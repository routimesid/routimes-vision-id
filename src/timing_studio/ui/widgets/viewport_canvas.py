"""Interactive video viewport with zoom/pan and draggable Timing Gate & ROI handles."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QWidget


class ViewportCanvas(QWidget):
    """High-DPI interactive frame display with mouse-draggable Gate and ROI handles."""

    gate_position_changed = Signal(float)  # normalized ratio 0.05..0.95
    roi_rect_changed = Signal(tuple)  # (nx0, ny0, nx1, ny1)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 280)
        self.setMouseTracking(True)

        self._image: QImage | None = None
        self._zoom: float = 1.0
        self._pan = QPointF(0.0, 0.0)

        self._gate_armed: bool = False
        self._gate_visible: bool = True
        self._gate_orientation: str = "horizontal"
        self._gate_ratio: float = 0.75

        self._roi_enabled: bool = False
        self._roi_rect: tuple[float, float, float, float] = (0.05, 0.05, 0.95, 0.95)

        self._recording: bool = False
        self._toast_text: str = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        self._drag_mode: str | None = None  # "gate" | "pan" | "roi_move" | "roi_tl" | "roi_br"
        self._drag_start_pos = QPointF()
        self._drag_start_pan = QPointF()
        self._drag_start_roi = (0.05, 0.05, 0.95, 0.95)

    def set_frame(self, image: QImage) -> None:
        self._image = image
        self.update()

    def clear_frame(self) -> None:
        self._image = None
        self.update()

    def set_overlay_state(
        self,
        gate_armed: bool,
        gate_visible: bool,
        gate_orientation: str,
        gate_ratio: float,
        roi_enabled: bool,
        roi_rect: tuple[float, float, float, float],
        recording: bool = False,
    ) -> None:
        self._gate_armed = gate_armed
        self._gate_visible = gate_visible
        self._gate_orientation = gate_orientation
        self._gate_ratio = gate_ratio
        self._roi_enabled = roi_enabled
        self._roi_rect = roi_rect
        self._recording = recording
        self.update()

    def show_toast(self, message: str, duration_ms: int = 2400) -> None:
        self._toast_text = message
        self._toast_timer.start(duration_ms)
        self.update()

    def _clear_toast(self) -> None:
        self._toast_text = ""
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
        base_scale = min(ww / iw, wh / ih)
        disp_w = iw * base_scale * self._zoom
        disp_h = ih * base_scale * self._zoom
        cx = ww * 0.5 + self._pan.x()
        cy = wh * 0.5 + self._pan.y()
        return QRectF(cx - disp_w * 0.5, cy - disp_h * 0.5, disp_w, disp_h)

    def _widget_to_norm(self, pos: QPointF, img_rect: QRectF) -> tuple[float, float]:
        if img_rect.isEmpty():
            return 0.5, 0.5
        nx = (pos.x() - img_rect.left()) / max(1.0, img_rect.width())
        ny = (pos.y() - img_rect.top()) / max(1.0, img_rect.height())
        return max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny))

    def _hit_test(self, pos: QPointF) -> str | None:
        img_rect = self._compute_image_rect()
        if img_rect.isEmpty():
            return None

        if self._roi_enabled:
            nx0, ny0, nx1, ny1 = self._roi_rect
            tl = QPointF(img_rect.left() + nx0 * img_rect.width(), img_rect.top() + ny0 * img_rect.height())
            br = QPointF(img_rect.left() + nx1 * img_rect.width(), img_rect.top() + ny1 * img_rect.height())
            if (pos - tl).manhattanLength() <= 16:
                return "roi_tl"
            if (pos - br).manhattanLength() <= 16:
                return "roi_br"
            roi_box = QRectF(tl, br).normalized()
            if abs(pos.y() - roi_box.top()) <= 10 and roi_box.left() <= pos.x() <= roi_box.right():
                return "roi_move"

        if self._gate_visible:
            if self._gate_orientation == "vertical":
                gx = img_rect.left() + self._gate_ratio * img_rect.width()
                if abs(pos.x() - gx) <= 10 and img_rect.top() <= pos.y() <= img_rect.bottom():
                    return "gate"
            else:
                gy = img_rect.top() + self._gate_ratio * img_rect.height()
                if abs(pos.y() - gy) <= 10 and img_rect.left() <= pos.x() <= img_rect.right():
                    return "gate"
        return None

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#09090B"))

        if self._image is None or self._image.isNull():
            painter.setPen(QColor("#71717A"))
            painter.setFont(QFont("Segoe UI", 12))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "No Active Video Source\nUse the Source panel (left) or toolbar to open Camera, Video, or Image.",
            )
            return

        img_rect = self._compute_image_rect()
        painter.drawImage(img_rect, self._image)

        # Draw subtle interactive handles when ROI or Gate is visible
        if self._roi_enabled:
            nx0, ny0, nx1, ny1 = self._roi_rect
            tl = QPointF(img_rect.left() + nx0 * img_rect.width(), img_rect.top() + ny0 * img_rect.height())
            br = QPointF(img_rect.left() + nx1 * img_rect.width(), img_rect.top() + ny1 * img_rect.height())
            painter.setPen(QPen(QColor("#E6DE00"), 2, Qt.PenStyle.DashLine))
            painter.drawRect(QRectF(tl, br))
            for handle in (tl, br):
                painter.setBrush(QColor("#E6DE00"))
                painter.drawEllipse(handle, 6, 6)

        # Top-right floating status badges
        badge_x = self.width() - 14
        badge_y = 14
        gate_txt = "GATE ARMED" if self._gate_armed else "GATE STANDBY"
        gate_bg = QColor("#15803D") if self._gate_armed else QColor("#92400E")
        self._draw_pill(painter, badge_x, badge_y, gate_txt, gate_bg, align_right=True)

        if self._recording:
            self._draw_pill(painter, badge_x, badge_y + 30, "REC", QColor("#B91C1C"), align_right=True)

        if abs(self._zoom - 1.0) > 0.02:
            self._draw_pill(
                painter,
                14,
                14,
                f"ZOOM {self._zoom:.1f}x (dbl-click fit)",
                QColor("#18181B"),
                align_right=False,
            )

        if self._toast_text:
            self._draw_pill(
                painter,
                14,
                self.height() - 38,
                self._toast_text,
                QColor("#E6DE00"),
                align_right=False,
                fg=QColor("#09090B"),
            )

    @staticmethod
    def _draw_pill(
        painter: QPainter,
        x: int,
        y: int,
        text: str,
        bg: QColor,
        align_right: bool = True,
        fg: QColor | None = None,
    ) -> None:
        font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        tw = metrics.horizontalAdvance(text) + 18
        th = 22
        rx = x - tw if align_right else x
        rect = QRectF(rx, y, tw, th)
        painter.setPen(Qt.PenStyle.NoPen)
        bg_alpha = QColor(bg)
        bg_alpha.setAlpha(230)
        painter.setBrush(bg_alpha)
        painter.drawRoundedRect(rect, 11, 11)
        painter.setPen(fg if fg is not None else QColor("#FFFFFF"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(pos)
            if hit is not None:
                self._drag_mode = hit
                self._drag_start_pos = pos
                self._drag_start_roi = self._roi_rect
                return
            if self._zoom > 1.02:
                self._drag_mode = "pan"
                self._drag_start_pos = pos
                self._drag_start_pan = QPointF(self._pan)
        elif event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._drag_mode = "pan"
            self._drag_start_pos = pos
            self._drag_start_pan = QPointF(self._pan)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        img_rect = self._compute_image_rect()

        if self._drag_mode is None:
            hit = self._hit_test(pos)
            if hit == "gate":
                cursor = (
                    Qt.CursorShape.SizeHorCursor
                    if self._gate_orientation == "vertical"
                    else Qt.CursorShape.SizeVerCursor
                )
                self.setCursor(cursor)
            elif hit in ("roi_tl", "roi_br"):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif hit == "roi_move":
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            return

        if self._drag_mode == "pan":
            self._pan = self._drag_start_pan + (pos - self._drag_start_pos)
            self.update()
        elif self._drag_mode == "gate" and not img_rect.isEmpty():
            nx, ny = self._widget_to_norm(pos, img_rect)
            ratio = nx if self._gate_orientation == "vertical" else ny
            ratio = max(0.05, min(0.95, ratio))
            self._gate_ratio = ratio
            self.gate_position_changed.emit(ratio)
            self.update()
        elif self._drag_mode in ("roi_tl", "roi_br", "roi_move") and not img_rect.isEmpty():
            nx, ny = self._widget_to_norm(pos, img_rect)
            x0, y0, x1, y1 = self._drag_start_roi
            if self._drag_mode == "roi_tl":
                x0 = min(nx, x1 - 0.1)
                y0 = min(ny, y1 - 0.1)
            elif self._drag_mode == "roi_br":
                x1 = max(nx, x0 + 0.1)
                y1 = max(ny, y0 + 0.1)
            else:
                sx, sy = self._widget_to_norm(self._drag_start_pos, img_rect)
                dx = nx - sx
                dy = ny - sy
                w_box = x1 - x0
                h_box = y1 - y0
                x0 = max(0.0, min(1.0 - w_box, x0 + dx))
                y0 = max(0.0, min(1.0 - h_box, y0 + dy))
                x1 = x0 + w_box
                y1 = y0 + h_box
            new_roi = (
                round(max(0.0, x0), 3),
                round(max(0.0, y0), 3),
                round(min(1.0, x1), 3),
                round(min(1.0, y1), 3),
            )
            self._roi_rect = new_roi
            self.roi_rect_changed.emit(new_roi)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_mode = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.reset_zoom()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.15 if delta > 0 else (1.0 / 1.15)
        self._zoom = max(0.5, min(4.0, self._zoom * factor))
        if abs(self._zoom - 1.0) < 0.04:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        self.update()
