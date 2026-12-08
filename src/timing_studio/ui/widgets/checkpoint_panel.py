"""Checkpoint configuration panel backed by SQLite checkpoints table."""

from __future__ import annotations

from datetime import datetime
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import Checkpoint


class CheckpointPanel(QWidget):
    """Manage active race checkpoint name, distance (km), and gun start time."""

    active_checkpoint_changed = Signal(int)
    checkpoint_saved = Signal(object)  # Checkpoint
    checkpoint_created = Signal(str)
    checkpoint_deleted = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._block = False
        self._current_cp = Checkpoint()

        root = QVBoxLayout(self)

        sel_box = QGroupBox("Active Race Checkpoint")
        sel_v = QVBoxLayout(sel_box)
        self.cp_combo = QComboBox()
        self.cp_combo.currentIndexChanged.connect(self._on_cp_selected)
        sel_v.addWidget(self.cp_combo)

        btn_row = QHBoxLayout()
        new_btn = QPushButton("New Checkpoint...")
        new_btn.clicked.connect(self._prompt_new)
        del_btn = QPushButton("Delete")
        del_btn.setProperty("variant", "danger")
        del_btn.clicked.connect(self._confirm_delete)
        btn_row.addWidget(new_btn)
        btn_row.addWidget(del_btn)
        sel_v.addLayout(btn_row)
        root.addWidget(sel_box)

        edit_box = QGroupBox("Checkpoint Parameters")
        form = QFormLayout(edit_box)
        self.name_edit = QLineEdit()
        self.dist_spin = QDoubleSpinBox()
        self.dist_spin.setRange(0.0, 1000.0)
        self.dist_spin.setDecimals(2)
        self.dist_spin.setSuffix(" km")

        start_row = QHBoxLayout()
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("HH:MM:SS or YYYY-MM-DD HH:MM:SS")
        now_btn = QPushButton("Set Now")
        now_btn.clicked.connect(
            lambda: self.start_edit.setText(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )
        start_row.addWidget(self.start_edit, 1)
        start_row.addWidget(now_btn)

        self.notes_edit = QLineEdit()

        form.addRow("Name:", self.name_edit)
        form.addRow("Distance:", self.dist_spin)
        form.addRow("Default Gun Start:", start_row)
        form.addRow("Notes:", self.notes_edit)

        save_btn = QPushButton("Save Checkpoint to SQLite")
        save_btn.setProperty("variant", "primary")
        save_btn.clicked.connect(self._emit_save)
        form.addRow(save_btn)

        root.addWidget(edit_box)
        root.addStretch(1)

    def set_checkpoints(self, checkpoints: list[Checkpoint], active: Checkpoint) -> None:
        self._block = True
        try:
            self._current_cp = active
            self.cp_combo.clear()
            for cp in checkpoints:
                self.cp_combo.addItem(f"{cp.name} ({cp.distance_km:.2f} km)", cp.id)
            idx = self.cp_combo.findData(active.id)
            if idx >= 0:
                self.cp_combo.setCurrentIndex(idx)
            self.name_edit.setText(active.name)
            self.dist_spin.setValue(active.distance_km)
            self.start_edit.setText(active.default_start_time)
            self.notes_edit.setText(active.notes)
        finally:
            self._block = False

    def _on_cp_selected(self) -> None:
        if self._block:
            return
        cp_id = self.cp_combo.currentData()
        if cp_id is not None:
            self.active_checkpoint_changed.emit(int(cp_id))

    def _emit_save(self) -> None:
        cp = Checkpoint(
            id=self._current_cp.id,
            name=self.name_edit.text().strip(),
            distance_km=float(self.dist_spin.value()),
            default_start_time=self.start_edit.text().strip() or "06:00:00",
            notes=self.notes_edit.text().strip(),
            is_active=True,
        )
        if not cp.name:
            QMessageBox.warning(self, "Validation", "Checkpoint name cannot be empty.")
            return
        self.checkpoint_saved.emit(cp)

    def _prompt_new(self) -> None:
        name, ok = QInputDialog.getText(self, "New Checkpoint", "Checkpoint name:")
        if ok and name.strip():
            self.checkpoint_created.emit(name.strip())

    def _confirm_delete(self) -> None:
        if self._current_cp.id is None:
            return
        ans = QMessageBox.question(
            self,
            "Delete Checkpoint",
            f"Delete checkpoint '{self._current_cp.name}' and its race logs?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.checkpoint_deleted.emit(self._current_cp.id)
