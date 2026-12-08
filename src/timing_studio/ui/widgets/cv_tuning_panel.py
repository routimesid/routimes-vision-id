"""Real-time Computer Vision tuning panel backed by SQLite cv_profiles."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import CVProfile


class CVTuningPanel(QWidget):
    """Live sliders, preset manager, and debug view selector."""

    profile_values_changed = Signal(object)  # CVProfile
    profile_selected = Signal(int)  # profile_id
    save_profile_requested = Signal(object)  # CVProfile
    save_as_profile_requested = Signal(str, object)  # name, CVProfile
    reset_profile_requested = Signal(int)  # profile_id
    delete_profile_requested = Signal(int)  # profile_id
    view_mode_changed = Signal(str)  # view_mode

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._block = False
        self._active_profile = CVProfile()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)
        layout = QVBoxLayout(container)

        # --- Profile Manager ---
        prof_box = QGroupBox("SQLite CV Profile")
        prof_v = QVBoxLayout(prof_box)
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)
        prof_v.addWidget(self.profile_combo)

        btn_row = QHBoxLayout()
        self.save_btn = QPushButton("Save")
        self.save_btn.setProperty("variant", "primary")
        self.save_btn.clicked.connect(lambda: self.save_profile_requested.emit(self.get_profile()))
        self.save_as_btn = QPushButton("Save As...")
        self.save_as_btn.clicked.connect(self._prompt_save_as)
        self.reset_btn = QPushButton("Reset")
        self.reset_btn.clicked.connect(
            lambda: self._active_profile.id and self.reset_profile_requested.emit(self._active_profile.id)
        )
        self.del_btn = QPushButton("Delete")
        self.del_btn.setProperty("variant", "danger")
        self.del_btn.clicked.connect(self._confirm_delete)
        for b in (self.save_btn, self.save_as_btn, self.reset_btn, self.del_btn):
            btn_row.addWidget(b)
        prof_v.addLayout(btn_row)
        layout.addWidget(prof_box)

        # --- View Mode ---
        view_box = QGroupBox("Viewport Diagnostic Mode")
        view_form = QFormLayout(view_box)
        self.view_mode_combo = QComboBox()
        for label, key in (
            ("AR Broadcast", "ar"),
            ("Raw Camera Feed", "raw"),
            ("Adaptive Binary", "adaptive"),
            ("Otsu Binary", "otsu"),
            ("Candidate Quads", "quads"),
            ("Split View (AR | Binary)", "split"),
        ):
            self.view_mode_combo.addItem(label, key)
        self.view_mode_combo.currentIndexChanged.connect(
            lambda: (not self._block)
            and self.view_mode_changed.emit(str(self.view_mode_combo.currentData()))
        )
        view_form.addRow("View Mode:", self.view_mode_combo)
        layout.addWidget(view_box)

        # --- Binarization ---
        bin_box = QGroupBox("Binarization Passes")
        bin_form = QFormLayout(bin_box)
        self.use_adapt_cb = QCheckBox("Pass 1: Adaptive Threshold")
        self.use_otsu_cb = QCheckBox("Pass 2: Otsu Threshold")
        bin_form.addRow(self.use_adapt_cb)
        bin_form.addRow(self.use_otsu_cb)

        self.block_slider, self.block_spin = self._make_int_slider(11, 151, step=2, odd=True)
        bin_form.addRow("Block Size:", self._pair(self.block_slider, self.block_spin))

        self.c_slider, self.c_spin = self._make_float_slider(-20.0, 40.0, scale=10.0)
        bin_form.addRow("Adaptive C:", self._pair(self.c_slider, self.c_spin))
        layout.addWidget(bin_box)

        # --- Contour & Decoding ---
        dec_box = QGroupBox("Quad Detection & 6x6 Decoding")
        dec_form = QFormLayout(dec_box)

        self.perim_slider, self.perim_spin = self._make_int_slider(20, 300)
        dec_form.addRow("Min Perimeter (px):", self._pair(self.perim_slider, self.perim_spin))

        self.eps_slider, self.eps_spin = self._make_float_slider(0.01, 0.08, scale=1000.0, decimals=3)
        dec_form.addRow("Poly Epsilon:", self._pair(self.eps_slider, self.eps_spin))

        self.nested_cb = QCheckBox("Nested Quads Only (Reduce False Positives)")
        self.subpix_cb = QCheckBox("Sub-pixel Corner Refinement")
        dec_form.addRow(self.nested_cb)
        dec_form.addRow(self.subpix_cb)

        self.border_slider, self.border_spin = self._make_float_slider(0.40, 0.95, scale=100.0)
        dec_form.addRow("Border Black Ratio:", self._pair(self.border_slider, self.border_spin))

        self.margin_slider, self.margin_spin = self._make_float_slider(0.10, 0.40, scale=100.0)
        dec_form.addRow("Cell Sample Margin:", self._pair(self.margin_slider, self.margin_spin))

        self.hamming_spin = QSpinBox()
        self.hamming_spin.setRange(0, 3)
        dec_form.addRow("Max Hamming Dist:", self.hamming_spin)
        layout.addWidget(dec_box)

        # --- Face AI ---
        face_box = QGroupBox("Face AI (MediaPipe HUD Anchor)")
        face_form = QFormLayout(face_box)
        self.face_enabled_cb = QCheckBox("Enable Face Detection")
        self.face_only_markers_cb = QCheckBox("Only Run When Markers Detected")
        face_form.addRow(self.face_enabled_cb)
        face_form.addRow(self.face_only_markers_cb)

        self.face_conf_slider, self.face_conf_spin = self._make_float_slider(0.20, 0.90, scale=100.0)
        face_form.addRow("Min Confidence:", self._pair(self.face_conf_slider, self.face_conf_spin))

        self.face_scale_combo = QComboBox()
        for val in (0.25, 0.50, 1.00):
            self.face_scale_combo.addItem(f"{val:.2f}x", val)
        face_form.addRow("Downscale:", self.face_scale_combo)

        self.face_interval_spin = QSpinBox()
        self.face_interval_spin.setRange(1, 10)
        face_form.addRow("Frame Interval:", self.face_interval_spin)
        layout.addWidget(face_box)
        layout.addStretch(1)

        # Connect value change signals
        for w in (
            self.use_adapt_cb.toggled,
            self.use_otsu_cb.toggled,
            self.block_spin.valueChanged,
            self.c_spin.valueChanged,
            self.perim_spin.valueChanged,
            self.eps_spin.valueChanged,
            self.nested_cb.toggled,
            self.subpix_cb.toggled,
            self.border_spin.valueChanged,
            self.margin_spin.valueChanged,
            self.hamming_spin.valueChanged,
            self.face_enabled_cb.toggled,
            self.face_only_markers_cb.toggled,
            self.face_conf_spin.valueChanged,
            self.face_scale_combo.currentIndexChanged,
            self.face_interval_spin.valueChanged,
        ):
            w.connect(self._emit_values_changed)

    @staticmethod
    def _pair(slider: QSlider, spin: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(slider, 1)
        row.addWidget(spin)
        return row

    def _make_int_slider(
        self, low: int, high: int, step: int = 1, odd: bool = False
    ) -> tuple[QSlider, QSpinBox]:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        slider.setSingleStep(step)
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setSingleStep(step)

        def on_slider(val: int) -> None:
            if odd and val % 2 == 0:
                val = min(high, val + 1)
            spin.blockSignals(True)
            spin.setValue(val)
            spin.blockSignals(False)
            self._emit_values_changed()

        def on_spin(val: int) -> None:
            if odd and val % 2 == 0:
                val = min(high, val + 1)
                spin.blockSignals(True)
                spin.setValue(val)
                spin.blockSignals(False)
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)

        slider.valueChanged.connect(on_slider)
        spin.valueChanged.connect(on_spin)
        return slider, spin

    def _make_float_slider(
        self, low: float, high: float, scale: float = 100.0, decimals: int = 2
    ) -> tuple[QSlider, QDoubleSpinBox]:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(int(round(low * scale)), int(round(high * scale)))
        spin = QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setDecimals(decimals)
        spin.setSingleStep(1.0 / scale)

        def on_slider(val: int) -> None:
            spin.blockSignals(True)
            spin.setValue(val / scale)
            spin.blockSignals(False)
            self._emit_values_changed()

        def on_spin(val: float) -> None:
            slider.blockSignals(True)
            slider.setValue(int(round(val * scale)))
            slider.blockSignals(False)

        slider.valueChanged.connect(on_slider)
        spin.valueChanged.connect(on_spin)
        return slider, spin

    def set_profiles(self, profiles: list[CVProfile], active: CVProfile) -> None:
        self._block = True
        try:
            self.profile_combo.clear()
            for p in profiles:
                tag = " [Built-in]" if p.is_builtin else " [Custom]"
                self.profile_combo.addItem(f"{p.name}{tag}", p.id)
            idx = self.profile_combo.findData(active.id)
            if idx >= 0:
                self.profile_combo.setCurrentIndex(idx)
            self.set_profile(active)
        finally:
            self._block = False

    def set_profile(self, p: CVProfile) -> None:
        self._active_profile = p
        self._block = True
        try:
            self.use_adapt_cb.setChecked(p.use_adaptive)
            self.use_otsu_cb.setChecked(p.use_otsu)
            self.block_spin.setValue(p.at_block_size)
            self.block_slider.setValue(p.at_block_size)
            self.c_spin.setValue(p.at_c)
            self.c_slider.setValue(int(round(p.at_c * 10.0)))
            self.perim_spin.setValue(p.min_perim)
            self.perim_slider.setValue(p.min_perim)
            self.eps_spin.setValue(p.poly_eps)
            self.eps_slider.setValue(int(round(p.poly_eps * 1000.0)))
            self.nested_cb.setChecked(p.nested_only)
            self.subpix_cb.setChecked(p.subpix_refine)
            self.border_spin.setValue(p.border_black_ratio)
            self.border_slider.setValue(int(round(p.border_black_ratio * 100.0)))
            self.margin_spin.setValue(p.cell_sample_margin)
            self.margin_slider.setValue(int(round(p.cell_sample_margin * 100.0)))
            self.hamming_spin.setValue(p.max_hamming)
            self.face_enabled_cb.setChecked(p.face_enabled)
            self.face_only_markers_cb.setChecked(p.face_only_with_markers)
            self.face_conf_spin.setValue(p.face_confidence)
            self.face_conf_slider.setValue(int(round(p.face_confidence * 100.0)))
            s_idx = self.face_scale_combo.findData(p.face_scale)
            if s_idx >= 0:
                self.face_scale_combo.setCurrentIndex(s_idx)
            self.face_interval_spin.setValue(p.face_interval)

            self.reset_btn.setEnabled(p.is_builtin)
            self.del_btn.setEnabled(not p.is_builtin)
        finally:
            self._block = False

    def set_view_mode(self, mode: str) -> None:
        self._block = True
        try:
            idx = self.view_mode_combo.findData(mode)
            if idx >= 0:
                self.view_mode_combo.setCurrentIndex(idx)
        finally:
            self._block = False

    def get_profile(self) -> CVProfile:
        return CVProfile(
            id=self._active_profile.id,
            name=self._active_profile.name,
            is_builtin=self._active_profile.is_builtin,
            use_adaptive=self.use_adapt_cb.isChecked(),
            use_otsu=self.use_otsu_cb.isChecked(),
            at_block_size=int(self.block_spin.value()),
            at_c=float(self.c_spin.value()),
            min_perim=int(self.perim_spin.value()),
            poly_eps=float(self.eps_spin.value()),
            nested_only=self.nested_cb.isChecked(),
            subpix_refine=self.subpix_cb.isChecked(),
            border_black_ratio=float(self.border_spin.value()),
            cell_sample_margin=float(self.margin_spin.value()),
            max_hamming=int(self.hamming_spin.value()),
            face_enabled=self.face_enabled_cb.isChecked(),
            face_confidence=float(self.face_conf_spin.value()),
            face_scale=float(self.face_scale_combo.currentData() or 0.5),
            face_interval=int(self.face_interval_spin.value()),
            face_only_with_markers=self.face_only_markers_cb.isChecked(),
        )

    def _emit_values_changed(self) -> None:
        if not self._block:
            self.profile_values_changed.emit(self.get_profile())

    def _on_profile_combo_changed(self) -> None:
        if self._block:
            return
        pid = self.profile_combo.currentData()
        if pid is not None:
            self.profile_selected.emit(int(pid))

    def _prompt_save_as(self) -> None:
        name, ok = QInputDialog.getText(
            self, "Save CV Profile As", "New profile name:", text=f"{self._active_profile.name} Copy"
        )
        if ok and name.strip():
            self.save_as_profile_requested.emit(name.strip(), self.get_profile())

    def _confirm_delete(self) -> None:
        if self._active_profile.is_builtin or self._active_profile.id is None:
            return
        ans = QMessageBox.question(
            self,
            "Delete CV Profile",
            f"Delete custom profile '{self._active_profile.name}'?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.delete_profile_requested.emit(self._active_profile.id)
