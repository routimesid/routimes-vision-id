"""Race timing gate evaluator, overnight elapsed calculator, and log exporter."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
import threading
import time

from timing_studio.domain.models import (
    Checkpoint,
    GateConfig,
    RaceLog,
    Runner,
    TrackedMarker,
)
from timing_studio.persistence.repositories import RaceLogRepository


def _parse_start_datetime(start_time_str: str, reference_dt: datetime) -> datetime | None:
    raw = (start_time_str or "").strip()
    if not raw:
        return None

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass

    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            t = datetime.strptime(raw, fmt).time()
            candidate = reference_dt.replace(
                hour=t.hour, minute=t.minute, second=t.second, microsecond=0
            )
            # Overnight rollover: if start time (e.g. 21:40:42) is after crossing
            # time (e.g. 01:15:00), gun start occurred on the previous calendar day.
            if candidate > reference_dt:
                candidate -= timedelta(days=1)
            return candidate
        except ValueError:
            pass
    return None


def compute_elapsed_seconds(start_time_str: str, crossed_epoch: float) -> float | None:
    """Compute elapsed seconds from gun start to crossing epoch, supporting overnight races."""
    crossed_dt = datetime.fromtimestamp(float(crossed_epoch))
    start_dt = _parse_start_datetime(start_time_str, crossed_dt)
    if start_dt is None:
        return None
    return max(0.0, (crossed_dt - start_dt).total_seconds())


def format_elapsed(seconds: float | None) -> str:
    """Format elapsed seconds as HH:MM:SS."""
    if seconds is None:
        return "--:--:--"
    total = max(0, int(round(seconds)))
    hours = total // 3600
    minutes = (total % 3600) // 60
    secs = total % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_pace(elapsed_sec: float | None, distance_km: float) -> str:
    """Format pace as MM:SS /km."""
    if elapsed_sec is None or distance_km <= 0.0:
        return "--:-- /km"
    pace_sec = elapsed_sec / float(distance_km)
    mins = int(pace_sec // 60)
    secs = int(round(pace_sec % 60))
    if secs >= 60:
        mins += 1
        secs -= 60
    return f"{mins:02d}:{secs:02d} /km"


class TimingService:
    """Thread-safe race crossing evaluator backed by SQLite RaceLogRepository."""

    def __init__(self, log_repo: RaceLogRepository) -> None:
        self.log_repo = log_repo
        self._lock = threading.RLock()
        self._last_epoch_by_cp_bib: dict[tuple[int, str], float] = {}
        self.reload_cache()

    def reload_cache(self) -> None:
        """Synchronize in-memory last-crossing cache from SQLite race_logs."""
        with self._lock:
            self._last_epoch_by_cp_bib.clear()
            for log in self.log_repo.list_logs():
                key = (log.checkpoint_id, log.bib)
                prev = self._last_epoch_by_cp_bib.get(key)
                if prev is None or log.crossed_at_epoch > prev:
                    self._last_epoch_by_cp_bib[key] = log.crossed_at_epoch

    def get_recorded_times_for_checkpoint(self, checkpoint_id: int) -> dict[str, float]:
        """Return mapping of bib -> latest crossing epoch for the given checkpoint."""
        with self._lock:
            return {
                bib: epoch
                for (cp_id, bib), epoch in self._last_epoch_by_cp_bib.items()
                if cp_id == checkpoint_id
            }

    @staticmethod
    def _direction_matches(crossed_direction: str | None, expected: str) -> bool:
        if expected == "forward":
            return crossed_direction == "forward"
        if expected == "reverse":
            return crossed_direction == "reverse"
        return crossed_direction in ("forward", "reverse", "present_past")

    def evaluate_crossings(
        self,
        tracked_markers: list[TrackedMarker],
        gate_cfg: GateConfig,
        checkpoint: Checkpoint,
        runners_by_marker: dict[int, Runner],
        now_epoch: float | None = None,
        source_type: str = "camera",
    ) -> list[RaceLog]:
        """Evaluate debounced marker tracks against timing gate and persist crossings."""
        if not gate_cfg.armed or checkpoint.id is None:
            return []

        epoch = float(now_epoch if now_epoch is not None else time.time())
        recorded_now: list[RaceLog] = []

        with self._lock:
            for tm in tracked_markers:
                if tm.confirm_count < max(1, int(gate_cfg.confirm_frames)):
                    continue
                if not self._direction_matches(tm.crossed_direction, gate_cfg.direction):
                    continue

                det = tm.detection
                runner = runners_by_marker.get(det.marker_id)
                bib = runner.bib if runner else f"ID:{det.marker_id}"
                key = (checkpoint.id, bib)
                prev_epoch = self._last_epoch_by_cp_bib.get(key)

                if prev_epoch is not None:
                    if not gate_cfg.multi_lap:
                        continue
                    if (epoch - prev_epoch) < float(gate_cfg.cooldown_sec):
                        continue

                start_str = runner.start_time if runner else checkpoint.default_start_time
                elapsed_sec = compute_elapsed_seconds(start_str, epoch)
                pace_sec_per_km = (
                    elapsed_sec / checkpoint.distance_km
                    if elapsed_sec is not None and checkpoint.distance_km > 0.0
                    else None
                )
                lap_num = self.log_repo.count_laps(checkpoint.id, bib) + 1
                crossed_iso = datetime.fromtimestamp(epoch).isoformat(timespec="milliseconds")

                saved = self.log_repo.insert(
                    RaceLog(
                        checkpoint_id=checkpoint.id,
                        checkpoint_name=checkpoint.name,
                        runner_id=runner.id if runner else None,
                        marker_id=det.marker_id,
                        bib=bib,
                        runner_name=runner.name if runner else f"UNKNOWN MARKER #{det.marker_id}",
                        category=runner.category if runner else "-",
                        crossed_at_epoch=epoch,
                        crossed_at_iso=crossed_iso,
                        elapsed_sec=elapsed_sec,
                        pace_sec_per_km=pace_sec_per_km,
                        hamming_dist=det.hamming_dist,
                        lap_number=lap_num,
                        source_type=source_type,
                    )
                )
                self._last_epoch_by_cp_bib[key] = epoch
                recorded_now.append(saved)

        return recorded_now

    def add_manual_log(
        self,
        checkpoint: Checkpoint,
        bib: str,
        runner_name: str,
        marker_id: int = -1,
        runner_id: int | None = None,
        category: str = "-",
        start_time: str = "",
        crossed_epoch: float | None = None,
        notes: str = "Manual entry",
    ) -> RaceLog:
        """Record a manual checkpoint timing entry directly into SQLite."""
        if checkpoint.id is None:
            raise ValueError("Checkpoint ID is required")
        clean_bib = bib.strip()
        if not clean_bib:
            raise ValueError("BIB cannot be empty")
        epoch = float(crossed_epoch if crossed_epoch is not None else time.time())
        start_str = start_time.strip() or checkpoint.default_start_time
        elapsed_sec = compute_elapsed_seconds(start_str, epoch)
        pace_sec_per_km = (
            elapsed_sec / checkpoint.distance_km
            if elapsed_sec is not None and checkpoint.distance_km > 0.0
            else None
        )
        crossed_iso = datetime.fromtimestamp(epoch).isoformat(timespec="milliseconds")
        with self._lock:
            lap_num = self.log_repo.count_laps(checkpoint.id, clean_bib) + 1
            saved = self.log_repo.insert(
                RaceLog(
                    checkpoint_id=checkpoint.id,
                    checkpoint_name=checkpoint.name,
                    runner_id=runner_id,
                    marker_id=marker_id,
                    bib=clean_bib,
                    runner_name=runner_name.strip() or f"Runner {clean_bib}",
                    category=category.strip() or "-",
                    crossed_at_epoch=epoch,
                    crossed_at_iso=crossed_iso,
                    elapsed_sec=elapsed_sec,
                    pace_sec_per_km=pace_sec_per_km,
                    hamming_dist=0,
                    lap_number=lap_num,
                    source_type="manual",
                    notes=notes,
                )
            )
            self._last_epoch_by_cp_bib[(checkpoint.id, clean_bib)] = epoch
            return saved

    def undo_log(self, log_id: int) -> None:
        """Delete a log record and update cache so the runner can be re-timed."""
        with self._lock:
            logs = self.log_repo.list_logs()
            target = next((l for l in logs if l.id == log_id), None)
            if target is None:
                return
            self.log_repo.delete(log_id)
            key = (target.checkpoint_id, target.bib)
            latest = self.log_repo.get_latest_for_bib(target.checkpoint_id, target.bib)
            if latest is not None:
                self._last_epoch_by_cp_bib[key] = latest.crossed_at_epoch
            else:
                self._last_epoch_by_cp_bib.pop(key, None)

    def clear_checkpoint_logs(self, checkpoint_id: int) -> int:
        """Remove all logs for a checkpoint and purge its cache entries."""
        with self._lock:
            deleted = self.log_repo.clear_checkpoint(checkpoint_id)
            to_drop = [k for k in self._last_epoch_by_cp_bib if k[0] == checkpoint_id]
            for k in to_drop:
                del self._last_epoch_by_cp_bib[k]
            return deleted

    def export_csv(self, output_path: str | Path, checkpoint_id: int | None = None) -> Path:
        """Export race logs to UTF-8 CSV."""
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        logs = self.log_repo.list_logs(checkpoint_id=checkpoint_id)
        with dest.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "id",
                    "checkpoint",
                    "bib",
                    "runner_name",
                    "category",
                    "marker_id",
                    "lap",
                    "crossed_at_iso",
                    "crossed_at_epoch",
                    "elapsed",
                    "elapsed_sec",
                    "pace_sec_per_km",
                    "hamming_dist",
                    "source_type",
                    "snapshot_path",
                    "notes",
                ]
            )
            for r in logs:
                writer.writerow(
                    [
                        r.id,
                        r.checkpoint_name,
                        r.bib,
                        r.runner_name,
                        r.category,
                        r.marker_id,
                        r.lap_number,
                        r.crossed_at_iso,
                        f"{r.crossed_at_epoch:.3f}",
                        format_elapsed(r.elapsed_sec),
                        f"{r.elapsed_sec:.3f}" if r.elapsed_sec is not None else "",
                        f"{r.pace_sec_per_km:.2f}" if r.pace_sec_per_km is not None else "",
                        r.hamming_dist,
                        r.source_type,
                        r.snapshot_path,
                        r.notes,
                    ]
                )
        return dest

    def export_json(self, output_path: str | Path, checkpoint_id: int | None = None) -> Path:
        """Export race logs to structured JSON."""
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        logs = self.log_repo.list_logs(checkpoint_id=checkpoint_id)
        payload = [
            {
                "id": r.id,
                "checkpoint": r.checkpoint_name,
                "bib": r.bib,
                "runner_name": r.runner_name,
                "category": r.category,
                "marker_id": r.marker_id,
                "lap": r.lap_number,
                "crossed_at_iso": r.crossed_at_iso,
                "time": r.crossed_at_epoch,
                "elapsed": format_elapsed(r.elapsed_sec),
                "elapsed_sec": r.elapsed_sec,
                "pace_sec_per_km": r.pace_sec_per_km,
                "hamming_dist": r.hamming_dist,
                "source_type": r.source_type,
                "snapshot_path": r.snapshot_path,
                "notes": r.notes,
            }
            for r in logs
        ]
        dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return dest
