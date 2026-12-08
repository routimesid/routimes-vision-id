"""Offscreen PySide6 GUI smoke and SQLite persistence verification tests."""

from __future__ import annotations

import os
from pathlib import Path
import time
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from timing_studio.domain.models import Checkpoint
from timing_studio.persistence import (
    CheckpointRepository,
    DatabaseManager,
    ProfileRepository,
    RaceLogRepository,
    SettingsRepository,
)
from timing_studio.ui.main_window import MainWindow
from timing_studio.ui.theme import STUDIO_QSS


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["test-timing-studio"])
    app.setStyleSheet(STUDIO_QSS)
    return app


def _pump_events_until(app: QApplication, predicate, timeout_sec: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_gui_loads_image_and_persists_all_settings_in_sqlite(
    qapp: QApplication, tmp_path: Path
) -> None:
    db_path = tmp_path / "gui_smoke.db"
    project_root = Path(__file__).resolve().parents[1]
    b_jpg = Path(__file__).resolve().parent / "fixtures" / "b.jpg"

    with DatabaseManager(db_path, project_root=project_root) as db:
        win = MainWindow(db)
        win.show()
        qapp.processEvents()

        # Verify image pipeline runs cleanly inside QThread and detects {256, 894}
        if b_jpg.exists():
            win.start_image(str(b_jpg))
            ok = _pump_events_until(
                qapp,
                lambda: win.inspector_panel.det_combo.count() == 2
                and win.viewport._image is not None,
                timeout_sec=10.0,
            )
            assert ok, "Expected MainWindow to render b.jpg and populate Inspector with 2 markers"
            detected_ids = {
                win.inspector_panel.det_combo.itemData(i)
                for i in range(win.inspector_panel.det_combo.count())
            }
            assert detected_ids == {256, 894}

        # Mutate controls through the UI panels
        win.cv_panel.block_spin.setValue(45)
        win.cv_panel.hamming_spin.setValue(1)
        win.cv_panel.view_mode_combo.setCurrentIndex(
            win.cv_panel.view_mode_combo.findData("quads")
        )
        win.gate_panel.set_armed(True)
        win.gate_panel.set_gate_position_from_canvas(0.60)
        win.gate_panel.confirm_spin.setValue(4)
        win.gate_panel.roi_cb.setChecked(True)

        # Edit active checkpoint via UI
        win.cp_panel.name_edit.setText("CP Smoke Test")
        win.cp_panel.dist_spin.setValue(15.5)
        win.cp_panel._emit_save()

        # Add manual race log via UI slot
        win._on_manual_log("T-900", "GUI Smoke Runner", "21K", "06:00:00", "Smoke test")
        assert win.log_panel.table.rowCount() == 1

        # Toggle theme to light mode
        assert win.tb_theme_btn.isChecked() is False
        win.tb_theme_btn.setChecked(True)
        assert win._theme == "light"
        assert win.tb_theme_btn.text() == "Theme: Light"

        # Closing must flush debounced timers + window state to SQLite
        win.close()
        qapp.processEvents()

    # Reopen MainWindow against the SAME SQLite DB and verify persistence
    with DatabaseManager(db_path, project_root=project_root) as db2:
        win2 = MainWindow(db2)
        assert win2.cv_profile.at_block_size == 45
        assert win2.cv_profile.max_hamming == 1
        assert win2.overlay_cfg.view_mode == "quads"
        assert win2.gate_cfg.armed is True
        assert win2.gate_cfg.position_ratio == pytest.approx(0.60)
        assert win2.gate_cfg.confirm_frames == 4
        assert win2.overlay_cfg.roi_enabled is True
        assert win2.active_cp.name == "CP Smoke Test"
        assert win2.active_cp.distance_km == pytest.approx(15.5)
        assert win2.log_panel.table.rowCount() == 1
        assert win2._theme == "light"
        assert win2.tb_theme_btn.isChecked() is True
        assert win2.tb_theme_btn.text() == "Theme: Light"

        # Also assert directly from SQLite repositories
        assert SettingsRepository(db2).load_gate().armed is True
        assert ProfileRepository(db2).get_active().at_block_size == 45
        assert CheckpointRepository(db2).get_active().name == "CP Smoke Test"
        assert len(RaceLogRepository(db2).list_logs()) == 1
        win2.close()
        qapp.processEvents()


def test_camera_backend_fallback_handles_cv2_error(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cv2
    import numpy as np
    from timing_studio.ui import pipeline_worker as pw_mod

    class BrokenMsmfCapture:
        def isOpened(self) -> bool:
            return True

        def set(self, prop, val) -> bool:
            return True

        def read(self):
            raise cv2.error("mock (-215:Assertion failed) _step >= minstep")

        def release(self) -> None:
            pass

    class GoodDshowCapture:
        def isOpened(self) -> bool:
            return True

        def set(self, prop, val) -> bool:
            return True

        def read(self):
            return True, np.zeros((480, 640, 3), dtype=np.uint8)

        def release(self) -> None:
            pass

    dshow_flag = getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY)

    def fake_capture(index, flag=cv2.CAP_ANY):
        if flag == dshow_flag:
            return GoodDshowCapture()
        return BrokenMsmfCapture()

    monkeypatch.setattr(pw_mod.cv2, "VideoCapture", fake_capture)

    db_path = tmp_path / "cam_fallback.db"
    project_root = Path(__file__).resolve().parents[1]
    with DatabaseManager(db_path, project_root=project_root) as db:
        cam = SettingsRepository(db).load_camera()
        # Even if user configured "msmf", it must fall back to dshow cleanly without crashing
        cam.backend = "msmf"
        SettingsRepository(db).save_camera(cam)

        win = MainWindow(db)
        win.show()
        win.start_camera()
        ok = _pump_events_until(
            qapp,
            lambda: win.viewport._image is not None and "[DSHOW]" in win.tele_lbl.text(),
            timeout_sec=6.0,
        )
        assert ok, f"Expected camera fallback stream to render, got status={win.tele_lbl.text()!r}"
        win.stop_pipeline()
        win.close()
        qapp.processEvents()


def test_real_camera_stream_start_restart_and_stop(
    qapp: QApplication, tmp_path: Path
) -> None:
    from timing_studio.ui.pipeline_worker import scan_camera_devices

    devices = scan_camera_devices(1)
    if not devices:
        pytest.skip("No physical camera at index 0")

    db_path = tmp_path / "real_cam.db"
    project_root = Path(__file__).resolve().parents[1]
    with DatabaseManager(db_path, project_root=project_root) as db:
        win = MainWindow(db)
        win.show()

        win.start_camera()
        ok = _pump_events_until(
            qapp,
            lambda: win.viewport._image is not None,
            timeout_sec=8.0,
        )
        assert ok, f"Expected live camera frame, status={win.tele_lbl.text()!r}"

        # Rapid restart and stop must not crash or throw QThread destruction errors
        win.start_camera()
        qapp.processEvents()
        win.stop_pipeline()
        win.close()
        qapp.processEvents()
