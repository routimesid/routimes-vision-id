"""Interactive zoom/pan still-photo preview canvas with marker overlays and ROI selection."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from timing_studio.domain.models import PhotoTag


class PhotoPreviewCanvas(QWidget):
    """High-DPI still photo viewer supporting wheel zoom, pan, marker polygons, and ROI drag."""

    roi_selected = Signal(tuple)  # (nx0, ny0, nx1, ny1)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(260, 220)
        self.setMouseTracking(True)
        self._image: QImage | None = None
        self._tags: list[PhotoTag] = []
        self._show_overlays: bool = True
        self._roi_mode: bool = False
        self._placeholder: str = "Pilih foto di galeri untuk preview."

        self._zoom: float = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._dragging: bool = False
        self._drag_start = QPointF()
        self._drag_curr = QPointF()
        self._pan_start = QPointF()

    def set_photo(
        self,
        image: QImage | None,
        tags: list[PhotoTag] | None = None,
        placeholder: str = "Pilih foto di galeri untuk preview.",
    ) -> None:
        self._image = image
        self._tags = list(tags) if tags else []
        self._placeholder = placeholder
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._dragging = False
        self.update()

    def set_tags(self, tags: list[PhotoTag]) -> None:
        self._tags = list(tags)
        self.update()

    def set_show_overlays(self, enabled: bool) -> None:
        self._show_overlays = bool(enabled)
        self.update()

    def set_roi_mode(self, enabled: bool) -> None:
        self._roi_mode = bool(enabled)
        self.setCursor(
            Qt.CursorShape.CrossCursor if self._roi_mode else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def reset_zoom(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()

    def _compute_image_rect(self) -> QRectF:
        if self._image is None or self._image.isNull():
            return QRectF()
        iw = float(self._image.width())
        ih = float(self._image.height())
        ww = float(max(1, self.width()))
        wh = float(max(1, self.height()))
        scale = min(ww / iw, wh / ih) * self._zoom
        dw, dh = iw * scale, ih * scale
        cx = ww * 0.5 + self._pan.x()
        cy = wh * 0.5 + self._pan.y()
        return QRectF(cx - dw * 0.5, cy - dh * 0.5, dw, dh)

    def _to_norm(self, pt: QPointF, rect: QRectF) -> tuple[float, float]:
        nx = (pt.x() - rect.left()) / max(1.0, rect.width())
        ny = (pt.y() - rect.top()) / max(1.0, rect.height())
        return max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny))

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self._image is None or self._image.isNull():
            return
        delta = event.angleDelta().y()
        factor = 1.18 if delta > 0 else (1.0 / 1.18)
        self._zoom = max(1.0, min(12.0, self._zoom * factor))
        if self._zoom <= 1.01:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.reset_zoom()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._image is None:
            return
        self._dragging = True
        self._drag_start = event.position()
        self._drag_curr = event.position()
        self._pan_start = QPointF(self._pan)
        if not self._roi_mode:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._dragging:
            return
        self._drag_curr = event.position()
        if not self._roi_mode and self._zoom > 1.0:
            self._pan = self._pan_start + (self._drag_curr - self._drag_start)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._dragging:
            return
        self._dragging = False
        if self._roi_mode and self._image is not None:
            rect = self._compute_image_rect()
            if not rect.isEmpty():
                x0, y0 = self._to_norm(self._drag_start, rect)
                x1, y1 = self._to_norm(event.position(), rect)
                nx0, nx1 = min(x0, x1), max(x0, x1)
                ny0, ny1 = min(y0, y1), max(y0, y1)
                if (nx1 - nx0) >= 0.02 and (ny1 - ny0) >= 0.02:
                    self._roi_mode = False
                    self.setCursor(Qt.CursorShape.ArrowCursor)
                    self.roi_selected.emit((nx0, ny0, nx1, ny1))
            self.update()
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        painter.fillRect(self.rect(), QColor("#09090B"))
        if self._image is None or self._image.isNull():
            painter.setPen(QColor("#A1A1AA"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._placeholder)
            return

        rect = self._compute_image_rect()
        painter.drawImage(rect, self._image)

        if self._show_overlays:
            font = QFont(self.font())
            font.setPointSize(9)
            font.setBold(True)
            painter.setFont(font)
            for tag in self._tags:
                if not tag.corners_norm or len(tag.corners_norm) != 4:
                    continue
                poly = QPolygonF(
                    [
                        QPointF(rect.left() + x * rect.width(), rect.top() + y * rect.height())
                        for x, y in tag.corners_norm
                    ]
                )
                color = QColor("#22C55E") if tag.bib else QColor("#E6DE00")
                painter.setPen(QPen(color, 2.5))
                painter.setBrush(QColor(color.red(), color.green(), color.blue(), 36))
                painter.drawPolygon(poly)

                label = tag.bib if tag.bib else f"? #{tag.marker_id}"
                if tag.hamming_dist is not None:
                    label = f"{label} (d={tag.hamming_dist})"
                bbox = poly.boundingRect()
                tw = painter.fontMetrics().horizontalAdvance(label) + 12
                th = 20
                lx = max(rect.left(), min(rect.right() - tw, bbox.left()))
                ly = max(rect.top(), bbox.top() - th - 4)
                lrect = QRectF(lx, ly, tw, th)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(9, 9, 11, 220))
                painter.drawRoundedRect(lrect, 3, 3)
                painter.setPen(color)
                painter.drawText(lrect, Qt.AlignmentFlag.AlignCenter, label)

        if self._roi_mode:
            hint_rect = QRectF(8, 8, min(self.width() - 16, 360), 24)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(230, 222, 0, 235))
            painter.drawRoundedRect(hint_rect, 4, 4)
            painter.setPen(QColor("#09090B"))
            painter.drawText(
                hint_rect,
                Qt.AlignmentFlag.AlignCenter,
                "ROI Mode: Tarik kotak di sekitar marker 6x6",
            )
            if self._dragging:
                sel = QRectF(self._drag_start, self._drag_curr).normalized()
                painter.setPen(QPen(QColor("#E6DE00"), 2.0, Qt.PenStyle.DashLine))
                painter.setBrush(QColor(230, 222, 0, 45))
                painter.drawRect(sel)
