"""Timing Gate, Capture/Audio, AR Overlay, and Detection ROI control panel."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import AudioConfig, CaptureConfig, GateConfig, OverlayConfig


class GateOverlayPanel(QWidget):
    """Controls Timing Gate trigger behavior, auto-capture, audio cues, AR HUD, and ROI."""

    gate_changed = Signal(object)  # GateConfig
    overlay_changed = Signal(object)  # OverlayConfig
    capture_changed = Signal(object)  # CaptureConfig
    audio_changed = Signal(object)  # AudioConfig
    test_beep_requested = Signal()

    def __init__(
        self,
        gate: GateConfig,
        overlay: OverlayConfig,
        capture: CaptureConfig,
        audio: AudioConfig,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._block = False
        self._roi_rect = overlay.roi_rect

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)
        layout = QVBoxLayout(container)

        # --- Gate Box ---
        gate_box = QGroupBox("Timing Gate & Crossing")
        g_v = QVBoxLayout(gate_box)

        self.arm_btn = QPushButton("ARM TIMING GATE")
        self.arm_btn.setCheckable(True)
        self.arm_btn.clicked.connect(self._on_arm_toggled)
        g_v.addWidget(self.arm_btn)

        g_form = QFormLayout()
        self.gate_visible_cb = QCheckBox("Show Gate Line")
        g_form.addRow(self.gate_visible_cb)

        self.orient_combo = QComboBox()
        self.orient_combo.addItem("Horizontal", "horizontal")
        self.orient_combo.addItem("Vertical", "vertical")
        g_form.addRow("Orientation:", self.orient_combo)

        pos_row = QHBoxLayout()
        self.pos_slider = QSlider(Qt.Orientation.Horizontal)
        self.pos_slider.setRange(5, 95)
        self.pos_lbl = QLabel("75%")
        pos_row.addWidget(self.pos_slider, 1)
        pos_row.addWidget(self.pos_lbl)
        g_form.addRow("Position:", pos_row)

        self.anchor_combo = QComboBox()
        self.anchor_combo.addItem("Bottom / Trailing Edge", "bottom")
        self.anchor_combo.addItem("Center", "center")
        self.anchor_combo.addItem("Top / Leading Edge", "top")
        g_form.addRow("Trigger Point:", self.anchor_combo)

        self.dir_combo = QComboBox()
        self.dir_combo.addItem("Any (Cross or Past)", "any")
        self.dir_combo.addItem("Forward (Top→Bot / L→R)", "forward")
        self.dir_combo.addItem("Reverse (Bot→Top / R→L)", "reverse")
        g_form.addRow("Direction:", self.dir_combo)

        self.confirm_spin = QSpinBox()
        self.confirm_spin.setRange(1, 10)
        g_form.addRow("Confirm Frames:", self.confirm_spin)

        self.multi_lap_cb = QCheckBox("Enable Multi-Lap Mode")
        g_form.addRow(self.multi_lap_cb)

        self.cooldown_spin = QDoubleSpinBox()
        self.cooldown_spin.setRange(1.0, 3600.0)
        self.cooldown_spin.setDecimals(1)
        self.cooldown_spin.setSuffix(" s")
        g_form.addRow("Lap Cooldown:", self.cooldown_spin)

        g_v.addLayout(g_form)
        layout.addWidget(gate_box)

        # --- Capture & Audio ---
        cap_box = QGroupBox("Auto-Capture & Audio")
        c_form = QFormLayout(cap_box)
        self.auto_cap_cb = QCheckBox("Auto-Capture Snapshot on Crossing")
        self.save_raw_cb = QCheckBox("Save Raw + AR Pair")
        self.rec_overlay_cb = QCheckBox("Record Video With AR Overlay")
        self.jpeg_spin = QSpinBox()
        self.jpeg_spin.setRange(50, 100)
        self.jpeg_spin.setSuffix("%")

        audio_row = QHBoxLayout()
        self.beep_cb = QCheckBox("Audio Beep on Crossing")
        test_beep = QPushButton("Test")
        test_beep.clicked.connect(self.test_beep_requested.emit)
        audio_row.addWidget(self.beep_cb, 1)
        audio_row.addWidget(test_beep)

        c_form.addRow(self.auto_cap_cb)
        c_form.addRow(self.save_raw_cb)
        c_form.addRow(self.rec_overlay_cb)
        c_form.addRow("JPEG Quality:", self.jpeg_spin)
        c_form.addRow(audio_row)
        layout.addWidget(cap_box)

        # --- AR Overlay & ROI ---
        ov_box = QGroupBox("AR Overlay & Detection ROI")
        o_form = QFormLayout(ov_box)

        roi_row = QHBoxLayout()
        self.roi_cb = QCheckBox("Enable Detection ROI")
        reset_roi = QPushButton("Reset ROI")
        reset_roi.clicked.connect(self._reset_roi)
        roi_row.addWidget(self.roi_cb, 1)
        roi_row.addWidget(reset_roi)
        o_form.addRow(roi_row)

        self.show_poly_cb = QCheckBox("Marker Bounding Poly")
        self.show_card_cb = QCheckBox("Runner AR Info Card")
        self.show_conn_cb = QCheckBox("Card Connector & Reticle")
        self.show_face_cb = QCheckBox("Face Bounding Box (Debug)")
        self.show_tele_cb = QCheckBox("On-Screen CP / FPS Watermark")
        self.avoid_overlap_cb = QCheckBox("Avoid Card Overlap")
        for cb in (
            self.show_poly_cb,
            self.show_card_cb,
            self.show_conn_cb,
            self.show_face_cb,
            self.show_tele_cb,
            self.avoid_overlap_cb,
        ):
            o_form.addRow(cb)

        self.smooth_spin = QDoubleSpinBox()
        self.smooth_spin.setRange(0.05, 1.00)
        self.smooth_spin.setSingleStep(0.05)
        o_form.addRow("EMA Smoothing:", self.smooth_spin)

        self.opacity_spin = QDoubleSpinBox()
        self.opacity_spin.setRange(0.15, 0.95)
        self.opacity_spin.setSingleStep(0.05)
        o_form.addRow("HUD Opacity:", self.opacity_spin)

        self.scale_spin = QDoubleSpinBox()
        self.scale_spin.setRange(0.60, 1.60)
        self.scale_spin.setSingleStep(0.05)
        o_form.addRow("HUD Scale:", self.scale_spin)

        layout.addWidget(ov_box)
        layout.addStretch(1)

        # Wire signals
        self.pos_slider.valueChanged.connect(self._on_pos_slider_changed)
        for sig in (
            self.gate_visible_cb.toggled,
            self.orient_combo.currentIndexChanged,
            self.anchor_combo.currentIndexChanged,
            self.dir_combo.currentIndexChanged,
            self.confirm_spin.valueChanged,
            self.multi_lap_cb.toggled,
            self.cooldown_spin.valueChanged,
        ):
            sig.connect(self._emit_gate)

        self.multi_lap_cb.toggled.connect(self.cooldown_spin.setEnabled)

        for sig in (
            self.auto_cap_cb.toggled,
            self.save_raw_cb.toggled,
            self.rec_overlay_cb.toggled,
            self.jpeg_spin.valueChanged,
        ):
            sig.connect(self._emit_capture)

        self.beep_cb.toggled.connect(self._emit_audio)

        for sig in (
            self.roi_cb.toggled,
            self.show_poly_cb.toggled,
            self.show_card_cb.toggled,
            self.show_conn_cb.toggled,
            self.show_face_cb.toggled,
            self.show_tele_cb.toggled,
            self.avoid_overlap_cb.toggled,
            self.smooth_spin.valueChanged,
            self.opacity_spin.valueChanged,
            self.scale_spin.valueChanged,
        ):
            sig.connect(self._emit_overlay)

        self.set_all(gate, overlay, capture, audio)

    def set_all(
        self,
        gate: GateConfig,
        overlay: OverlayConfig,
        capture: CaptureConfig,
        audio: AudioConfig,
    ) -> None:
        self._block = True
        try:
            self.arm_btn.setChecked(gate.armed)
            self._update_arm_button_style(gate.armed)
            self.gate_visible_cb.setChecked(gate.visible)
            self.orient_combo.setCurrentIndex(max(0, self.orient_combo.findData(gate.orientation)))
            pct = int(round(gate.position_ratio * 100))
            self.pos_slider.setValue(pct)
            self.pos_lbl.setText(f"{pct}%")
            self.anchor_combo.setCurrentIndex(max(0, self.anchor_combo.findData(gate.trigger_anchor)))
            self.dir_combo.setCurrentIndex(max(0, self.dir_combo.findData(gate.direction)))
            self.confirm_spin.setValue(gate.confirm_frames)
            self.multi_lap_cb.setChecked(gate.multi_lap)
            self.cooldown_spin.setValue(gate.cooldown_sec)
            self.cooldown_spin.setEnabled(gate.multi_lap)

            self.auto_cap_cb.setChecked(capture.auto_capture_on_cross)
            self.save_raw_cb.setChecked(capture.save_raw_and_ar)
            self.rec_overlay_cb.setChecked(capture.record_with_overlay)
            self.jpeg_spin.setValue(capture.jpeg_quality)
            self.beep_cb.setChecked(audio.beep_enabled)

            self._roi_rect = overlay.roi_rect
            self.roi_cb.setChecked(overlay.roi_enabled)
            self.show_poly_cb.setChecked(overlay.show_marker_poly)
            self.show_card_cb.setChecked(overlay.show_ar_card)
            self.show_conn_cb.setChecked(overlay.show_connector)
            self.show_face_cb.setChecked(overlay.show_face_box)
            self.show_tele_cb.setChecked(overlay.show_hud_telemetry)
            self.avoid_overlap_cb.setChecked(overlay.avoid_overlap)
            self.smooth_spin.setValue(overlay.smoothing_alpha)
            self.opacity_spin.setValue(overlay.hud_opacity)
            self.scale_spin.setValue(overlay.hud_scale)
        finally:
            self._block = False

    def set_gate_position_from_canvas(self, ratio: float) -> None:
        self._block = True
        try:
            pct = max(5, min(95, int(round(ratio * 100))))
            self.pos_slider.setValue(pct)
            self.pos_lbl.setText(f"{pct}%")
        finally:
            self._block = False
        self._emit_gate()

    def set_roi_from_canvas(self, roi_rect: tuple[float, float, float, float]) -> None:
        self._roi_rect = roi_rect
        self._emit_overlay()

    def set_armed(self, armed: bool) -> None:
        self._block = True
        try:
            self.arm_btn.setChecked(armed)
            self._update_arm_button_style(armed)
        finally:
            self._block = False
        self._emit_gate()

    def _update_arm_button_style(self, armed: bool) -> None:
        self.arm_btn.setProperty("armed", "true" if armed else "false")
        self.arm_btn.setText("TIMING GATE: ARMED (LIVE)" if armed else "TIMING GATE: STANDBY (CLICK TO ARM)")
        self.arm_btn.style().unpolish(self.arm_btn)
        self.arm_btn.style().polish(self.arm_btn)

    def _on_arm_toggled(self, checked: bool) -> None:
        self._update_arm_button_style(checked)
        self._emit_gate()

    def _on_pos_slider_changed(self, val: int) -> None:
        self.pos_lbl.setText(f"{val}%")
        self._emit_gate()

    def _reset_roi(self) -> None:
        self._roi_rect = (0.05, 0.05, 0.95, 0.95)
        self._emit_overlay()

    def get_gate_config(self) -> GateConfig:
        return GateConfig(
            armed=self.arm_btn.isChecked(),
            visible=self.gate_visible_cb.isChecked(),
            orientation=str(self.orient_combo.currentData() or "horizontal"),
            position_ratio=self.pos_slider.value() / 100.0,
            trigger_anchor=str(self.anchor_combo.currentData() or "bottom"),
            direction=str(self.dir_combo.currentData() or "any"),
            confirm_frames=int(self.confirm_spin.value()),
            multi_lap=self.multi_lap_cb.isChecked(),
            cooldown_sec=float(self.cooldown_spin.value()),
        )

    def get_overlay_config(self, view_mode: str = "ar") -> OverlayConfig:
        return OverlayConfig(
            view_mode=view_mode,
            show_gate=self.gate_visible_cb.isChecked(),
            show_marker_poly=self.show_poly_cb.isChecked(),
            show_ar_card=self.show_card_cb.isChecked(),
            show_connector=self.show_conn_cb.isChecked(),
            show_face_box=self.show_face_cb.isChecked(),
            show_hud_telemetry=self.show_tele_cb.isChecked(),
            smoothing_alpha=float(self.smooth_spin.value()),
            hud_opacity=float(self.opacity_spin.value()),
            hud_scale=float(self.scale_spin.value()),
            avoid_overlap=self.avoid_overlap_cb.isChecked(),
            roi_enabled=self.roi_cb.isChecked(),
            roi_rect=self._roi_rect,
        )

    def get_capture_config(self) -> CaptureConfig:
        return CaptureConfig(
            auto_capture_on_cross=self.auto_cap_cb.isChecked(),
            save_raw_and_ar=self.save_raw_cb.isChecked(),
            jpeg_quality=int(self.jpeg_spin.value()),
            record_with_overlay=self.rec_overlay_cb.isChecked(),
        )

    def get_audio_config(self, existing: AudioConfig) -> AudioConfig:
        return AudioConfig(
            beep_enabled=self.beep_cb.isChecked(),
            registered_freq_hz=existing.registered_freq_hz,
            unknown_freq_hz=existing.unknown_freq_hz,
            beep_duration_ms=existing.beep_duration_ms,
        )

    def _emit_gate(self) -> None:
        if not self._block:
            self.gate_changed.emit(self.get_gate_config())

    def _emit_overlay(self) -> None:
        if not self._block:
            self.overlay_changed.emit(self.get_overlay_config())

    def _emit_capture(self) -> None:
        if not self._block:
            self.capture_changed.emit(self.get_capture_config())

    def _emit_audio(self) -> None:
        if not self._block:
            self.audio_changed.emit(self.beep_cb.isChecked())
