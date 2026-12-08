"""Source control panel for Camera, Video Playback, and Image/Batch Folder modes."""

from __future__ import annotations

from pathlib import Path
import cv2
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import CameraConfig
from timing_studio.ui.pipeline_worker import scan_camera_devices


class SourcePanel(QWidget):
    """Controls camera hardware, video playback, and single/batch image inspection."""

    camera_config_changed = Signal(object)  # CameraConfig
    start_camera_requested = Signal()
    open_video_requested = Signal(str)
    open_image_requested = Signal(str)
    play_pause_requested = Signal()
    step_frame_requested = Signal(int)
    seek_frame_requested = Signal(int)
    playback_speed_changed = Signal(float)
    loop_changed = Signal(bool)
    batch_scan_requested = Signal(list)  # list[str] paths
    batch_export_requested = Signal(list, str)  # list[str] paths, dest_dir

    def __init__(self, initial_camera: CameraConfig, parent=None) -> None:
        super().__init__(parent)
        self._block_signals = False
        self._batch_paths: list[str] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)
        layout = QVBoxLayout(container)

        self.mode_tabs = QTabWidget()
        layout.addWidget(self.mode_tabs)

        self._build_camera_tab()
        self._build_video_tab()
        self._build_images_tab()

        # Shared Frame Transform Box
        tr_box = QGroupBox("Frame Transforms (All Sources)")
        tr_form = QFormLayout(tr_box)
        self.flip_h_cb = QCheckBox("Mirror Horizontal")
        self.flip_v_cb = QCheckBox("Flip Vertical")
        self.rotate_combo = QComboBox()
        for deg in (0, 90, 180, 270):
            self.rotate_combo.addItem(f"{deg}°", deg)
        tr_form.addRow(self.flip_h_cb)
        tr_form.addRow(self.flip_v_cb)
        tr_form.addRow("Rotation:", self.rotate_combo)
        layout.addWidget(tr_box)
        layout.addStretch(1)

        for sig in (
            self.flip_h_cb.toggled,
            self.flip_v_cb.toggled,
            self.rotate_combo.currentIndexChanged,
        ):
            sig.connect(self._emit_camera_config)

        self.set_camera_config(initial_camera)

    def _build_camera_tab(self) -> None:
        tab = QWidget()
        v = QVBoxLayout(tab)
        form = QFormLayout()

        dev_row = QHBoxLayout()
        self.device_combo = QComboBox()
        for idx in range(6):
            self.device_combo.addItem(f"Camera {idx}", idx)
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.clicked.connect(self._scan_cameras)
        dev_row.addWidget(self.device_combo, 1)
        dev_row.addWidget(self.scan_btn)
        form.addRow("Device:", dev_row)

        self.backend_combo = QComboBox()
        self.backend_combo.addItem("Auto (DirectShow First)", "auto")
        self.backend_combo.addItem("DirectShow (Windows)", "dshow")
        self.backend_combo.addItem("Media Foundation", "msmf")
        form.addRow("Backend:", self.backend_combo)

        self.res_combo = QComboBox()
        for w, h in ((640, 480), (1280, 720), (1920, 1080)):
            self.res_combo.addItem(f"{w} x {h}", (w, h))
        form.addRow("Resolution:", self.res_combo)

        self.fps_spin = QSpinBox()
        self.fps_spin.setRange(5, 120)
        form.addRow("Target FPS:", self.fps_spin)

        self.auto_exp_cb = QCheckBox("Auto Exposure")
        form.addRow(self.auto_exp_cb)

        self.exp_spin = QDoubleSpinBox()
        self.exp_spin.setRange(-13.0, 0.0)
        self.exp_spin.setSingleStep(0.5)
        form.addRow("Manual Exposure:", self.exp_spin)

        self.bright_spin = QDoubleSpinBox()
        self.bright_spin.setRange(-100.0, 100.0)
        self.bright_spin.setSingleStep(2.0)
        form.addRow("Brightness:", self.bright_spin)

        v.addLayout(form)
        self.start_cam_btn = QPushButton("Start / Restart Camera")
        self.start_cam_btn.setProperty("variant", "primary")
        self.start_cam_btn.clicked.connect(self.start_camera_requested.emit)
        v.addWidget(self.start_cam_btn)

        for sig in (
            self.device_combo.currentIndexChanged,
            self.backend_combo.currentIndexChanged,
            self.res_combo.currentIndexChanged,
            self.fps_spin.valueChanged,
            self.auto_exp_cb.toggled,
            self.exp_spin.valueChanged,
            self.bright_spin.valueChanged,
        ):
            sig.connect(self._emit_camera_config)

        self.auto_exp_cb.toggled.connect(lambda on: self.exp_spin.setEnabled(not on))
        self.mode_tabs.addTab(tab, "Camera")

    def _build_video_tab(self) -> None:
        tab = QWidget()
        v = QVBoxLayout(tab)

        file_row = QHBoxLayout()
        self.video_path_edit = QLineEdit()
        self.video_path_edit.setPlaceholderText("Select video file (.mp4, .avi, .mkv)...")
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_video)
        file_row.addWidget(self.video_path_edit, 1)
        file_row.addWidget(browse_btn)
        v.addLayout(file_row)

        open_btn = QPushButton("Load Video")
        open_btn.setProperty("variant", "primary")
        open_btn.clicked.connect(self._open_video)
        v.addWidget(open_btn)

        ctrl_row = QHBoxLayout()
        self.step_back_btn = QPushButton("◀ -1")
        self.step_back_btn.clicked.connect(lambda: self.step_frame_requested.emit(-1))
        self.play_pause_btn = QPushButton("Play / Pause")
        self.play_pause_btn.clicked.connect(self.play_pause_requested.emit)
        self.step_fwd_btn = QPushButton("+1 ▶")
        self.step_fwd_btn.clicked.connect(lambda: self.step_frame_requested.emit(1))
        ctrl_row.addWidget(self.step_back_btn)
        ctrl_row.addWidget(self.play_pause_btn, 1)
        ctrl_row.addWidget(self.step_fwd_btn)
        v.addLayout(ctrl_row)

        self.timeline_slider = QSlider(Qt.Orientation.Horizontal)
        self.timeline_slider.setRange(0, 0)
        self.timeline_slider.sliderReleased.connect(
            lambda: self.seek_frame_requested.emit(self.timeline_slider.value())
        )
        v.addWidget(self.timeline_slider)

        self.video_pos_lbl = QLabel("Frame: 0 / 0")
        self.video_pos_lbl.setProperty("muted", "true")
        v.addWidget(self.video_pos_lbl)

        opt_row = QFormLayout()
        self.speed_combo = QComboBox()
        for spd in (0.25, 0.5, 1.0, 1.5, 2.0):
            self.speed_combo.addItem(f"{spd:.2f}x", spd)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.currentIndexChanged.connect(
            lambda: self.playback_speed_changed.emit(float(self.speed_combo.currentData()))
        )
        self.loop_cb = QCheckBox("Loop Playback")
        self.loop_cb.setChecked(True)
        self.loop_cb.toggled.connect(self.loop_changed.emit)
        opt_row.addRow("Speed:", self.speed_combo)
        opt_row.addRow(self.loop_cb)
        v.addLayout(opt_row)
        v.addStretch(1)

        self.mode_tabs.addTab(tab, "Video File")

    def _build_images_tab(self) -> None:
        tab = QWidget()
        v = QVBoxLayout(tab)

        btn_row = QHBoxLayout()
        single_btn = QPushButton("Open Image...")
        single_btn.setProperty("variant", "primary")
        single_btn.clicked.connect(self._browse_single_image)
        folder_btn = QPushButton("Open Folder...")
        folder_btn.clicked.connect(self._browse_image_folder)
        btn_row.addWidget(single_btn)
        btn_row.addWidget(folder_btn)
        v.addLayout(btn_row)

        batch_row = QHBoxLayout()
        self.batch_scan_btn = QPushButton("Scan Batch")
        self.batch_scan_btn.clicked.connect(self._trigger_batch_scan)
        self.batch_export_btn = QPushButton("Export Annotated...")
        self.batch_export_btn.clicked.connect(self._trigger_batch_export)
        batch_row.addWidget(self.batch_scan_btn)
        batch_row.addWidget(self.batch_export_btn)
        v.addLayout(batch_row)

        self.image_list = QListWidget()
        self.image_list.setMinimumHeight(140)
        self.image_list.itemClicked.connect(self._on_image_item_clicked)
        v.addWidget(self.image_list)

        self.mode_tabs.addTab(tab, "Images")

    def set_camera_config(self, cfg: CameraConfig) -> None:
        self._block_signals = True
        try:
            idx = self.device_combo.findData(cfg.device_index)
            if idx >= 0:
                self.device_combo.setCurrentIndex(idx)
            b_idx = self.backend_combo.findData(cfg.backend)
            if b_idx >= 0:
                self.backend_combo.setCurrentIndex(b_idx)
            r_idx = self.res_combo.findData((cfg.width, cfg.height))
            if r_idx >= 0:
                self.res_combo.setCurrentIndex(r_idx)
            self.fps_spin.setValue(cfg.target_fps)
            self.auto_exp_cb.setChecked(cfg.exposure_auto)
            self.exp_spin.setValue(cfg.exposure_val)
            self.exp_spin.setEnabled(not cfg.exposure_auto)
            self.bright_spin.setValue(cfg.brightness)
            self.flip_h_cb.setChecked(cfg.flip_h)
            self.flip_v_cb.setChecked(cfg.flip_v)
            rot_idx = self.rotate_combo.findData(cfg.rotate_deg)
            if rot_idx >= 0:
                self.rotate_combo.setCurrentIndex(rot_idx)
        finally:
            self._block_signals = False

    def get_camera_config(self) -> CameraConfig:
        res = self.res_combo.currentData() or (1280, 720)
        return CameraConfig(
            device_index=int(self.device_combo.currentData() or 0),
            backend=str(self.backend_combo.currentData() or "auto"),
            width=int(res[0]),
            height=int(res[1]),
            target_fps=int(self.fps_spin.value()),
            flip_h=self.flip_h_cb.isChecked(),
            flip_v=self.flip_v_cb.isChecked(),
            rotate_deg=int(self.rotate_combo.currentData() or 0),
            exposure_auto=self.auto_exp_cb.isChecked(),
            exposure_val=float(self.exp_spin.value()),
            brightness=float(self.bright_spin.value()),
        )

    def _emit_camera_config(self) -> None:
        if not self._block_signals:
            self.camera_config_changed.emit(self.get_camera_config())

    def _scan_cameras(self) -> None:
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("Scanning...")
        try:
            devices = scan_camera_devices(6)
            current = self.device_combo.currentData()
            self.device_combo.blockSignals(True)
            self.device_combo.clear()
            if devices:
                for idx in devices:
                    self.device_combo.addItem(f"Camera {idx} (Detected)", idx)
            else:
                for idx in range(4):
                    self.device_combo.addItem(f"Camera {idx}", idx)
            pos = self.device_combo.findData(current)
            if pos >= 0:
                self.device_combo.setCurrentIndex(pos)
            self.device_combo.blockSignals(False)
            QMessageBox.information(
                self,
                "Camera Scan",
                f"Detected {len(devices)} camera device(s): {devices}" if devices else "No active camera detected.",
            )
        finally:
            self.scan_btn.setEnabled(True)
            self.scan_btn.setText("Scan")

    def _browse_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Video File", self.video_path_edit.text(), "Video (*.mp4 *.avi *.mkv *.mov)"
        )
        if path:
            self.video_path_edit.setText(path)
            self.open_video_requested.emit(path)

    def _open_video(self) -> None:
        path = self.video_path_edit.text().strip()
        if path:
            self.open_video_requested.emit(path)

    def update_video_progress(self, frame_idx: int, total_frames: int, fps: float) -> None:
        if total_frames > 0 and not self.timeline_slider.isSliderDown():
            self.timeline_slider.setRange(0, total_frames - 1)
            self.timeline_slider.setValue(min(frame_idx, total_frames - 1))
        sec = frame_idx / max(1.0, fps)
        tot_sec = total_frames / max(1.0, fps) if total_frames > 0 else 0.0
        self.video_pos_lbl.setText(
            f"Frame: {frame_idx} / {total_frames}  ({sec:.1f}s / {tot_sec:.1f}s)"
        )

    def _browse_single_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Image", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if path:
            self.load_image_paths([path])
            self.open_image_requested.emit(path)

    def _browse_image_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Image Folder", "")
        if not folder:
            return
        exts = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
        files = sorted(
            str(p) for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in exts
        )
        if not files:
            QMessageBox.information(self, "Empty Folder", "No supported image files found.")
            return
        self.load_image_paths(files)
        self.open_image_requested.emit(files[0])

    def load_image_paths(self, paths: list[str]) -> None:
        self._batch_paths = list(paths)
        self.image_list.clear()
        for p in paths:
            item = QListWidgetItem(Path(p).name)
            item.setData(Qt.ItemDataRole.UserRole, p)
            self.image_list.addItem(item)
        if self.image_list.count() > 0:
            self.image_list.setCurrentRow(0)

    def update_batch_item_badge(self, path: str, count: int) -> None:
        for i in range(self.image_list.count()):
            item = self.image_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == path:
                item.setText(f"{Path(path).name}  [{count} markers]")
                break

    def _on_image_item_clicked(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.open_image_requested.emit(str(path))

    def _trigger_batch_scan(self) -> None:
        if self._batch_paths:
            self.batch_scan_requested.emit(self._batch_paths)

    def _trigger_batch_export(self) -> None:
        if not self._batch_paths:
            return
        dest = QFileDialog.getExistingDirectory(self, "Select Export Folder", "")
        if dest:
            self.batch_export_requested.emit(self._batch_paths, dest)
