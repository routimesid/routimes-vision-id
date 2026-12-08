"""Tests for TimingService: midnight rollover, debounce, directions, laps, undo, exports."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import numpy as np
import pytest

from timing_studio.domain.models import (
    Checkpoint,
    GateConfig,
    MarkerDetection,
    Runner,
)
from timing_studio.persistence import (
    CheckpointRepository,
    DatabaseManager,
    RaceLogRepository,
    RunnerRepository,
)
from timing_studio.services.timing_service import (
    TimingService,
    compute_elapsed_seconds,
    format_elapsed,
    format_pace,
)
from timing_studio.vision.tracker import MarkerTracker


def _fake_detection(marker_id: int, y_top: float, y_bot: float) -> MarkerDetection:
    corners = np.array(
        [
            [100.0, y_top],
            [180.0, y_top],
            [180.0, y_bot],
            [100.0, y_bot],
        ],
        dtype=np.float32,
    )
    return MarkerDetection(
        marker_id=marker_id,
        rotation=0,
        corners=corners,
        code=12345,
        hamming_dist=0,
        border_ratio=1.0,
        source_pass="adaptive",
        is_nested=True,
        warped=np.zeros((160, 160), dtype=np.uint8),
        bit_grid=np.zeros((6, 6), dtype=np.uint8),
    )


def test_overnight_midnight_rollover_calculation() -> None:
    crossed_dt = datetime(2026, 11, 23, 1, 15, 0)
    elapsed = compute_elapsed_seconds("21:40:42", crossed_dt.timestamp())
    assert elapsed is not None
    # 21:40:42 -> 01:15:00 = 3h 34m 18s = 12858s
    assert elapsed == pytest.approx(12858.0, abs=1.0)
    assert format_elapsed(elapsed) == "03:34:18"
    assert format_pace(elapsed, 10.0) == "21:26 /km"


def test_debounce_direction_cooldown_and_undo(tmp_path: Path) -> None:
    db_path = tmp_path / "timing.db"
    with DatabaseManager(db_path) as db:
        cp = CheckpointRepository(db).get_active()
        cp.distance_km = 10.0
        cp = CheckpointRepository(db).update(cp)

        runner = RunnerRepository(db).create(
            Runner(
                marker_id=894,
                bib="A-45011",
                name="AJI SANTOSO",
                category="42K",
                start_time="06:00:00",
            )
        )
        runners_map = {runner.marker_id: runner}

        timing = TimingService(RaceLogRepository(db))
        tracker = MarkerTracker(grace_frames=2)

        gate = GateConfig(
            armed=True,
            orientation="horizontal",
            position_ratio=0.75,  # 750 px on height=1000
            trigger_anchor="bottom",
            direction="forward",
            confirm_frames=3,
            multi_lap=True,
            cooldown_sec=10.0,
        )
        shape = (1000, 1000)

        # Frame 1: above gate (y_bot=700)
        tm1 = tracker.update([_fake_detection(894, 620, 700)], shape, gate)
        assert timing.evaluate_crossings(tm1, gate, cp, runners_map, now_epoch=1000.0) == []

        # Frame 2: crosses gate (y_bot=760), confirm_count=2 < 3 -> must NOT trigger yet
        tm2 = tracker.update([_fake_detection(894, 680, 760)], shape, gate)
        assert tm2[0].confirm_count == 2
        assert timing.evaluate_crossings(tm2, gate, cp, runners_map, now_epoch=1001.0) == []

        # Re-simulate clean 2-frame pre-cross + frame 3 crossing forward:
        tracker.reset()
        tm_a = tracker.update([_fake_detection(894, 600, 700)], shape, gate)
        timing.evaluate_crossings(tm_a, gate, cp, runners_map, now_epoch=1000.0)
        tm_b = tracker.update([_fake_detection(894, 620, 730)], shape, gate)
        timing.evaluate_crossings(tm_b, gate, cp, runners_map, now_epoch=1001.0)
        tm_c = tracker.update([_fake_detection(894, 680, 770)], shape, gate)
        assert tm_c[0].confirm_count == 3
        assert tm_c[0].crossed_direction == "forward"
        logs_1 = timing.evaluate_crossings(tm_c, gate, cp, runners_map, now_epoch=1002.0)
        assert len(logs_1) == 1
        assert logs_1[0].bib == "A-45011"
        assert logs_1[0].lap_number == 1

        # Reverse crossing should be ignored when direction='forward'
        tm_rev = tracker.update([_fake_detection(894, 610, 700)], shape, gate)
        assert tm_rev[0].crossed_direction == "reverse"
        assert timing.evaluate_crossings(tm_rev, gate, cp, runners_map, now_epoch=1005.0) == []

        # Forward crossing inside cooldown (1006 < 1002 + 10) ignored
        tm_too_soon = tracker.update([_fake_detection(894, 680, 780)], shape, gate)
        assert timing.evaluate_crossings(tm_too_soon, gate, cp, runners_map, now_epoch=1006.0) == []

        # Forward crossing after cooldown succeeds as lap 2
        tracker.update([_fake_detection(894, 610, 700)], shape, gate)
        tm_lap2 = tracker.update([_fake_detection(894, 680, 780)], shape, gate)
        logs_2 = timing.evaluate_crossings(tm_lap2, gate, cp, runners_map, now_epoch=1015.0)
        assert len(logs_2) == 1
        assert logs_2[0].lap_number == 2

        # Export CSV and JSON
        csv_out = timing.export_csv(tmp_path / "out.csv", cp.id)
        json_out = timing.export_json(tmp_path / "out.json", cp.id)
        assert csv_out.exists()
        assert len(json.loads(json_out.read_text(encoding="utf-8"))) == 2

        # Undo lap 2 and verify cache reverts to lap 1
        assert logs_2[0].id is not None
        timing.undo_log(logs_2[0].id)
        assert len(RaceLogRepository(db).list_logs(cp.id)) == 1
        assert timing.get_recorded_times_for_checkpoint(cp.id)["A-45011"] == pytest.approx(1002.0)
