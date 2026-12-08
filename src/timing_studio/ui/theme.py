"""Dark Broadcast Control-Room QSS theme and typography helpers."""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


def monospace_font(size: int = 10) -> QFont:
    """Return a clean monospace font suitable for telemetry and timing clocks."""
    font = QFont("Cascadia Mono", size)
    if not font.exactMatch():
        font = QFont("Consolas", size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


STUDIO_QSS = """
QMainWindow, QDialog {
    background-color: #09090B;
    color: #F4F4F5;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 12px;
}

QWidget {
    color: #F4F4F5;
}

QMenuBar {
    background-color: #0E0E10;
    border-bottom: 1px solid #232327;
}

QMenuBar::item:selected {
    background-color: #202024;
}

QMenu {
    background-color: #141417;
    border: 1px solid #2E2E33;
    padding: 4px;
}

QMenu::item:selected {
    background-color: #E6DE00;
    color: #09090B;
}

QToolBar {
    background-color: #0E0E10;
    border-bottom: 1px solid #232327;
    spacing: 6px;
    padding: 4px 8px;
}

QDockWidget {
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
    font-weight: 600;
}

QDockWidget::title {
    background-color: #141417;
    border: 1px solid #232327;
    padding: 6px 10px;
    color: #A1A1AA;
    text-transform: uppercase;
    font-size: 11px;
    letter-spacing: 0.6px;
}

QTabWidget::pane {
    background-color: #141417;
    border: 1px solid #232327;
    border-radius: 4px;
}

QTabBar::tab {
    background-color: #0E0E10;
    color: #A1A1AA;
    border: 1px solid #232327;
    border-bottom: none;
    padding: 6px 12px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #E6DE00;
    color: #09090B;
    border-top: 2px solid #E6DE00;
    border-color: #E6DE00;
    font-weight: 700;
}

QTabBar::tab:hover:!selected {
    color: #F4F4F5;
    background-color: #1C1C20;
}

QGroupBox {
    background-color: #121215;
    border: 1px solid #27272A;
    border-radius: 6px;
    margin-top: 12px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
    color: #A1A1AA;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: #E6DE00;
    font-size: 11px;
    letter-spacing: 0.4px;
}

QLabel[muted="true"] {
    color: #A1A1AA;
}

QPushButton {
    background-color: #1C1C20;
    border: 1px solid #2E2E33;
    border-radius: 5px;
    padding: 5px 11px;
    color: #F4F4F5;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #25252A;
    border-color: #3F3F46;
}

QPushButton:pressed {
    background-color: #121215;
}

QPushButton:disabled {
    background-color: #141417;
    color: #52525B;
    border-color: #202024;
}

QPushButton[variant="primary"] {
    background-color: #E6DE00;
    border-color: #E6DE00;
    color: #09090B;
    font-weight: 700;
}

QPushButton[variant="primary"]:hover {
    background-color: #F2EA1A;
    border-color: #F2EA1A;
    color: #09090B;
}

QPushButton[variant="primary"]:pressed {
    background-color: #C7C000;
    border-color: #C7C000;
    color: #09090B;
}

QPushButton[variant="success"] {
    background-color: #15803D;
    border-color: #22C55E;
    color: #FFFFFF;
}

QPushButton[variant="success"]:hover {
    background-color: #16A34A;
}

QPushButton[variant="warning"] {
    background-color: #B45309;
    border-color: #F59E0B;
    color: #FFFFFF;
}

QPushButton[variant="danger"] {
    background-color: #991B1B;
    border-color: #EF4444;
    color: #FFFFFF;
}

QPushButton[variant="danger"]:hover {
    background-color: #B91C1C;
}

QPushButton[armed="true"] {
    background-color: #15803D;
    border: 2px solid #22C55E;
    color: #FFFFFF;
}

QPushButton[armed="false"] {
    background-color: #262308;
    border: 1px solid #E6DE00;
    color: #E6DE00;
}

QPushButton[recording="true"] {
    background-color: #991B1B;
    border: 2px solid #EF4444;
    color: #FFFFFF;
}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit {
    background-color: #0E0E10;
    border: 1px solid #2E2E33;
    border-radius: 4px;
    padding: 4px 6px;
    color: #F4F4F5;
    selection-background-color: #E6DE00;
    selection-color: #09090B;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #E6DE00;
}

QComboBox QAbstractItemView {
    background-color: #18181B;
    border: 1px solid #2E2E33;
    selection-background-color: #E6DE00;
    selection-color: #09090B;
}

QSlider::groove:horizontal {
    height: 6px;
    background: #27272A;
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background: #E6DE00;
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background: #09090B;
    border: 2px solid #E6DE00;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

QCheckBox {
    spacing: 6px;
}

QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 3px;
    border: 1px solid #3F3F46;
    background-color: #0E0E10;
}

QCheckBox::indicator:checked {
    background-color: #E6DE00;
    border-color: #E6DE00;
}

QTableWidget, QListWidget {
    background-color: #0E0E10;
    alternate-background-color: #151518;
    border: 1px solid #232327;
    gridline-color: #202024;
    selection-background-color: #262408;
    selection-color: #E6DE00;
}

QHeaderView::section {
    background-color: #18181B;
    color: #A1A1AA;
    border: none;
    border-right: 1px solid #232327;
    border-bottom: 1px solid #232327;
    padding: 5px 6px;
    font-weight: 600;
}

QStatusBar {
    background-color: #0E0E10;
    border-top: 1px solid #232327;
    color: #A1A1AA;
}

QScrollArea {
    border: none;
    background-color: #141417;
}

QScrollArea > QWidget > QWidget {
    background-color: #141417;
}

QScrollBar:vertical {
    background: #0E0E10;
    width: 10px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background: #2E2E33;
    min-height: 24px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background: #3F3F46;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar:horizontal {
    background: #0E0E10;
    height: 10px;
    margin: 0;
}

QScrollBar::handle:horizontal {
    background: #2E2E33;
    min-width: 24px;
    border-radius: 4px;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}

QMainWindow::separator {
    background: #27272A;
    width: 1px;
    height: 1px;
}

QToolBar::separator {
    background: #27272A;
    width: 1px;
    margin: 4px 2px;
}

QProgressBar {
    background-color: #0E0E10;
    border: 1px solid #2E2E33;
    border-radius: 4px;
    text-align: center;
    color: #F4F4F5;
    font-weight: 700;
    min-height: 18px;
}

QProgressBar::chunk {
    background-color: #E6DE00;
    border-radius: 3px;
}

QFrame[role="heroCard"] {
    background-color: #141417;
    border: 1px solid #27272A;
    border-radius: 12px;
}

QFrame[role="heroCard"]:hover {
    border-color: #E6DE00;
}

QFrame[role="statPill"] {
    background-color: #0E0E10;
    border: 1px solid #232327;
    border-radius: 8px;
}

QFrame[role="headerBar"] {
    background-color: #0E0E10;
    border-bottom: 1px solid #232327;
}

QFrame[role="footerBar"] {
    background-color: #0E0E10;
    border-top: 1px solid #232327;
}

QLabel[role="badgeCyan"] {
    background-color: #E6DE00;
    color: #09090B;
    border: 1px solid #E6DE00;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 10px;
    font-weight: 700;
}

QLabel[role="badgeGreen"] {
    background-color: #123823;
    color: #4ADE80;
    border: 1px solid #16A34A;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 10px;
    font-weight: 700;
}

QPushButton[role="filterBtn"] {
    text-align: left;
    padding: 5px 9px;
    border-radius: 4px;
    background-color: transparent;
    border: 1px solid transparent;
    color: #D4D4D8;
}

QPushButton[role="filterBtn"]:hover {
    background-color: #1C1C20;
}

QPushButton[role="filterBtn"]:checked {
    background-color: #E6DE00;
    border-color: #E6DE00;
    color: #09090B;
    font-weight: 700;
}
"""

DARK_STUDIO_QSS = STUDIO_QSS

LIGHT_STUDIO_QSS = """
QMainWindow, QDialog {
    background-color: #F1F5F9;
    color: #0F172A;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 12px;
}

QWidget {
    color: #0F172A;
}

QMenuBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #CBD5E1;
}

QMenuBar::item:selected {
    background-color: #E2E8F0;
}

QMenu {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    padding: 4px;
}

QMenu::item:selected {
    background-color: #0284C7;
    color: #FFFFFF;
}

QToolBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #CBD5E1;
    spacing: 6px;
    padding: 4px 8px;
}

QDockWidget {
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
    font-weight: 600;
}

QDockWidget::title {
    background-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    padding: 6px 10px;
    color: #475569;
    text-transform: uppercase;
    font-size: 11px;
    letter-spacing: 0.6px;
}

QTabWidget::pane {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
}

QTabBar::tab {
    background-color: #E2E8F0;
    color: #475569;
    border: 1px solid #CBD5E1;
    border-bottom: none;
    padding: 6px 12px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #0284C7;
    border-top: 2px solid #0284C7;
}

QTabBar::tab:hover:!selected {
    color: #0F172A;
    background-color: #F1F5F9;
}

QGroupBox {
    background-color: #F8FAFC;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    margin-top: 12px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
    color: #475569;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: #0284C7;
    font-size: 11px;
    letter-spacing: 0.4px;
}

QLabel[muted="true"] {
    color: #475569;
}

QPushButton {
    background-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    padding: 5px 11px;
    color: #0F172A;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #CBD5E1;
    border-color: #94A3B8;
}

QPushButton:pressed {
    background-color: #94A3B8;
}

QPushButton:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border-color: #E2E8F0;
}

QPushButton[variant="primary"] {
    background-color: #0284C7;
    border-color: #0369A1;
    color: #FFFFFF;
}

QPushButton[variant="primary"]:hover {
    background-color: #0EA5E9;
}

QPushButton[variant="success"] {
    background-color: #16A34A;
    border-color: #15803D;
    color: #FFFFFF;
}

QPushButton[variant="success"]:hover {
    background-color: #22C55E;
}

QPushButton[variant="warning"] {
    background-color: #D97706;
    border-color: #B45309;
    color: #FFFFFF;
}

QPushButton[variant="danger"] {
    background-color: #DC2626;
    border-color: #B91C1C;
    color: #FFFFFF;
}

QPushButton[variant="danger"]:hover {
    background-color: #EF4444;
}

QPushButton[armed="true"] {
    background-color: #16A34A;
    border: 2px solid #15803D;
    color: #FFFFFF;
}

QPushButton[armed="false"] {
    background-color: #FEF3C7;
    border: 1px solid #D97706;
    color: #92400E;
}

QPushButton[recording="true"] {
    background-color: #DC2626;
    border: 2px solid #B91C1C;
    color: #FFFFFF;
}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    padding: 4px 6px;
    color: #0F172A;
    selection-background-color: #0284C7;
    selection-color: #FFFFFF;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #0284C7;
}

QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    selection-background-color: #0284C7;
    selection-color: #FFFFFF;
}

QSlider::groove:horizontal {
    height: 6px;
    background: #CBD5E1;
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background: #0284C7;
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background: #FFFFFF;
    border: 2px solid #0284C7;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

QCheckBox {
    spacing: 6px;
}

QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 3px;
    border: 1px solid #94A3B8;
    background-color: #FFFFFF;
}

QCheckBox::indicator:checked {
    background-color: #0284C7;
    border-color: #0284C7;
}

QTableWidget, QListWidget {
    background-color: #FFFFFF;
    alternate-background-color: #F8FAFC;
    border: 1px solid #CBD5E1;
    gridline-color: #E2E8F0;
    selection-background-color: #BAE6FD;
    selection-color: #0F172A;
}

QHeaderView::section {
    background-color: #E2E8F0;
    color: #334155;
    border: none;
    border-right: 1px solid #CBD5E1;
    border-bottom: 1px solid #CBD5E1;
    padding: 5px 6px;
    font-weight: 600;
}

QStatusBar {
    background-color: #FFFFFF;
    border-top: 1px solid #CBD5E1;
    color: #475569;
}

QScrollArea {
    border: none;
    background-color: #FFFFFF;
}

QScrollArea > QWidget > QWidget {
    background-color: #FFFFFF;
}

QScrollBar:vertical {
    background: #F1F5F9;
    width: 10px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background: #CBD5E1;
    min-height: 24px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background: #94A3B8;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar:horizontal {
    background: #F1F5F9;
    height: 10px;
    margin: 0;
}

QScrollBar::handle:horizontal {
    background: #CBD5E1;
    min-width: 24px;
    border-radius: 4px;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}

QMainWindow::separator {
    background: #CBD5E1;
    width: 1px;
    height: 1px;
}

QToolBar::separator {
    background: #CBD5E1;
    width: 1px;
    margin: 4px 2px;
}

QProgressBar {
    background-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    text-align: center;
    color: #0F172A;
    font-weight: 600;
    min-height: 18px;
}

QProgressBar::chunk {
    background-color: #0284C7;
    border-radius: 3px;
}

QFrame[role="heroCard"] {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 12px;
}

QFrame[role="heroCard"]:hover {
    border-color: #0284C7;
}

QFrame[role="statPill"] {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
}

QFrame[role="headerBar"] {
    background-color: #FFFFFF;
    border-bottom: 1px solid #CBD5E1;
}

QFrame[role="footerBar"] {
    background-color: #FFFFFF;
    border-top: 1px solid #CBD5E1;
}

QLabel[role="badgeCyan"] {
    background-color: #E0F2FE;
    color: #0369A1;
    border: 1px solid #7DD3FC;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 10px;
    font-weight: 700;
}

QLabel[role="badgeGreen"] {
    background-color: #DCFCE7;
    color: #15803D;
    border: 1px solid #86EFAC;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 10px;
    font-weight: 700;
}

QPushButton[role="filterBtn"] {
    text-align: left;
    padding: 5px 9px;
    border-radius: 4px;
    background-color: transparent;
    border: 1px solid transparent;
    color: #334155;
}

QPushButton[role="filterBtn"]:hover {
    background-color: #E2E8F0;
}

QPushButton[role="filterBtn"]:checked {
    background-color: #E0F2FE;
    border-color: #0284C7;
    color: #0369A1;
}
"""


def normalize_theme_name(theme: str | None) -> str:
    """Return 'light' or 'dark', defaulting to 'dark' for unknown values."""
    return "light" if str(theme or "").strip().lower() == "light" else "dark"


def get_theme_qss(theme: str | None) -> str:
    """Return the QSS stylesheet string for the requested theme."""
    return LIGHT_STUDIO_QSS if normalize_theme_name(theme) == "light" else DARK_STUDIO_QSS


def build_palette(theme: str | None) -> QPalette:
    """Build a matching QPalette for dark or light mode so native Fusion widgets match."""
    pal = QPalette()
    if normalize_theme_name(theme) == "light":
        pal.setColor(QPalette.ColorRole.Window, QColor("#F1F5F9"))
        pal.setColor(QPalette.ColorRole.WindowText, QColor("#0F172A"))
        pal.setColor(QPalette.ColorRole.Base, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#F8FAFC"))
        pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#0F172A"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#0F172A"))
        pal.setColor(QPalette.ColorRole.Button, QColor("#E2E8F0"))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor("#0F172A"))
        pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#0284C7"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#64748B"))
    else:
        pal.setColor(QPalette.ColorRole.Window, QColor("#09090B"))
        pal.setColor(QPalette.ColorRole.WindowText, QColor("#F4F4F5"))
        pal.setColor(QPalette.ColorRole.Base, QColor("#0E0E10"))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#151518"))
        pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#18181B"))
        pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#F4F4F5"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#F4F4F5"))
        pal.setColor(QPalette.ColorRole.Button, QColor("#1C1C20"))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor("#F4F4F5"))
        pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#E6DE00"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#09090B"))
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#71717A"))
    return pal


def apply_theme(theme: str | None, app: QApplication | None = None) -> str:
    """Apply dark or light QPalette + QSS stylesheet to the active QApplication."""
    normalized = normalize_theme_name(theme)
    target_app = app or QApplication.instance()
    if isinstance(target_app, QApplication):
        target_app.setPalette(build_palette(normalized))
        target_app.setStyleSheet(get_theme_qss(normalized))
    return normalized
