"""SQLite repositories for Photo Tagging sessions, indexed photos, and marker/manual tags."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
from typing import Iterable, Sequence

from timing_studio.domain.models import (
    PhotoFilter,
    PhotoRecord,
    PhotoSession,
    PhotoSessionStats,
    PhotoTag,
    Runner,
)
from .database import DatabaseManager
from .schema import utc_now_iso

SUPPORTED_IMAGE_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})


@dataclass(slots=True)
class FolderSyncSummary:
    """Result counts of an incremental directory scan against SQLite photos."""

    total_on_disk: int = 0
    added: int = 0
    modified: int = 0
    unchanged: int = 0
    restored: int = 0
    missing: int = 0


@dataclass(slots=True)
class PhotoScanCommitItem:
    """Lightweight worker scan output committed in batched SQLite transactions."""

    photo_id: int
    scan_status: str  # "done" | "error" | "missing"
    width: int = 0
    height: int = 0
    exif_orientation: int = 1
    captured_at_iso: str = ""
    captured_at_epoch: float | None = None
    camera_model: str = ""
    thumb_rel_path: str = ""
    scan_scale_px: int = 0
    scan_ms: float = 0.0
    scan_error: str = ""
    auto_tags: list[PhotoTag] | None = None
    replace_auto_tags: bool = True


def discover_image_files(source_dir: str | Path, include_subfolders: bool = True) -> list[Path]:
    """Return sorted list of supported image files under source_dir."""
    root = Path(source_dir)
    if not root.exists() or not root.is_dir():
        return []
    found: list[Path] = []
    if include_subfolders:
        for dirpath, _dirnames, filenames in os.walk(root):
            base = Path(dirpath)
            for fname in filenames:
                if Path(fname).suffix.lower() in SUPPORTED_IMAGE_EXTS:
                    found.append(base / fname)
    else:
        with os.scandir(root) as it:
            for entry in it:
                if entry.is_file() and Path(entry.name).suffix.lower() in SUPPORTED_IMAGE_EXTS:
                    found.append(Path(entry.path))
    found.sort(key=lambda p: str(p).lower())
    return found


class PhotoSessionRepository:
    """CRUD repository for photo_sessions table."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> PhotoSession:
        return PhotoSession(
            id=int(row["id"]),
            name=str(row["name"]),
            source_dir=str(row["source_dir"]),
            include_subfolders=bool(row["include_subfolders"]),
            checkpoint_id=int(row["checkpoint_id"]) if row["checkpoint_id"] is not None else None,
            cv_profile_id=int(row["cv_profile_id"]) if row["cv_profile_id"] is not None else None,
            scan_max_edge=int(row["scan_max_edge"]),
            deep_fallback=bool(row["deep_fallback"]),
            camera_clock_offset_sec=float(row["camera_clock_offset_sec"]),
            notes=str(row["notes"]),
            last_export_dir=str(row["last_export_dir"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_scanned_at=str(row["last_scanned_at"]),
        )

    def list_all(self) -> list[PhotoSession]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM photo_sessions ORDER BY updated_at DESC, id DESC"
        ).fetchall()
        return [self._row_to_session(r) for r in rows]

    def get_by_id(self, session_id: int) -> PhotoSession | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM photo_sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def get_latest(self) -> PhotoSession | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM photo_sessions ORDER BY updated_at DESC, id DESC LIMIT 1"
        ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def create(self, session: PhotoSession) -> PhotoSession:
        now = utc_now_iso()
        name = session.name.strip() or Path(session.source_dir).name or "Untitled Session"
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO photo_sessions (
                    name, source_dir, include_subfolders, checkpoint_id, cv_profile_id,
                    scan_max_edge, deep_fallback, camera_clock_offset_sec, notes,
                    last_export_dir, created_at, updated_at, last_scanned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    str(Path(session.source_dir)),
                    int(session.include_subfolders),
                    session.checkpoint_id,
                    session.cv_profile_id,
                    max(640, int(session.scan_max_edge)),
                    int(session.deep_fallback),
                    float(session.camera_clock_offset_sec),
                    session.notes.strip(),
                    session.last_export_dir.strip(),
                    now,
                    now,
                    session.last_scanned_at,
                ),
            )
            session.id = int(cur.lastrowid)
        session.name = name
        session.created_at = now
        session.updated_at = now
        return session

    def update(self, session: PhotoSession) -> PhotoSession:
        if session.id is None:
            raise ValueError("PhotoSession.id is required for update")
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE photo_sessions
                SET name = ?, source_dir = ?, include_subfolders = ?,
                    checkpoint_id = ?, cv_profile_id = ?, scan_max_edge = ?,
                    deep_fallback = ?, camera_clock_offset_sec = ?, notes = ?,
                    last_export_dir = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    session.name.strip(),
                    str(Path(session.source_dir)),
                    int(session.include_subfolders),
                    session.checkpoint_id,
                    session.cv_profile_id,
                    max(640, int(session.scan_max_edge)),
                    int(session.deep_fallback),
                    float(session.camera_clock_offset_sec),
                    session.notes.strip(),
                    session.last_export_dir.strip(),
                    now,
                    int(session.id),
                ),
            )
        session.updated_at = now
        return session

    def update_last_scanned(self, session_id: int) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE photo_sessions SET last_scanned_at = ?, updated_at = ? WHERE id = ?",
                (now, now, int(session_id)),
            )

    def update_last_export_dir(self, session_id: int, export_dir: str) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE photo_sessions SET last_export_dir = ?, updated_at = ? WHERE id = ?",
                (str(export_dir), now, int(session_id)),
            )

    def relocate_folder(self, session_id: int, new_source_dir: str | Path) -> int:
        """Remap photo file_path values using rel_path after a drive/folder move."""
        new_root = Path(new_source_dir)
        now = utc_now_iso()
        updated = 0
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE photo_sessions SET source_dir = ?, updated_at = ? WHERE id = ?",
                (str(new_root), now, int(session_id)),
            )
            rows = conn.execute(
                "SELECT id, rel_path, scan_status, width FROM photos WHERE session_id = ?",
                (int(session_id),),
            ).fetchall()
            for r in rows:
                candidate = new_root / str(r["rel_path"])
                exists = candidate.is_file()
                new_status = str(r["scan_status"])
                if exists and new_status == "missing":
                    new_status = "done" if int(r["width"]) > 0 else "pending"
                elif not exists:
                    new_status = "missing"
                conn.execute(
                    """
                    UPDATE photos
                    SET file_path = ?, scan_status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (str(candidate), new_status, now, int(r["id"])),
                )
                updated += 1
        return updated

    def delete(self, session_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM photo_sessions WHERE id = ?", (int(session_id),))


class PhotoRepository:
    """Repository managing indexed photos, marker/manual tags, filtering, and runner relinking."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_tag(row: sqlite3.Row) -> PhotoTag:
        try:
            corners = json.loads(row["corners_norm_json"] or "[]")
        except json.JSONDecodeError:
            corners = []
        return PhotoTag(
            id=int(row["id"]),
            photo_id=int(row["photo_id"]),
            runner_id=int(row["runner_id"]) if row["runner_id"] is not None else None,
            marker_id=int(row["marker_id"]) if row["marker_id"] is not None else None,
            bib=str(row["bib"]),
            runner_name=str(row["runner_name"]),
            category=str(row["category"]),
            tag_source=str(row["tag_source"]),
            hamming_dist=int(row["hamming_dist"]) if row["hamming_dist"] is not None else None,
            border_ratio=float(row["border_ratio"]) if row["border_ratio"] is not None else None,
            source_pass=str(row["source_pass"]),
            corners_norm=corners if isinstance(corners, list) else [],
            is_verified=bool(row["is_verified"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_photo(row: sqlite3.Row, tags: list[PhotoTag] | None = None) -> PhotoRecord:
        return PhotoRecord(
            id=int(row["id"]),
            session_id=int(row["session_id"]),
            file_path=str(row["file_path"]),
            rel_path=str(row["rel_path"]),
            file_name=str(row["file_name"]),
            file_size=int(row["file_size"]),
            mtime_ns=int(row["mtime_ns"]),
            width=int(row["width"]),
            height=int(row["height"]),
            exif_orientation=int(row["exif_orientation"]),
            captured_at_iso=str(row["captured_at_iso"]),
            captured_at_epoch=(
                float(row["captured_at_epoch"]) if row["captured_at_epoch"] is not None else None
            ),
            camera_model=str(row["camera_model"]),
            thumb_rel_path=str(row["thumb_rel_path"]),
            scan_status=str(row["scan_status"]),
            scan_scale_px=int(row["scan_scale_px"]),
            scan_ms=float(row["scan_ms"]),
            scan_error=str(row["scan_error"]),
            review_status=str(row["review_status"]),
            updated_at=str(row["updated_at"]),
            tags=tags if tags is not None else [],
        )

    def _load_tags_map(self, photo_ids: Sequence[int]) -> dict[int, list[PhotoTag]]:
        if not photo_ids:
            return {}
        conn = self.db.get_connection()
        result: dict[int, list[PhotoTag]] = {}
        chunk_size = 450
        for i in range(0, len(photo_ids), chunk_size):
            chunk = [int(pid) for pid in photo_ids[i : i + chunk_size]]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT * FROM photo_tags
                WHERE photo_id IN ({placeholders})
                ORDER BY
                    CASE WHEN bib != '' THEN 0 ELSE 1 END,
                    bib ASC,
                    marker_id ASC,
                    id ASC
                """,
                chunk,
            ).fetchall()
            for r in rows:
                tag = self._row_to_tag(r)
                result.setdefault(tag.photo_id, []).append(tag)
        return result

    def sync_folder_files(
        self,
        session_id: int,
        source_dir: str | Path,
        include_subfolders: bool = True,
    ) -> FolderSyncSummary:
        """Incrementally index images in source_dir into photos table."""
        root = Path(source_dir)
        files = discover_image_files(root, include_subfolders=include_subfolders)
        summary = FolderSyncSummary(total_on_disk=len(files))
        now = utc_now_iso()

        with self.db.transaction() as conn:
            existing_rows = conn.execute(
                """
                SELECT id, file_path, file_size, mtime_ns, scan_status, width
                FROM photos
                WHERE session_id = ?
                """,
                (int(session_id),),
            ).fetchall()
            existing_by_path: dict[str, sqlite3.Row] = {
                str(r["file_path"]).lower(): r for r in existing_rows
            }
            seen_keys: set[str] = set()

            for fpath in files:
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                fsize = int(st.st_size)
                mtime = int(st.st_mtime_ns)
                full_str = str(fpath)
                key = full_str.lower()
                seen_keys.add(key)

                try:
                    rel_str = str(fpath.relative_to(root)).replace("\\", "/")
                except ValueError:
                    rel_str = fpath.name

                prev = existing_by_path.get(key)
                if prev is None:
                    conn.execute(
                        """
                        INSERT INTO photos (
                            session_id, file_path, rel_path, file_name,
                            file_size, mtime_ns, scan_status, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                        """,
                        (int(session_id), full_str, rel_str, fpath.name, fsize, mtime, now),
                    )
                    summary.added += 1
                else:
                    changed = int(prev["file_size"]) != fsize or int(prev["mtime_ns"]) != mtime
                    prev_status = str(prev["scan_status"])
                    if changed:
                        conn.execute(
                            """
                            UPDATE photos
                            SET file_size = ?, mtime_ns = ?, rel_path = ?, file_name = ?,
                                scan_status = 'pending', scan_error = '', updated_at = ?
                            WHERE id = ?
                            """,
                            (fsize, mtime, rel_str, fpath.name, now, int(prev["id"])),
                        )
                        summary.modified += 1
                    elif prev_status == "missing":
                        restored_status = "done" if int(prev["width"]) > 0 else "pending"
                        conn.execute(
                            "UPDATE photos SET scan_status = ?, updated_at = ? WHERE id = ?",
                            (restored_status, now, int(prev["id"])),
                        )
                        summary.restored += 1
                    else:
                        summary.unchanged += 1

            for key, prev in existing_by_path.items():
                if key not in seen_keys and str(prev["scan_status"]) != "missing":
                    conn.execute(
                        "UPDATE photos SET scan_status = 'missing', updated_at = ? WHERE id = ?",
                        (now, int(prev["id"])),
                    )
                    summary.missing += 1

            conn.execute(
                "UPDATE photo_sessions SET updated_at = ? WHERE id = ?",
                (now, int(session_id)),
            )
        return summary

    def list_pending(self, session_id: int, include_errors: bool = False) -> list[PhotoRecord]:
        statuses = ("pending", "error") if include_errors else ("pending",)
        placeholders = ",".join("?" for _ in statuses)
        rows = self.db.get_connection().execute(
            f"""
            SELECT * FROM photos
            WHERE session_id = ? AND scan_status IN ({placeholders})
            ORDER BY id ASC
            """,
            (int(session_id), *statuses),
        ).fetchall()
        return [self._row_to_photo(r) for r in rows]

    def list_untagged(self, session_id: int) -> list[PhotoRecord]:
        rows = self.db.get_connection().execute(
            """
            SELECT p.* FROM photos p
            WHERE p.session_id = ?
              AND p.scan_status = 'done'
              AND NOT EXISTS (SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id)
            ORDER BY p.id ASC
            """,
            (int(session_id),),
        ).fetchall()
        return [self._row_to_photo(r) for r in rows]

    def reset_scan_status(self, session_id: int, only_untagged: bool = False) -> int:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            if only_untagged:
                cur = conn.execute(
                    """
                    UPDATE photos
                    SET scan_status = 'pending', scan_error = '', updated_at = ?
                    WHERE session_id = ?
                      AND scan_status != 'missing'
                      AND NOT EXISTS (SELECT 1 FROM photo_tags t WHERE t.photo_id = photos.id)
                    """,
                    (now, int(session_id)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE photos
                    SET scan_status = 'pending', scan_error = '', updated_at = ?
                    WHERE session_id = ? AND scan_status != 'missing'
                    """,
                    (now, int(session_id)),
                )
            return int(cur.rowcount)

    def commit_scan_batch(self, items: Sequence[PhotoScanCommitItem]) -> int:
        """Persist a batch of scanned photo metadata and auto tags in a single transaction."""
        if not items:
            return 0
        now = utc_now_iso()
        with self.db.transaction() as conn:
            for item in items:
                conn.execute(
                    """
                    UPDATE photos
                    SET width = ?, height = ?, exif_orientation = ?,
                        captured_at_iso = ?, captured_at_epoch = ?, camera_model = ?,
                        thumb_rel_path = CASE WHEN ? != '' THEN ? ELSE thumb_rel_path END,
                        scan_status = ?, scan_scale_px = ?, scan_ms = ?, scan_error = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        int(item.width),
                        int(item.height),
                        int(item.exif_orientation),
                        item.captured_at_iso,
                        item.captured_at_epoch,
                        item.camera_model,
                        item.thumb_rel_path,
                        item.thumb_rel_path,
                        item.scan_status,
                        int(item.scan_scale_px),
                        float(item.scan_ms),
                        item.scan_error,
                        now,
                        int(item.photo_id),
                    ),
                )
                if item.scan_status == "done" and item.auto_tags is not None:
                    if item.replace_auto_tags:
                        conn.execute(
                            "DELETE FROM photo_tags WHERE photo_id = ? AND tag_source = 'auto'",
                            (int(item.photo_id),),
                        )
                    for tag in item.auto_tags:
                        corners_json = json.dumps(tag.corners_norm)
                        if tag.marker_id is not None:
                            existing_manual = conn.execute(
                                """
                                SELECT id FROM photo_tags
                                WHERE photo_id = ? AND marker_id = ?
                                """,
                                (int(item.photo_id), int(tag.marker_id)),
                            ).fetchone()
                            if existing_manual is not None:
                                conn.execute(
                                    """
                                    UPDATE photo_tags
                                    SET corners_norm_json = CASE
                                            WHEN corners_norm_json = '[]' THEN ?
                                            ELSE corners_norm_json
                                        END
                                    WHERE id = ?
                                    """,
                                    (corners_json, int(existing_manual["id"])),
                                )
                                continue
                        conn.execute(
                            """
                            INSERT INTO photo_tags (
                                photo_id, runner_id, marker_id, bib, runner_name, category,
                                tag_source, hamming_dist, border_ratio, source_pass,
                                corners_norm_json, is_verified, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'auto', ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                int(item.photo_id),
                                tag.runner_id,
                                tag.marker_id,
                                tag.bib,
                                tag.runner_name,
                                tag.category or "-",
                                tag.hamming_dist,
                                tag.border_ratio,
                                tag.source_pass,
                                corners_json,
                                int(tag.is_verified),
                                now,
                            ),
                        )
        return len(items)

    def get_by_id(self, photo_id: int) -> PhotoRecord | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM photos WHERE id = ?",
            (int(photo_id),),
        ).fetchone()
        if row is None:
            return None
        tags_map = self._load_tags_map([int(row["id"])])
        return self._row_to_photo(row, tags_map.get(int(row["id"]), []))

    def list_by_ids(self, photo_ids: Sequence[int]) -> list[PhotoRecord]:
        if not photo_ids:
            return []
        conn = self.db.get_connection()
        rows_by_id: dict[int, sqlite3.Row] = {}
        chunk_size = 450
        for i in range(0, len(photo_ids), chunk_size):
            chunk = [int(pid) for pid in photo_ids[i : i + chunk_size]]
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(f"SELECT * FROM photos WHERE id IN ({ph})", chunk).fetchall():
                rows_by_id[int(r["id"])] = r
        tags_map = self._load_tags_map(list(rows_by_id.keys()))
        out: list[PhotoRecord] = []
        for pid in photo_ids:
            row = rows_by_id.get(int(pid))
            if row is not None:
                out.append(self._row_to_photo(row, tags_map.get(int(pid), [])))
        return out

    def query_photos(self, session_id: int, flt: PhotoFilter | None = None) -> list[PhotoRecord]:
        """Query filtered & sorted photos for a session with eager batch-loaded tags."""
        f = flt or PhotoFilter()
        where: list[str] = ["p.session_id = ?"]
        params: list[object] = [int(session_id)]

        status = (f.status or "all").strip().lower()
        if status == "tagged":
            where.append(
                "EXISTS (SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id AND t.bib != '')"
            )
        elif status == "unknown":
            where.append(
                "EXISTS (SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id "
                "AND t.bib = '' AND t.marker_id IS NOT NULL)"
            )
        elif status == "untagged":
            where.append(
                "p.scan_status = 'done' AND NOT EXISTS "
                "(SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id)"
            )
        elif status == "multi":
            where.append(
                "(SELECT COUNT(*) FROM photo_tags t WHERE t.photo_id = p.id) >= 2"
            )
        elif status in ("verified", "flagged", "rejected"):
            where.append("p.review_status = ?")
            params.append(status)
        elif status in ("pending", "error", "missing"):
            where.append("p.scan_status = ?")
            params.append(status)

        cat = (f.category or "").strip()
        if cat:
            where.append(
                "EXISTS (SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id AND t.category = ?)"
            )
            params.append(cat)

        raw_search = (f.search or "").strip()
        if raw_search:
            tokens = [tok.strip() for tok in raw_search.split(",") if tok.strip()]
            if len(tokens) > 1:
                or_clauses: list[str] = []
                for tok in tokens:
                    like = f"%{tok}%"
                    or_clauses.append(
                        "(p.file_name LIKE ? OR EXISTS ("
                        "SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id "
                        "AND (t.bib LIKE ? OR t.runner_name LIKE ? OR CAST(t.marker_id AS TEXT) = ?)"
                        "))"
                    )
                    params.extend([like, like, like, tok])
                where.append("(" + " OR ".join(or_clauses) + ")")
            else:
                tok = tokens[0]
                like = f"%{tok}%"
                where.append(
                    "(p.file_name LIKE ? OR EXISTS ("
                    "SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id "
                    "AND (t.bib LIKE ? OR t.runner_name LIKE ? OR CAST(t.marker_id AS TEXT) LIKE ?)"
                    "))"
                )
                params.extend([like, like, like, like])

        sort_map = {
            "captured_asc": "CASE WHEN p.captured_at_epoch IS NULL THEN 1 ELSE 0 END, p.captured_at_epoch ASC, p.file_name ASC",
            "captured_desc": "CASE WHEN p.captured_at_epoch IS NULL THEN 1 ELSE 0 END, p.captured_at_epoch DESC, p.file_name DESC",
            "name_asc": "LOWER(p.file_name) ASC, p.id ASC",
            "name_desc": "LOWER(p.file_name) DESC, p.id DESC",
            "tags_desc": "(SELECT COUNT(*) FROM photo_tags t WHERE t.photo_id = p.id) DESC, LOWER(p.file_name) ASC",
            "hamming_desc": "COALESCE((SELECT MAX(t.hamming_dist) FROM photo_tags t WHERE t.photo_id = p.id), -1) DESC, LOWER(p.file_name) ASC",
        }
        order_by = sort_map.get(f.sort_by, sort_map["captured_asc"])

        sql = f"SELECT p.* FROM photos p WHERE {' AND '.join(where)} ORDER BY {order_by}"
        rows = self.db.get_connection().execute(sql, params).fetchall()
        photo_ids = [int(r["id"]) for r in rows]
        tags_map = self._load_tags_map(photo_ids)
        return [self._row_to_photo(r, tags_map.get(int(r["id"]), [])) for r in rows]

    def list_all_for_export(
        self,
        session_id: int,
        exclude_rejected: bool = True,
        only_photo_ids: Sequence[int] | None = None,
    ) -> list[PhotoRecord]:
        if only_photo_ids is not None:
            records = self.list_by_ids(only_photo_ids)
            return [
                r
                for r in records
                if r.session_id == int(session_id)
                and r.scan_status != "missing"
                and (not exclude_rejected or r.review_status != "rejected")
            ]
        where = ["session_id = ?", "scan_status != 'missing'"]
        if exclude_rejected:
            where.append("review_status != 'rejected'")
        rows = self.db.get_connection().execute(
            f"""
            SELECT * FROM photos
            WHERE {' AND '.join(where)}
            ORDER BY LOWER(file_name) ASC, id ASC
            """,
            (int(session_id),),
        ).fetchall()
        tags_map = self._load_tags_map([int(r["id"]) for r in rows])
        return [self._row_to_photo(r, tags_map.get(int(r["id"]), [])) for r in rows]

    def list_categories(self, session_id: int) -> list[str]:
        rows = self.db.get_connection().execute(
            """
            SELECT DISTINCT t.category
            FROM photo_tags t
            JOIN photos p ON p.id = t.photo_id
            WHERE p.session_id = ? AND t.category != '' AND t.category != '-'
            ORDER BY t.category ASC
            """,
            (int(session_id),),
        ).fetchall()
        return [str(r["category"]) for r in rows]

    def get_session_stats(self, session_id: int | None = None) -> PhotoSessionStats:
        """Compute summary counts for one session, or across all sessions when None."""
        conn = self.db.get_connection()
        if session_id is None:
            where = "1=1"
            params: tuple[object, ...] = ()
        else:
            where = "p.session_id = ?"
            params = (int(session_id),)

        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_photos,
                SUM(CASE WHEN p.scan_status = 'done' THEN 1 ELSE 0 END) AS scanned_photos,
                SUM(CASE WHEN p.scan_status = 'pending' THEN 1 ELSE 0 END) AS pending_photos,
                SUM(CASE WHEN p.scan_status = 'error' THEN 1 ELSE 0 END) AS error_photos,
                SUM(CASE WHEN p.scan_status = 'missing' THEN 1 ELSE 0 END) AS missing_photos,
                SUM(CASE WHEN EXISTS (
                    SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id AND t.bib != ''
                ) THEN 1 ELSE 0 END) AS tagged_photos,
                SUM(CASE WHEN EXISTS (
                    SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id
                    AND t.bib = '' AND t.marker_id IS NOT NULL
                ) THEN 1 ELSE 0 END) AS unknown_marker_photos,
                SUM(CASE WHEN p.scan_status = 'done' AND NOT EXISTS (
                    SELECT 1 FROM photo_tags t WHERE t.photo_id = p.id
                ) THEN 1 ELSE 0 END) AS untagged_photos,
                SUM(CASE WHEN (
                    SELECT COUNT(*) FROM photo_tags t WHERE t.photo_id = p.id
                ) >= 2 THEN 1 ELSE 0 END) AS multi_runner_photos,
                SUM(CASE WHEN p.review_status = 'verified' THEN 1 ELSE 0 END) AS verified_photos,
                SUM(CASE WHEN p.review_status = 'flagged' THEN 1 ELSE 0 END) AS flagged_photos,
                SUM(CASE WHEN p.review_status = 'rejected' THEN 1 ELSE 0 END) AS rejected_photos
            FROM photos p
            WHERE {where}
            """,
            params,
        ).fetchone()

        if session_id is None:
            tag_count = conn.execute("SELECT COUNT(*) FROM photo_tags").fetchone()[0]
        else:
            tag_count = conn.execute(
                """
                SELECT COUNT(*) FROM photo_tags t
                JOIN photos p ON p.id = t.photo_id
                WHERE p.session_id = ?
                """,
                (int(session_id),),
            ).fetchone()[0]

        if row is None:
            return PhotoSessionStats()
        return PhotoSessionStats(
            total_photos=int(row["total_photos"] or 0),
            scanned_photos=int(row["scanned_photos"] or 0),
            pending_photos=int(row["pending_photos"] or 0),
            error_photos=int(row["error_photos"] or 0),
            missing_photos=int(row["missing_photos"] or 0),
            tagged_photos=int(row["tagged_photos"] or 0),
            unknown_marker_photos=int(row["unknown_marker_photos"] or 0),
            untagged_photos=int(row["untagged_photos"] or 0),
            multi_runner_photos=int(row["multi_runner_photos"] or 0),
            verified_photos=int(row["verified_photos"] or 0),
            flagged_photos=int(row["flagged_photos"] or 0),
            rejected_photos=int(row["rejected_photos"] or 0),
            total_tags=int(tag_count or 0),
        )

    def add_manual_tag(
        self,
        photo_id: int,
        bib: str,
        runner_name: str = "",
        category: str = "-",
        runner_id: int | None = None,
        marker_id: int | None = None,
        is_verified: bool = True,
    ) -> PhotoTag:
        """Attach a manual runner/BIB tag to a photo, avoiding duplicate BIB/marker entries."""
        clean_bib = bib.strip()
        if not clean_bib and marker_id is None:
            raise ValueError("BIB or marker_id is required for a manual tag")
        clean_name = runner_name.strip()
        clean_cat = category.strip() or "-"
        now = utc_now_iso()

        with self.db.transaction() as conn:
            existing = None
            if marker_id is not None:
                existing = conn.execute(
                    "SELECT * FROM photo_tags WHERE photo_id = ? AND marker_id = ?",
                    (int(photo_id), int(marker_id)),
                ).fetchone()
            if existing is None and clean_bib:
                existing = conn.execute(
                    "SELECT * FROM photo_tags WHERE photo_id = ? AND LOWER(bib) = LOWER(?)",
                    (int(photo_id), clean_bib),
                ).fetchone()

            if existing is not None:
                conn.execute(
                    """
                    UPDATE photo_tags
                    SET runner_id = COALESCE(?, runner_id),
                        marker_id = COALESCE(?, marker_id),
                        bib = CASE WHEN ? != '' THEN ? ELSE bib END,
                        runner_name = CASE WHEN ? != '' THEN ? ELSE runner_name END,
                        category = CASE WHEN ? != '-' THEN ? ELSE category END,
                        is_verified = ?
                    WHERE id = ?
                    """,
                    (
                        runner_id,
                        marker_id,
                        clean_bib,
                        clean_bib,
                        clean_name,
                        clean_name,
                        clean_cat,
                        clean_cat,
                        int(is_verified),
                        int(existing["id"]),
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM photo_tags WHERE id = ?",
                    (int(existing["id"]),),
                ).fetchone()
                assert row is not None
                return self._row_to_tag(row)

            cur = conn.execute(
                """
                INSERT INTO photo_tags (
                    photo_id, runner_id, marker_id, bib, runner_name, category,
                    tag_source, corners_norm_json, is_verified, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'manual', '[]', ?, ?)
                """,
                (
                    int(photo_id),
                    runner_id,
                    marker_id,
                    clean_bib,
                    clean_name,
                    clean_cat,
                    int(is_verified),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM photo_tags WHERE id = ?",
                (int(cur.lastrowid),),
            ).fetchone()
            assert row is not None
            return self._row_to_tag(row)

    def add_manual_tag_from_runner(self, photo_id: int, runner: Runner) -> PhotoTag:
        return self.add_manual_tag(
            photo_id=photo_id,
            bib=runner.bib,
            runner_name=runner.name,
            category=runner.category,
            runner_id=runner.id,
            marker_id=runner.marker_id,
            is_verified=True,
        )

    def bulk_add_manual_tag(
        self,
        photo_ids: Iterable[int],
        bib: str,
        runner_name: str = "",
        category: str = "-",
        runner_id: int | None = None,
        marker_id: int | None = None,
    ) -> int:
        count = 0
        for pid in photo_ids:
            self.add_manual_tag(
                photo_id=int(pid),
                bib=bib,
                runner_name=runner_name,
                category=category,
                runner_id=runner_id,
                marker_id=marker_id,
                is_verified=True,
            )
            count += 1
        return count

    def remove_tag(self, tag_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM photo_tags WHERE id = ?", (int(tag_id),))

    def set_tag_verified(self, tag_id: int, verified: bool) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE photo_tags SET is_verified = ? WHERE id = ?",
                (int(verified), int(tag_id)),
            )

    def set_review_status(self, photo_ids: Sequence[int], status: str) -> int:
        if status not in ("unreviewed", "verified", "flagged", "rejected"):
            raise ValueError(f"Invalid review_status: {status}")
        if not photo_ids:
            return 0
        now = utc_now_iso()
        updated = 0
        with self.db.transaction() as conn:
            chunk_size = 450
            for i in range(0, len(photo_ids), chunk_size):
                chunk = [int(pid) for pid in photo_ids[i : i + chunk_size]]
                ph = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"UPDATE photos SET review_status = ?, updated_at = ? WHERE id IN ({ph})",
                    (status, now, *chunk),
                )
                updated += int(cur.rowcount)
                if status == "verified":
                    conn.execute(
                        f"UPDATE photo_tags SET is_verified = 1 WHERE photo_id IN ({ph})",
                        chunk,
                    )
        return updated

    def relink_runners(self, session_id: int | None = None) -> int:
        """Resolve unknown markers and refresh runner metadata from runners table."""
        updated = 0
        with self.db.transaction() as conn:
            runners = conn.execute(
                "SELECT id, marker_id, bib, name, category FROM runners"
            ).fetchall()
            by_marker = {int(r["marker_id"]): r for r in runners}
            by_bib = {str(r["bib"]).lower(): r for r in runners}

            if session_id is None:
                tags = conn.execute(
                    "SELECT id, runner_id, marker_id, bib, runner_name, category FROM photo_tags"
                ).fetchall()
            else:
                tags = conn.execute(
                    """
                    SELECT t.id, t.runner_id, t.marker_id, t.bib, t.runner_name, t.category
                    FROM photo_tags t
                    JOIN photos p ON p.id = t.photo_id
                    WHERE p.session_id = ?
                    """,
                    (int(session_id),),
                ).fetchall()

            for t in tags:
                match = None
                if t["marker_id"] is not None:
                    match = by_marker.get(int(t["marker_id"]))
                if match is None and t["bib"]:
                    match = by_bib.get(str(t["bib"]).lower())
                if match is None:
                    continue
                rid = int(match["id"])
                bib = str(match["bib"])
                name = str(match["name"])
                cat = str(match["category"]) or "-"
                if (
                    t["runner_id"] != rid
                    or str(t["bib"]) != bib
                    or str(t["runner_name"]) != name
                    or str(t["category"]) != cat
                ):
                    conn.execute(
                        """
                        UPDATE photo_tags
                        SET runner_id = ?, bib = ?, runner_name = ?, category = ?
                        WHERE id = ?
                        """,
                        (rid, bib, name, cat, int(t["id"])),
                    )
                    updated += 1
        return updated
