"""Main PySide6 Studio window assembling viewport, docks, toolbar, and SQLite persistence."""

from __future__ import annotations

import csv
from pathlib import Path
import time
import cv2
from PySide6.QtCore import QByteArray, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QImage, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import (
    AudioConfig,
    CameraConfig,
    CaptureConfig,
    Checkpoint,
    CVProfile,
    FrameTelemetry,
    GateConfig,
    MarkerDetection,
    OverlayConfig,
    PathsConfig,
    RaceLog,
    Runner,
    RuntimePipelineConfig,
)
from timing_studio.persistence import (
    CaptureRepository,
    CheckpointRepository,
    DatabaseManager,
    ProfileRepository,
    RaceLogRepository,
    RunnerRepository,
    SettingsRepository,
    import_runners_csv,
)
from timing_studio.services import AudioService, CaptureService, TimingService
from timing_studio.ui.pipeline_worker import PipelineWorker
from timing_studio.ui.theme import apply_theme, monospace_font
from timing_studio.ui.widgets.broadcast_window import BroadcastWindow
from timing_studio.ui.widgets.checkpoint_panel import CheckpointPanel
from timing_studio.ui.widgets.cv_tuning_panel import CVTuningPanel
from timing_studio.ui.widgets.gate_overlay_panel import GateOverlayPanel
from timing_studio.ui.widgets.inspector_panel import InspectorPanel
from timing_studio.ui.widgets.runner_panel import RunnerPanel
from timing_studio.ui.widgets.settings_dialog import SettingsDialog
from timing_studio.ui.widgets.source_panel import SourcePanel
from timing_studio.ui.widgets.timing_log_panel import TimingLogPanel
from timing_studio.ui.widgets.viewport_canvas import ViewportCanvas
from timing_studio.vision import FrameRenderer, MarkerDetector, MarkerDictionary


