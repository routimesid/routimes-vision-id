"""Background QThread wrapper executing resumable Google Drive folder upload jobs."""

from __future__ import annotations

import threading
from PySide6.QtCore import QThread, Signal

from timing_studio.persistence import DatabaseManager, GDriveUploadRepository
from timing_studio.services import (
    GDriveAuthManager,
    GDriveRestClient,
    UploadProgressSnapshot,
    default_token_path,
    execute_upload_job,
)


class GDriveUploadWorker(QThread):
    """Runs execute_upload_job off the UI thread with pause, cancel, and live progress."""

    progress_updated = Signal(object)  # UploadProgressSnapshot
    job_finished = Signal(object)  # GDriveUploadJob
    error_occurred = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        job_id: int,
        client_secret_path: str,
        *,
        parent_folder_id: str = "",
        chunk_size_mb: int = 8,
        max_workers: int = 3,
        web_jpeg_quality: int = 85,
        export_links_csv: bool = True,
        client: GDriveRestClient | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.job_id = int(job_id)
        self.client_secret_path = client_secret_path
        self.parent_folder_id = parent_folder_id
        self.chunk_size_mb = int(chunk_size_mb)
        self.max_workers = int(max_workers)
        self.web_jpeg_quality = int(web_jpeg_quality)
        self.export_links_csv = bool(export_links_csv)
        self._injected_client = client

        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()

    def request_pause(self) -> None:
        self.pause_event.set()

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            repo = GDriveUploadRepository(self.db)
            if self._injected_client is not None:
                client = self._injected_client
            else:
                auth = GDriveAuthManager(default_token_path(self.db.db_path))
                # Verify token eagerly before spinning worker threads
                auth.get_valid_access_token(self.client_secret_path)
                client = GDriveRestClient(
                    token_provider=lambda: auth.get_valid_access_token(self.client_secret_path)
                )

            def _on_progress(snap: UploadProgressSnapshot) -> None:
                self.progress_updated.emit(snap)

            job = execute_upload_job(
                repo,
                client,
                self.job_id,
                parent_folder_id=self.parent_folder_id,
                chunk_size_mb=self.chunk_size_mb,
                max_workers=self.max_workers,
                web_jpeg_quality=self.web_jpeg_quality,
                export_links_csv=self.export_links_csv,
                progress_cb=_on_progress,
                pause_event=self.pause_event,
                cancel_event=self.cancel_event,
            )
            self.job_finished.emit(job)
        except Exception as exc:
            try:
                GDriveUploadRepository(self.db).set_job_status(self.job_id, "partial_error")
            except Exception:
                pass
            self.error_occurred.emit(str(exc))
