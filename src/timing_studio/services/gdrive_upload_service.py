"""Google Drive API v3 resumable chunked upload service with folder dedup & shortcuts."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import csv
from dataclasses import dataclass
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import random
import re
import threading
import time
from typing import Callable
import requests

from timing_studio.domain.models import (
    GDriveFolderRecord,
    GDriveUploadItem,
    GDriveUploadJob,
    GDriveUploadOptions,
)
from timing_studio.persistence.gdrive_repository import GDriveUploadRepository
from .gdrive_auth import parse_drive_folder_id
from .photo_io import encode_web_ready_jpeg

DRIVE_FILES_URI = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URI = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
_SKIP_GENERATED_NAMES = {"gdrive_links.csv", "gdrive_links.json"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


class GDriveApiError(RuntimeError):
    """Raised on non-retryable Google Drive REST API failures."""

    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class UploadProgressSnapshot:
    """Snapshot pushed to UI during an active Google Drive upload job."""

    job_id: int
    phase: str  # "folders" | "uploading" | "shortcuts" | "sharing" | "done"
    total_files: int
    uploaded_files: int
    failed_files: int
    total_bytes: int
    uploaded_bytes: int
    speed_bps: float
    eta_sec: float | None
    current_label: str = ""


def _is_retryable_response(resp: requests.Response) -> bool:
    if resp.status_code in (429, 500, 502, 503, 504):
        return True
    if resp.status_code == 403:
        text = (resp.text or "").lower()
        return any(
            token in text
            for token in (
                "ratelimitexceeded",
                "userratelimitexceeded",
                "sharingratelimitexceeded",
                "backenderror",
            )
        )
    return False


def _escape_drive_q(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _folder_web_url(folder_id: str, provided: str = "") -> str:
    if provided:
        return provided
    return f"https://drive.google.com/drive/folders/{folder_id}" if folder_id else ""


def _file_web_url(file_id: str, provided: str = "") -> str:
    if provided:
        return provided
    return f"https://drive.google.com/file/d/{file_id}/view" if file_id else ""


def _quick_file_fingerprint(path: Path, size: int) -> str:
    """Compute fast deterministic fingerprint (head+tail 64KB + size) for shortcut dedup."""
    h = hashlib.sha1()
    h.update(str(size).encode("ascii"))
    chunk = 65536
    with path.open("rb") as f:
        h.update(f.read(chunk))
        if size > chunk:
            f.seek(max(chunk, size - chunk))
            h.update(f.read(chunk))
    return f"sha1:{size}:{h.hexdigest()[:20]}"


def _sleep_interruptible(seconds: float, stop_events: tuple[threading.Event | None, ...]) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < end:
        for ev in stop_events:
            if ev is not None and ev.is_set():
                return
        time.sleep(min(0.15, max(0.01, end - time.monotonic())))


class GDriveRestClient:
    """Thin Google Drive API v3 REST client with exponential backoff & resumable uploads."""

    def __init__(
        self,
        token_provider: Callable[[], str],
        session: requests.Session | None = None,
        max_retries: int = 5,
        base_backoff_sec: float = 0.8,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._token_provider = token_provider
        self._http = session or requests.Session()
        self.max_retries = max(0, int(max_retries))
        self.base_backoff_sec = max(0.01, float(base_backoff_sec))
        self._sleep_fn = sleep_fn

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {"Authorization": f"Bearer {self._token_provider()}"}
        if extra:
            hdrs.update(extra)
        return hdrs

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, object] | None = None,
        json_body: dict[str, object] | None = None,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
        stop_events: tuple[threading.Event | None, ...] = (),
        allowed_statuses: tuple[int, ...] = (200, 201),
    ) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            for ev in stop_events:
                if ev is not None and ev.is_set():
                    raise InterruptedError("Upload paused or cancelled")
            try:
                resp = self._http.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    data=data,
                    headers=self._headers(headers),
                    timeout=timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                if attempt >= self.max_retries:
                    raise GDriveApiError(f"Network error: {exc}") from exc
                delay = self.base_backoff_sec * (2**attempt) + random.uniform(0.0, 0.25)
                if self._sleep_fn is not None:
                    self._sleep_fn(delay)
                else:
                    _sleep_interruptible(delay, stop_events)
                continue

            if resp.status_code in allowed_statuses:
                return resp

            if _is_retryable_response(resp) and attempt < self.max_retries:
                retry_after = resp.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else 0.0
                except ValueError:
                    delay = 0.0
                if delay <= 0.0:
                    delay = self.base_backoff_sec * (2**attempt) + random.uniform(0.0, 0.35)
                if self._sleep_fn is not None:
                    self._sleep_fn(delay)
                else:
                    _sleep_interruptible(delay, stop_events)
                continue

            raise GDriveApiError(
                f"Drive API {method} HTTP {resp.status_code}: {(resp.text or '')[:260]}",
                status_code=resp.status_code,
            )

        raise GDriveApiError(f"Drive API request failed: {last_exc}")

    def find_folder(
        self,
        name: str,
        parent_id: str = "",
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[str, str] | None:
        parent_clause = (
            f" and '{_escape_drive_q(parent_id)}' in parents"
            if parent_id
            else " and 'root' in parents"
        )
        q = (
            f"name = '{_escape_drive_q(name)}' "
            f"and mimeType = '{FOLDER_MIME}' "
            f"and trashed = false{parent_clause}"
        )
        resp = self._request(
            "GET",
            DRIVE_FILES_URI,
            params={
                "q": q,
                "fields": "files(id,name,webViewLink)",
                "pageSize": 1,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
            stop_events=stop_events,
        )
        files = resp.json().get("files") or []
        if not files:
            return None
        fid = str(files[0]["id"])
        return fid, _folder_web_url(fid, str(files[0].get("webViewLink", "")))

    def create_folder(
        self,
        name: str,
        parent_id: str = "",
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[str, str]:
        meta: dict[str, object] = {"name": name, "mimeType": FOLDER_MIME}
        if parent_id:
            meta["parents"] = [parent_id]
        resp = self._request(
            "POST",
            DRIVE_FILES_URI,
            params={"fields": "id,webViewLink", "supportsAllDrives": "true"},
            json_body=meta,
            stop_events=stop_events,
        )
        data = resp.json()
        fid = str(data["id"])
        return fid, _folder_web_url(fid, str(data.get("webViewLink", "")))

    def find_or_create_folder(
        self,
        name: str,
        parent_id: str = "",
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[str, str]:
        existing = self.find_folder(name, parent_id=parent_id, stop_events=stop_events)
        if existing is not None:
            return existing
        return self.create_folder(name, parent_id=parent_id, stop_events=stop_events)

    def find_file(
        self,
        name: str,
        parent_id: str,
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[str, str] | None:
        q = (
            f"name = '{_escape_drive_q(name)}' "
            f"and '{_escape_drive_q(parent_id)}' in parents "
            f"and mimeType != '{FOLDER_MIME}' "
            f"and trashed = false"
        )
        resp = self._request(
            "GET",
            DRIVE_FILES_URI,
            params={
                "q": q,
                "fields": "files(id,webViewLink,size)",
                "pageSize": 1,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
            stop_events=stop_events,
        )
        files = resp.json().get("files") or []
        if not files:
            return None
        fid = str(files[0]["id"])
        return fid, _file_web_url(fid, str(files[0].get("webViewLink", "")))

    def start_resumable_upload(
        self,
        name: str,
        parent_id: str,
        mime_type: str,
        total_bytes: int,
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> str:
        meta = {"name": name, "parents": [parent_id]}
        resp = self._request(
            "POST",
            DRIVE_UPLOAD_URI,
            params={
                "uploadType": "resumable",
                "fields": "id,webViewLink",
                "supportsAllDrives": "true",
            },
            json_body=meta,
            headers={
                "X-Upload-Content-Type": mime_type,
                "X-Upload-Content-Length": str(int(total_bytes)),
            },
            stop_events=stop_events,
            allowed_statuses=(200,),
        )
        loc = resp.headers.get("Location") or resp.headers.get("location") or ""
        if not loc:
            raise GDriveApiError("Google Drive tidak mengembalikan header Location untuk resumable upload.")
        return loc

    def query_resumable_status(
        self,
        resumable_uri: str,
        total_bytes: int,
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[int | None, dict | None]:
        """Check current uploaded byte offset for a resumable session URI."""
        resp = self._request(
            "PUT",
            resumable_uri,
            headers={"Content-Range": f"bytes */{int(total_bytes)}"},
            stop_events=stop_events,
            allowed_statuses=(200, 201, 308, 404, 410),
        )
        if resp.status_code in (200, 201):
            return total_bytes, resp.json()
        if resp.status_code in (404, 410):
            return None, None
        rng = resp.headers.get("Range") or resp.headers.get("range") or ""
        m = re.search(r"bytes=0-(\d+)", rng)
        if m:
            return int(m.group(1)) + 1, None
        return 0, None

    def upload_chunk(
        self,
        resumable_uri: str,
        chunk: bytes,
        start_byte: int,
        total_bytes: int,
        mime_type: str,
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[int, dict | None]:
        if total_bytes == 0:
            hdrs = {"Content-Type": mime_type, "Content-Length": "0"}
        else:
            end_byte = start_byte + len(chunk) - 1
            hdrs = {
                "Content-Type": mime_type,
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {start_byte}-{end_byte}/{total_bytes}",
            }
        resp = self._request(
            "PUT",
            resumable_uri,
            data=chunk,
            headers=hdrs,
            timeout=120.0,
            stop_events=stop_events,
            allowed_statuses=(200, 201, 308, 404, 410),
        )
        if resp.status_code in (200, 201):
            return total_bytes, resp.json()
        if resp.status_code in (404, 410):
            raise GDriveApiError("Resumable upload URI expired", status_code=resp.status_code)
        rng = resp.headers.get("Range") or resp.headers.get("range") or ""
        m = re.search(r"bytes=0-(\d+)", rng)
        if m:
            return int(m.group(1)) + 1, None
        return start_byte + len(chunk), None

    def create_shortcut(
        self,
        name: str,
        parent_id: str,
        target_file_id: str,
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> tuple[str, str]:
        meta = {
            "name": name,
            "mimeType": SHORTCUT_MIME,
            "parents": [parent_id],
            "shortcutDetails": {"targetId": target_file_id},
        }
        resp = self._request(
            "POST",
            DRIVE_FILES_URI,
            params={"fields": "id,webViewLink", "supportsAllDrives": "true"},
            json_body=meta,
            stop_events=stop_events,
        )
        data = resp.json()
        fid = str(data["id"])
        return fid, _file_web_url(fid, str(data.get("webViewLink", "")))

    def set_anyone_reader(
        self,
        file_id: str,
        stop_events: tuple[threading.Event | None, ...] = (),
    ) -> None:
        self._request(
            "POST",
            f"{DRIVE_FILES_URI}/{file_id}/permissions",
            params={"supportsAllDrives": "true"},
            json_body={"type": "anyone", "role": "reader"},
            stop_events=stop_events,
            allowed_statuses=(200, 201),
        )


def _load_export_manifest_metadata(
    local_root: Path,
) -> tuple[dict[str, dict[str, object]], dict[str, int]]:
    """Read photo_tags.json (if present) for folder BIB metadata and rel_path -> photo_id."""
    manifest_path = local_root / "photo_tags.json"
    folder_meta: dict[str, dict[str, object]] = {}
    photo_id_by_rel: dict[str, int] = {}
    if not manifest_path.is_file():
        return folder_meta, photo_id_by_rel
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        for f in data.get("folders") or []:
            rdir = str(f.get("rel_dir", "")).strip("/")
            if rdir:
                folder_meta[rdir] = f
        for p in data.get("photos") or []:
            pid = p.get("photo_id")
            if pid is None:
                continue
            for rp in p.get("exported_paths") or []:
                photo_id_by_rel[str(rp).replace("\\", "/")] = int(pid)
    except Exception:
        pass
    return folder_meta, photo_id_by_rel


def _infer_bib_from_rel_dir(rel_dir: str) -> tuple[str, str]:
    if not rel_dir or rel_dir.startswith("_"):
        return "", ""
    leaf = rel_dir.split("/")[-1]
    if "_" in leaf:
        bib, name = leaf.split("_", 1)
        return bib.strip(), name.strip()
    return leaf.strip(), ""


def prepare_upload_job(
    repo: GDriveUploadRepository,
    options: GDriveUploadOptions,
) -> GDriveUploadJob:
    """Scan local exported folder and persist a resumable Google Drive upload job."""
    root = Path(options.local_root_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"Folder hasil photo tagging tidak ditemukan: {root}")

    remote_name = (options.remote_root_name or root.name or "PhotoTagging_Export").strip()
    upload_mode = (
        "shortcut_dedup" if options.upload_mode == "shortcut_dedup" else "mirror"
    )
    quality_mode = (
        options.image_quality_mode
        if options.image_quality_mode in ("original", "web_2048", "web_2400")
        else "original"
    )
    share_mode = (
        options.share_mode
        if options.share_mode in ("private", "root_anyone", "per_bib_anyone")
        else "private"
    )

    _, photo_id_by_rel = _load_export_manifest_metadata(root)

    discovered: list[tuple[Path, str, str, int, int, int | None]] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        for fname in sorted(filenames, key=str.lower):
            if fname.lower() in _SKIP_GENERATED_NAMES:
                continue
            fpath = base / fname
            try:
                st = fpath.stat()
            except OSError:
                continue
            rel_path = str(fpath.relative_to(root)).replace("\\", "/")
            rel_dir = (
                ""
                if base == root
                else str(base.relative_to(root)).replace("\\", "/")
            )
            pid = photo_id_by_rel.get(rel_path)
            discovered.append((fpath, rel_path, rel_dir, int(st.st_size), int(st.st_mtime_ns), pid))

    if not discovered:
        raise ValueError(f"Tidak ada file untuk di-upload di folder: {root}")

    job = repo.create_job(
        GDriveUploadJob(
            session_id=options.session_id,
            local_root_dir=str(root),
            remote_root_name=remote_name,
            upload_mode=upload_mode,
            image_quality_mode=quality_mode,
            share_mode=share_mode,
            status="queued",
        )
    )
    assert job.id is not None

    items: list[GDriveUploadItem] = []
    if upload_mode == "shortcut_dedup":
        # Group image files by content fingerprint (detects hardlinks & duplicate copies).
        inode_key_cache: dict[tuple[int, int], str] = {}
        groups: dict[str, list[tuple[Path, str, str, int, int, int | None]]] = {}
        non_image_entries: list[tuple[Path, str, str, int, int, int | None]] = []

        for entry in discovered:
            fpath, rel_path, rel_dir, fsize, mtime_ns, pid = entry
            if fpath.suffix.lower() not in _IMAGE_EXTS:
                non_image_entries.append(entry)
                continue
            if pid is not None:
                ckey = f"photo:{pid}"
            else:
                try:
                    st = fpath.stat()
                    ino_pair = (int(st.st_dev), int(st.st_ino))
                except OSError:
                    ino_pair = (0, 0)
                if ino_pair[1] != 0 and ino_pair in inode_key_cache:
                    ckey = inode_key_cache[ino_pair]
                else:
                    ckey = _quick_file_fingerprint(fpath, fsize)
                    if ino_pair[1] != 0:
                        inode_key_cache[ino_pair] = ckey
            groups.setdefault(ckey, []).append(entry)

        used_canonical_names: set[str] = set()
        for ckey, group in groups.items():
            if len(group) == 1:
                fpath, rel_path, rel_dir, fsize, mtime_ns, pid = group[0]
                items.append(
                    GDriveUploadItem(
                        job_id=job.id,
                        source_photo_id=pid,
                        content_key=ckey,
                        local_path=str(fpath),
                        rel_path=rel_path,
                        rel_dir=rel_dir,
                        file_name=fpath.name,
                        file_size=fsize,
                        mtime_ns=mtime_ns,
                        is_shortcut=False,
                    )
                )
            else:
                first_path, _rp, _rd, fsize, mtime_ns, pid = group[0]
                cname = first_path.name
                counter = 2
                while cname.lower() in used_canonical_names:
                    cname = f"{first_path.stem}_{counter}{first_path.suffix}"
                    counter += 1
                used_canonical_names.add(cname.lower())

                items.append(
                    GDriveUploadItem(
                        job_id=job.id,
                        source_photo_id=pid,
                        content_key=ckey,
                        local_path=str(first_path),
                        rel_path=f"_all_photos/{cname}",
                        rel_dir="_all_photos",
                        file_name=cname,
                        file_size=fsize,
                        mtime_ns=mtime_ns,
                        is_shortcut=False,
                    )
                )
                for fpath, rel_path, rel_dir, _sz, _mt, gpid in group:
                    items.append(
                        GDriveUploadItem(
                            job_id=job.id,
                            source_photo_id=gpid,
                            content_key=ckey,
                            local_path=str(fpath),
                            rel_path=rel_path,
                            rel_dir=rel_dir,
                            file_name=fpath.name,
                            file_size=0,
                            mtime_ns=mtime_ns,
                            is_shortcut=True,
                        )
                    )

        for fpath, rel_path, rel_dir, fsize, mtime_ns, pid in non_image_entries:
            items.append(
                GDriveUploadItem(
                    job_id=job.id,
                    source_photo_id=pid,
                    content_key="",
                    local_path=str(fpath),
                    rel_path=rel_path,
                    rel_dir=rel_dir,
                    file_name=fpath.name,
                    file_size=fsize,
                    mtime_ns=mtime_ns,
                    is_shortcut=False,
                )
            )
    else:
        for fpath, rel_path, rel_dir, fsize, mtime_ns, pid in discovered:
            items.append(
                GDriveUploadItem(
                    job_id=job.id,
                    source_photo_id=pid,
                    content_key="",
                    local_path=str(fpath),
                    rel_path=rel_path,
                    rel_dir=rel_dir,
                    file_name=fpath.name,
                    file_size=fsize,
                    mtime_ns=mtime_ns,
                    is_shortcut=False,
                )
            )

    repo.seed_items(job.id, items)
    refreshed = repo.get_job(job.id)
    assert refreshed is not None
    return refreshed


def export_gdrive_links_manifest(
    repo: GDriveUploadRepository,
    job_id: int,
    dest_dir: str | Path | None = None,
) -> tuple[Path, Path]:
    """Write gdrive_links.csv and gdrive_links.json summarizing uploaded runner folders."""
    job = repo.get_job(job_id)
    if job is None:
        raise ValueError(f"Upload job {job_id} not found")
    out_root = Path(dest_dir) if dest_dir else Path(job.local_root_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    folders = repo.list_folders(job_id)

    csv_path = out_root / "gdrive_links.csv"
    rows_json: list[dict[str, object]] = []
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "rel_dir",
                "bib",
                "runner_name",
                "category",
                "photo_count",
                "drive_folder_id",
                "share_url",
                "is_public_link",
            ]
        )
        for fld in folders:
            if fld.rel_dir in ("", "_all_photos"):
                continue
            writer.writerow(
                [
                    fld.rel_dir,
                    fld.bib,
                    fld.runner_name,
                    fld.category,
                    fld.photo_count,
                    fld.remote_folder_id,
                    fld.remote_web_link,
                    "1" if fld.share_enabled else "0",
                ]
            )
            rows_json.append(
                {
                    "rel_dir": fld.rel_dir,
                    "bib": fld.bib,
                    "runner_name": fld.runner_name,
                    "category": fld.category,
                    "photo_count": fld.photo_count,
                    "drive_folder_id": fld.remote_folder_id,
                    "share_url": fld.remote_web_link,
                    "is_public_link": fld.share_enabled,
                }
            )

    json_path = out_root / "gdrive_links.json"
    json_payload = {
        "job_id": job.id,
        "remote_root_name": job.remote_root_name,
        "remote_root_folder_id": job.remote_root_folder_id,
        "remote_root_url": job.remote_root_url,
        "upload_mode": job.upload_mode,
        "image_quality_mode": job.image_quality_mode,
        "share_mode": job.share_mode,
        "total_files": job.total_files,
        "uploaded_files": job.uploaded_files,
        "failed_files": job.failed_files,
        "folders": rows_json,
    }
    json_path.write_text(json.dumps(json_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return csv_path, json_path


def _ensure_folder_tree(
    repo: GDriveUploadRepository,
    client: GDriveRestClient,
    job: GDriveUploadJob,
    parent_folder_id: str,
    stop_events: tuple[threading.Event | None, ...],
    progress_emit: Callable[[str, str], None],
) -> dict[str, GDriveFolderRecord]:
    """Sequentially create and cache all required Google Drive subfolders to prevent duplicates."""
    assert job.id is not None
    folder_map = repo.get_folder_map(job.id)
    clean_parent = parse_drive_folder_id(parent_folder_id)

    if "" not in folder_map:
        if job.remote_root_folder_id:
            root_id = job.remote_root_folder_id
            root_url = _folder_web_url(root_id, job.remote_root_url)
        else:
            progress_emit("folders", f"Membuat folder root: {job.remote_root_name}")
            root_id, root_url = client.find_or_create_folder(
                job.remote_root_name,
                parent_id=clean_parent,
                stop_events=stop_events,
            )
            repo.set_job_remote_root(job.id, root_id, root_url)
            job.remote_root_folder_id = root_id
            job.remote_root_url = root_url
        root_rec = GDriveFolderRecord(
            job_id=job.id,
            rel_dir="",
            remote_folder_id=root_id,
            remote_web_link=root_url,
        )
        repo.upsert_folder(root_rec)
        folder_map[""] = root_rec

    all_items = repo.list_items(job.id)
    counts_by_dir: dict[str, int] = {}
    needed_dirs: set[str] = set()
    for it in all_items:
        rdir = it.rel_dir.strip("/")
        if rdir:
            if Path(it.file_name).suffix.lower() in _IMAGE_EXTS:
                counts_by_dir[rdir] = counts_by_dir.get(rdir, 0) + 1
            parts = rdir.split("/")
            for i in range(1, len(parts) + 1):
                needed_dirs.add("/".join(parts[:i]))

    manifest_folders, _ = _load_export_manifest_metadata(Path(job.local_root_dir))

    for rdir in sorted(needed_dirs, key=lambda s: (s.count("/"), s.lower())):
        if rdir in folder_map and folder_map[rdir].remote_folder_id:
            rec = folder_map[rdir]
            rec.photo_count = counts_by_dir.get(rdir, rec.photo_count)
            repo.upsert_folder(rec)
            continue
        parent_rel = "/".join(rdir.split("/")[:-1])
        leaf_name = rdir.split("/")[-1]
        parent_drive_id = folder_map[parent_rel].remote_folder_id
        progress_emit("folders", f"Folder: {rdir}")
        fid, furl = client.find_or_create_folder(
            leaf_name, parent_id=parent_drive_id, stop_events=stop_events
        )
        m = manifest_folders.get(rdir, {})
        bib = str(m.get("bib", ""))
        rname = str(m.get("runner_name", ""))
        cat = str(m.get("category", ""))
        if not bib and rdir in counts_by_dir:
            bib, rname = _infer_bib_from_rel_dir(rdir)
        rec = GDriveFolderRecord(
            job_id=job.id,
            rel_dir=rdir,
            remote_folder_id=fid,
            remote_web_link=furl,
            bib=bib,
            runner_name=rname,
            category=cat,
            photo_count=counts_by_dir.get(rdir, 0),
        )
        repo.upsert_folder(rec)
        folder_map[rdir] = rec

    return folder_map


def execute_upload_job(
    repo: GDriveUploadRepository,
    client: GDriveRestClient,
    job_id: int,
    *,
    parent_folder_id: str = "",
    chunk_size_mb: int = 8,
    max_workers: int = 3,
    web_jpeg_quality: int = 85,
    export_links_csv: bool = True,
    progress_cb: Callable[[UploadProgressSnapshot], None] | None = None,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
) -> GDriveUploadJob:
    """Execute or resume a persistent Google Drive upload job."""
    job = repo.get_job(job_id)
    if job is None:
        raise ValueError(f"Upload job {job_id} tidak ditemukan")

    stop_events = (pause_event, cancel_event)
    # Chunk size must be a positive multiple of 256 KiB per Google Drive resumable spec.
    chunk_bytes = max(256 * 1024, (max(1, int(chunk_size_mb)) * 1024 * 1024 // (256 * 1024)) * 256 * 1024)
    workers = max(1, min(6, int(max_workers)))
    repo.set_job_status(job_id, "running")

    start_time = time.monotonic()
    stats_lock = threading.Lock()
    initial_bytes = job.uploaded_bytes
    live_bytes = job.uploaded_bytes
    live_uploaded_files = job.uploaded_files
    live_failed_files = job.failed_files
    total_files = job.total_files
    total_bytes = job.total_bytes
    item_byte_tracker: dict[int, int] = {}

    def emit(phase: str, label: str = "") -> None:
        if progress_cb is None:
            return
        with stats_lock:
            elapsed = max(0.05, time.monotonic() - start_time)
            delta = max(0, live_bytes - initial_bytes)
            speed = delta / elapsed
            remaining = max(0, total_bytes - live_bytes)
            eta = (remaining / speed) if speed > 100.0 and remaining > 0 else None
            snap = UploadProgressSnapshot(
                job_id=job_id,
                phase=phase,
                total_files=total_files,
                uploaded_files=live_uploaded_files,
                failed_files=live_failed_files,
                total_bytes=total_bytes,
                uploaded_bytes=min(live_bytes, max(total_bytes, live_bytes)),
                speed_bps=speed,
                eta_sec=eta,
                current_label=label,
            )
        progress_cb(snap)

    def add_live_bytes(item_id: int, new_offset: int, baseline: int) -> None:
        nonlocal live_bytes
        with stats_lock:
            prev = item_byte_tracker.get(item_id, baseline)
            if new_offset > prev:
                live_bytes += new_offset - prev
                item_byte_tracker[item_id] = new_offset

    db_write_lock = threading.Lock()

    try:
        folder_map = _ensure_folder_tree(
            repo, client, job, parent_folder_id, stop_events, emit
        )
        actionable = repo.list_actionable_items(job_id)
        for it in actionable:
            assert it.id is not None
            item_byte_tracker[it.id] = it.bytes_uploaded

        regular_items = [it for it in actionable if not it.is_shortcut]
        shortcut_items = [it for it in actionable if it.is_shortcut]

        def _upload_one_regular(item: GDriveUploadItem) -> None:
            nonlocal live_uploaded_files, live_failed_files
            assert item.id is not None
            local_file = Path(item.local_path)
            if not local_file.is_file():
                with db_write_lock:
                    repo.mark_item_failed(item.id, f"File lokal hilang: {local_file}")
                with stats_lock:
                    live_failed_files += 1
                emit("uploading", item.rel_path)
                return

            folder_rec = folder_map.get(item.rel_dir.strip("/")) or folder_map[""]
            parent_id = folder_rec.remote_folder_id
            if item.remote_folder_id != parent_id:
                with db_write_lock:
                    repo.update_item_folder(item.id, parent_id)

            # Determine payload (original stream vs on-the-fly web-ready resized JPEG).
            is_img = local_file.suffix.lower() in _IMAGE_EXTS
            web_bytes: bytes | None = None
            upload_name = item.file_name
            if is_img and job.image_quality_mode in ("web_2048", "web_2400"):
                target_edge = 2048 if job.image_quality_mode == "web_2048" else 2400
                web_bytes = encode_web_ready_jpeg(
                    local_file, max_edge=target_edge, quality=web_jpeg_quality
                )
                mime_type = "image/jpeg"
                if local_file.suffix.lower() not in (".jpg", ".jpeg"):
                    upload_name = f"{local_file.stem}.jpg"
                payload_size = len(web_bytes)
            else:
                mime_type = mimetypes.guess_type(local_file.name)[0] or "application/octet-stream"
                payload_size = local_file.stat().st_size

            # Idempotency check if not resuming an in-progress URI.
            resumable_uri = item.resumable_uri
            offset = 0
            if not resumable_uri:
                existing = client.find_file(upload_name, parent_id, stop_events=stop_events)
                if existing is not None:
                    fid, furl = existing
                    with db_write_lock:
                        repo.mark_item_done(item.id, fid, furl, item.file_size, status="skipped")
                    add_live_bytes(item.id, item.file_size, item.bytes_uploaded)
                    with stats_lock:
                        live_uploaded_files += 1
                    emit("uploading", f"Skipped (exists): {item.file_name}")
                    return

            # Validate existing resumable URI offset if resuming.
            if resumable_uri:
                try:
                    queried_offset, completed_meta = client.query_resumable_status(
                        resumable_uri, payload_size, stop_events=stop_events
                    )
                    if completed_meta is not None:
                        fid = str(completed_meta["id"])
                        furl = _file_web_url(fid, str(completed_meta.get("webViewLink", "")))
                        with db_write_lock:
                            repo.mark_item_done(item.id, fid, furl, item.file_size)
                        add_live_bytes(item.id, item.file_size, item.bytes_uploaded)
                        with stats_lock:
                            live_uploaded_files += 1
                        emit("uploading", item.file_name)
                        return
                    if queried_offset is None:
                        resumable_uri = ""
                        offset = 0
                    else:
                        offset = queried_offset
                except InterruptedError:
                    raise
                except Exception:
                    resumable_uri = ""
                    offset = 0

            if not resumable_uri:
                resumable_uri = client.start_resumable_upload(
                    upload_name, parent_id, mime_type, payload_size, stop_events=stop_events
                )
                with db_write_lock:
                    repo.update_item_progress(item.id, resumable_uri, 0, status="uploading")

            # Stream chunks
            completed_meta: dict | None = None
            if payload_size == 0:
                _, completed_meta = client.upload_chunk(
                    resumable_uri, b"", 0, 0, mime_type, stop_events=stop_events
                )
            elif web_bytes is not None:
                while offset < payload_size:
                    chunk = web_bytes[offset : offset + chunk_bytes]
                    next_off, meta = client.upload_chunk(
                        resumable_uri, chunk, offset, payload_size, mime_type, stop_events=stop_events
                    )
                    offset = next_off
                    scaled_prog = int(round((offset / max(1, payload_size)) * item.file_size))
                    with db_write_lock:
                        repo.update_item_progress(item.id, resumable_uri, scaled_prog, status="uploading")
                    add_live_bytes(item.id, scaled_prog, item.bytes_uploaded)
                    emit("uploading", item.file_name)
                    if meta is not None:
                        completed_meta = meta
                        break
            else:
                with local_file.open("rb") as fh:
                    while offset < payload_size:
                        fh.seek(offset)
                        chunk = fh.read(chunk_bytes)
                        if not chunk:
                            break
                        next_off, meta = client.upload_chunk(
                            resumable_uri,
                            chunk,
                            offset,
                            payload_size,
                            mime_type,
                            stop_events=stop_events,
                        )
                        offset = next_off
                        with db_write_lock:
                            repo.update_item_progress(item.id, resumable_uri, offset, status="uploading")
                        add_live_bytes(item.id, offset, item.bytes_uploaded)
                        emit("uploading", item.file_name)
                        if meta is not None:
                            completed_meta = meta
                            break

            if completed_meta is None:
                raise GDriveApiError("Upload selesai tanpa metadata file dari Google Drive.")

            fid = str(completed_meta["id"])
            furl = _file_web_url(fid, str(completed_meta.get("webViewLink", "")))
            with db_write_lock:
                repo.mark_item_done(item.id, fid, furl, item.file_size)
            add_live_bytes(item.id, item.file_size, item.bytes_uploaded)
            with stats_lock:
                live_uploaded_files += 1
            emit("uploading", item.file_name)

        # Phase 2: Parallel resumable upload for canonical/regular files
        if regular_items:
            emit("uploading", f"Mengunggah {len(regular_items)} file...")
            idx = 0
            in_flight: dict[Future[None], GDriveUploadItem] = {}
            max_queued = workers * 2
            with ThreadPoolExecutor(max_workers=workers) as pool:
                while idx < len(regular_items) or in_flight:
                    stopping = any(ev is not None and ev.is_set() for ev in stop_events)
                    while not stopping and idx < len(regular_items) and len(in_flight) < max_queued:
                        it = regular_items[idx]
                        idx += 1
                        fut = pool.submit(_upload_one_regular, it)
                        in_flight[fut] = it
                    if not in_flight:
                        break
                    done_set, _ = wait(in_flight.keys(), timeout=0.25, return_when=FIRST_COMPLETED)
                    for fut in done_set:
                        it = in_flight.pop(fut)
                        try:
                            fut.result()
                        except InterruptedError:
                            pass
                        except Exception as exc:
                            assert it.id is not None
                            with db_write_lock:
                                repo.mark_item_failed(it.id, str(exc))
                            with stats_lock:
                                live_failed_files += 1
                            emit("uploading", f"Error: {it.file_name}")

        if cancel_event is not None and cancel_event.is_set():
            repo.recompute_job_counts(job_id)
            repo.set_job_status(job_id, "cancelled")
            return repo.get_job(job_id) or job
        if pause_event is not None and pause_event.is_set():
            repo.recompute_job_counts(job_id)
            repo.set_job_status(job_id, "paused")
            return repo.get_job(job_id) or job

        # Phase 3: Create Drive shortcuts for multi-runner deduplicated photos
        if shortcut_items:
            emit("shortcuts", f"Membuat {len(shortcut_items)} Google Drive shortcut...")
            content_map = repo.get_uploaded_content_map(job_id)
            for it in shortcut_items:
                if any(ev is not None and ev.is_set() for ev in stop_events):
                    break
                assert it.id is not None
                target = content_map.get(it.content_key)
                if target is None:
                    repo.mark_item_failed(
                        it.id, "File utama (_all_photos) belum berhasil di-upload untuk shortcut."
                    )
                    with stats_lock:
                        live_failed_files += 1
                    continue
                parent_id = (folder_map.get(it.rel_dir.strip("/")) or folder_map[""]).remote_folder_id
                try:
                    existing = client.find_file(it.file_name, parent_id, stop_events=stop_events)
                    if existing is not None:
                        sid, surl = existing
                        repo.mark_item_done(it.id, sid, surl, 0, status="skipped")
                    else:
                        sid, surl = client.create_shortcut(
                            it.file_name, parent_id, target[0], stop_events=stop_events
                        )
                        repo.mark_item_done(it.id, sid, surl, 0, status="done")
                    with stats_lock:
                        live_uploaded_files += 1
                    emit("shortcuts", f"Shortcut: {it.rel_path}")
                except InterruptedError:
                    break
                except Exception as exc:
                    repo.mark_item_failed(it.id, str(exc))
                    with stats_lock:
                        live_failed_files += 1

        if cancel_event is not None and cancel_event.is_set():
            repo.recompute_job_counts(job_id)
            repo.set_job_status(job_id, "cancelled")
            return repo.get_job(job_id) or job
        if pause_event is not None and pause_event.is_set():
            repo.recompute_job_counts(job_id)
            repo.set_job_status(job_id, "paused")
            return repo.get_job(job_id) or job

        # Phase 4: Optional share permissions (default private!)
        if job.share_mode == "root_anyone" and "" in folder_map:
            root_rec = folder_map[""]
            if not root_rec.share_enabled:
                emit("sharing", "Mengatur izin read-only pada folder root...")
                client.set_anyone_reader(root_rec.remote_folder_id, stop_events=stop_events)
                for rec in folder_map.values():
                    rec.share_enabled = True
                    repo.upsert_folder(rec)
        elif job.share_mode == "per_bib_anyone":
            # In shortcut_dedup mode, _all_photos must also be readable so shortcuts open!
            for rdir, rec in sorted(folder_map.items()):
                if any(ev is not None and ev.is_set() for ev in stop_events):
                    break
                if rdir == "" or rec.share_enabled:
                    continue
                if rdir == "_all_photos" or rec.bib or rec.photo_count > 0:
                    emit("sharing", f"Share folder: {rdir}")
                    client.set_anyone_reader(rec.remote_folder_id, stop_events=stop_events)
                    rec.share_enabled = True
                    repo.upsert_folder(rec)

        refreshed = repo.recompute_job_counts(job_id) or job
        final_status = "done" if refreshed.failed_files == 0 else "partial_error"
        repo.set_job_status(job_id, final_status, completed=(final_status == "done"))

        if export_links_csv:
            try:
                export_gdrive_links_manifest(repo, job_id)
            except Exception:
                pass

        final_job = repo.get_job(job_id) or refreshed
        emit("done", "Selesai" if final_status == "done" else f"{final_job.failed_files} gagal")
        return final_job
    except InterruptedError:
        repo.recompute_job_counts(job_id)
        if cancel_event is not None and cancel_event.is_set():
            repo.set_job_status(job_id, "cancelled")
        else:
            repo.set_job_status(job_id, "paused")
        return repo.get_job(job_id) or job
