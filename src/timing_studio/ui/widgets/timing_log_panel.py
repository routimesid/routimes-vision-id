"""Live race timing log panel with search, undo, manual entry, snapshot preview, and export."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import RaceLog
from timing_studio.services.timing_service import format_elapsed, format_pace


class ManualLogDialog(QDialog):
    """Dialog for manual runner checkpoint timing entry."""

    def __init__(self, default_start: str = "06:00:00", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Manual Timing Entry")
        self.resize(360, 220)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.bib_edit = QLineEdit()
        self.name_edit = QLineEdit()
        self.cat_edit = QLineEdit("-")
        self.start_edit = QLineEdit(default_start)
        self.notes_edit = QLineEdit("Manual entry")

        form.addRow("BIB *:", self.bib_edit)
        form.addRow("Runner Name:", self.name_edit)
        form.addRow("Category:", self.cat_edit)
        form.addRow("Start Time:", self.start_edit)
        form.addRow("Notes:", self.notes_edit)
        layout.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self._validate_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _validate_accept(self) -> None:
        if not self.bib_edit.text().strip():
            QMessageBox.warning(self, "Validation", "BIB is required.")
            return
        self.accept()


class TimingLogPanel(QWidget):
    """Live sortable SQLite race log monitor with operator actions."""

    undo_requested = Signal(int)  # log_id
    manual_entry_requested = Signal(str, str, str, str, str)  # bib, name, cat, start, notes
    clear_cp_requested = Signal()
    export_csv_requested = Signal(str)
    export_json_requested = Signal(str)
    filter_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._logs: list[RaceLog] = []
        self._cp_distances: dict[int, float] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        # Filter bar
        top_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter BIB / Name / Marker...")
        self.search_edit.textChanged.connect(self.filter_changed.emit)
        self.active_cp_only_cb = QCheckBox("Active CP Only")
        self.active_cp_only_cb.setChecked(True)
        self.active_cp_only_cb.toggled.connect(self.filter_changed.emit)
        self.count_lbl = QLabel("0 logs")
        self.count_lbl.setProperty("muted", "true")
        top_row.addWidget(self.search_edit, 1)
        top_row.addWidget(self.active_cp_only_cb)
        top_row.addWidget(self.count_lbl)
        root.addLayout(top_row)

        # Table
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["BIB", "Name", "Cat", "CP", "Cross Time", "Elapsed", "Pace", "d", "Lap", "Photo"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self._view_selected_snapshot)
        root.addWidget(self.table, 1)

        # Action buttons row 1
        row1 = QHBoxLayout()
        add_btn = QPushButton("Manual Entry...")
        add_btn.clicked.connect(self._open_manual_dialog)
        undo_btn = QPushButton("Undo Selected")
        undo_btn.setProperty("variant", "warning")
        undo_btn.clicked.connect(self._undo_selected)
        snap_btn = QPushButton("View Snapshot")
        snap_btn.clicked.connect(self._view_selected_snapshot)
        row1.addWidget(add_btn)
        row1.addWidget(undo_btn)
        row1.addWidget(snap_btn)
        root.addLayout(row1)

        # Action buttons row 2
        row2 = QHBoxLayout()
        csv_btn = QPushButton("Export CSV...")
        csv_btn.setProperty("variant", "primary")
        csv_btn.clicked.connect(self._export_csv)
        json_btn = QPushButton("Export JSON...")
        json_btn.clicked.connect(self._export_json)
        clear_btn = QPushButton("Clear CP Logs")
        clear_btn.setProperty("variant", "danger")
        clear_btn.clicked.connect(self._confirm_clear)
        row2.addWidget(csv_btn)
        row2.addWidget(json_btn)
        row2.addWidget(clear_btn)
        root.addLayout(row2)

    def set_logs(self, logs: list[RaceLog], cp_distances: dict[int, float] | None = None) -> None:
        self._logs = list(logs)
        if cp_distances is not None:
            self._cp_distances = dict(cp_distances)

        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(logs))
        for row_idx, log in enumerate(logs):
            cross_str = datetime.fromtimestamp(log.crossed_at_epoch).strftime("%H:%M:%S.%f")[:-3]
            elapsed_str = format_elapsed(log.elapsed_sec)
            dist = self._cp_distances.get(log.checkpoint_id, 0.0)
            pace_str = format_pace(log.elapsed_sec, dist)
            has_photo = "Yes" if log.snapshot_path else "-"

            values = [
                log.bib,
                log.runner_name,
                log.category,
                log.checkpoint_name,
                cross_str,
                elapsed_str,
                pace_str,
                str(log.hamming_dist),
                str(log.lap_number),
                has_photo,
            ]
            for col_idx, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, log)
                self.table.setItem(row_idx, col_idx, item)
        self.table.setSortingEnabled(True)
        self.count_lbl.setText(f"{len(logs)} logs")

    def _selected_log(self) -> RaceLog | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _open_manual_dialog(self) -> None:
        dlg = ManualLogDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.manual_entry_requested.emit(
                dlg.bib_edit.text().strip(),
                dlg.name_edit.text().strip(),
                dlg.cat_edit.text().strip() or "-",
                dlg.start_edit.text().strip(),
                dlg.notes_edit.text().strip(),
            )

    def _undo_selected(self) -> None:
        log = self._selected_log()
        if log is None or log.id is None:
            return
        ans = QMessageBox.question(
            self,
            "Undo Timing Record",
            f"Remove crossing for BIB {log.bib} ({log.runner_name})?\n"
            "This allows the runner to be timed again.",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.undo_requested.emit(log.id)

    def _view_selected_snapshot(self) -> None:
        log = self._selected_log()
        if log is None or not log.snapshot_path:
            QMessageBox.information(self, "No Snapshot", "Selected log has no snapshot image.")
            return
        snap_path = Path(log.snapshot_path)
        if not snap_path.exists():
            QMessageBox.warning(self, "Missing File", f"Snapshot file not found:\n{snap_path}")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Snapshot — {log.bib} ({log.runner_name})")
        dlg.resize(720, 480)
        v = QVBoxLayout(dlg)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = QPixmap(str(snap_path))
        lbl.setPixmap(
            pix.scaled(
                680,
                420,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        v.addWidget(lbl)
        v.addWidget(QLabel(str(snap_path)))
        dlg.exec()

    def _confirm_clear(self) -> None:
        ans = QMessageBox.warning(
            self,
            "Clear Checkpoint Logs",
            "Delete ALL timing records for the active checkpoint?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.clear_cp_requested.emit()

    def _export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Race Logs CSV", "race_logs.csv", "CSV (*.csv)")
        if path:
            self.export_csv_requested.emit(path)

    def _export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Race Logs JSON", "race_logs.json", "JSON (*.json)")
        if path:
            self.export_json_requested.emit(path)
