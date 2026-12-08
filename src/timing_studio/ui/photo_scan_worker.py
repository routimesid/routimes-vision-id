"""Background QThread coordinator for parallel high-res photo scanning with batched SQLite commits."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import threading
import time
from PySide6.QtCore import QThread, Signal

from timing_studio.domain.models import CVProfile, PhotoRecord, Runner
from timing_studio.persistence import (
    DatabaseManager,
    PhotoRepository,
    PhotoScanCommitItem,
    PhotoSessionRepository,
)
from timing_studio.services import resolve_worker_count, scan_single_photo
from timing_studio.vision import MarkerDictionary


class PhotoScanWorker(QThread):
    """Runs bounded ThreadPoolExecutor photo scanning with single-writer SQLite batch commits."""

    progress_updated = Signal(int, int, int, float, str)  # done, total, markers, photos_per_sec, current_name
    batch_committed = Signal(int)  # count committed in latest batch
    finished_summary = Signal(int, int, int, int, bool)  # done, total, markers, errors, was_stopped
    error_occurred = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        session_id: int,
        photos: list[PhotoRecord],
        dictionary: MarkerDictionary,
        profile: CVProfile,
        runners_by_marker: dict[int, Runner],
        cache_dir: str,
        *,
        max_edge: int = 2048,
        deep_fallback: bool = True,
        force_deep: bool = False,
        max_workers: int = 0,
        thumb_size_px: int = 320,
        thumb_quality: int = 78,
        batch_size: int = 30,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.session_id = int(session_id)
        self.photos = list(photos)
        self.dictionary = dictionary
        self.profile = profile
        self.runners_by_marker = dict(runners_by_marker)
        self.cache_dir = cache_dir
        self.max_edge = max(640, int(max_edge))
        self.deep_fallback = bool(deep_fallback)
        self.force_deep = bool(force_deep)
        self.worker_count = resolve_worker_count(max_workers)
        self.thumb_size_px = max(96, int(thumb_size_px))
        self.thumb_quality = max(40, min(98, int(thumb_quality)))
        self.batch_size = max(1, int(batch_size))

        self._pause_event = threading.Event()
        self._stop_event = threading.Event()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.set()
        else:
            self._pause_event.clear()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def run(self) -> None:
        total = len(self.photos)
        if total == 0:
            self.finished_summary.emit(0, 0, 0, 0, False)
            return

        photo_repo = PhotoRepository(self.db)
        session_repo = PhotoSessionRepository(self.db)
        buffer: list[PhotoScanCommitItem] = []
        done_count = 0
        marker_count = 0
        error_count = 0
        t_start = time.monotonic()
        last_commit_t = t_start
        last_name = ""

        def _flush() -> None:
            nonlocal last_commit_t
            if not buffer:
                return
            committed = photo_repo.commit_scan_batch(buffer)
            buffer.clear()
            last_commit_t = time.monotonic()
            self.batch_committed.emit(committed)

        try:
            max_in_flight = self.worker_count * 2
            idx = 0
            in_flight: dict[Future[PhotoScanCommitItem], PhotoRecord] = {}

            with ThreadPoolExecutor(max_workers=self.worker_count) as pool:
                while idx < total or in_flight:
                    if self._stop_event.is_set() and not in_flight:
                        break

                    # Pause before dispatching new photos while allowing active ones to finish cleanly.
                    while self._pause_event.is_set() and not self._stop_event.is_set() and not in_flight:
                        _flush()
                        self.msleep(120)

                    while (
                        not self._stop_event.is_set()
                        and not self._pause_event.is_set()
                        and idx < total
                        and len(in_flight) < max_in_flight
                    ):
                        rec = self.photos[idx]
                        idx += 1
                        fut = pool.submit(
                            scan_single_photo,
                            rec,
                            self.dictionary,
                            self.profile,
                            self.runners_by_marker,
                            self.cache_dir,
                            self.max_edge,
                            self.deep_fallback,
                            self.thumb_size_px,
                            self.thumb_quality,
                            None,
                            self.force_deep,
                        )
                        in_flight[fut] = rec

                    if not in_flight:
                        continue

                    done_futs, _ = wait(
                        in_flight.keys(), timeout=0.25, return_when=FIRST_COMPLETED
                    )
                    for fut in done_futs:
                        rec = in_flight.pop(fut)
                        last_name = rec.file_name
                        try:
                            item = fut.result()
                        except Exception as exc:
                            assert rec.id is not None
                            item = PhotoScanCommitItem(
                                photo_id=rec.id,
                                scan_status="error",
                                scan_error=str(exc)[:400],
                            )
                        buffer.append(item)
                        done_count += 1
                        if item.scan_status == "done" and item.auto_tags:
                            marker_count += len(item.auto_tags)
                        elif item.scan_status in ("error", "missing"):
                            error_count += 1

                        elapsed = max(0.05, time.monotonic() - t_start)
                        rate = done_count / elapsed
                        self.progress_updated.emit(
                            done_count, total, marker_count, rate, last_name
                        )

                    if len(buffer) >= self.batch_size or (
                        buffer and (time.monotonic() - last_commit_t) >= 0.6
                    ):
                        _flush()

            _flush()
            session_repo.update_last_scanned(self.session_id)
            self.finished_summary.emit(
                done_count, total, marker_count, error_count, self._stop_event.is_set()
            )
        except Exception as exc:
            try:
                _flush()
            except Exception:
                pass
            self.error_occurred.emit(str(exc))
