"""Background local export dialog for Photo Tagging (Copy/Hardlink/Move, CSV, JSON, XMP)."""

from __future__ import annotations

from pathlib import Path
import threading
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from timing_studio.domain.models import (
    PhotoExportOptions,
    PhotoExportResult,
    PhotoRecord,
    PhotoSession,
)
from timing_studio.services import export_session_photos, sanitize_segment


class _ExportWorker(QThread):
    progress = Signal(int, int, str)
    completed = Signal(object)  # PhotoExportResult
    failed = Signal(str)

    def __init__(
        self,
        session: PhotoSession,
        photos: list[PhotoRecord],
        options: PhotoExportOptions,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.photos = photos
        self.options = options
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            res = export_session_photos(
                self.session,
                self.photos,
                self.options,
                progress_cb=lambda cur, tot, name: self.progress.emit(cur, tot, name),
                cancel_event=self.cancel_event,
            )
            self.completed.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class PhotoExportDialog(QDialog):
    """Configures and executes non-destructive folder & metadata exports."""

    export_finished = Signal(str)  # dest_dir
    upload_to_gdrive_requested = Signal(str)  # dest_dir

    def __init__(
        self,
        session: PhotoSession,
        all_photos: list[PhotoRecord],
        selected_photos: list[PhotoRecord],
        default_exports_root: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.all_photos = all_photos
        self.selected_photos = selected_photos
        self._worker: _ExportWorker | None = None
        self.last_exported_dir: str = ""

        self.setWindowTitle(f"Export Photo Tagging — {session.name}")
        self.resize(560, 480)
        self._build_ui(default_exports_root)

    def _build_ui(self, default_exports_root: str) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        dest_default = self.session.last_export_dir or str(
            Path(default_exports_root or "data/photo_exports")
            / sanitize_segment(self.session.name, "session")
        )

        cfg_box = QGroupBox("Tujuan & Struktur Ekspor")
        form = QFormLayout(cfg_box)

        self.dest_edit = QLineEdit(dest_default)
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_dest)
        d_row = QHBoxLayout()
        d_row.addWidget(self.dest_edit, 1)
        d_row.addWidget(browse_btn)
        form.addRow("Folder Tujuan:", d_row)

        self.scope_combo = QComboBox()
        self.scope_combo.addItem(f"Semua foto sesi ({len(self.all_photos):,})", "all")
        if self.selected_photos:
            self.scope_combo.addItem(
                f"Hanya foto terpilih ({len(self.selected_photos):,})", "selected"
            )
        form.addRow("Cakupan:", self.scope_combo)

        self.layout_combo = QComboBox()
        self.layout_combo.addItem("Folder per BIB (<BIB>_<Nama>/)", "by_bib")
        self.layout_combo.addItem("Kategori → BIB (<Cat>/<BIB>_<Nama>/)", "by_category_bib")
        self.layout_combo.addItem("Flat + Prefix BIB (<BIB1>_<BIB2>_file.jpg)", "flat_prefix")
        form.addRow("Struktur Folder:", self.layout_combo)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem(
            "Hardlink (0 byte ekstra di drive NTFS sama, fallback Copy)", "hardlink"
        )
        self.mode_combo.addItem("Copy (salin file terpisah)", "copy")
        self.mode_combo.addItem("Move (pindahkan file asli)", "move")
        form.addRow("Metode File:", self.mode_combo)

        self.img_mode_combo = QComboBox()
        self.img_mode_combo.addItem("Original (untouched, kualitas & EXIF 100%)", "original")
        self.img_mode_combo.addItem("Annotated (gambar kotak marker + label BIB)", "annotated")
        self.img_mode_combo.currentIndexChanged.connect(self._update_quality_enabled)
        form.addRow("Mode Gambar:", self.img_mode_combo)

        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(50, 100)
        self.quality_spin.setValue(92)
        self.quality_spin.setEnabled(False)
        form.addRow("JPEG Quality:", self.quality_spin)
        root.addWidget(cfg_box)

        opt_box = QGroupBox("Filter & Metadata")
        o_lay = QVBoxLayout(opt_box)
        self.excl_rejected_cb = QCheckBox("Kecualikan foto berstatus REJECTED")
        self.excl_rejected_cb.setChecked(True)
        self.inc_unknown_cb = QCheckBox("Sertakan marker belum terdaftar (_unknown_marker/)")
        self.inc_unknown_cb.setChecked(True)
        self.inc_untagged_cb = QCheckBox("Sertakan foto tanpa tag (_untagged/)")
        self.inc_untagged_cb.setChecked(False)
        self.csv_cb = QCheckBox("Buat manifest photo_tags.csv")
        self.csv_cb.setChecked(True)
        self.json_cb = QCheckBox("Buat manifest photo_tags.json (disarankan untuk Google Drive)")
        self.json_cb.setChecked(True)
        self.xmp_cb = QCheckBox("Buat XMP Sidecar (.xmp — Lightroom / Photo Mechanic)")
        self.xmp_cb.setChecked(False)
        for cb in (
            self.excl_rejected_cb,
            self.inc_unknown_cb,
            self.inc_untagged_cb,
            self.csv_cb,
            self.json_cb,
            self.xmp_cb,
        ):
            o_lay.addWidget(cb)
        root.addWidget(opt_box)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_lbl = QLabel("Siap mengekspor.")
        self.status_lbl.setProperty("muted", "true")
        root.addWidget(self.progress_bar)
        root.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        self.start_btn = QPushButton("Mulai Export")
        self.start_btn.setProperty("variant", "primary")
        self.start_btn.clicked.connect(self._start_export)

        self.upload_btn = QPushButton("Upload ke Google Drive...")
        self.upload_btn.setProperty("variant", "success")
        self.upload_btn.setEnabled(False)
        self.upload_btn.clicked.connect(self._open_gdrive_upload)

        self.close_btn = QPushButton("Tutup")
        self.close_btn.clicked.connect(self._on_close_clicked)

        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.upload_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)
        root.addLayout(btn_row)

    def _browse_dest(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Pilih Folder Tujuan", self.dest_edit.text())
        if folder:
            self.dest_edit.setText(folder)

    def _update_quality_enabled(self) -> None:
        is_ann = self.img_mode_combo.currentData() == "annotated"
        self.quality_spin.setEnabled(is_ann)
        self.mode_combo.setEnabled(not is_ann)

    def _start_export(self) -> None:
        dest = self.dest_edit.text().strip()
        if not dest:
            QMessageBox.warning(self, "Folder Kosong", "Pilih folder tujuan ekspor terlebih dahulu.")
            return

        file_mode = str(self.mode_combo.currentData())
        if file_mode == "move" and self.img_mode_combo.currentData() == "original":
            ans = QMessageBox.warning(
                self,
                "Konfirmasi Move File",
                "Mode MOVE akan memindahkan file foto asli dari folder sumber.\nLanjutkan?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        photos = (
            self.selected_photos
            if self.scope_combo.currentData() == "selected"
            else self.all_photos
        )
        opts = PhotoExportOptions(
            dest_dir=dest,
            file_mode=file_mode,
            folder_layout=str(self.layout_combo.currentData()),
            image_mode=str(self.img_mode_combo.currentData()),
            jpeg_quality=int(self.quality_spin.value()),
            include_untagged=self.inc_untagged_cb.isChecked(),
            include_unknown=self.inc_unknown_cb.isChecked(),
            exclude_rejected=self.excl_rejected_cb.isChecked(),
            export_csv=self.csv_cb.isChecked(),
            export_json=self.json_cb.isChecked(),
            export_xmp_sidecar=self.xmp_cb.isChecked(),
        )

        self.start_btn.setEnabled(False)
        self.upload_btn.setEnabled(False)
        self.close_btn.setText("Batal")
        self.progress_bar.setRange(0, max(1, len(photos)))
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Mengekspor foto...")

        self._worker = _ExportWorker(self.session, photos, opts, self)
        self._worker.progress.connect(self._on_progress)
        self._worker.completed.connect(self._on_completed)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_progress(self, cur: int, tot: int, name: str) -> None:
        self.progress_bar.setRange(0, max(1, tot))
        self.progress_bar.setValue(cur)
        self.status_lbl.setText(f"[{cur}/{tot}] {name}")

    def _on_completed(self, res: PhotoExportResult) -> None:
        self.start_btn.setEnabled(True)
        self.close_btn.setText("Tutup")
        self.last_exported_dir = res.dest_dir
        self.upload_btn.setEnabled(res.exported_files > 0)
        self.export_finished.emit(res.dest_dir)

        note_fb = (
            f" ({res.copy_fallback_count} fallback Copy)"
            if res.copy_fallback_count > 0
            else ""
        )
        self.status_lbl.setText(
            f"Selesai: {res.unique_photos} foto → {res.exported_files} file{note_fb}, "
            f"{res.xmp_count} XMP, {len(res.errors)} error."
        )
        msg = (
            f"Export selesai ke:\n{res.dest_dir}\n\n"
            f"• Foto unik: {res.unique_photos:,}\n"
            f"• Total file output: {res.exported_files:,}\n"
            f"• Hardlink: {res.hardlink_count:,}{note_fb}\n"
            f"• XMP sidecar: {res.xmp_count:,}"
        )
        if res.errors:
            msg += "\n\nPeringatan/Error:\n" + "\n".join(res.errors[:8])
        QMessageBox.information(self, "Export Selesai", msg)

    def _on_failed(self, err: str) -> None:
        self.start_btn.setEnabled(True)
        self.close_btn.setText("Tutup")
        self.status_lbl.setText(f"Gagal: {err}")
        QMessageBox.warning(self, "Export Gagal", err)

    def _open_gdrive_upload(self) -> None:
        target = self.last_exported_dir or self.dest_edit.text().strip()
        if target:
            self.upload_to_gdrive_requested.emit(target)
            self.accept()

    def _on_close_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel_event.set()
            self.status_lbl.setText("Membatalkan...")
            return
        self.reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel_event.set()
            self._worker.wait(5000)
        super().closeEvent(event)
