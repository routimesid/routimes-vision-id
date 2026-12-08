"""Unit tests for Google Drive OAuth DPAPI protection, resumable upload, retry & shortcuts."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from io import BytesIO
from PIL import Image
import pytest

from timing_studio.domain.models import GDriveUploadOptions
from timing_studio.persistence import DatabaseManager, GDriveUploadRepository
from timing_studio.services import (
    GDriveAuthManager,
    GDriveRestClient,
    OAuthTokenData,
    execute_upload_job,
    parse_drive_folder_id,
    prepare_upload_job,
    protect_token_bytes,
    unprotect_token_bytes,
)


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        json_data: dict | None = None,
        headers: dict[str, str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}
        self.text = text or (json.dumps(json_data) if json_data is not None else "")

    def json(self) -> dict:
        if self._json is None:
            return {}
        return self._json


class _FakeDriveSession:
    """In-memory mock of Google Drive API v3 REST endpoints including resumable uploads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self.folders: dict[str, dict] = {}
        self.files: dict[str, dict] = {}
        self.shortcuts: dict[str, dict] = {}
        self.permissions: dict[str, list[dict]] = {}
        self.uploads: dict[str, dict] = {}
        self.fail_once_429 = False
        self.fail_second_chunk_for: set[str] = set()
        self._failed_429_done = False

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    def request(
        self,
        method: str,
        url: str,
        *,
        params=None,
        json=None,
        data=None,
        headers=None,
        timeout=None,
    ) -> _FakeResponse:
        with self._lock:
            params = params or {}
            headers = headers or {}
            assert headers.get("Authorization", "").startswith("Bearer ")

            # Inject a transient 429 rate-limit once when requested
            if self.fail_once_429 and not self._failed_429_done:
                self._failed_429_done = True
                return _FakeResponse(429, {"error": "rateLimitExceeded"}, headers={"Retry-After": "0.01"})

            # 1. Permissions endpoint
            m_perm = re.search(r"/drive/v3/files/([^/]+)/permissions$", url)
            if method == "POST" and m_perm:
                fid = m_perm.group(1)
                self.permissions.setdefault(fid, []).append(json or {})
                return _FakeResponse(200, {"id": self._next_id("perm")})

            # 2. Resumable upload initiation
            if method == "POST" and "/upload/drive/v3/files" in url and params.get("uploadType") == "resumable":
                uid = self._next_id("sess")
                uri = f"https://mock.upload/{uid}"
                total = int(headers.get("X-Upload-Content-Length", "0"))
                self.uploads[uri] = {
                    "name": json["name"],
                    "parent": json["parents"][0],
                    "total": total,
                    "buf": bytearray(),
                    "chunk_calls": 0,
                    "done_meta": None,
                }
                return _FakeResponse(200, {}, headers={"Location": uri})

            # 3. Resumable upload chunk / status probe
            if method == "PUT" and url.startswith("https://mock.upload/"):
                up = self.uploads.get(url)
                if up is None:
                    return _FakeResponse(404, text="not found")
                cr = headers.get("Content-Range", "")
                if cr.startswith("bytes */"):
                    if up["done_meta"] is not None:
                        return _FakeResponse(200, up["done_meta"])
                    n = len(up["buf"])
                    hdr = {"Range": f"bytes=0-{n - 1}"} if n > 0 else {}
                    return _FakeResponse(308, headers=hdr)

                up["chunk_calls"] += 1
                if up["name"] in self.fail_second_chunk_for and up["chunk_calls"] == 2:
                    self.fail_second_chunk_for.remove(up["name"])
                    # Return non-retryable 400 to force item failure mid-file and test SQLite resume!
                    return _FakeResponse(400, text="simulated mid-upload abort")

                chunk = data or b""
                if up["total"] > 0:
                    m_rng = re.match(r"bytes (\d+)-(\d+)/(\d+)", cr)
                    assert m_rng is not None, f"Bad Content-Range: {cr}"
                    start = int(m_rng.group(1))
                    assert start == len(up["buf"]), f"Expected offset {len(up['buf'])}, got {start}"
                    up["buf"].extend(chunk)

                if len(up["buf"]) >= up["total"]:
                    fid = self._next_id("file")
                    meta = {
                        "id": fid,
                        "name": up["name"],
                        "parent": up["parent"],
                        "bytes": bytes(up["buf"]),
                        "webViewLink": f"https://drive.google.com/file/d/{fid}/view",
                    }
                    self.files[fid] = meta
                    up["done_meta"] = {"id": fid, "webViewLink": meta["webViewLink"]}
                    return _FakeResponse(200, up["done_meta"])
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(up['buf']) - 1}"})

            # 4. List / search folders or files
            if method == "GET" and url.endswith("/drive/v3/files"):
                q = str(params.get("q", ""))
                m_name = re.search(r"name = '([^']+)'", q)
                m_par = re.search(r"'([^']+)' in parents", q)
                name = m_name.group(1) if m_name else ""
                parent = m_par.group(1) if m_par else "root"
                if "mimeType = 'application/vnd.google-apps.folder'" in q:
                    matches = [
                        {"id": fid, "name": f["name"], "webViewLink": f["webViewLink"]}
                        for fid, f in self.folders.items()
                        if f["name"] == name and f["parent"] == parent
                    ]
                    return _FakeResponse(200, {"files": matches})
                matches = [
                    {"id": fid, "name": f["name"], "webViewLink": f["webViewLink"]}
                    for fid, f in list(self.files.items()) + list(self.shortcuts.items())
                    if f["name"] == name and f["parent"] == parent
                ]
                return _FakeResponse(200, {"files": matches})

            # 5. Create folder or shortcut
            if method == "POST" and url.endswith("/drive/v3/files"):
                mime = json.get("mimeType", "")
                parent = (json.get("parents") or ["root"])[0]
                if mime == "application/vnd.google-apps.folder":
                    fid = self._next_id("fld")
                    rec = {
                        "id": fid,
                        "name": json["name"],
                        "parent": parent,
                        "webViewLink": f"https://drive.google.com/drive/folders/{fid}",
                    }
                    self.folders[fid] = rec
                    return _FakeResponse(200, {"id": fid, "webViewLink": rec["webViewLink"]})
                if mime == "application/vnd.google-apps.shortcut":
                    sid = self._next_id("sc")
                    rec = {
                        "id": sid,
                        "name": json["name"],
                        "parent": parent,
                        "targetId": json["shortcutDetails"]["targetId"],
                        "webViewLink": f"https://drive.google.com/file/d/{sid}/view",
                    }
                    self.shortcuts[sid] = rec
                    return _FakeResponse(200, {"id": sid, "webViewLink": rec["webViewLink"]})

            raise AssertionError(f"Unhandled mock request: {method} {url} {params}")


