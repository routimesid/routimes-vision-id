"""SQLite repository for persistent, resumable Google Drive upload jobs."""

from __future__ import annotations

import sqlite3
from typing import Sequence

from timing_studio.domain.models import (
    GDriveFolderRecord,
    GDriveUploadItem,
    GDriveUploadJob,
)
from .database import DatabaseManager
from .schema import utc_now_iso


class GDriveUploadRepository:
    """Tracks upload jobs, cached Drive folder IDs, and per-file resumable URIs."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> GDriveUploadJob:
        return GDriveUploadJob(
            id=int(row["id"]),
            session_id=int(row["session_id"]) if row["session_id"] is not None else None,
            local_root_dir=str(row["local_root_dir"]),
            remote_root_folder_id=str(row["remote_root_folder_id"]),
            remote_root_name=str(row["remote_root_name"]),
            remote_root_url=str(row["remote_root_url"]),
            upload_mode=str(row["upload_mode"]),
            image_quality_mode=str(row["image_quality_mode"]),
            share_mode=str(row["share_mode"]),
            total_files=int(row["total_files"]),
            total_bytes=int(row["total_bytes"]),
            uploaded_files=int(row["uploaded_files"]),
            uploaded_bytes=int(row["uploaded_bytes"]),
            failed_files=int(row["failed_files"]),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            completed_at=str(row["completed_at"]),
        )

    @staticmethod
    def _row_to_folder(row: sqlite3.Row) -> GDriveFolderRecord:
        return GDriveFolderRecord(
            job_id=int(row["job_id"]),
            rel_dir=str(row["rel_dir"]),
            remote_folder_id=str(row["remote_folder_id"]),
            remote_web_link=str(row["remote_web_link"]),
            bib=str(row["bib"]),
            runner_name=str(row["runner_name"]),
            category=str(row["category"]),
            photo_count=int(row["photo_count"]),
            share_enabled=bool(row["share_enabled"]),
        )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> GDriveUploadItem:
        return GDriveUploadItem(
            id=int(row["id"]),
            job_id=int(row["job_id"]),
            source_photo_id=(
                int(row["source_photo_id"]) if row["source_photo_id"] is not None else None
            ),
            content_key=str(row["content_key"]),
            local_path=str(row["local_path"]),
            rel_path=str(row["rel_path"]),
            rel_dir=str(row["rel_dir"]),
            file_name=str(row["file_name"]),
            file_size=int(row["file_size"]),
            mtime_ns=int(row["mtime_ns"]),
            remote_folder_id=str(row["remote_folder_id"]),
            remote_file_id=str(row["remote_file_id"]),
            remote_web_link=str(row["remote_web_link"]),
            is_shortcut=bool(row["is_shortcut"]),
            resumable_uri=str(row["resumable_uri"]),
            bytes_uploaded=int(row["bytes_uploaded"]),
            status=str(row["status"]),
            retry_count=int(row["retry_count"]),
            last_error=str(row["last_error"]),
            updated_at=str(row["updated_at"]),
        )

    def create_job(self, job: GDriveUploadJob) -> GDriveUploadJob:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO gdrive_upload_jobs (
                    session_id, local_root_dir, remote_root_folder_id, remote_root_name,
                    remote_root_url, upload_mode, image_quality_mode, share_mode,
                    total_files, total_bytes, uploaded_files, uploaded_bytes,
                    failed_files, status, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.session_id,
                    job.local_root_dir,
                    job.remote_root_folder_id,
                    job.remote_root_name,
                    job.remote_root_url,
                    job.upload_mode,
                    job.image_quality_mode,
                    job.share_mode,
                    int(job.total_files),
                    int(job.total_bytes),
                    int(job.uploaded_files),
                    int(job.uploaded_bytes),
                    int(job.failed_files),
                    job.status,
                    now,
                    now,
                    job.completed_at,
                ),
            )
            job.id = int(cur.lastrowid)
        job.created_at = now
        job.updated_at = now
        return job

    def get_job(self, job_id: int) -> GDriveUploadJob | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM gdrive_upload_jobs WHERE id = ?",
            (int(job_id),),
        ).fetchone()
        return self._row_to_job(row) if row is not None else None

    def list_jobs(self, limit: int = 30) -> list[GDriveUploadJob]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM gdrive_upload_jobs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def set_job_remote_root(self, job_id: int, folder_id: str, web_url: str) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE gdrive_upload_jobs
                SET remote_root_folder_id = ?, remote_root_url = ?, updated_at = ?
                WHERE id = ?
                """,
                (folder_id, web_url, now, int(job_id)),
            )

    def set_job_status(self, job_id: int, status: str, completed: bool = False) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE gdrive_upload_jobs
                SET status = ?,
                    updated_at = ?,
                    completed_at = CASE WHEN ? THEN ? ELSE completed_at END
                WHERE id = ?
                """,
                (status, now, int(completed), now, int(job_id)),
            )

    def recompute_job_counts(self, job_id: int) -> GDriveUploadJob | None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_files,
                    COALESCE(SUM(file_size), 0) AS total_bytes,
                    SUM(CASE WHEN status IN ('done', 'skipped') THEN 1 ELSE 0 END) AS uploaded_files,
                    COALESCE(SUM(
                        CASE WHEN status IN ('done', 'skipped') THEN file_size ELSE bytes_uploaded END
                    ), 0) AS uploaded_bytes,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_files
                FROM gdrive_upload_items
                WHERE job_id = ?
                """,
                (int(job_id),),
            ).fetchone()
            assert row is not None
            conn.execute(
                """
                UPDATE gdrive_upload_jobs
                SET total_files = ?, total_bytes = ?, uploaded_files = ?,
                    uploaded_bytes = ?, failed_files = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    int(row["total_files"] or 0),
                    int(row["total_bytes"] or 0),
                    int(row["uploaded_files"] or 0),
                    int(row["uploaded_bytes"] or 0),
                    int(row["failed_files"] or 0),
                    now,
                    int(job_id),
                ),
            )
        return self.get_job(job_id)

    def delete_job(self, job_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM gdrive_upload_jobs WHERE id = ?", (int(job_id),))

    # --- Folders ---
    def upsert_folder(self, folder: GDriveFolderRecord) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO gdrive_folders (
                    job_id, rel_dir, remote_folder_id, remote_web_link,
                    bib, runner_name, category, photo_count, share_enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, rel_dir) DO UPDATE SET
                    remote_folder_id = excluded.remote_folder_id,
                    remote_web_link = CASE
                        WHEN excluded.remote_web_link != '' THEN excluded.remote_web_link
                        ELSE gdrive_folders.remote_web_link
                    END,
                    bib = CASE WHEN excluded.bib != '' THEN excluded.bib ELSE gdrive_folders.bib END,
                    runner_name = CASE
                        WHEN excluded.runner_name != '' THEN excluded.runner_name
                        ELSE gdrive_folders.runner_name
                    END,
                    category = CASE
                        WHEN excluded.category != '' THEN excluded.category
                        ELSE gdrive_folders.category
                    END,
                    photo_count = excluded.photo_count,
                    share_enabled = MAX(gdrive_folders.share_enabled, excluded.share_enabled)
                """,
                (
                    int(folder.job_id),
                    folder.rel_dir,
                    folder.remote_folder_id,
                    folder.remote_web_link,
                    folder.bib,
                    folder.runner_name,
                    folder.category,
                    int(folder.photo_count),
                    int(folder.share_enabled),
                ),
            )

    def get_folder_map(self, job_id: int) -> dict[str, GDriveFolderRecord]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM gdrive_folders WHERE job_id = ? ORDER BY rel_dir ASC",
            (int(job_id),),
        ).fetchall()
        return {str(r["rel_dir"]): self._row_to_folder(r) for r in rows}

    def list_folders(self, job_id: int) -> list[GDriveFolderRecord]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM gdrive_folders WHERE job_id = ? ORDER BY rel_dir ASC",
            (int(job_id),),
        ).fetchall()
        return [self._row_to_folder(r) for r in rows]

    # --- Items ---
    def seed_items(self, job_id: int, items: Sequence[GDriveUploadItem]) -> int:
        if not items:
            return 0
        now = utc_now_iso()
        inserted = 0
        with self.db.transaction() as conn:
            for item in items:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO gdrive_upload_items (
                        job_id, source_photo_id, content_key, local_path, rel_path, rel_dir,
                        file_name, file_size, mtime_ns, remote_folder_id, is_shortcut,
                        status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(job_id),
                        item.source_photo_id,
                        item.content_key,
                        item.local_path,
                        item.rel_path,
                        item.rel_dir,
                        item.file_name,
                        int(item.file_size),
                        int(item.mtime_ns),
                        item.remote_folder_id,
                        int(item.is_shortcut),
                        item.status,
                        now,
                    ),
                )
                inserted += int(cur.rowcount)
        self.recompute_job_counts(job_id)
        return inserted

    def list_items(self, job_id: int, status: str | None = None) -> list[GDriveUploadItem]:
        conn = self.db.get_connection()
        if status is None:
            rows = conn.execute(
                "SELECT * FROM gdrive_upload_items WHERE job_id = ? ORDER BY is_shortcut ASC, id ASC",
                (int(job_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM gdrive_upload_items
                WHERE job_id = ? AND status = ?
                ORDER BY is_shortcut ASC, id ASC
                """,
                (int(job_id), status),
            ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def list_actionable_items(self, job_id: int) -> list[GDriveUploadItem]:
        rows = self.db.get_connection().execute(
            """
            SELECT * FROM gdrive_upload_items
            WHERE job_id = ? AND status IN ('pending', 'uploading')
            ORDER BY is_shortcut ASC, id ASC
            """,
            (int(job_id),),
        ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def get_uploaded_content_map(self, job_id: int) -> dict[str, tuple[str, str]]:
        """Map content_key -> (remote_file_id, remote_web_link) for completed canonical uploads."""
        rows = self.db.get_connection().execute(
            """
            SELECT content_key, remote_file_id, remote_web_link
            FROM gdrive_upload_items
            WHERE job_id = ? AND is_shortcut = 0 AND status IN ('done', 'skipped')
              AND content_key != '' AND remote_file_id != ''
            """,
            (int(job_id),),
        ).fetchall()
        return {
            str(r["content_key"]): (str(r["remote_file_id"]), str(r["remote_web_link"]))
            for r in rows
        }

    def update_item_folder(self, item_id: int, remote_folder_id: str) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE gdrive_upload_items SET remote_folder_id = ?, updated_at = ? WHERE id = ?",
                (remote_folder_id, now, int(item_id)),
            )

    def update_item_progress(
        self,
        item_id: int,
        resumable_uri: str,
        bytes_uploaded: int,
        status: str = "uploading",
    ) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE gdrive_upload_items
                SET resumable_uri = ?, bytes_uploaded = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (resumable_uri, int(bytes_uploaded), status, now, int(item_id)),
            )

    def mark_item_done(
        self,
        item_id: int,
        remote_file_id: str,
        remote_web_link: str,
        bytes_uploaded: int,
        status: str = "done",
    ) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE gdrive_upload_items
                SET remote_file_id = ?, remote_web_link = ?, bytes_uploaded = ?,
                    resumable_uri = '', status = ?, last_error = '', updated_at = ?
                WHERE id = ?
                """,
                (remote_file_id, remote_web_link, int(bytes_uploaded), status, now, int(item_id)),
            )

    def mark_item_failed(
        self,
        item_id: int,
        error_msg: str,
        resumable_uri: str | None = None,
        bytes_uploaded: int | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE gdrive_upload_items
                SET status = 'failed',
                    retry_count = retry_count + 1,
                    last_error = ?,
                    resumable_uri = COALESCE(?, resumable_uri),
                    bytes_uploaded = COALESCE(?, bytes_uploaded),
                    updated_at = ?
                WHERE id = ?
                """,
                (error_msg[:500], resumable_uri, bytes_uploaded, now, int(item_id)),
            )

    def reset_failed_items(self, job_id: int) -> int:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE gdrive_upload_items
                SET status = 'pending', last_error = '', updated_at = ?
                WHERE job_id = ? AND status = 'failed'
                """,
                (now, int(job_id)),
            )
            return int(cur.rowcount)
