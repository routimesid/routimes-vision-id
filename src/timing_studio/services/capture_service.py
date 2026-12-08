"""Snapshot capture and MP4 video recording services."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import cv2
import numpy as np

from timing_studio.domain.models import CaptureConfig, PathsConfig, RaceLog
from timing_studio.persistence.repositories import CaptureRepository, RaceLogRepository


def _sanitize_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned.strip("_") or "default"


class CaptureService:
    """Handles crossing auto-snapshots, manual snapshots, and capture metadata in SQLite."""

    def __init__(self, capture_repo: CaptureRepository, log_repo: RaceLogRepository) -> None:
        self.capture_repo = capture_repo
        self.log_repo = log_repo

    def save_crossing_snapshot(
        self,
        raw_frame: np.ndarray,
        ar_frame: np.ndarray,
        log: RaceLog,
        capture_cfg: CaptureConfig,
        paths_cfg: PathsConfig,
        checkpoint_name: str,
    ) -> str:
        """Persist snapshot JPEG(s) for a crossing event and link to race_logs."""
        base_dir = Path(paths_cfg.captures_dir) / _sanitize_name(checkpoint_name)
        base_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(log.crossed_at_epoch).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        safe_bib = _sanitize_name(log.bib)
        quality = max(40, min(100, int(capture_cfg.jpeg_quality)))
        params = [cv2.IMWRITE_JPEG_QUALITY, quality]

        ar_path = base_dir / f"{safe_bib}_lap{log.lap_number}_{stamp}_ar.jpg"
        cv2.imwrite(str(ar_path), ar_frame, params)

        raw_path_str = ""
        if capture_cfg.save_raw_and_ar:
            raw_path = base_dir / f"{safe_bib}_lap{log.lap_number}_{stamp}_raw.jpg"
            cv2.imwrite(str(raw_path), raw_frame, params)
            raw_path_str = str(raw_path)

        if log.id is not None:
            self.log_repo.update_snapshot_path(log.id, str(ar_path))

        self.capture_repo.insert(
            file_path=str(ar_path),
            raw_file_path=raw_path_str,
            race_log_id=log.id,
            checkpoint_id=log.checkpoint_id,
            detected_markers=[log.marker_id],
        )
        return str(ar_path)

    def save_manual_snapshot(
        self,
        frame: np.ndarray,
        paths_cfg: PathsConfig,
        jpeg_quality: int = 90,
        label: str = "manual",
    ) -> str:
        """Save an operator-triggered snapshot JPEG and record it in SQLite."""
        base_dir = Path(paths_cfg.captures_dir) / "_manual"
        base_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        out_path = base_dir / f"{_sanitize_name(label)}_{stamp}.jpg"
        quality = max(40, min(100, int(jpeg_quality)))
        cv2.imwrite(str(out_path), frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
        self.capture_repo.insert(file_path=str(out_path))
        return str(out_path)


class VideoRecorder:
    """Safe OpenCV MP4 video recorder with automatic frame size alignment."""

    def __init__(self) -> None:
        self._writer: cv2.VideoWriter | None = None
        self._size: tuple[int, int] | None = None
        self.output_path: str = ""

    @property
    def is_recording(self) -> bool:
        return self._writer is not None

    def start(self, output_path: str | Path, fps: float, frame_size: tuple[int, int]) -> Path:
        self.stop()
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        w, h = int(frame_size[0]), int(frame_size[1])
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(dest), fourcc, max(5.0, float(fps)), (w, h))
        if not writer.isOpened():
            raise RuntimeError(f"Could not open VideoWriter for {dest}")
        self._writer = writer
        self._size = (w, h)
        self.output_path = str(dest)
        return dest

    def write(self, frame: np.ndarray) -> None:
        if self._writer is None or self._size is None or frame is None:
            return
        fh, fw = frame.shape[:2]
        if (fw, fh) != self._size:
            frame = cv2.resize(frame, self._size)
        self._writer.write(frame)

    def stop(self) -> str:
        path = self.output_path
        if self._writer is not None:
            try:
                self._writer.release()
            except Exception:
                pass
            self._writer = None
            self._size = None
            self.output_path = ""
        return path