def test_parse_drive_folder_id_variants() -> None:
    assert parse_drive_folder_id("") == ""
    assert parse_drive_folder_id("1AbCdEfGhIjKlMnOpQr") == "1AbCdEfGhIjKlMnOpQr"
    assert (
        parse_drive_folder_id("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp?usp=sharing")
        == "1AbCdEfGhIjKlMnOp"
    )
    assert (
        parse_drive_folder_id("https://drive.google.com/drive/u/0/folders/9XyZ_0123456789ab")
        == "9XyZ_0123456789ab"
    )
    assert (
        parse_drive_folder_id("https://drive.google.com/open?id=1OpenLinkFolderId99")
        == "1OpenLinkFolderId99"
    )


def test_dpapi_token_protection_and_refresh(tmp_path: Path) -> None:
    secret_raw = b'{"access_token":"super-secret-xyz","refresh_token":"ref-123"}'
    protected = protect_token_bytes(secret_raw)
    if sys.platform == "win32":
        assert protected.startswith(b"DPAPI1:")
        assert b"super-secret-xyz" not in protected
    assert unprotect_token_bytes(protected) == secret_raw

    # Auto-refresh test with fake HTTP session
    class _RefreshHttp:
        def __init__(self) -> None:
            self.calls = 0

        def post(self, url, data=None, params=None, timeout=None):
            self.calls += 1
            if "revoke" in url:
                return _FakeResponse(200)
            assert data["grant_type"] == "refresh_token"
            return _FakeResponse(200, {"access_token": "fresh-tok-999", "expires_in": 3600})

    cs_path = tmp_path / "client_secret.json"
    cs_path.write_text(
        json.dumps(
            {"installed": {"client_id": "cid-1", "client_secret": "csec-1"}}
        ),
        encoding="utf-8",
    )
    http = _RefreshHttp()
    mgr = GDriveAuthManager(tmp_path / ".secrets" / "gdrive_token.bin", session=http)  # type: ignore[arg-type]
    mgr.save_token(
        OAuthTokenData(
            access_token="old-expired",
            refresh_token="ref-abc",
            expires_at=time.time() - 60,
            account_email="eo@example.com",
        )
    )
    tok = mgr.get_valid_access_token(cs_path)
    assert tok == "fresh-tok-999"
    assert http.calls == 1
    mgr.sign_out()
    assert not mgr.has_token()


