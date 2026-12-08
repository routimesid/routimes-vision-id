"""Custom QStyledItemDelegate rendering virtualized Photo Tagging gallery cards."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from timing_studio.domain.models import PhotoRecord
from .photo_grid_model import ROLE_PHOTO, ROLE_THUMB


class PhotoCardDelegate(QStyledItemDelegate):
    """Paints compact, theme-aware photo cards with status strip and BIB pills."""

    def __init__(self, card_width: int = 196, parent=None) -> None:
        super().__init__(parent)
        self._card_w = max(132, int(card_width))
        self._footer_h = 52

    def set_card_width(self, width: int) -> None:
        self._card_w = max(132, min(320, int(width)))

    def card_size(self) -> QSize:
        thumb_h = int(round(self._card_w * 0.72))
        return QSize(self._card_w, thumb_h + self._footer_h)

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        return self.card_size()

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        rec: PhotoRecord | None = index.data(ROLE_PHOTO)
        if rec is None:
            return
        pm = index.data(ROLE_THUMB)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        outer = option.rect.adjusted(4, 4, -4, -4)
        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)

        base_bg = option.palette.base().color()
        is_light = base_bg.lightness() > 128

        card_bg = QColor("#FFFFFF" if is_light else "#18181B")
        thumb_bg = QColor("#09090B")
        text_fg = QColor("#0F172A" if is_light else "#F4F4F5")
        muted_fg = QColor("#64748B" if is_light else "#A1A1AA")
        border_col = (
            QColor("#0284C7" if is_light else "#E6DE00")
            if is_selected
            else QColor("#94A3B8" if is_light else "#3F3F46")
            if is_hover
            else QColor("#CBD5E1" if is_light else "#27272A")
        )

        # Card body
        painter.setBrush(card_bg)
        painter.setPen(QPen(border_col, 2.0 if is_selected else 1.0))
        painter.drawRoundedRect(outer, 7, 7)

        # Thumbnail box
        thumb_rect = QRect(
            outer.left() + 4,
            outer.top() + 4,
            outer.width() - 8,
            max(40, outer.height() - self._footer_h - 4),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(thumb_bg)
        painter.drawRoundedRect(thumb_rect, 4, 4)

        if pm is not None and not pm.isNull():
            scaled = pm.scaled(
                thumb_rect.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            tx = thumb_rect.left() + (thumb_rect.width() - scaled.width()) // 2
            ty = thumb_rect.top() + (thumb_rect.height() - scaled.height()) // 2
            painter.drawPixmap(tx, ty, scaled)
        else:
            painter.setPen(QColor("#64748B"))
            msg = "MISSING" if rec.scan_status == "missing" else "Loading..."
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, msg)

        # Top-right status pill overlay
        reg_tags = [t for t in rec.tags if t.bib.strip()]
        unk_tags = [t for t in rec.tags if not t.bib.strip() and t.marker_id is not None]

        badge_fg = QColor("#FFFFFF")
        if rec.review_status == "rejected":
            badge_txt, badge_bg = "REJECTED", QColor("#DC2626")
        elif rec.review_status == "verified":
            badge_txt, badge_bg = "VERIFIED", QColor("#16A34A")
        elif rec.review_status == "flagged":
            badge_txt, badge_bg = "FLAGGED", QColor("#D97706")
        elif rec.scan_status == "pending":
            badge_txt, badge_bg = "PENDING", QColor("#3F3F46")
        elif rec.scan_status == "error":
            badge_txt, badge_bg = "ERROR", QColor("#B91C1C")
        elif rec.scan_status == "missing":
            badge_txt, badge_bg = "MISSING", QColor("#7F1D1D")
        elif reg_tags:
            badge_txt = f"{len(reg_tags)} TAG"
            if is_light:
                badge_bg = QColor("#0284C7")
            else:
                badge_bg = QColor("#E6DE00")
                badge_fg = QColor("#09090B")
        elif unk_tags:
            badge_txt, badge_bg = f"{len(unk_tags)} UNK", QColor("#D97706")
        else:
            badge_txt, badge_bg = "UNTAGGED", QColor("#27272A")

        bfont = QFont(option.font)
        bfont.setPointSize(7)
        bfont.setBold(True)
        painter.setFont(bfont)
        bfm = QFontMetrics(bfont)
        bw = bfm.horizontalAdvance(badge_txt) + 10
        bh = 16
        brect = QRect(thumb_rect.right() - bw - 4, thumb_rect.top() + 4, bw, bh)
        painter.setBrush(badge_bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(brect, 3, 3)
        painter.setPen(badge_fg)
        painter.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge_txt)

        # Footer: filename
        name_rect = QRect(outer.left() + 8, thumb_rect.bottom() + 5, outer.width() - 16, 17)
        nfont = QFont(option.font)
        nfont.setPointSize(8)
        nfont.setBold(True)
        painter.setFont(nfont)
        nfm = QFontMetrics(nfont)
        painter.setPen(text_fg)
        painter.drawText(
            name_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            nfm.elidedText(rec.file_name, Qt.TextElideMode.ElideMiddle, name_rect.width()),
        )

        # Footer row 2: BIB pills
        pill_y = name_rect.bottom() + 4
        pill_x = outer.left() + 8
        max_x = outer.right() - 8
        pfont = QFont(option.font)
        pfont.setPointSize(7)
        pfont.setBold(True)
        painter.setFont(pfont)
        pfm = QFontMetrics(pfont)

        pills: list[tuple[str, QColor, QColor]] = []
        for t in reg_tags:
            pills.append(
                (
                    t.bib,
                    QColor("#DBEAFE" if is_light else "#E6DE00"),
                    QColor("#0369A1" if is_light else "#09090B"),
                )
            )
        for t in unk_tags:
            pills.append(
                (
                    f"?#{t.marker_id}",
                    QColor("#FEF3C7" if is_light else "#2B260C"),
                    QColor("#92400E" if is_light else "#FCD34D"),
                )
            )

        if not pills:
            painter.setPen(muted_fg)
            p_empty = QRect(pill_x, pill_y, max(10, max_x - pill_x), 17)
            sub = "Belum dipindai" if rec.scan_status == "pending" else "0 marker"
            painter.drawText(p_empty, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub)
        else:
            shown = 0
            for label, bg_c, fg_c in pills:
                pw = pfm.horizontalAdvance(label) + 10
                if pill_x + pw > max_x - 24 and shown < len(pills) - 1:
                    rem = f"+{len(pills) - shown}"
                    rw = pfm.horizontalAdvance(rem) + 8
                    rrect = QRect(pill_x, pill_y, min(rw, max_x - pill_x), 17)
                    painter.setBrush(QColor("#E2E8F0" if is_light else "#27272A"))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(rrect, 3, 3)
                    painter.setPen(text_fg)
                    painter.drawText(rrect, Qt.AlignmentFlag.AlignCenter, rem)
                    break
                if pill_x + pw > max_x:
                    break
                prect = QRect(pill_x, pill_y, pw, 17)
                painter.setBrush(bg_c)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(prect, 3, 3)
                painter.setPen(fg_c)
                painter.drawText(prect, Qt.AlignmentFlag.AlignCenter, label)
                pill_x += pw + 4
                shown += 1

        painter.restore()