class MainWindow(QMainWindow):
    """ROUTIMES VISION ID primary control room window."""

    home_requested = Signal()
    theme_changed = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        parent=None,
        *,
        show_home_button: bool = False,
        shared_dictionary: MarkerDictionary | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self._show_home_button = bool(show_home_button)
        self.setWindowTitle("ROUTIMES VISION ID — 6x6 AR Timing & Control")
        self.resize(1460, 880)

        # Repositories & Services
        self.settings_repo = SettingsRepository(db)
        self.profile_repo = ProfileRepository(db)
        self.cp_repo = CheckpointRepository(db)
        self.runner_repo = RunnerRepository(db)
        self.log_repo = RaceLogRepository(db)
        self.capture_repo = CaptureRepository(db)

        self.timing_service = TimingService(self.log_repo)
        self.capture_service = CaptureService(self.capture_repo, self.log_repo)
        self.audio_service = AudioService()

        # Load persisted state from SQLite
        self.paths_cfg: PathsConfig = self.settings_repo.load_paths()
        self.camera_cfg: CameraConfig = self.settings_repo.load_camera()
        self.cv_profile: CVProfile = self.profile_repo.get_active()
        self.gate_cfg: GateConfig = self.settings_repo.load_gate()
        self.overlay_cfg: OverlayConfig = self.settings_repo.load_overlay()
        self.capture_cfg: CaptureConfig = self.settings_repo.load_capture()
        self.audio_cfg: AudioConfig = self.settings_repo.load_audio()
        self.active_cp: Checkpoint = self.cp_repo.get_active()
        self.runners_by_marker: dict[int, Runner] = self.runner_repo.get_map_by_marker_id()

        self.dictionary = (
            shared_dictionary
            if shared_dictionary is not None
            else self._load_dictionary(self.paths_cfg.dict_path)
        )
        self.worker: PipelineWorker | None = None
        self._retiring_workers: list[PipelineWorker] = []
        self._active_source_mode: str = "stopped"
        self._is_recording: bool = False
        self._is_paused: bool = False
        self._theme: str = "dark"

        # Debounce timers for high-frequency slider updates -> SQLite
        self._cv_save_timer = self._make_debounce_timer(self._persist_cv_profile)
        self._gate_save_timer = self._make_debounce_timer(
            lambda: self.settings_repo.save_gate(self.gate_cfg)
        )
        self._overlay_save_timer = self._make_debounce_timer(
            lambda: self.settings_repo.save_overlay(self.overlay_cfg)
        )
        self._cam_save_timer = self._make_debounce_timer(
            lambda: self.settings_repo.save_camera(self.camera_cfg)
        )

        self._build_ui()
        self._wire_signals()
        self._hydrate_panels()
        self._restore_window_layout()

    def _make_debounce_timer(self, callback) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(300)
        timer.timeout.connect(callback)
        return timer

    def _load_dictionary(self, path: str) -> MarkerDictionary:
        if path and Path(path).exists():
            try:
                return MarkerDictionary.from_json(path)
            except Exception as exc:
                QMessageBox.warning(self, "Dictionary Error", f"Failed loading {path}:\n{exc}")
        return MarkerDictionary([], source_path=path)

    def _build_ui(self) -> None:
        # --- Toolbar ---
        tb = QToolBar("Main Toolbar")
        tb.setObjectName("MainToolBar")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.tb_home_btn: QPushButton | None = None
        if self._show_home_button:
            self.tb_home_btn = QPushButton("← Home")
            self.tb_home_btn.setToolTip("Kembali ke Home Screen")
            tb.addWidget(self.tb_home_btn)
            tb.addSeparator()

        self.tb_cam_btn = QPushButton("Camera")
        self.tb_cam_btn.setProperty("variant", "primary")
        self.tb_vid_btn = QPushButton("Video...")
        self.tb_img_btn = QPushButton("Image...")
        self.tb_stop_btn = QPushButton("Stop")
        tb.addWidget(self.tb_cam_btn)
        tb.addWidget(self.tb_vid_btn)
        tb.addWidget(self.tb_img_btn)
        tb.addWidget(self.tb_stop_btn)
        tb.addSeparator()

        self.tb_arm_btn = QPushButton("GATE STANDBY [G]")
        self.tb_arm_btn.setCheckable(True)
        self.tb_snap_btn = QPushButton("Snapshot")
        self.tb_rec_btn = QPushButton("Record MP4 [R]")
        self.tb_rec_btn.setCheckable(True)
        tb.addWidget(self.tb_arm_btn)
        tb.addWidget(self.tb_snap_btn)
        tb.addWidget(self.tb_rec_btn)
        tb.addSeparator()

        self.tb_broadcast_btn = QPushButton("Broadcast Window")
        self.tb_settings_btn = QPushButton("Settings...")
        self.tb_theme_btn = QPushButton("Theme: Dark")
        self.tb_theme_btn.setCheckable(True)
        self.tb_theme_btn.setToolTip("Toggle Dark / Light theme")
        tb.addWidget(self.tb_broadcast_btn)
        tb.addWidget(self.tb_settings_btn)
        tb.addWidget(self.tb_theme_btn)

        # Shortcut action for Ctrl+,
        settings_act = QAction("Settings", self)
        settings_act.setShortcut(QKeySequence("Ctrl+,"))
        settings_act.triggered.connect(self._open_settings_dialog)
        self.addAction(settings_act)

        # --- Central Viewport ---
        central = QWidget()
        c_layout = QVBoxLayout(central)
        c_layout.setContentsMargins(4, 4, 4, 4)
        c_layout.setSpacing(4)

        self.viewport = ViewportCanvas()
        c_layout.addWidget(self.viewport, 1)

        # Compact playback strip (shown in video mode)
        self.playback_bar = QWidget()
        pb_h = QHBoxLayout(self.playback_bar)
        pb_h.setContentsMargins(6, 2, 6, 2)
        self.pb_step_back = QPushButton("◀ -1")
        self.pb_play_pause = QPushButton("Play / Pause")
        self.pb_step_fwd = QPushButton("+1 ▶")
        self.pb_info_lbl = QLabel("Frame 0 / 0")
        self.pb_info_lbl.setFont(monospace_font(9))
        pb_h.addWidget(self.pb_step_back)
        pb_h.addWidget(self.pb_play_pause)
        pb_h.addWidget(self.pb_step_fwd)
        pb_h.addWidget(self.pb_info_lbl, 1)
        self.playback_bar.setVisible(False)
        c_layout.addWidget(self.playback_bar)
        self.setCentralWidget(central)

        # --- Left Dock: Controls ---
        self.left_dock = QDockWidget("Studio Controls", self)
        self.left_dock.setObjectName("LeftControlsDock")
        self.left_dock.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.left_tabs = QTabWidget()
        self.source_panel = SourcePanel(self.camera_cfg)
        self.cv_panel = CVTuningPanel()
        self.gate_panel = GateOverlayPanel(
            self.gate_cfg, self.overlay_cfg, self.capture_cfg, self.audio_cfg
        )
        self.cp_panel = CheckpointPanel()

        self.left_tabs.addTab(self.source_panel, "Source")
        self.left_tabs.addTab(self.cv_panel, "CV Tuning")
        self.left_tabs.addTab(self.gate_panel, "Gate & AR")
        self.left_tabs.addTab(self.cp_panel, "Checkpoint")
        self.left_dock.setWidget(self.left_tabs)
        self.left_dock.setMinimumWidth(340)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.left_dock)

        # --- Right Dock: Operations ---
        self.right_dock = QDockWidget("Race Operations", self)
        self.right_dock.setObjectName("RightOperationsDock")
        self.right_dock.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.right_tabs = QTabWidget()
        self.log_panel = TimingLogPanel()
        self.runner_panel = RunnerPanel(self.runner_repo)
        self.inspector_panel = InspectorPanel()

        self.right_tabs.addTab(self.log_panel, "Race Log")
        self.right_tabs.addTab(self.runner_panel, "Runners")
        self.right_tabs.addTab(self.inspector_panel, "Inspector")
        self.right_dock.setWidget(self.right_tabs)
        self.right_dock.setMinimumWidth(420)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.right_dock)

        # --- Broadcast Pop-out ---
        self.broadcast_win = BroadcastWindow()

        # --- Status Bar ---
        sb = QStatusBar()
        self.setStatusBar(sb)
        self.tele_lbl = QLabel("Idle")
        self.tele_lbl.setFont(monospace_font(9))
        self.cp_status_lbl = QLabel("")
        self.dict_status_lbl = QLabel("")
        self.db_status_lbl = QLabel(f"SQLite: {self.db.db_path.name}")
        sb.addWidget(self.tele_lbl, 1)
        sb.addPermanentWidget(self.cp_status_lbl)
        sb.addPermanentWidget(self.dict_status_lbl)
        sb.addPermanentWidget(self.db_status_lbl)

    def _wire_signals(self) -> None:
        # Toolbar
        if self.tb_home_btn is not None:
            self.tb_home_btn.clicked.connect(self.home_requested.emit)
        self.tb_cam_btn.clicked.connect(self.start_camera)
        self.tb_vid_btn.clicked.connect(
            lambda: (self.left_tabs.setCurrentWidget(self.source_panel), self.source_panel.mode_tabs.setCurrentIndex(1), self.source_panel._browse_video())
        )
        self.tb_img_btn.clicked.connect(
            lambda: (self.left_tabs.setCurrentWidget(self.source_panel), self.source_panel.mode_tabs.setCurrentIndex(2), self.source_panel._browse_single_image())
        )
        self.tb_stop_btn.clicked.connect(self.stop_pipeline)
        self.tb_arm_btn.toggled.connect(self._on_toolbar_arm_toggled)
        self.tb_snap_btn.clicked.connect(self._trigger_snapshot)
        self.tb_rec_btn.toggled.connect(self._on_record_toggled)
        self.tb_broadcast_btn.clicked.connect(self._toggle_broadcast_window)
        self.tb_settings_btn.clicked.connect(self._open_settings_dialog)
        self.tb_theme_btn.toggled.connect(self._on_theme_toggled)

        # Playback bar
        self.pb_step_back.clicked.connect(lambda: self.worker and self.worker.step_frame(-1))
        self.pb_play_pause.clicked.connect(self._toggle_pause)
        self.pb_step_fwd.clicked.connect(lambda: self.worker and self.worker.step_frame(1))

        # Source panel
        self.source_panel.camera_config_changed.connect(self._on_camera_changed)
        self.source_panel.start_camera_requested.connect(self.start_camera)
        self.source_panel.open_video_requested.connect(self.start_video)
        self.source_panel.open_image_requested.connect(self.start_image)
        self.source_panel.play_pause_requested.connect(self._toggle_pause)
        self.source_panel.step_frame_requested.connect(
            lambda d: self.worker and self.worker.step_frame(d)
        )
        self.source_panel.seek_frame_requested.connect(
            lambda idx: self.worker and self.worker.seek_frame(idx)
        )
        self.source_panel.playback_speed_changed.connect(
            lambda s: self.worker and self.worker.set_playback_speed(s)
        )
        self.source_panel.loop_changed.connect(
            lambda l: self.worker and self.worker.set_loop(l)
        )
        self.source_panel.batch_scan_requested.connect(self._run_batch_scan)
        self.source_panel.batch_export_requested.connect(self._run_batch_export)

        # CV Tuning panel
        self.cv_panel.profile_values_changed.connect(self._on_cv_values_changed)
        self.cv_panel.profile_selected.connect(self._on_cv_profile_selected)
        self.cv_panel.save_profile_requested.connect(self._on_save_profile)
        self.cv_panel.save_as_profile_requested.connect(self._on_save_as_profile)
        self.cv_panel.reset_profile_requested.connect(self._on_reset_profile)
        self.cv_panel.delete_profile_requested.connect(self._on_delete_profile)
        self.cv_panel.view_mode_changed.connect(self._on_view_mode_changed)

        # Gate & Overlay panel + Viewport interactive handles
        self.gate_panel.gate_changed.connect(self._on_gate_changed)
        self.gate_panel.overlay_changed.connect(self._on_overlay_changed)
        self.gate_panel.capture_changed.connect(self._on_capture_changed)
        self.gate_panel.audio_changed.connect(self._on_audio_beep_toggled)
        self.gate_panel.test_beep_requested.connect(
            lambda: self.audio_service.play_crossing_cue(True, self.audio_cfg)
        )
        self.viewport.gate_position_changed.connect(self.gate_panel.set_gate_position_from_canvas)
        self.viewport.roi_rect_changed.connect(self.gate_panel.set_roi_from_canvas)

        # Checkpoint panel
        self.cp_panel.active_checkpoint_changed.connect(self._on_active_cp_changed)
        self.cp_panel.checkpoint_saved.connect(self._on_cp_saved)
        self.cp_panel.checkpoint_created.connect(self._on_cp_created)
        self.cp_panel.checkpoint_deleted.connect(self._on_cp_deleted)

        # Timing Log panel
        self.log_panel.filter_changed.connect(self._refresh_logs)
        self.log_panel.undo_requested.connect(self._on_undo_log)
        self.log_panel.manual_entry_requested.connect(self._on_manual_log)
        self.log_panel.clear_cp_requested.connect(self._on_clear_cp_logs)
        self.log_panel.export_csv_requested.connect(self._on_export_csv)
        self.log_panel.export_json_requested.connect(self._on_export_json)

        # Runner panel
        self.runner_panel.runners_changed.connect(self._on_runners_changed)
        self.runner_panel.import_csv_requested.connect(self._on_import_runners_csv)

    def _hydrate_panels(self) -> None:
        profiles = self.profile_repo.list_all()
        self.cv_panel.set_profiles(profiles, self.cv_profile)
        self.cv_panel.set_view_mode(self.overlay_cfg.view_mode)

        cps = self.cp_repo.list_all()
        self.cp_panel.set_checkpoints(cps, self.active_cp)

        self.gate_panel.set_all(self.gate_cfg, self.overlay_cfg, self.capture_cfg, self.audio_cfg)
        self._sync_arm_button_ui()
        self._sync_viewport_overlay_state()

        self.runner_panel.set_dictionary(self.dictionary)
        self.runner_panel.refresh()
        self.inspector_panel.set_runners(self.runners_by_marker)
        self._refresh_logs()
        self._refresh_status_badges()

    def _refresh_status_badges(self) -> None:
        self.cp_status_lbl.setText(f"CP: {self.active_cp.name} ({self.active_cp.distance_km:.2f} km)")
        self.dict_status_lbl.setText(
            f"Dict: {len(self.dictionary):,} codes"
            if len(self.dictionary) > 0
            else "Dict: NOT LOADED (check Settings)"
        )

    def _build_runtime_config(self) -> RuntimePipelineConfig:
        return RuntimePipelineConfig(
            cv=self.cv_profile,
            gate=self.gate_cfg,
            overlay=self.overlay_cfg,
            camera=self.camera_cfg,
            capture=self.capture_cfg,
            audio=self.audio_cfg,
            checkpoint=self.active_cp,
        )

    def _push_config_to_worker(self) -> None:
        if self.worker is not None:
            self.worker.update_config(self._build_runtime_config(), self.paths_cfg)

    def _sync_viewport_overlay_state(self) -> None:
        self.viewport.set_overlay_state(
            gate_armed=self.gate_cfg.armed,
            gate_visible=self.gate_cfg.visible and self.overlay_cfg.show_gate,
            gate_orientation=self.gate_cfg.orientation,
            gate_ratio=self.gate_cfg.position_ratio,
            roi_enabled=self.overlay_cfg.roi_enabled,
            roi_rect=self.overlay_cfg.roi_rect,
            recording=self._is_recording,
        )

    def _sync_arm_button_ui(self) -> None:
        self.tb_arm_btn.blockSignals(True)
        self.tb_arm_btn.setChecked(self.gate_cfg.armed)
        self.tb_arm_btn.setProperty("armed", "true" if self.gate_cfg.armed else "false")
        self.tb_arm_btn.setText("GATE ARMED [G]" if self.gate_cfg.armed else "GATE STANDBY [G]")
        self.tb_arm_btn.style().unpolish(self.tb_arm_btn)
        self.tb_arm_btn.style().polish(self.tb_arm_btn)
        self.tb_arm_btn.blockSignals(False)

    # ─── Source Launchers ─────────────────────────────────────────
    def _cleanup_retired_worker(self, worker: PipelineWorker) -> None:
        if worker in self._retiring_workers:
            self._retiring_workers.remove(worker)
        if not worker.isRunning():
            worker.deleteLater()

    def _ensure_stopped_worker(self, wait_ms: int = 1500) -> None:
        if self.worker is not None:
            w = self.worker
            self.worker = None
            for sig in (
                w.frame_ready,
                w.telemetry_updated,
                w.crossings_recorded,
                w.inspector_updated,
                w.video_progress,
                w.snapshot_saved,
                w.error_occurred,
            ):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass

            finished_ok = w.stop_worker(wait_ms)
            if finished_ok and not w.isRunning():
                w.deleteLater()
            else:
                self._retiring_workers.append(w)
                w.finished.connect(lambda worker=w: self._cleanup_retired_worker(worker))
                if not w.isRunning():
                    self._cleanup_retired_worker(w)
        self._is_recording = False
        self.tb_rec_btn.blockSignals(True)
        self.tb_rec_btn.setChecked(False)
        self.tb_rec_btn.setProperty("recording", "false")
        self.tb_rec_btn.style().unpolish(self.tb_rec_btn)
        self.tb_rec_btn.style().polish(self.tb_rec_btn)
        self.tb_rec_btn.blockSignals(False)

    def _launch_worker(self, mode: str, value: int | str) -> None:
        self._ensure_stopped_worker()
        self._active_source_mode = mode
        self._is_paused = False
        self.playback_bar.setVisible(mode == "video")
        self.settings_repo.set_ui_state("last_source_mode", mode)

        w = PipelineWorker(
            dictionary=self.dictionary,
            initial_config=self._build_runtime_config(),
            paths=self.paths_cfg,
            runners_by_marker=self.runners_by_marker,
            timing_service=self.timing_service,
            capture_service=self.capture_service,
            audio_service=self.audio_service,
            parent=None,
        )
        w.configure_source(mode, value)
        w.frame_ready.connect(self._on_frame_ready)
        w.telemetry_updated.connect(self._on_telemetry_updated)
        w.crossings_recorded.connect(self._on_crossings_recorded)
        w.inspector_updated.connect(self._on_inspector_updated)
        w.video_progress.connect(self._on_video_progress)
        w.snapshot_saved.connect(lambda p: self.viewport.show_toast(f"Saved: {Path(p).name}"))
        w.error_occurred.connect(lambda msg: self.tele_lbl.setText(f"Warning: {msg}"))
        self.worker = w
        w.start()

    def start_camera(self) -> None:
        self.camera_cfg = self.source_panel.get_camera_config()
        self.settings_repo.save_camera(self.camera_cfg)
        self._launch_worker("camera", self.camera_cfg.device_index)

    def start_video(self, path: str) -> None:
        self.settings_repo.set_ui_state("last_video_path", path)
        self._launch_worker("video", path)

    def start_image(self, path: str) -> None:
        self.settings_repo.set_ui_state("last_image_path", path)
        self._launch_worker("image", path)

    def stop_pipeline(self) -> None:
        self._ensure_stopped_worker()
        self._active_source_mode = "stopped"
        self.playback_bar.setVisible(False)
        self.tele_lbl.setText("Stream Stopped")

    # ─── Pipeline Worker Slots ────────────────────────────────────
    def _on_frame_ready(self, disp_img: QImage, ar_img: QImage) -> None:
        self.viewport.set_frame(disp_img)
        if self.broadcast_win.isVisible():
            self.broadcast_win.set_frame(ar_img)

    def _on_telemetry_updated(self, tele: FrameTelemetry) -> None:
        self.tele_lbl.setText(
            f"{tele.source_label} ({tele.frame_width}x{tele.frame_height}) | "
            f"Grab {tele.grab_ms:.1f}ms | CV {tele.marker_ms:.1f}ms | "
            f"Face {tele.face_ms:.1f}ms | Rend {tele.render_ms:.1f}ms | "
            f"{tele.fps:.1f} FPS | Det: {tele.marker_count}"
        )

    def _on_crossings_recorded(self, logs: list[RaceLog]) -> None:
        self._refresh_logs()
        if logs:
            last = logs[-1]
            self.viewport.show_toast(f"CROSSING: {last.bib} — {last.runner_name}")

    def _on_inspector_updated(self, detections: list[MarkerDetection]) -> None:
        self.inspector_panel.update_detections(detections)
        unknown = next(
            (d.marker_id for d in detections if d.marker_id not in self.runners_by_marker),
            None,
        )
        self.runner_panel.set_detected_unknown_marker(unknown)

    def _on_video_progress(self, frame_idx: int, total_frames: int, fps: float) -> None:
        self.source_panel.update_video_progress(frame_idx, total_frames, fps)
        self.pb_info_lbl.setText(f"Frame {frame_idx} / {total_frames}")

    # ─── Config & Panel Handlers ──────────────────────────────────
    def _on_camera_changed(self, cfg: CameraConfig) -> None:
        self.camera_cfg = cfg
        self._push_config_to_worker()
        self._cam_save_timer.start()

    def _persist_cv_profile(self) -> None:
        if self.cv_profile.id is not None:
            self.cv_profile = self.profile_repo.save_profile(self.cv_profile)

    def _on_cv_values_changed(self, prof: CVProfile) -> None:
        self.cv_profile = prof
        self._push_config_to_worker()
        self._cv_save_timer.start()

    def _on_cv_profile_selected(self, profile_id: int) -> None:
        self._cv_save_timer.stop()
        self.profile_repo.set_active(profile_id)
        prof = self.profile_repo.get_by_id(profile_id)
        if prof is not None:
            self.cv_profile = prof
            self.cv_panel.set_profile(prof)
            self._push_config_to_worker()

    def _on_save_profile(self, prof: CVProfile) -> None:
        self._cv_save_timer.stop()
        self.cv_profile = self.profile_repo.save_profile(prof)
        self.cv_panel.set_profiles(self.profile_repo.list_all(), self.cv_profile)
        self.viewport.show_toast(f"Saved profile: {self.cv_profile.name}")

    def _on_save_as_profile(self, name: str, base: CVProfile) -> None:
        self._cv_save_timer.stop()
        try:
            self.cv_profile = self.profile_repo.create_custom_profile(name, base)
            self.cv_panel.set_profiles(self.profile_repo.list_all(), self.cv_profile)
            self._push_config_to_worker()
        except Exception as exc:
            QMessageBox.warning(self, "Save Profile As", str(exc))

    def _on_reset_profile(self, profile_id: int) -> None:
        self._cv_save_timer.stop()
        self.cv_profile = self.profile_repo.reset_builtin_profile(profile_id)
        self.cv_panel.set_profiles(self.profile_repo.list_all(), self.cv_profile)
        self._push_config_to_worker()

    def _on_delete_profile(self, profile_id: int) -> None:
        self._cv_save_timer.stop()
        self.profile_repo.delete_profile(profile_id)
        self.cv_profile = self.profile_repo.get_active()
        self.cv_panel.set_profiles(self.profile_repo.list_all(), self.cv_profile)
        self._push_config_to_worker()

    def _on_view_mode_changed(self, view_mode: str) -> None:
        self.overlay_cfg.view_mode = view_mode
        self._push_config_to_worker()
        self._overlay_save_timer.start()

    def _on_toolbar_arm_toggled(self, checked: bool) -> None:
        self.gate_panel.set_armed(checked)

    def _on_gate_changed(self, gate: GateConfig) -> None:
        self.gate_cfg = gate
        self.overlay_cfg.show_gate = gate.visible
        self._sync_arm_button_ui()
        self._sync_viewport_overlay_state()
        self._push_config_to_worker()
        self._gate_save_timer.start()
        self._overlay_save_timer.start()

    def _on_overlay_changed(self, overlay: OverlayConfig) -> None:
        overlay.view_mode = self.overlay_cfg.view_mode
        self.overlay_cfg = overlay
        self._sync_viewport_overlay_state()
        self._push_config_to_worker()
        self._overlay_save_timer.start()

    def _on_capture_changed(self, capture: CaptureConfig) -> None:
        self.capture_cfg = capture
        self._push_config_to_worker()
        self.settings_repo.save_capture(capture)

    def _on_audio_beep_toggled(self, enabled: bool) -> None:
        self.audio_cfg.beep_enabled = enabled
        self._push_config_to_worker()
        self.settings_repo.save_audio(self.audio_cfg)

    def _trigger_snapshot(self) -> None:
        if self.worker is not None:
            self.worker.request_manual_snapshot()

    def _on_record_toggled(self, checked: bool) -> None:
        if self.worker is None:
            self.tb_rec_btn.setChecked(False)
            return
        self._is_recording = checked
        self.tb_rec_btn.setProperty("recording", "true" if checked else "false")
        self.tb_rec_btn.setText("STOP REC [R]" if checked else "Record MP4 [R]")
        self.tb_rec_btn.style().unpolish(self.tb_rec_btn)
        self.tb_rec_btn.style().polish(self.tb_rec_btn)
        self.worker.set_recording(checked)
        self._sync_viewport_overlay_state()

    def _toggle_pause(self) -> None:
        if self.worker is None:
            return
        self._is_paused = not self._is_paused
        self.worker.set_paused(self._is_paused)

    def _toggle_broadcast_window(self) -> None:
        if self.broadcast_win.isVisible():
            self.broadcast_win.hide()
        else:
            self.broadcast_win.show()

    # ─── Checkpoint & Log Handlers ────────────────────────────────
    def _on_active_cp_changed(self, cp_id: int) -> None:
        self.cp_repo.set_active(cp_id)
        self.active_cp = self.cp_repo.get_active()
        self.cp_panel.set_checkpoints(self.cp_repo.list_all(), self.active_cp)
        self._refresh_status_badges()
        self._refresh_logs()
        self._push_config_to_worker()

    def _on_cp_saved(self, cp: Checkpoint) -> None:
        try:
            self.active_cp = self.cp_repo.update(cp)
            self.cp_panel.set_checkpoints(self.cp_repo.list_all(), self.active_cp)
            self._refresh_status_badges()
            self._refresh_logs()
            self._push_config_to_worker()
            self.viewport.show_toast(f"Saved CP: {self.active_cp.name}")
        except Exception as exc:
            QMessageBox.warning(self, "Checkpoint Error", str(exc))

    def _on_cp_created(self, name: str) -> None:
        try:
            self.active_cp = self.cp_repo.create(
                Checkpoint(name=name, distance_km=0.0, is_active=True)
            )
            self.cp_panel.set_checkpoints(self.cp_repo.list_all(), self.active_cp)
            self._refresh_status_badges()
            self._refresh_logs()
            self._push_config_to_worker()
        except Exception as exc:
            QMessageBox.warning(self, "Checkpoint Error", str(exc))

    def _on_cp_deleted(self, cp_id: int) -> None:
        try:
            self.cp_repo.delete(cp_id)
            self.active_cp = self.cp_repo.get_active()
            self.timing_service.reload_cache()
            self.cp_panel.set_checkpoints(self.cp_repo.list_all(), self.active_cp)
            self._refresh_status_badges()
            self._refresh_logs()
            self._push_config_to_worker()
        except Exception as exc:
            QMessageBox.warning(self, "Delete Checkpoint", str(exc))

    def _refresh_logs(self) -> None:
        cp_filter = self.active_cp.id if self.log_panel.active_cp_only_cb.isChecked() else None
        logs = self.log_repo.list_logs(
            checkpoint_id=cp_filter,
            search=self.log_panel.search_edit.text(),
        )
        cp_dist = {cp.id: cp.distance_km for cp in self.cp_repo.list_all() if cp.id is not None}
        self.log_panel.set_logs(logs, cp_dist)

    def _on_undo_log(self, log_id: int) -> None:
        self.timing_service.undo_log(log_id)
        self._refresh_logs()
        self._push_config_to_worker()

    def _on_manual_log(
        self, bib: str, name: str, cat: str, start_time: str, notes: str
    ) -> None:
        runner = self.runner_repo.get_by_bib(bib)
        self.timing_service.add_manual_log(
            checkpoint=self.active_cp,
            bib=bib,
            runner_name=name or (runner.name if runner else f"Runner {bib}"),
            marker_id=runner.marker_id if runner else -1,
            runner_id=runner.id if runner else None,
            category=cat if cat != "-" else (runner.category if runner else "-"),
            start_time=start_time or (runner.start_time if runner else ""),
            notes=notes,
        )
        self._refresh_logs()
        self._push_config_to_worker()

    def _on_clear_cp_logs(self) -> None:
        if self.active_cp.id is None:
            return
        self.timing_service.clear_checkpoint_logs(self.active_cp.id)
        self._refresh_logs()
        self._push_config_to_worker()

    def _on_export_csv(self, path: str) -> None:
        cp_filter = self.active_cp.id if self.log_panel.active_cp_only_cb.isChecked() else None
        out = self.timing_service.export_csv(path, cp_filter)
        QMessageBox.information(self, "CSV Exported", f"Saved race logs to:\n{out}")

    def _on_export_json(self, path: str) -> None:
        cp_filter = self.active_cp.id if self.log_panel.active_cp_only_cb.isChecked() else None
        out = self.timing_service.export_json(path, cp_filter)
        QMessageBox.information(self, "JSON Exported", f"Saved race logs to:\n{out}")

    # ─── Runner & Batch Handlers ──────────────────────────────────
    def _on_runners_changed(self) -> None:
        self.runners_by_marker = self.runner_repo.get_map_by_marker_id()
        self.inspector_panel.set_runners(self.runners_by_marker)
        if self.worker is not None:
            self.worker.update_runners(self.runners_by_marker)

    def _on_import_runners_csv(self, path: str) -> None:
        res = import_runners_csv(path, self.runner_repo, max_codes=max(1, len(self.dictionary)))
        self.runner_panel.refresh()
        self._on_runners_changed()
        msg = f"Imported/updated {res.imported_count} runner(s)."
        if res.warnings:
            msg += "\n\nWarnings:\n" + "\n".join(res.warnings[:10])
        QMessageBox.information(self, "CSV Import", msg)

    def _run_batch_scan(self, paths: list[str]) -> None:
        det_engine = MarkerDetector()
        total_markers = 0
        for p in paths:
            img = cv2.imread(p)
            if img is None:
                continue
            dets, _ = det_engine.detect(img, self.dictionary, self.cv_profile)
            total_markers += len(dets)
            self.source_panel.update_batch_item_badge(p, len(dets))
        QMessageBox.information(
            self,
            "Batch Scan Complete",
            f"Scanned {len(paths)} image(s) and detected {total_markers} marker(s).",
        )

    def _run_batch_export(self, paths: list[str], dest_dir: str) -> None:
        det_engine = MarkerDetector()
        renderer = FrameRenderer()
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        rows: list[list] = []

        for p in paths:
            img = cv2.imread(p)
            if img is None:
                continue
            dets, _ = det_engine.detect(img, self.dictionary, self.cv_profile)
            self.source_panel.update_batch_item_badge(p, len(dets))
            # Render clean annotated image using existing renderer
            from timing_studio.vision.tracker import MarkerTracker

            tr = MarkerTracker()
            tracked = tr.update(dets, img.shape[:2], self.gate_cfg)
            out_img = renderer.render(
                img,
                tracked,
                [],
                self.runners_by_marker,
                {},
                self.active_cp,
                self.gate_cfg,
                self.overlay_cfg,
                force_ar_mode=True,
            )
            out_file = dest / f"{Path(p).stem}_annotated.jpg"
            cv2.imwrite(str(out_file), out_img, [cv2.IMWRITE_JPEG_QUALITY, self.capture_cfg.jpeg_quality])
            for d in dets:
                runner = self.runners_by_marker.get(d.marker_id)
                rows.append(
                    [
                        Path(p).name,
                        d.marker_id,
                        runner.bib if runner else "",
                        runner.name if runner else "",
                        d.hamming_dist,
                        f"{d.border_ratio:.2f}",
                    ]
                )

        csv_path = dest / "batch_detections.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["filename", "marker_id", "bib", "runner_name", "hamming_d", "border_ratio"])
            writer.writerows(rows)
        QMessageBox.information(
            self,
            "Batch Export Complete",
            f"Exported {len(paths)} image(s) and summary CSV to:\n{dest}",
        )

    # ─── Settings Dialog & Lifecycle ──────────────────────────────
    def _open_settings_dialog(self) -> None:
        dlg = SettingsDialog(
            self.db, self.settings_repo, self.audio_service, len(self.dictionary), self
        )
        dlg.settings_applied.connect(self._on_settings_applied)
        dlg.legacy_imported.connect(self._on_legacy_imported)
        dlg.exec()

    def _on_settings_applied(self) -> None:
        self.paths_cfg = self.settings_repo.load_paths()
        self.audio_cfg = self.settings_repo.load_audio()
        self.dictionary = self._load_dictionary(self.paths_cfg.dict_path)
        self.runner_panel.set_dictionary(self.dictionary)
        if self.worker is not None:
            self.worker.set_dictionary(self.dictionary)
        self._refresh_status_badges()
        self._push_config_to_worker()

    def _on_legacy_imported(self) -> None:
        self.active_cp = self.cp_repo.get_active()
        self.cp_panel.set_checkpoints(self.cp_repo.list_all(), self.active_cp)
        self.runner_panel.refresh()
        self._on_runners_changed()
        self.timing_service.reload_cache()
        self._refresh_logs()
        self._refresh_status_badges()
        self._push_config_to_worker()

    def sync_theme_button(self, theme: str) -> None:
        is_light = theme == "light"
        self._theme = "light" if is_light else "dark"
        self.tb_theme_btn.blockSignals(True)
        self.tb_theme_btn.setChecked(is_light)
        self.tb_theme_btn.setText("Theme: Light" if is_light else "Theme: Dark")
        self.tb_theme_btn.blockSignals(False)

    def _apply_theme(self, theme: str, persist: bool = True) -> None:
        normalized = apply_theme(theme)
        self.sync_theme_button(normalized)
        if persist:
            self.settings_repo.set_ui_state("theme", normalized)
        self.theme_changed.emit(normalized)

    def reload_shared_state(self, shared_dictionary: MarkerDictionary | None = None) -> None:
        """Refresh shared DB entities when re-entering Vision Timing from Home Screen."""
        new_paths = self.settings_repo.load_paths()
        dict_changed = new_paths.dict_path != self.paths_cfg.dict_path
        self.paths_cfg = new_paths
        self.audio_cfg = self.settings_repo.load_audio()
        if shared_dictionary is not None:
            self.dictionary = shared_dictionary
            self.runner_panel.set_dictionary(self.dictionary)
        elif dict_changed:
            self.dictionary = self._load_dictionary(self.paths_cfg.dict_path)
            self.runner_panel.set_dictionary(self.dictionary)
        self.active_cp = self.cp_repo.get_active()
        self.cp_panel.set_checkpoints(self.cp_repo.list_all(), self.active_cp)
        self.runner_panel.refresh()
        self.runners_by_marker = self.runner_repo.get_map_by_marker_id()
        self.timing_service.reload_cache()
        self._refresh_logs()
        self._refresh_status_badges()
        self._push_config_to_worker()
        ui_state = self.settings_repo.get_ui_state()
        self.sync_theme_button(str(ui_state.get("theme", self._theme)))

    def prepare_leave_to_home(self) -> bool:
        """Safely pause/stop recording & pipeline before leaving Vision Timing view."""
        if self._is_recording:
            ans = QMessageBox.question(
                self,
                "Recording Aktif",
                "Perekaman MP4 masih berjalan. Hentikan rekaman & kembali ke Home Screen?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False
            self.tb_rec_btn.setChecked(False)
        self._flush_pending_saves()
        self.stop_pipeline()
        if self.broadcast_win.isVisible():
            self.broadcast_win.close()
        self.settings_repo.set_ui_state(
            "window_state_b64", bytes(self.saveState().toBase64()).decode("ascii")
        )
        return True

    def _on_theme_toggled(self, checked: bool) -> None:
        self._apply_theme("light" if checked else "dark", persist=True)

    def _restore_window_layout(self) -> None:
        ui_state = self.settings_repo.get_ui_state()
        self._apply_theme(ui_state.get("theme", "dark"), persist=False)
        geom_b64 = ui_state.get("window_geometry_b64", "")
        state_b64 = ui_state.get("window_state_b64", "")
        if geom_b64 and self.parent() is None:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geom_b64.encode("ascii")))
            except Exception:
                pass
        if state_b64:
            try:
                self.restoreState(QByteArray.fromBase64(state_b64.encode("ascii")))
            except Exception:
                pass

    def _flush_pending_saves(self) -> None:
        for timer, fn in (
            (self._cv_save_timer, self._persist_cv_profile),
            (self._gate_save_timer, lambda: self.settings_repo.save_gate(self.gate_cfg)),
            (self._overlay_save_timer, lambda: self.settings_repo.save_overlay(self.overlay_cfg)),
            (self._cam_save_timer, lambda: self.settings_repo.save_camera(self.camera_cfg)),
        ):
            if timer.isActive():
                timer.stop()
                fn()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        focused = QApplication.focusWidget()
        from PySide6.QtWidgets import QDoubleSpinBox, QLineEdit, QSpinBox, QTextEdit

        if isinstance(focused, (QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox)):
            super().keyPressEvent(event)
            return

        if event.key() == Qt.Key.Key_G:
            self.tb_arm_btn.toggle()
        elif event.key() == Qt.Key.Key_R:
            self.tb_rec_btn.toggle()
        elif event.key() == Qt.Key.Key_F11:
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()
        elif event.key() == Qt.Key.Key_Space:
            if self._active_source_mode == "video":
                self._toggle_pause()
            else:
                self._trigger_snapshot()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._flush_pending_saves()
        self._ensure_stopped_worker(wait_ms=4000)
        for rw in list(self._retiring_workers):
            if rw.isRunning():
                rw.wait(6000)
            if not rw.isRunning():
                rw.deleteLater()
        self._retiring_workers.clear()
        self._active_source_mode = "stopped"
        if self.broadcast_win.isVisible():
            self.broadcast_win.close()
        if self.parent() is None:
            self.settings_repo.set_ui_state(
                "window_geometry_b64", bytes(self.saveGeometry().toBase64()).decode("ascii")
            )
        self.settings_repo.set_ui_state(
            "window_state_b64", bytes(self.saveState().toBase64()).decode("ascii")
        )
        super().closeEvent(event)