def test_mirror_upload_retry_429_resume_and_links_csv(tmp_path: Path) -> None:
    export_dir = tmp_path / "exported_event"
    (export_dir / "A-101_Andi").mkdir(parents=True)
    (export_dir / "B-202_Sari").mkdir(parents=True)
    # Create a 2.4 MB file so chunk_size_mb=1 splits into 3 chunks for resume testing
    big_bytes = b"A" * (2 * 1024 * 1024 + 400_000)
    (export_dir / "A-101_Andi" / "big.jpg").write_bytes(big_bytes)
    (export_dir / "B-202_Sari" / "small.jpg").write_bytes(b"small-jpeg-data")

    fake_http = _FakeDriveSession()
    fake_http.fail_once_429 = True
    fake_http.fail_second_chunk_for.add("big.jpg")

    client = GDriveRestClient(
        token_provider=lambda: "mock-token",
        session=fake_http,  # type: ignore[arg-type]
        base_backoff_sec=0.01,
        sleep_fn=lambda _s: None,
    )

    with DatabaseManager(tmp_path / "gd.db") as db:
        repo = GDriveUploadRepository(db)
        job = prepare_upload_job(
            repo,
            GDriveUploadOptions(
                local_root_dir=str(export_dir),
                remote_root_name="Race_2026",
                upload_mode="mirror",
                share_mode="per_bib_anyone",
                chunk_size_mb=1,
                max_concurrent_uploads=2,
            ),
        )
        assert job.id is not None

        # First run: big.jpg fails on chunk 2 (resumable_uri & offset preserved in SQLite)
        res1 = execute_upload_job(
            repo, client, job.id, chunk_size_mb=1, max_workers=2
        )
        assert res1.status == "partial_error"
        assert res1.uploaded_files == 1
        assert res1.failed_files == 1
        failed = repo.list_items(job.id, status="failed")[0]
        assert failed.file_name == "big.jpg"
        assert failed.resumable_uri.startswith("https://mock.upload/")
        assert failed.bytes_uploaded == 1024 * 1024

        folder_count_before = len(fake_http.folders)

        # Retry failed -> resumes cleanly from byte 1MB without recreating folders!
        assert repo.reset_failed_items(job.id) == 1
        res2 = execute_upload_job(
            repo, client, job.id, chunk_size_mb=1, max_workers=2
        )
        assert res2.status == "done"
        assert res2.uploaded_files == 2
        assert res2.failed_files == 0
        assert len(fake_http.folders) == folder_count_before

        # Verify uploaded file bytes match exactly
        uploaded_big = [f for f in fake_http.files.values() if f["name"] == "big.jpg"][0]
        assert uploaded_big["bytes"] == big_bytes

        # Verify gdrive_links.csv created with both BIB rows & public permissions
        csv_path = export_dir / "gdrive_links.csv"
        assert csv_path.is_file()
        with csv_path.open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        assert {r["bib"] for r in rows} == {"A-101", "B-202"}
        assert all(r["is_public_link"] == "1" for r in rows)


def test_shortcut_dedup_and_web_ready_resize(tmp_path: Path) -> None:
    export_dir = tmp_path / "exported_dedup"
    (export_dir / "A-101_Andi").mkdir(parents=True)
    (export_dir / "B-202_Sari").mkdir(parents=True)

    # Create a large 3000x2000 JPEG shared in both BIB folders (multi-runner photo)
    p_a = export_dir / "A-101_Andi" / "group.jpg"
    p_b = export_dir / "B-202_Sari" / "group.jpg"
    Image.new("RGB", (3000, 2000), (40, 120, 200)).save(p_a, format="JPEG", quality=92)
    shutil.copy2(p_a, p_b)
    orig_size = p_a.stat().st_size

    fake_http = _FakeDriveSession()
    client = GDriveRestClient(
        token_provider=lambda: "mock-token",
        session=fake_http,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )

    with DatabaseManager(tmp_path / "gd_dedup.db") as db:
        repo = GDriveUploadRepository(db)
        job = prepare_upload_job(
            repo,
            GDriveUploadOptions(
                local_root_dir=str(export_dir),
                remote_root_name="Dedup_Event",
                upload_mode="shortcut_dedup",
                image_quality_mode="web_2048",
                share_mode="per_bib_anyone",
            ),
        )
        assert job.id is not None
        final_job = execute_upload_job(repo, client, job.id, chunk_size_mb=2, max_workers=2)
        assert final_job.status == "done"

        # Canonical file uploaded ONCE into _all_photos/, plus 2 Drive shortcuts!
        assert len(fake_http.files) == 1
        assert len(fake_http.shortcuts) == 2
        canonical_id, canonical_file = next(iter(fake_http.files.items()))
        assert all(sc["targetId"] == canonical_id for sc in fake_http.shortcuts.values())

        # Uploaded bytes were resized to <= 2048px while original on disk is untouched!
        with Image.open(BytesIO(canonical_file["bytes"])) as up_img:
            assert max(up_img.size) == 2048
        assert p_a.stat().st_size == orig_size

        # _all_photos folder must also have reader permission when per_bib_anyone is active
        all_photos_fld = [f for f in fake_http.folders.values() if f["name"] == "_all_photos"][0]
        assert all_photos_fld["id"] in fake_http.permissions
