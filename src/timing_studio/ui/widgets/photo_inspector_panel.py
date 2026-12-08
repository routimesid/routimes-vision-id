"""Right-side Inspector & fast manual tagging panel for Photo Tagging Studio."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QStringListModel, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QCheckBox,
    QCompleter,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import PhotoRecord, PhotoTag, Runner
from .photo_preview_canvas import PhotoPreviewCanvas


class PhotoInspectorPanel(QWidget):
    """Displays selected photo preview, EXIF metadata, marker tags, and manual tag controls."""

    add_manual_tag_requested = Signal(str)  # raw BIB or autocomplete string
    remove_tag_requested = Signal(int)  # tag_id
    toggle_tag_verified_requested = Signal(int, bool)  # tag_id, verified
    assign_unknown_marker_requested = Signal(int)  # marker_id
    review_status_requested = Signal(str)  # "verified"|"flagged"|"rejected"|"unreviewed"
    rescan_deep_requested = Signal(int)  # photo_id
    rescan_roi_requested = Signal(int, tuple)  # photo_id, (nx0, ny0, nx1, ny1)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._current_photo: PhotoRecord | None = None
        self._selected_count: int = 0
        self._completer_model = QStringListModel(self)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Preview canvas
        self.preview = PhotoPreviewCanvas()
        self.preview.roi_selected.connect(self._on_roi_selected)
        root.addWidget(self.preview, 3)

        # Preview controls strip
        p_ctrl = QHBoxLayout()
        p_ctrl.setSpacing(6)
        self.overlay_cb = QCheckBox("Overlay")
        self.overlay_cb.setChecked(True)
        self.overlay_cb.toggled.connect(self.preview.set_show_overlays)
        self.reset_zoom_btn = QPushButton("Reset Zoom")
        self.reset_zoom_btn.clicked.connect(self.preview.reset_zoom)
        self.rescan_btn = QPushButton("Deep Re-scan")
        self.rescan_btn.setToolTip("Pindai ulang foto ini di resolusi tinggi + tiled 2x2")
        self.rescan_btn.clicked.connect(self._emit_rescan_deep)
        self.roi_btn = QPushButton("ROI Re-scan")
        self.roi_btn.setCheckable(True)
        self.roi_btn.setToolTip("Tarik kotak di sekitar marker kecil lalu pindai resolusi penuh")
        self.roi_btn.toggled.connect(self.preview.set_roi_mode)
        p_ctrl.addWidget(self.overlay_cb)
        p_ctrl.addWidget(self.reset_zoom_btn)
        p_ctrl.addStretch(1)
        p_ctrl.addWidget(self.rescan_btn)
        p_ctrl.addWidget(self.roi_btn)
        root.addLayout(p_ctrl)

        # Review status buttons
        rev_row = QHBoxLayout()
        rev_row.setSpacing(5)
        self.verify_btn = QPushButton("Verify [V]")
        self.verify_btn.setProperty("variant", "success")
        self.verify_btn.clicked.connect(lambda: self.review_status_requested.emit("verified"))
        self.flag_btn = QPushButton("Flag [F]")
        self.flag_btn.setProperty("variant", "warning")
        self.flag_btn.clicked.connect(lambda: self.review_status_requested.emit("flagged"))
        self.reject_btn = QPushButton("Reject [X]")
        self.reject_btn.setProperty("variant", "danger")
        self.reject_btn.clicked.connect(lambda: self.review_status_requested.emit("rejected"))
        self.clear_rev_btn = QPushButton("Reset")
        self.clear_rev_btn.clicked.connect(lambda: self.review_status_requested.emit("unreviewed"))
        rev_row.addWidget(self.verify_btn)
        rev_row.addWidget(self.flag_btn)
        rev_row.addWidget(self.reject_btn)
        rev_row.addWidget(self.clear_rev_btn)
        root.addLayout(rev_row)

        # Tags section
        tag_box = QGroupBox("Tags & Kurasi Manual")
        tb_lay = QVBoxLayout(tag_box)
        tb_lay.setSpacing(6)

        self.selection_lbl = QLabel("Tidak ada foto dipilih")
        self.selection_lbl.setProperty("muted", "true")
        tb_lay.addWidget(self.selection_lbl)

        self.tag_list = QListWidget()
        self.tag_list.setMaximumHeight(140)
        self.tag_list.itemSelectionChanged.connect(self._update_tag_buttons)
        tb_lay.addWidget(self.tag_list)

        t_btn_row = QHBoxLayout()
        self.tag_verify_btn = QPushButton("Toggle Verify")
        self.tag_verify_btn.clicked.connect(self._toggle_selected_tag_verified)
        self.tag_assign_btn = QPushButton("Assign Runner...")
        self.tag_assign_btn.setProperty("variant", "primary")
        self.tag_assign_btn.clicked.connect(self._assign_selected_unknown)
        self.tag_remove_btn = QPushButton("Hapus Tag")
        self.tag_remove_btn.clicked.connect(self._remove_selected_tag)
        t_btn_row.addWidget(self.tag_verify_btn)
        t_btn_row.addWidget(self.tag_assign_btn)
        t_btn_row.addWidget(self.tag_remove_btn)
        tb_lay.addLayout(t_btn_row)

        add_row = QHBoxLayout()
        self.tag_input = QLineEdit()
        self.tag_input.setPlaceholderText("Tambah BIB / Nama pelari [T] lalu Enter...")
        completer = QCompleter(self._completer_model, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.tag_input.setCompleter(completer)
        self.tag_input.returnPressed.connect(self._submit_manual_tag)
        self.add_tag_btn = QPushButton("Add Tag")
        self.add_tag_btn.setProperty("variant", "primary")
        self.add_tag_btn.clicked.connect(self._submit_manual_tag)
        add_row.addWidget(self.tag_input, 1)
        add_row.addWidget(self.add_tag_btn)
        tb_lay.addLayout(add_row)
        root.addWidget(tag_box)

        # EXIF / File Info
        meta_box = QGroupBox("Info File & EXIF")
        m_form = QFormLayout(meta_box)
        m_form.setContentsMargins(8, 6, 8, 6)
        m_form.setSpacing(3)
        self.lbl_file = QLabel("-")
        self.lbl_file.setWordWrap(True)
        self.lbl_dim = QLabel("-")
        self.lbl_exif_time = QLabel("-")
        self.lbl_camera = QLabel("-")
        self.lbl_scan_info = QLabel("-")
        m_form.addRow("File:", self.lbl_file)
        m_form.addRow("Resolusi:", self.lbl_dim)
        m_form.addRow("Waktu EXIF:", self.lbl_exif_time)
        m_form.addRow("Kamera:", self.lbl_camera)
        m_form.addRow("Scan:", self.lbl_scan_info)
        root.addWidget(meta_box)

        self._set_controls_enabled(False)

    def set_runners_for_autocomplete(self, runners: list[Runner]) -> None:
        items = [f"{r.bib} — {r.name} ({r.category})" for r in runners]
        self._completer_model.setStringList(items)

    def focus_tag_input(self) -> None:
        if self.tag_input.isEnabled():
            self.tag_input.setFocus()
            self.tag_input.selectAll()

    def set_photo(
        self,
        photo: PhotoRecord | None,
        preview_image: QImage | None,
        selected_count: int = 0,
    ) -> None:
        self._current_photo = photo
        self._selected_count = selected_count
        self.roi_btn.blockSignals(True)
        self.roi_btn.setChecked(False)
        self.roi_btn.blockSignals(False)
        self.preview.set_roi_mode(False)

        if photo is None:
            self.preview.set_photo(None, [], "Pilih foto di galeri untuk preview.")
            self.tag_list.clear()
            self.selection_lbl.setText("Tidak ada foto dipilih")
            self.lbl_file.setText("-")
            self.lbl_dim.setText("-")
            self.lbl_exif_time.setText("-")
            self.lbl_camera.setText("-")
            self.lbl_scan_info.setText("-")
            self._set_controls_enabled(False)
            return

        placeholder = (
            f"File hilang: {photo.file_name}"
            if photo.scan_status == "missing"
            else "Tidak dapat memuat preview gambar."
        )
        self.preview.set_photo(preview_image, photo.tags, placeholder)
        self._populate_tags(photo)

        if selected_count > 1:
            self.selection_lbl.setText(
                f"{selected_count} foto dipilih — Add Tag & Verify/Reject berlaku massal"
            )
        else:
            self.selection_lbl.setText(
                f"{len(photo.tags)} tag | Status review: {photo.review_status.upper()}"
            )

        size_mb = photo.file_size / (1024.0 * 1024.0) if photo.file_size > 0 else 0.0
        self.lbl_file.setText(photo.file_name)
        self.lbl_file.setToolTip(photo.file_path)
        self.lbl_dim.setText(
            f"{photo.width} × {photo.height} px  ({size_mb:.2f} MB)"
            if photo.width > 0
            else f"({size_mb:.2f} MB)"
        )
        self.lbl_exif_time.setText(photo.captured_at_iso or "-")
        self.lbl_camera.setText(photo.camera_model or "-")
        if photo.scan_status == "error":
            self.lbl_scan_info.setText(f"ERROR: {photo.scan_error[:80]}")
        elif photo.scan_status == "done":
            self.lbl_scan_info.setText(
                f"Done @ {photo.scan_scale_px}px ({photo.scan_ms:.0f} ms)"
            )
        else:
            self.lbl_scan_info.setText(photo.scan_status.upper())

        self._set_controls_enabled(True)
        can_scan = photo.scan_status != "missing" and Path(photo.file_path).is_file()
        self.rescan_btn.setEnabled(can_scan)
        self.roi_btn.setEnabled(can_scan and preview_image is not None)
        self._update_tag_buttons()

    def refresh_tags_only(self, photo: PhotoRecord, selected_count: int = 1) -> None:
        self._current_photo = photo
        self._selected_count = selected_count
        self.preview.set_tags(photo.tags)
        self._populate_tags(photo)
        if selected_count > 1:
            self.selection_lbl.setText(
                f"{selected_count} foto dipilih — Add Tag & Verify/Reject berlaku massal"
            )
        else:
            self.selection_lbl.setText(
                f"{len(photo.tags)} tag | Status review: {photo.review_status.upper()}"
            )
        self._update_tag_buttons()

    def _populate_tags(self, photo: PhotoRecord) -> None:
        self.tag_list.clear()
        for t in photo.tags:
            src_lbl = "MANUAL" if t.tag_source == "manual" else f"AUTO d={t.hamming_dist}"
            chk = "✓ " if t.is_verified else ""
            if t.bib:
                text = f"{chk}{t.bib} — {t.runner_name or 'Runner'}  [{t.category}]  ({src_lbl})"
            else:
                text = f"{chk}UNKNOWN Marker #{t.marker_id}  ({src_lbl})"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, t)
            self.tag_list.addItem(item)

    def _selected_tag(self) -> PhotoTag | None:
        item = self.tag_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _set_controls_enabled(self, enabled: bool) -> None:
        for w in (
            self.verify_btn,
            self.flag_btn,
            self.reject_btn,
            self.clear_rev_btn,
            self.tag_input,
            self.add_tag_btn,
            self.rescan_btn,
            self.roi_btn,
        ):
            w.setEnabled(enabled)
        if not enabled:
            self.tag_verify_btn.setEnabled(False)
            self.tag_assign_btn.setEnabled(False)
            self.tag_remove_btn.setEnabled(False)

    def _update_tag_buttons(self) -> None:
        tag = self._selected_tag()
        has = tag is not None and tag.id is not None
        self.tag_verify_btn.setEnabled(has)
        self.tag_remove_btn.setEnabled(has)
        self.tag_assign_btn.setEnabled(
            has and tag is not None and not tag.bib and tag.marker_id is not None
        )

    def _submit_manual_tag(self) -> None:
        text = self.tag_input.text().strip()
        if not text:
            return
        self.add_manual_tag_requested.emit(text)
        self.tag_input.clear()

    def _remove_selected_tag(self) -> None:
        tag = self._selected_tag()
        if tag is not None and tag.id is not None:
            self.remove_tag_requested.emit(tag.id)

    def _toggle_selected_tag_verified(self) -> None:
        tag = self._selected_tag()
        if tag is not None and tag.id is not None:
            self.toggle_tag_verified_requested.emit(tag.id, not tag.is_verified)

    def _assign_selected_unknown(self) -> None:
        tag = self._selected_tag()
        if tag is not None and tag.marker_id is not None:
            self.assign_unknown_marker_requested.emit(tag.marker_id)

    def _emit_rescan_deep(self) -> None:
        if self._current_photo is not None and self._current_photo.id is not None:
            self.rescan_deep_requested.emit(self._current_photo.id)

    def _on_roi_selected(self, rect: tuple) -> None:
        self.roi_btn.blockSignals(True)
        self.roi_btn.setChecked(False)
        self.roi_btn.blockSignals(False)
        if self._current_photo is not None and self._current_photo.id is not None:
            self.rescan_roi_requested.emit(self._current_photo.id, rect)
