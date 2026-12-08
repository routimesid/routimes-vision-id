"""Runner CRUD, CSV import, unknown marker quick-assign, and 6x6 marker PNG exporter."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import Runner
from timing_studio.persistence.repositories import RunnerRepository
from timing_studio.vision.dictionary import MarkerDictionary, save_marker_png


class RunnerEditDialog(QDialog):
    """Modal dialog for adding or editing a runner in SQLite."""

    def __init__(
        self,
        runner_repo: RunnerRepository,
        max_codes: int = 22000,
        runner: Runner | None = None,
        preset_marker_id: int | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.runner_repo = runner_repo
        self.max_codes = max(1, max_codes)
        self.editing_runner = runner
        self.setWindowTitle("Edit Runner" if runner else "Add Runner")
        self.resize(400, 320)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        marker_row = QHBoxLayout()
        self.marker_spin = QSpinBox()
        self.marker_spin.setRange(0, self.max_codes - 1)
        rand_btn = QPushButton("Random Unused")
        rand_btn.clicked.connect(self._pick_random)
        marker_row.addWidget(self.marker_spin, 1)
        marker_row.addWidget(rand_btn)

        self.bib_edit = QLineEdit()
        self.name_edit = QLineEdit()
        self.cat_edit = QLineEdit("10K")
        self.gender_edit = QLineEdit("Male")
        self.nation_edit = QLineEdit("INA")
        self.team_edit = QLineEdit()
        self.start_edit = QLineEdit("06:00:00")

        if runner is not None:
            self.marker_spin.setValue(runner.marker_id)
            self.bib_edit.setText(runner.bib)
            self.name_edit.setText(runner.name)
            self.cat_edit.setText(runner.category)
            self.gender_edit.setText(runner.gender)
            self.nation_edit.setText(runner.nationality)
            self.team_edit.setText(runner.team)
            self.start_edit.setText(runner.start_time)
        elif preset_marker_id is not None:
            self.marker_spin.setValue(max(0, min(self.max_codes - 1, preset_marker_id)))
        else:
            self._pick_random()

        form.addRow("Marker ID *:", marker_row)
        form.addRow("BIB *:", self.bib_edit)
        form.addRow("Full Name *:", self.name_edit)
        form.addRow("Category:", self.cat_edit)
        form.addRow("Gender:", self.gender_edit)
        form.addRow("Nationality:", self.nation_edit)
        form.addRow("Team:", self.team_edit)
        form.addRow("Start Time:", self.start_edit)
        layout.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self._validate_and_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _pick_random(self) -> None:
        try:
            self.marker_spin.setValue(
                self.runner_repo.next_random_unused_marker_id(self.max_codes)
            )
        except Exception as exc:
            QMessageBox.warning(self, "Random ID", str(exc))

    def _validate_and_accept(self) -> None:
        if not self.bib_edit.text().strip() or not self.name_edit.text().strip():
            QMessageBox.warning(self, "Validation", "BIB and Name are required.")
            return
        self.accept()

    def build_runner(self) -> Runner:
        return Runner(
            id=self.editing_runner.id if self.editing_runner else None,
            marker_id=int(self.marker_spin.value()),
            bib=self.bib_edit.text().strip(),
            name=self.name_edit.text().strip(),
            category=self.cat_edit.text().strip() or "-",
            gender=self.gender_edit.text().strip() or "-",
            nationality=self.nation_edit.text().strip() or "INA",
            team=self.team_edit.text().strip(),
            start_time=self.start_edit.text().strip() or "06:00:00",
        )


class RunnerPanel(QWidget):
    """Manage SQLite runners, import CSVs, preview 6x6 markers, and export PNGs."""

    runners_changed = Signal()
    import_csv_requested = Signal(str)

    def __init__(self, runner_repo: RunnerRepository, parent=None) -> None:
        super().__init__(parent)
        self.runner_repo = runner_repo
        self._dictionary: MarkerDictionary | None = None
        self._unknown_marker_id: int | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search BIB, Name, Category, Marker ID...")
        self.search_edit.textChanged.connect(self.refresh)
        self.count_lbl = QLabel("0 runners")
        self.count_lbl.setProperty("muted", "true")
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.count_lbl)
        root.addLayout(search_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["BIB", "Name", "Cat", "Gender", "Start", "Marker"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_preview)
        self.table.doubleClicked.connect(self._edit_selected)
        root.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("Add Runner...")
        add_btn.setProperty("variant", "primary")
        add_btn.clicked.connect(lambda: self._add_runner(None))
        edit_btn = QPushButton("Edit...")
        edit_btn.clicked.connect(self._edit_selected)
        del_btn = QPushButton("Delete")
        del_btn.setProperty("variant", "danger")
        del_btn.clicked.connect(self._delete_selected)
        csv_btn = QPushButton("Import CSV...")
        csv_btn.clicked.connect(self._browse_csv)
        for b in (add_btn, edit_btn, del_btn, csv_btn):
            btn_row.addWidget(b)
        root.addLayout(btn_row)

        self.quick_assign_btn = QPushButton("Register Detected Unknown Marker")
        self.quick_assign_btn.setProperty("variant", "warning")
        self.quick_assign_btn.setVisible(False)
        self.quick_assign_btn.clicked.connect(
            lambda: self._add_runner(self._unknown_marker_id)
        )
        root.addWidget(self.quick_assign_btn)

        # Marker preview box
        prev_box = QGroupBox("6x6 Marker Preview & Export")
        prev_h = QHBoxLayout(prev_box)
        self.preview_img_lbl = QLabel("Select a runner")
        self.preview_img_lbl.setFixedSize(110, 110)
        self.preview_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img_lbl.setStyleSheet("background-color: #09090B; border: 1px solid #27272A;")
        prev_h.addWidget(self.preview_img_lbl)

        prev_info = QVBoxLayout()
        self.preview_meta_lbl = QLabel("No runner selected")
        self.preview_meta_lbl.setWordWrap(True)
        self.download_png_btn = QPushButton("Download Marker PNG (500px)...")
        self.download_png_btn.clicked.connect(self._download_marker_png)
        prev_info.addWidget(self.preview_meta_lbl)
        prev_info.addWidget(self.download_png_btn)
        prev_info.addStretch(1)
        prev_h.addLayout(prev_info, 1)
        root.addWidget(prev_box)

    def set_dictionary(self, dictionary: MarkerDictionary | None) -> None:
        self._dictionary = dictionary
        self._update_preview()

    def set_detected_unknown_marker(self, marker_id: int | None) -> None:
        self._unknown_marker_id = marker_id
        if marker_id is not None:
            self.quick_assign_btn.setText(f"Assign Runner to Unknown Marker #{marker_id}...")
            self.quick_assign_btn.setVisible(True)
        else:
            self.quick_assign_btn.setVisible(False)

    def refresh(self) -> None:
        runners = self.runner_repo.list_all(self.search_edit.text())
        self.table.setRowCount(len(runners))
        for row_idx, r in enumerate(runners):
            vals = [r.bib, r.name, r.category, r.gender, r.start_time, str(r.marker_id)]
            for col_idx, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, r)
                self.table.setItem(row_idx, col_idx, item)
        self.count_lbl.setText(f"{len(runners)} runners")
        self._update_preview()

    def _selected_runner(self) -> Runner | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _add_runner(self, preset_marker: int | None) -> None:
        max_codes = len(self._dictionary) if self._dictionary else 22000
        dlg = RunnerEditDialog(
            self.runner_repo,
            max_codes=max_codes,
            preset_marker_id=preset_marker,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self.runner_repo.create(dlg.build_runner())
                self.refresh()
                self.runners_changed.emit()
            except Exception as exc:
                QMessageBox.warning(self, "Save Runner Failed", str(exc))

    def _edit_selected(self) -> None:
        runner = self._selected_runner()
        if runner is None:
            return
        max_codes = len(self._dictionary) if self._dictionary else 22000
        dlg = RunnerEditDialog(
            self.runner_repo, max_codes=max_codes, runner=runner, parent=self
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self.runner_repo.update(dlg.build_runner())
                self.refresh()
                self.runners_changed.emit()
            except Exception as exc:
                QMessageBox.warning(self, "Update Runner Failed", str(exc))

    def _delete_selected(self) -> None:
        runner = self._selected_runner()
        if runner is None or runner.id is None:
            return
        ans = QMessageBox.question(
            self, "Delete Runner", f"Delete runner {runner.bib} ({runner.name})?"
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.runner_repo.delete(runner.id)
            self.refresh()
            self.runners_changed.emit()

    def _browse_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Runners CSV", "", "CSV (*.csv)")
        if path:
            self.import_csv_requested.emit(path)

    def _update_preview(self) -> None:
        runner = self._selected_runner()
        if runner is None:
            self.preview_img_lbl.clear()
            self.preview_img_lbl.setText("No selection")
            self.preview_meta_lbl.setText("Select a runner to preview their 6x6 marker.")
            self.download_png_btn.setEnabled(False)
            return

        self.preview_meta_lbl.setText(
            f"BIB: {runner.bib}\nName: {runner.name}\nMarker ID: #{runner.marker_id}"
        )
        if self._dictionary is None or runner.marker_id >= len(self._dictionary):
            self.preview_img_lbl.clear()
            self.preview_img_lbl.setText("Dict N/A")
            self.download_png_btn.setEnabled(False)
            return

        gray = self._dictionary.render_marker_image(runner.marker_id, pixel_size=100)
        qimg = QImage(
            gray.data, gray.shape[1], gray.shape[0], gray.strides[0], QImage.Format.Format_Grayscale8
        ).copy()
        self.preview_img_lbl.setPixmap(QPixmap.fromImage(qimg))
        self.download_png_btn.setEnabled(True)

    def _download_marker_png(self) -> None:
        runner = self._selected_runner()
        if runner is None or self._dictionary is None:
            return
        default_name = f"marker_{runner.bib}_{runner.marker_id:06d}.png"
        dest, _ = QFileDialog.getSaveFileName(self, "Save Marker PNG", default_name, "PNG (*.png)")
        if not dest:
            return
        code = self._dictionary.get_code(runner.marker_id)
        save_marker_png(code, dest, pixel_size=500)
        QMessageBox.information(self, "Saved", f"Saved 500x500 marker PNG:\n{dest}")
