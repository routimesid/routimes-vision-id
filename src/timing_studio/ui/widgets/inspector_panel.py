"""Live 6x6 Marker Inspector panel showing 160x160 warp, extracted bit matrix, and metrics."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import MarkerDetection, Runner
from timing_studio.ui.theme import monospace_font


class InspectorPanel(QWidget):
    """Diagnostic view of the warped 160x160 marker patch and 6x6 bit matrix."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._detections: list[MarkerDetection] = []
        self._runners: dict[int, Runner] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        self.det_combo = QComboBox()
        self.det_combo.currentIndexChanged.connect(self._render_selected)
        root.addWidget(self.det_combo)

        img_row = QHBoxLayout()
        warp_box = QGroupBox("Warped 160x160 Patch")
        wv = QVBoxLayout(warp_box)
        self.warp_lbl = QLabel("No marker")
        self.warp_lbl.setFixedSize(160, 160)
        self.warp_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.warp_lbl.setStyleSheet("background-color: #09090B; border: 1px solid #27272A;")
        wv.addWidget(self.warp_lbl, 0, Qt.AlignmentFlag.AlignCenter)
        img_row.addWidget(warp_box)

        grid_box = QGroupBox("Extracted 6x6 Bits")
        gv = QVBoxLayout(grid_box)
        self.bits_lbl = QLabel("No grid")
        self.bits_lbl.setFixedSize(160, 160)
        self.bits_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bits_lbl.setStyleSheet("background-color: #09090B; border: 1px solid #27272A;")
        gv.addWidget(self.bits_lbl, 0, Qt.AlignmentFlag.AlignCenter)
        img_row.addWidget(grid_box)
        root.addLayout(img_row)

        info_box = QGroupBox("Decoding Telemetry")
        form = QFormLayout(info_box)
        self.id_lbl = QLabel("-")
        self.bib_lbl = QLabel("-")
        self.hamming_lbl = QLabel("-")
        self.rot_lbl = QLabel("-")
        self.border_lbl = QLabel("-")
        self.pass_lbl = QLabel("-")
        self.nested_lbl = QLabel("-")
        self.hex_lbl = QLabel("-")
        for lbl in (
            self.id_lbl,
            self.bib_lbl,
            self.hamming_lbl,
            self.rot_lbl,
            self.border_lbl,
            self.pass_lbl,
            self.nested_lbl,
            self.hex_lbl,
        ):
            lbl.setFont(monospace_font(10))

        form.addRow("Marker ID:", self.id_lbl)
        form.addRow("Assigned BIB:", self.bib_lbl)
        form.addRow("Hamming Distance:", self.hamming_lbl)
        form.addRow("Rotation:", self.rot_lbl)
        form.addRow("Border Black %:", self.border_lbl)
        form.addRow("Detection Pass:", self.pass_lbl)
        form.addRow("Nested Contour:", self.nested_lbl)
        form.addRow("Raw 36-bit Hex:", self.hex_lbl)
        root.addWidget(info_box)
        root.addStretch(1)

    def set_runners(self, runners: dict[int, Runner]) -> None:
        self._runners = runners

    def update_detections(self, detections: list[MarkerDetection]) -> None:
        selected_id = self.det_combo.currentData()
        self._detections = list(detections)

        self.det_combo.blockSignals(True)
        self.det_combo.clear()
        for det in self._detections:
            runner = self._runners.get(det.marker_id)
            tag = f"{runner.bib} ({runner.name})" if runner else "Unregistered"
            self.det_combo.addItem(f"ID #{det.marker_id} — {tag}", det.marker_id)
        if selected_id is not None:
            idx = self.det_combo.findData(selected_id)
            if idx >= 0:
                self.det_combo.setCurrentIndex(idx)
        self.det_combo.blockSignals(False)
        self._render_selected()

    def _render_selected(self) -> None:
        idx = self.det_combo.currentIndex()
        if idx < 0 or idx >= len(self._detections):
            self.warp_lbl.clear()
            self.warp_lbl.setText("No marker")
            self.bits_lbl.clear()
            self.bits_lbl.setText("No grid")
            for lbl in (
                self.id_lbl,
                self.bib_lbl,
                self.hamming_lbl,
                self.rot_lbl,
                self.border_lbl,
                self.pass_lbl,
                self.nested_lbl,
                self.hex_lbl,
            ):
                lbl.setText("-")
            return

        det = self._detections[idx]
        warp = np.ascontiguousarray(det.warped)
        q_warp = QImage(
            warp.data, warp.shape[1], warp.shape[0], warp.strides[0], QImage.Format.Format_Grayscale8
        ).copy()
        self.warp_lbl.setPixmap(QPixmap.fromImage(q_warp))

        # Render crisp 6x6 grid scaled to 144x144 (24px per bit) with 1px cell borders
        grid_img = np.full((150, 150), 100, dtype=np.uint8)
        for r in range(6):
            for c in range(6):
                val = 15 if det.bit_grid[r, c] else 245
                y0, y1 = 2 + r * 24 + 1, 2 + (r + 1) * 24 - 1
                x0, x1 = 2 + c * 24 + 1, 2 + (c + 1) * 24 - 1
                grid_img[y0:y1, x0:x1] = val
        q_grid = QImage(
            grid_img.data, 150, 150, grid_img.strides[0], QImage.Format.Format_Grayscale8
        ).copy()
        self.bits_lbl.setPixmap(QPixmap.fromImage(q_grid))

        runner = self._runners.get(det.marker_id)
        self.id_lbl.setText(str(det.marker_id))
        self.bib_lbl.setText(f"{runner.bib} ({runner.name})" if runner else "UNREGISTERED")
        self.hamming_lbl.setText(f"{det.hamming_dist} bit(s)")
        self.rot_lbl.setText(f"{det.rotation * 90}°")
        self.border_lbl.setText(f"{det.border_ratio * 100:.1f}%")
        self.pass_lbl.setText(det.source_pass.title())
        self.nested_lbl.setText("Yes" if det.is_nested else "No (Standalone)")
        self.hex_lbl.setText(f"0x{det.code:09X}")
