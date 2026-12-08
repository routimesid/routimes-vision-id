"""Home Screen launcher displayed on load to choose Vision Timing or Photo Tagging."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from timing_studio.persistence import (
    CheckpointRepository,
    DatabaseManager,
    PhotoRepository,
    PhotoSessionRepository,
    RaceLogRepository,
    RunnerRepository,
    SettingsRepository,
)
from timing_studio.ui.theme import monospace_font


def _make_stat_pill(title: str, initial: str = "0") -> tuple[QFrame, QLabel]:
    frame = QFrame()
    frame.setProperty("role", "statPill")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(12, 8, 12, 8)
    lay.setSpacing(2)
    val_lbl = QLabel(initial)
    val_font = monospace_font(13)
    val_font.setBold(True)
    val_lbl.setFont(val_font)
    key_lbl = QLabel(title)
    key_lbl.setProperty("muted", "true")
    key_font = QFont()
    key_font.setPointSize(8)
    key_lbl.setFont(key_font)
    lay.addWidget(val_lbl)
    lay.addWidget(key_lbl)
    return frame, val_lbl


class HomeScreen(QWidget):
    """Launcher page allowing operators to pick Vision Timing or Photo Tagging."""

    open_vision_timing = Signal()
    open_photo_tagging = Signal()
    resume_last_photo_session = Signal(int)
    open_settings_requested = Signal()
    theme_toggle_requested = Signal(bool)  # checked -> light mode
    import_runners_csv_requested = Signal()
    backup_db_requested = Signal()

    def __init__(self, db: DatabaseManager, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._last_session_id: int | None = None
        self._build_ui()
        self.refresh_stats()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- Top Header Bar ---
        header = QFrame()
        header.setProperty("role", "headerBar")
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(24, 14, 24, 14)
        h_lay.setSpacing(12)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(2)
        title_lbl = QLabel("ROUTIMES VISION ID")
        t_font = QFont()
        t_font.setPointSize(14)
        t_font.setBold(True)
        title_lbl.setFont(t_font)
        sub_lbl = QLabel("Vision-Based Race Timing, Broadcast AR & Offline Photo Tagging Suite")
        sub_lbl.setProperty("muted", "true")
        brand_col.addWidget(title_lbl)
        brand_col.addWidget(sub_lbl)
        h_lay.addLayout(brand_col, 1)

        self.dict_status_lbl = QLabel("Dict: -")
        self.dict_status_lbl.setProperty("muted", "true")
        self.dict_status_lbl.setFont(monospace_font(9))
        h_lay.addWidget(self.dict_status_lbl)

        self.settings_btn = QPushButton("Settings...")
        self.settings_btn.clicked.connect(self.open_settings_requested.emit)
        h_lay.addWidget(self.settings_btn)

        self.theme_btn = QPushButton("Theme: Dark")
        self.theme_btn.setCheckable(True)
        self.theme_btn.setToolTip("Toggle Dark / Light theme")
        self.theme_btn.toggled.connect(self.theme_toggle_requested.emit)
        h_lay.addWidget(self.theme_btn)
        root.addWidget(header)

        # --- Center Content ---
        center_wrap = QWidget()
        c_lay = QVBoxLayout(center_wrap)
        c_lay.setContentsMargins(36, 36, 36, 28)
        c_lay.setSpacing(20)
        c_lay.addStretch(1)

        heading = QLabel("Pilih Mode Kerja")
        hd_font = QFont()
        hd_font.setPointSize(20)
        hd_font.setBold(True)
        heading.setFont(hd_font)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lead = QLabel(
            "Kedua modul berbagi database pelari, checkpoint, profil CV, dan kamus marker 6x6 yang sama."
        )
        lead.setProperty("muted", "true")
        lead.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lead.setWordWrap(True)

        c_lay.addWidget(heading)
        c_lay.addWidget(lead)
        c_lay.addSpacing(8)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(24)
        cards_row.addStretch(1)

        # Card 1: Vision Timing
        self.timing_card = QFrame()
        self.timing_card.setProperty("role", "heroCard")
        self.timing_card.setMinimumWidth(380)
        self.timing_card.setMaximumWidth(500)
        self.timing_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tc = QVBoxLayout(self.timing_card)
        tc.setContentsMargins(24, 24, 24, 24)
        tc.setSpacing(14)

        t_badge_row = QHBoxLayout()
        t_badge = QLabel("LIVE & VIDEO TIMING")
        t_badge.setProperty("role", "badgeCyan")
        t_badge_row.addWidget(t_badge)
        t_badge_row.addStretch(1)
        tc.addLayout(t_badge_row)

        t_title = QLabel("Vision Timing")
        card_font = QFont()
        card_font.setPointSize(16)
        card_font.setBold(True)
        t_title.setFont(card_font)
        tc.addWidget(t_title)

        t_desc = QLabel(
            "Pencatatan waktu lintasan real-time dari kamera, video rekaman, atau gambar "
            "dengan virtual gate, AR broadcast overlay, audio cue, dan snapshot otomatis."
        )
        t_desc.setWordWrap(True)
        t_desc.setProperty("muted", "true")
        tc.addWidget(t_desc)

        t_stats = QHBoxLayout()
        t_stats.setSpacing(10)
        p_run, self.lbl_runners = _make_stat_pill("Runners", "0")
        p_log, self.lbl_logs = _make_stat_pill("Race Logs", "0")
        p_cp, self.lbl_cps = _make_stat_pill("Checkpoints", "0")
        t_stats.addWidget(p_run)
        t_stats.addWidget(p_log)
        t_stats.addWidget(p_cp)
        tc.addLayout(t_stats)

        self.lbl_active_cp = QLabel("Active CP: -")
        self.lbl_active_cp.setProperty("muted", "true")
        tc.addWidget(self.lbl_active_cp)

        t_bullets = QLabel(
            "• Dual-pass adaptive/Otsu marker detector + tracking debounce\n"
            "• Broadcast fullscreen window & perekaman MP4\n"
            "• Manajemen pelari CRUD, CSV import, & generator PNG marker"
        )
        t_bullets.setProperty("muted", "true")
        tc.addWidget(t_bullets)
        tc.addStretch(1)

        self.open_timing_btn = QPushButton("Open Vision Timing  →")
        self.open_timing_btn.setProperty("variant", "primary")
        self.open_timing_btn.setMinimumHeight(40)
        self.open_timing_btn.clicked.connect(self.open_vision_timing.emit)
        tc.addWidget(self.open_timing_btn)

        # Card 2: Photo Tagging
        self.tagging_card = QFrame()
        self.tagging_card.setProperty("role", "heroCard")
        self.tagging_card.setMinimumWidth(380)
        self.tagging_card.setMaximumWidth(500)
        self.tagging_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        pc = QVBoxLayout(self.tagging_card)
        pc.setContentsMargins(24, 24, 24, 24)
        pc.setSpacing(14)

        p_badge_row = QHBoxLayout()
        p_badge = QLabel("BATCH SORTER & CLOUD")
        p_badge.setProperty("role", "badgeGreen")
        p_badge_row.addWidget(p_badge)
        p_badge_row.addStretch(1)
        pc.addLayout(p_badge_row)

        p_title = QLabel("Photo Tagging")
        p_title.setFont(card_font)
        pc.addWidget(p_title)

        p_desc = QLabel(
            "Pindai dan tandai ribuan foto fotografer secara paralel & offline dengan "
            "galeri virtual, kurasi tag manual cepat, ekspor folder per BIB, dan upload ke Google Drive."
        )
        p_desc.setWordWrap(True)
        p_desc.setProperty("muted", "true")
        pc.addWidget(p_desc)

        p_stats = QHBoxLayout()
        p_stats.setSpacing(10)
        p_sess, self.lbl_sessions = _make_stat_pill("Sessions", "0")
        p_pho, self.lbl_photos = _make_stat_pill("Photos", "0")
        p_pct, self.lbl_tagged_pct = _make_stat_pill("Tagged", "0%")
        p_stats.addWidget(p_sess)
        p_stats.addWidget(p_pho)
        p_stats.addWidget(p_pct)
        pc.addLayout(p_stats)

        self.lbl_last_session = QLabel("Last Session: Belum ada sesi")
        self.lbl_last_session.setProperty("muted", "true")
        pc.addWidget(self.lbl_last_session)

        p_bullets = QLabel(
            "• Dual-scale scan paralel + pause/resume & ROI re-scan\n"
            "• Ekspor non-destruktif (Hardlink/Copy), CSV, JSON, & XMP sidecar\n"
            "• Upload resumable ke Google Drive + manifest link per BIB"
        )
        p_bullets.setProperty("muted", "true")
        pc.addWidget(p_bullets)
        pc.addStretch(1)

        p_btn_row = QHBoxLayout()
        p_btn_row.setSpacing(8)
        self.open_tagging_btn = QPushButton("Open Photo Tagging  →")
        self.open_tagging_btn.setProperty("variant", "success")
        self.open_tagging_btn.setMinimumHeight(40)
        self.open_tagging_btn.clicked.connect(self.open_photo_tagging.emit)
        p_btn_row.addWidget(self.open_tagging_btn, 1)

        self.resume_session_btn = QPushButton("Resume Last")
        self.resume_session_btn.setMinimumHeight(40)
        self.resume_session_btn.setVisible(False)
        self.resume_session_btn.clicked.connect(self._on_resume_last)
        p_btn_row.addWidget(self.resume_session_btn)
        pc.addLayout(p_btn_row)

        cards_row.addWidget(self.timing_card)
        cards_row.addWidget(self.tagging_card)
        cards_row.addStretch(1)
        c_lay.addLayout(cards_row)
        c_lay.addStretch(2)
        root.addWidget(center_wrap, 1)

        # --- Footer Utility Bar ---
        footer = QFrame()
        footer.setProperty("role", "footerBar")
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(24, 10, 24, 10)
        f_lay.setSpacing(10)

        self.import_csv_btn = QPushButton("Import Runners CSV...")
        self.import_csv_btn.clicked.connect(self.import_runners_csv_requested.emit)
        self.backup_btn = QPushButton("Backup Database...")
        self.backup_btn.clicked.connect(self.backup_db_requested.emit)
        f_lay.addWidget(self.import_csv_btn)
        f_lay.addWidget(self.backup_btn)
        f_lay.addStretch(1)

        self.db_path_lbl = QLabel(f"SQLite: {self.db.db_path.name}")
        self.db_path_lbl.setToolTip(str(self.db.db_path))
        self.db_path_lbl.setProperty("muted", "true")
        self.db_path_lbl.setFont(monospace_font(9))
        f_lay.addWidget(self.db_path_lbl)
        root.addWidget(footer)

    def _on_resume_last(self) -> None:
        if self._last_session_id is not None:
            self.resume_last_photo_session.emit(self._last_session_id)

    def sync_theme_button(self, theme: str) -> None:
        is_light = theme == "light"
        self.theme_btn.blockSignals(True)
        self.theme_btn.setChecked(is_light)
        self.theme_btn.setText("Theme: Light" if is_light else "Theme: Dark")
        self.theme_btn.blockSignals(False)

    def refresh_stats(self, dict_count: int | None = None) -> None:
        """Reload live summary metrics from SQLite without touching camera or images."""
        runner_count = len(RunnerRepository(self.db).list_all())
        cps = CheckpointRepository(self.db).list_all()
        active_cp = CheckpointRepository(self.db).get_active()
        log_count = len(RaceLogRepository(self.db).list_logs())

        self.lbl_runners.setText(f"{runner_count:,}")
        self.lbl_logs.setText(f"{log_count:,}")
        self.lbl_cps.setText(f"{len(cps):,}")
        self.lbl_active_cp.setText(
            f"Active CP: {active_cp.name} ({active_cp.distance_km:.1f} km)"
        )

        sess_repo = PhotoSessionRepository(self.db)
        sessions = sess_repo.list_all()
        p_stats = PhotoRepository(self.db).get_session_stats(None)
        self.lbl_sessions.setText(f"{len(sessions):,}")
        self.lbl_photos.setText(f"{p_stats.total_photos:,}")
        if p_stats.total_photos > 0:
            pct = int(round((p_stats.tagged_photos / p_stats.total_photos) * 100))
        else:
            pct = 0
        self.lbl_tagged_pct.setText(f"{pct}%")

        latest = sessions[0] if sessions else None
        if latest is not None and latest.id is not None:
            self._last_session_id = latest.id
            self.lbl_last_session.setText(f"Last Session: {latest.name}")
            self.resume_session_btn.setVisible(True)
            self.resume_session_btn.setToolTip(f"Buka kembali sesi '{latest.name}'")
        else:
            self._last_session_id = None
            self.lbl_last_session.setText("Last Session: Belum ada sesi")
            self.resume_session_btn.setVisible(False)

        paths = SettingsRepository(self.db).load_paths()
        dict_ok = bool(paths.dict_path and Path(paths.dict_path).is_file())
        if dict_count is not None and dict_count > 0:
            self.dict_status_lbl.setText(f"Dict: {dict_count:,} codes")
        elif dict_ok:
            self.dict_status_lbl.setText(f"Dict: {Path(paths.dict_path).name}")
        else:
            self.dict_status_lbl.setText("Dict: Missing!")
        size_kb = self.db.file_size_bytes() / 1024.0
        self.db_path_lbl.setText(f"SQLite: {self.db.db_path.name} ({size_kb:.0f} KB)")
