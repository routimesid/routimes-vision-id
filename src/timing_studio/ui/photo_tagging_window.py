"""Photo Tagging Studio 3-pane workspace with virtual gallery, inspector, export & Drive upload."""

from __future__ import annotations

from pathlib import Path
import cv2
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import (
    Checkpoint,
    CVProfile,
    PhotoFilter,
    PhotoRecord,
    PhotoSession,
    Runner,
)
from timing_studio.persistence import (
    CheckpointRepository,
    DatabaseManager,
    PhotoRepository,
    PhotoSessionRepository,
    ProfileRepository,
    RunnerRepository,
    SettingsRepository,
)
from timing_studio.services import (
    AudioService,
    load_image_bgr_safe,
    resolve_worker_count,
    scan_single_photo,
)
from timing_studio.ui.photo_scan_worker import PhotoScanWorker
from timing_studio.ui.pipeline_worker import bgr_to_qimage
from timing_studio.ui.theme import apply_theme, monospace_font
from timing_studio.ui.widgets.gdrive_upload_dialog import GDriveUploadDialog
from timing_studio.ui.widgets.photo_card_delegate import PhotoCardDelegate
from timing_studio.ui.widgets.photo_export_dialog import PhotoExportDialog
from timing_studio.ui.widgets.photo_grid_model import PhotoGridModel
from timing_studio.ui.widgets.photo_inspector_panel import PhotoInspectorPanel
from timing_studio.ui.widgets.runner_panel import RunnerEditDialog
from timing_studio.ui.widgets.settings_dialog import SettingsDialog
from timing_studio.vision import MarkerDictionary


class _NewSessionDialog(QDialog):
    """Modal dialog for creating a new Photo Tagging folder session."""

    def __init__(
        self,
        checkpoints: list[Checkpoint],
        profiles: list[CVProfile],
        initial_folder: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Buat Sesi Photo Tagging Baru")
        self.resize(500, 290)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.folder_edit = QLineEdit(initial_folder)
        self.folder_edit.setPlaceholderText("Pilih folder sumber foto...")
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse)
        f_row = QHBoxLayout()
        f_row.addWidget(self.folder_edit, 1)
        f_row.addWidget(browse_btn)
        form.addRow("Folder Foto *:", f_row)

        self.name_edit = QLineEdit(Path(initial_folder).name if initial_folder else "")
        self.name_edit.setPlaceholderText("Contoh: CP1 - Fotografer Andi")
        form.addRow("Nama Sesi *:", self.name_edit)

        self.sub_cb = QCheckBox("Sertakan subfolder secara rekursif")
        self.sub_cb.setChecked(True)
        form.addRow("", self.sub_cb)

        self.cp_combo = QComboBox()
        self.cp_combo.addItem("(Tanpa checkpoint)", None)
        for cp in checkpoints:
            self.cp_combo.addItem(f"{cp.name} ({cp.distance_km:.1f} km)", cp.id)
        form.addRow("Checkpoint:", self.cp_combo)

        self.prof_combo = QComboBox()
        for prof in profiles:
            self.prof_combo.addItem(prof.name, prof.id)
        form.addRow("Profil CV:", self.prof_combo)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Balanced — 2048px + Deep Fallback (Disarankan)", (2048, True))
        self.mode_combo.addItem("Fast — 1600px tanpa fallback", (1600, False))
        self.mode_combo.addItem("High Accuracy — 3200px + Deep Fallback", (3200, True))
        form.addRow("Mode Scan:", self.mode_combo)

        self.auto_scan_cb = QCheckBox("Langsung mulai scan marker setelah dibuat")
        self.auto_scan_cb.setChecked(True)
        form.addRow("", self.auto_scan_cb)
        layout.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self._validate)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Pilih Folder Foto", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)
            if not self.name_edit.text().strip():
                self.name_edit.setText(Path(folder).name)

    def _validate(self) -> None:
        folder = self.folder_edit.text().strip()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(self, "Folder Tidak Valid", "Pilih folder sumber foto yang ada.")
            return
        if not self.name_edit.text().strip():
            self.name_edit.setText(Path(folder).name or "Photo Session")
        self.accept()

    def build_session(self) -> PhotoSession:
        max_edge, fallback = self.mode_combo.currentData()
        return PhotoSession(
            name=self.name_edit.text().strip(),
            source_dir=self.folder_edit.text().strip(),
            include_subfolders=self.sub_cb.isChecked(),
            checkpoint_id=self.cp_combo.currentData(),
            cv_profile_id=self.prof_combo.currentData(),
            scan_max_edge=int(max_edge),
            deep_fallback=bool(fallback),
        )


class PhotoTaggingWindow(QMainWindow):
    """Offline mass Photo Tagging, virtual gallery curation, export & Google Drive upload."""

    home_requested = Signal()
    theme_changed = Signal(str)
    settings_updated = Signal()

    _FILTER_DEFS: tuple[tuple[str, str], ...] = (
        ("all", "All Photos"),
        ("tagged", "Tagged (BIB)"),
        ("unknown", "Unknown Marker"),
        ("untagged", "Untagged (0)"),
        ("multi", "Multi-Runner"),
        ("verified", "Verified"),
        ("flagged", "Flagged"),
        ("rejected", "Rejected"),
        ("pending", "Pending Scan"),
        ("error", "Errors"),
        ("missing", "Missing Files"),
    )

    def __init__(
        self,
        db: DatabaseManager,
        parent=None,
        *,
        show_home_button: bool = False,
        shared_dictionary: MarkerDictionary | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self._show_home_button = bool(show_home_button)
        self.setWindowTitle("ROUTIMES VISION ID — Photo Tagging")
        self.resize(1460, 880)

        self.settings_repo = SettingsRepository(db)
        self.profile_repo = ProfileRepository(db)
        self.cp_repo = CheckpointRepository(db)
        self.runner_repo = RunnerRepository(db)
        self.session_repo = PhotoSessionRepository(db)
        self.photo_repo = PhotoRepository(db)
        self.audio_service = AudioService()

        self.paths_cfg = self.settings_repo.load_paths()
        self.pt_cfg = self.settings_repo.load_photo_tagging()
        self.dictionary = (
            shared_dictionary
            if shared_dictionary is not None
            else self._load_dictionary(self.paths_cfg.dict_path)
        )
        self._runners_list: list[Runner] = []
        self._runners_by_marker: dict[int, Runner] = {}
        self._runners_by_bib: dict[str, Runner] = {}

        self._active_session: PhotoSession | None = None
        self._active_filter_status: str = "all"
        self._scan_worker: PhotoScanWorker | None = None
        self._theme: str = str(self.settings_repo.get_ui_state().get("theme", "dark"))

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self._reload_gallery)

        self._build_ui()
        self._reload_runners_cache()
        self._reload_cv_profiles_combo()
        self._reload_sessions_combo(
            select_id=self.settings_repo.get_ui_state().get("last_photo_session_id")
        )
        self.sync_theme_button(self._theme)

    def _load_dictionary(self, path: str) -> MarkerDictionary:
        if path and Path(path).is_file():
            try:
                return MarkerDictionary.from_json(path)
            except Exception:
                pass
        return MarkerDictionary([], source_path=path)

    def _build_ui(self) -> None:
        # --- Toolbar ---
        tb = QToolBar("Photo Tagging Toolbar")
        tb.setObjectName("PhotoTaggingToolBar")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.tb_home_btn: QPushButton | None = None
        if self._show_home_button:
            self.tb_home_btn = QPushButton("← Home")
            self.tb_home_btn.setToolTip("Kembali ke Home Screen")
            self.tb_home_btn.clicked.connect(self.home_requested.emit)
            tb.addWidget(self.tb_home_btn)
            tb.addSeparator()

        self.tb_new_sess_btn = QPushButton("New Session...")
        self.tb_new_sess_btn.setProperty("variant", "primary")
        self.tb_new_sess_btn.clicked.connect(self._create_new_session)
        self.tb_sync_btn = QPushButton("Sync Folder")
        self.tb_sync_btn.setToolTip("Cek foto baru / berubah secara inkremental")
        self.tb_sync_btn.clicked.connect(self._sync_active_folder)
        tb.addWidget(self.tb_new_sess_btn)
        tb.addWidget(self.tb_sync_btn)
        tb.addSeparator()

        self.tb_scan_btn = QPushButton("Scan Pending")
        self.tb_scan_btn.setProperty("variant", "success")
        self.tb_scan_btn.clicked.connect(self._start_scan_pending)
        self.tb_pause_btn = QPushButton("Pause")
        self.tb_pause_btn.setCheckable(True)
        self.tb_pause_btn.setEnabled(False)
        self.tb_pause_btn.toggled.connect(self._toggle_pause_scan)
        self.tb_stop_btn = QPushButton("Stop")
        self.tb_stop_btn.setEnabled(False)
        self.tb_stop_btn.clicked.connect(self._stop_scan)
        self.tb_deep_btn = QPushButton("Deep Scan Untagged")
        self.tb_deep_btn.setToolTip("Pindai ulang foto 0-marker di resolusi tinggi + tile 2x2")
        self.tb_deep_btn.clicked.connect(self._start_deep_scan_untagged)
        tb.addWidget(self.tb_scan_btn)
        tb.addWidget(self.tb_pause_btn)
        tb.addWidget(self.tb_stop_btn)
        tb.addWidget(self.tb_deep_btn)
        tb.addSeparator()

        self.tb_progress = QProgressBar()
        self.tb_progress.setFixedWidth(160)
        self.tb_progress.setRange(0, 100)
        self.tb_progress.setValue(0)
        self.tb_progress.setVisible(False)
        tb.addWidget(self.tb_progress)

        self.tb_relink_btn = QPushButton("Re-link Runners")
        self.tb_relink_btn.setToolTip("Cocokkan ulang marker_id ke database pelari terbaru")
        self.tb_relink_btn.clicked.connect(self._relink_runners)
        self.tb_export_btn = QPushButton("Export...")
        self.tb_export_btn.setProperty("variant", "primary")
        self.tb_export_btn.clicked.connect(self._open_export_dialog)
        self.tb_gdrive_btn = QPushButton("Upload to Drive...")
        self.tb_gdrive_btn.setProperty("variant", "success")
        self.tb_gdrive_btn.clicked.connect(lambda: self._open_gdrive_dialog())
        tb.addWidget(self.tb_relink_btn)
        tb.addWidget(self.tb_export_btn)
        tb.addWidget(self.tb_gdrive_btn)
        tb.addSeparator()

        self.tb_settings_btn = QPushButton("Settings...")
        self.tb_settings_btn.clicked.connect(lambda: self._open_settings())
        self.tb_theme_btn = QPushButton("Theme: Dark")
        self.tb_theme_btn.setCheckable(True)
        self.tb_theme_btn.toggled.connect(self._on_theme_toggled)
        tb.addWidget(self.tb_settings_btn)
        tb.addWidget(self.tb_theme_btn)

        # --- Central 3-Pane Splitter ---
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.setCentralWidget(self.splitter)

        # LEFT PANE: Session, Search, Filters, Scan Settings
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setMinimumWidth(240)
        left_scroll.setMaximumWidth(340)
        left_container = QWidget()
        l_lay = QVBoxLayout(left_container)
        l_lay.setContentsMargins(8, 8, 8, 8)
        l_lay.setSpacing(8)

        sess_box = QGroupBox("Photo Session / Album")
        sb = QVBoxLayout(sess_box)
        self.sess_combo = QComboBox()
        self.sess_combo.currentIndexChanged.connect(self._on_session_changed)
        sb.addWidget(self.sess_combo)
        self.sess_dir_lbl = QLabel("Belum ada sesi")
        self.sess_dir_lbl.setWordWrap(True)
        self.sess_dir_lbl.setProperty("muted", "true")
        sb.addWidget(self.sess_dir_lbl)

        s_btns = QHBoxLayout()
        self.relocate_btn = QPushButton("Relocate...")
        self.relocate_btn.clicked.connect(self._relocate_session_folder)
        self.del_sess_btn = QPushButton("Delete")
        self.del_sess_btn.setProperty("variant", "danger")
        self.del_sess_btn.clicked.connect(self._delete_active_session)
        s_btns.addWidget(self.relocate_btn)
        s_btns.addWidget(self.del_sess_btn)
        sb.addLayout(s_btns)

        self.open_captures_btn = QPushButton("Open Timing Captures")
        self.open_captures_btn.setToolTip("Buat/buka sesi dari folder snapshot Vision Timing")
        self.open_captures_btn.clicked.connect(self._open_timing_captures_session)
        sb.addWidget(self.open_captures_btn)
        l_lay.addWidget(sess_box)

        search_box = QGroupBox("Pencarian & Filter")
        fb = QVBoxLayout(search_box)
        fb.setSpacing(5)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("BIB, Nama, #Marker, File (koma = multi)")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda: self._search_timer.start())
        fb.addWidget(self.search_edit)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self._filter_buttons: dict[str, QPushButton] = {}
        for key, label in self._FILTER_DEFS:
            btn = QPushButton(f"{label}  (0)")
            btn.setCheckable(True)
            btn.setProperty("role", "filterBtn")
            if key == "all":
                btn.setChecked(True)
            btn.clicked.connect(lambda _chk, k=key: self._set_filter_status(k))
            self.filter_group.addButton(btn)
            self._filter_buttons[key] = btn
            fb.addWidget(btn)

        cat_form = QFormLayout()
        self.cat_combo = QComboBox()
        self.cat_combo.addItem("Semua Kategori", "")
        self.cat_combo.currentIndexChanged.connect(self._reload_gallery)
        cat_form.addRow("Kategori:", self.cat_combo)

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("EXIF Time (Terlama)", "captured_asc")
        self.sort_combo.addItem("EXIF Time (Terbaru)", "captured_desc")
        self.sort_combo.addItem("Filename (A → Z)", "name_asc")
        self.sort_combo.addItem("Filename (Z → A)", "name_desc")
        self.sort_combo.addItem("Jumlah Tag Terbanyak", "tags_desc")
        self.sort_combo.addItem("Hamming Distance Tertinggi", "hamming_desc")
        self.sort_combo.currentIndexChanged.connect(self._reload_gallery)
        cat_form.addRow("Urutkan:", self.sort_combo)
        fb.addLayout(cat_form)
        l_lay.addWidget(search_box)

        scan_box = QGroupBox("Pengaturan Scan")
        sc_form = QFormLayout(scan_box)
        self.profile_combo = QComboBox()
        sc_form.addRow("CV Profile:", self.profile_combo)

        self.scale_combo = QComboBox()
        self.scale_combo.addItem("Fast (1600px)", (1600, False))
        self.scale_combo.addItem("Balanced (2048px + Fallback)", (2048, True))
        self.scale_combo.addItem("Deep (3200px + Fallback)", (3200, True))
        self.scale_combo.setCurrentIndex(1)
        sc_form.addRow("Resolusi:", self.scale_combo)

        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(0, 16)
        self.workers_spin.setSpecialValueText(f"Auto ({resolve_worker_count(0)})")
        self.workers_spin.setValue(self.pt_cfg.max_workers)
        self.workers_spin.valueChanged.connect(self._save_workers_pref)
        sc_form.addRow("Threads:", self.workers_spin)

        self.rescan_all_btn = QPushButton("Reset & Scan Ulang Semua")
        self.rescan_all_btn.clicked.connect(self._reset_and_rescan_all)
        sc_form.addRow(self.rescan_all_btn)
        l_lay.addWidget(scan_box)
        l_lay.addStretch(1)
        left_scroll.setWidget(left_container)

        # CENTER PANE: Virtual Gallery Grid
        center_widget = QWidget()
        c_lay = QVBoxLayout(center_widget)
        c_lay.setContentsMargins(6, 6, 6, 6)
        c_lay.setSpacing(6)

        bar = QHBoxLayout()
        self.gallery_info_lbl = QLabel("0 foto ditampilkan")
        self.gallery_info_lbl.setFont(monospace_font(9))
        bar.addWidget(self.gallery_info_lbl, 1)

        self.sel_all_btn = QPushButton("Select All")
        self.sel_all_btn.clicked.connect(lambda: self.gallery_view.selectAll())
        bar.addWidget(self.sel_all_btn)

        bar.addWidget(QLabel("Ukuran:"))
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(140, 280)
        self.size_slider.setValue(196)
        self.size_slider.setFixedWidth(120)
        self.size_slider.valueChanged.connect(self._on_card_size_changed)
        bar.addWidget(self.size_slider)
        c_lay.addLayout(bar)

        self.grid_model = PhotoGridModel(cache_dir=self.paths_cfg.photo_cache_dir, parent=self)
        self.card_delegate = PhotoCardDelegate(card_width=196, parent=self)

        self.gallery_view = QListView()
        self.gallery_view.setModel(self.grid_model)
        self.gallery_view.setItemDelegate(self.card_delegate)
        self.gallery_view.setViewMode(QListView.ViewMode.IconMode)
        self.gallery_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.gallery_view.setLayoutMode(QListView.LayoutMode.Batched)
        self.gallery_view.setBatchSize(60)
        self.gallery_view.setUniformItemSizes(True)
        self.gallery_view.setMovement(QListView.Movement.Static)
        self.gallery_view.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self.gallery_view.setMouseTracking(True)
        self.gallery_view.setSpacing(4)
        self.gallery_view.setGridSize(self.card_delegate.card_size() + QSize(4, 4))
        self.gallery_view.selectionModel().selectionChanged.connect(self._on_selection_changed)
        c_lay.addWidget(self.gallery_view, 1)

        # RIGHT PANE: Inspector & Manual Tagging
        self.inspector = PhotoInspectorPanel()
        self.inspector.setMinimumWidth(340)
        self.inspector.add_manual_tag_requested.connect(self._on_add_manual_tag)
        self.inspector.remove_tag_requested.connect(self._on_remove_tag)
        self.inspector.toggle_tag_verified_requested.connect(self._on_toggle_tag_verified)
        self.inspector.assign_unknown_marker_requested.connect(self._on_assign_unknown_marker)
        self.inspector.review_status_requested.connect(self._on_set_review_status)
        self.inspector.rescan_deep_requested.connect(self._on_rescan_single_deep)
        self.inspector.rescan_roi_requested.connect(self._on_rescan_single_roi)

        self.splitter.addWidget(left_scroll)
        self.splitter.addWidget(center_widget)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 2)
        self.splitter.setSizes([270, 740, 440])

        # --- Status Bar ---
        sb_bar = QStatusBar()
        self.setStatusBar(sb_bar)
        self.status_left = QLabel("Idle — buat atau pilih Photo Session.")
        self.status_right = QLabel("")
        self.status_right.setFont(monospace_font(9))
        sb_bar.addWidget(self.status_left, 1)
        sb_bar.addPermanentWidget(self.status_right)
        self._update_status_right()

    # --- Theme & Shared State ---
    def sync_theme_button(self, theme: str) -> None:
        is_light = theme == "light"
        self._theme = "light" if is_light else "dark"
        self.tb_theme_btn.blockSignals(True)
        self.tb_theme_btn.setChecked(is_light)
        self.tb_theme_btn.setText("Theme: Light" if is_light else "Theme: Dark")
        self.tb_theme_btn.blockSignals(False)
        self.gallery_view.viewport().update()

    def _on_theme_toggled(self, checked: bool) -> None:
        normalized = apply_theme("light" if checked else "dark")
        self.sync_theme_button(normalized)
        self.settings_repo.set_ui_state("theme", normalized)
        self.theme_changed.emit(normalized)

    def reload_shared_state(self, shared_dictionary: MarkerDictionary | None = None) -> None:
        new_paths = self.settings_repo.load_paths()
        dict_changed = new_paths.dict_path != self.paths_cfg.dict_path
        self.paths_cfg = new_paths
        self.pt_cfg = self.settings_repo.load_photo_tagging()
        self.grid_model.set_cache_dir(self.paths_cfg.photo_cache_dir)
        if shared_dictionary is not None:
            self.dictionary = shared_dictionary
        elif dict_changed:
            self.dictionary = self._load_dictionary(self.paths_cfg.dict_path)
        self._reload_runners_cache()
        self._reload_cv_profiles_combo()
        self._update_status_right()
        if self._active_session is not None:
            self._refresh_stats_and_categories()

    def _reload_runners_cache(self) -> None:
        self._runners_list = self.runner_repo.list_all()
        self._runners_by_marker = {r.marker_id: r for r in self._runners_list}
        self._runners_by_bib = {r.bib.strip().lower(): r for r in self._runners_list}
        self.inspector.set_runners_for_autocomplete(self._runners_list)

    def _reload_cv_profiles_combo(self) -> None:
        cur = self.profile_combo.currentData()
        profiles = self.profile_repo.list_all()
        active_prof = self.profile_repo.get_active()
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for p in profiles:
            self.profile_combo.addItem(p.name, p.id)
        target_id = cur if cur is not None else active_prof.id
        idx = self.profile_combo.findData(target_id)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
        self.profile_combo.blockSignals(False)

    def _selected_cv_profile(self) -> CVProfile:
        pid = self.profile_combo.currentData()
        if pid is not None:
            prof = self.profile_repo.get_by_id(int(pid))
            if prof is not None:
                return prof
        return self.profile_repo.get_active()

    def _save_workers_pref(self, val: int) -> None:
        self.pt_cfg.max_workers = int(val)
        self.settings_repo.save_photo_tagging(self.pt_cfg)

    def _update_status_right(self) -> None:
        self.status_right.setText(
            f"Runners: {len(self._runners_list):,} | Dict: {len(self.dictionary):,} codes | "
            f"SQLite: {self.db.db_path.name}"
        )

    # --- Sessions ---
    def select_session(self, session_id: int) -> None:
        idx = self.sess_combo.findData(int(session_id))
        if idx >= 0:
            self.sess_combo.setCurrentIndex(idx)

    def _reload_sessions_combo(self, select_id: int | None = None) -> None:
        sessions = self.session_repo.list_all()
        self.sess_combo.blockSignals(True)
        self.sess_combo.clear()
        for s in sessions:
            self.sess_combo.addItem(s.name, s.id)
        if select_id is not None:
            idx = self.sess_combo.findData(int(select_id))
            if idx >= 0:
                self.sess_combo.setCurrentIndex(idx)
        self.sess_combo.blockSignals(False)
        self._on_session_changed()

    def _on_session_changed(self) -> None:
        sid = self.sess_combo.currentData()
        if sid is None:
            self._active_session = None
            self.sess_dir_lbl.setText("Belum ada sesi — klik 'New Session...'")
            self.grid_model.set_photos([])
            self.inspector.set_photo(None, None, 0)
            self._update_filter_badges_empty()
            self._update_action_enabled()
            self.gallery_info_lbl.setText("0 foto ditampilkan")
            return

        sess = self.session_repo.get_by_id(int(sid))
        self._active_session = sess
        if sess is None:
            return
        self.settings_repo.set_ui_state("last_photo_session_id", sess.id)
        exists_tag = "" if Path(sess.source_dir).is_dir() else "  [FOLDER HILANG]"
        self.sess_dir_lbl.setText(f"{sess.source_dir}{exists_tag}")
        self.sess_dir_lbl.setToolTip(sess.source_dir)

        if sess.cv_profile_id is not None:
            p_idx = self.profile_combo.findData(sess.cv_profile_id)
            if p_idx >= 0:
                self.profile_combo.setCurrentIndex(p_idx)
        s_idx = self.scale_combo.findData((sess.scan_max_edge, sess.deep_fallback))
        if s_idx >= 0:
            self.scale_combo.setCurrentIndex(s_idx)

        self._refresh_stats_and_categories()
        self._reload_gallery()
        self._update_action_enabled()

    def _create_new_session(self, initial_folder: str = "") -> None:
        if self._is_scanning():
            QMessageBox.information(self, "Scan Berjalan", "Hentikan scan aktif terlebih dahulu.")
            return
        dlg = _NewSessionDialog(
            self.cp_repo.list_all(),
            self.profile_repo.list_all(),
            initial_folder=initial_folder if isinstance(initial_folder, str) else "",
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        sess = self.session_repo.create(dlg.build_session())
        assert sess.id is not None
        summary = self.photo_repo.sync_folder_files(
            sess.id, sess.source_dir, include_subfolders=sess.include_subfolders
        )
        self._reload_sessions_combo(select_id=sess.id)
        self.status_left.setText(
            f"Sesi '{sess.name}' dibuat: {summary.added:,} foto ditemukan."
        )
        if dlg.auto_scan_cb.isChecked() and summary.added > 0:
            self._start_scan_pending()

    def create_session_from_folder(
        self,
        name: str,
        source_dir: str | Path,
        *,
        include_subfolders: bool = True,
        auto_scan: bool = False,
    ) -> PhotoSession:
        """Programmatic helper to create & index a photo session (also handy for tests)."""
        sess = self.session_repo.create(
            PhotoSession(
                name=name,
                source_dir=str(source_dir),
                include_subfolders=include_subfolders,
                cv_profile_id=self._selected_cv_profile().id,
            )
        )
        assert sess.id is not None
        self.photo_repo.sync_folder_files(
            sess.id, sess.source_dir, include_subfolders=include_subfolders
        )
        self._reload_sessions_combo(select_id=sess.id)
        if auto_scan:
            self._start_scan_pending()
        return sess

    def _open_timing_captures_session(self) -> None:
        cap_dir = Path(self.paths_cfg.captures_dir)
        if not cap_dir.is_dir():
            QMessageBox.information(
                self,
                "Folder Captures Kosong",
                f"Folder snapshot Vision Timing belum ada:\n{cap_dir}",
            )
            return
        self._create_new_session(initial_folder=str(cap_dir))

    def _sync_active_folder(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        if not Path(self._active_session.source_dir).is_dir():
            QMessageBox.warning(
                self,
                "Folder Tidak Ditemukan",
                f"Folder tidak tersedia:\n{self._active_session.source_dir}\n\n"
                "Gunakan tombol 'Relocate...' jika drive/folder berpindah.",
            )
            return
        summary = self.photo_repo.sync_folder_files(
            self._active_session.id,
            self._active_session.source_dir,
            include_subfolders=self._active_session.include_subfolders,
        )
        self._refresh_stats_and_categories()
        self._reload_gallery()
        self.status_left.setText(
            f"Sync selesai: +{summary.added} baru, {summary.modified} berubah, "
            f"{summary.unchanged} tetap, {summary.missing} hilang."
        )

    def _relocate_session_folder(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        folder = QFileDialog.getExistingDirectory(
            self, "Pilih Lokasi Baru Folder Foto", self._active_session.source_dir
        )
        if not folder:
            return
        count = self.session_repo.relocate_folder(self._active_session.id, folder)
        self._on_session_changed()
        QMessageBox.information(
            self, "Folder Direlokasi", f"Memperbarui path untuk {count:,} foto."
        )

    def _delete_active_session(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        if self._is_scanning():
            QMessageBox.warning(self, "Scan Berjalan", "Hentikan scan sebelum menghapus sesi.")
            return
        ans = QMessageBox.question(
            self,
            "Hapus Sesi Photo Tagging",
            f"Hapus sesi '{self._active_session.name}' dari SQLite?\n"
            "(File foto asli di disk TIDAK akan dihapus.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.session_repo.delete(self._active_session.id)
        self._reload_sessions_combo()

    # --- Filtering & Virtual Gallery ---
    def _set_filter_status(self, key: str) -> None:
        self._active_filter_status = key
        self._reload_gallery()

    def _update_filter_badges_empty(self) -> None:
        for key, label in self._FILTER_DEFS:
            self._filter_buttons[key].setText(f"{label}  (0)")

    def _refresh_stats_and_categories(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            self._update_filter_badges_empty()
            return
        st = self.photo_repo.get_session_stats(self._active_session.id)
        counts = {
            "all": st.total_photos,
            "tagged": st.tagged_photos,
            "unknown": st.unknown_marker_photos,
            "untagged": st.untagged_photos,
            "multi": st.multi_runner_photos,
            "verified": st.verified_photos,
            "flagged": st.flagged_photos,
            "rejected": st.rejected_photos,
            "pending": st.pending_photos,
            "error": st.error_photos,
            "missing": st.missing_photos,
        }
        for key, label in self._FILTER_DEFS:
            self._filter_buttons[key].setText(f"{label}  ({counts.get(key, 0):,})")

        cur_cat = self.cat_combo.currentData() or ""
        cats = self.photo_repo.list_categories(self._active_session.id)
        self.cat_combo.blockSignals(True)
        self.cat_combo.clear()
        self.cat_combo.addItem("Semua Kategori", "")
        for c in cats:
            self.cat_combo.addItem(c, c)
        idx = self.cat_combo.findData(cur_cat)
        if idx >= 0:
            self.cat_combo.setCurrentIndex(idx)
        self.cat_combo.blockSignals(False)

    def _reload_gallery(self, preserve_photo_id: int | None = None) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        if preserve_photo_id is None:
            sel = self._selected_photos()
            if sel and sel[0].id is not None:
                preserve_photo_id = sel[0].id

        flt = PhotoFilter(
            search=self.search_edit.text().strip(),
            status=self._active_filter_status,
            category=str(self.cat_combo.currentData() or ""),
            sort_by=str(self.sort_combo.currentData() or "captured_asc"),
        )
        rows = self.photo_repo.query_photos(self._active_session.id, flt)
        self.grid_model.set_photos(rows)
        self.gallery_info_lbl.setText(f"{len(rows):,} foto ditampilkan")

        if preserve_photo_id is not None:
            target_row = self.grid_model.row_for_photo_id(preserve_photo_id)
            if target_row >= 0:
                idx = self.grid_model.index(target_row, 0)
                self.gallery_view.setCurrentIndex(idx)
                return
        if rows:
            self.gallery_view.setCurrentIndex(self.grid_model.index(0, 0))
        else:
            self.inspector.set_photo(None, None, 0)

    def _on_card_size_changed(self, value: int) -> None:
        self.card_delegate.set_card_width(value)
        self.gallery_view.setGridSize(self.card_delegate.card_size() + QSize(4, 4))
        self.gallery_view.doItemsLayout()

    def _selected_photos(self) -> list[PhotoRecord]:
        indexes = self.gallery_view.selectionModel().selectedIndexes()
        out: list[PhotoRecord] = []
        for idx in sorted(indexes, key=lambda x: x.row()):
            rec = self.grid_model.photo_at(idx.row())
            if rec is not None:
                out.append(rec)
        return out

    def _load_preview_qimage(self, path: str, max_edge: int = 1600) -> QImage | None:
        try:
            img, _ = load_image_bgr_safe(path, apply_exif=True)
            h, w = img.shape[:2]
            long_e = max(h, w, 1)
            if long_e > max_edge:
                scale = max_edge / float(long_e)
                img = cv2.resize(
                    img,
                    (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                    interpolation=cv2.INTER_AREA,
                )
            return bgr_to_qimage(img)
        except Exception:
            return None

    def _on_selection_changed(self) -> None:
        selected = self._selected_photos()
        if not selected:
            cur_idx = self.gallery_view.currentIndex()
            rec = self.grid_model.photo_at(cur_idx.row()) if cur_idx.isValid() else None
            if rec is None:
                self.inspector.set_photo(None, None, 0)
                return
            selected = [rec]
        primary = selected[0]
        fresh = self.photo_repo.get_by_id(primary.id) if primary.id is not None else primary
        if fresh is None:
            fresh = primary
        preview_img = (
            self._load_preview_qimage(fresh.file_path)
            if fresh.scan_status != "missing" and Path(fresh.file_path).is_file()
            else None
        )
        self.inspector.set_photo(fresh, preview_img, selected_count=len(selected))

    # --- Batch Scanning ---
    def _is_scanning(self) -> bool:
        return self._scan_worker is not None and self._scan_worker.isRunning()

    def _update_action_enabled(self) -> None:
        has_sess = self._active_session is not None
        scanning = self._is_scanning()
        self.tb_sync_btn.setEnabled(has_sess and not scanning)
        self.tb_scan_btn.setEnabled(has_sess and not scanning)
        self.tb_deep_btn.setEnabled(has_sess and not scanning)
        self.tb_pause_btn.setEnabled(scanning)
        self.tb_stop_btn.setEnabled(scanning)
        self.tb_relink_btn.setEnabled(has_sess and not scanning)
        self.tb_export_btn.setEnabled(has_sess and not scanning)
        self.rescan_all_btn.setEnabled(has_sess and not scanning)
        self.relocate_btn.setEnabled(has_sess and not scanning)
        self.del_sess_btn.setEnabled(has_sess and not scanning)
        self.sess_combo.setEnabled(not scanning)
        self.tb_progress.setVisible(scanning)

    def _launch_scan_worker(self, photos: list[PhotoRecord], force_deep: bool = False) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        if not photos:
            self.status_left.setText("Tidak ada foto yang perlu dipindai.")
            return
        if len(self.dictionary) == 0:
            QMessageBox.warning(
                self,
                "Dictionary Kosong",
                "dict_6x6.json belum dimuat. Periksa path dictionary di Settings.",
            )
            return

        max_edge, deep_fb = self.scale_combo.currentData() or (2048, True)
        profile = self._selected_cv_profile()
        self._active_session.cv_profile_id = profile.id
        self._active_session.scan_max_edge = int(max_edge)
        self._active_session.deep_fallback = bool(deep_fb)
        self.session_repo.update(self._active_session)

        self.tb_progress.setRange(0, len(photos))
        self.tb_progress.setValue(0)
        self.tb_pause_btn.blockSignals(True)
        self.tb_pause_btn.setChecked(False)
        self.tb_pause_btn.setText("Pause")
        self.tb_pause_btn.blockSignals(False)

        self._scan_worker = PhotoScanWorker(
            self.db,
            self._active_session.id,
            photos,
            self.dictionary,
            profile,
            self._runners_by_marker,
            self.paths_cfg.photo_cache_dir,
            max_edge=int(max_edge),
            deep_fallback=bool(deep_fb),
            force_deep=force_deep,
            max_workers=int(self.workers_spin.value()),
            thumb_size_px=self.pt_cfg.thumb_size_px,
            thumb_quality=self.pt_cfg.thumb_quality,
            parent=self,
        )
        self._scan_worker.progress_updated.connect(self._on_scan_progress)
        self._scan_worker.batch_committed.connect(self._on_scan_batch_committed)
        self._scan_worker.finished_summary.connect(self._on_scan_finished)
        self._scan_worker.error_occurred.connect(self._on_scan_error)
        self._scan_worker.start()
        self._update_action_enabled()
        mode_lbl = "Deep Scan" if force_deep else f"Scan ({max_edge}px)"
        self.status_left.setText(
            f"{mode_lbl} dimulai: {len(photos):,} foto ({self._scan_worker.worker_count} threads)..."
        )

    def _start_scan_pending(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        pending = self.photo_repo.list_pending(self._active_session.id, include_errors=True)
        if not pending:
            QMessageBox.information(
                self,
                "Semua Sudah Dipindai",
                "Tidak ada foto pending. Klik 'Sync Folder' jika ada foto baru, atau 'Reset & Scan Ulang Semua'.",
            )
            return
        self._launch_scan_worker(pending, force_deep=False)

    def _start_deep_scan_untagged(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        untagged = self.photo_repo.list_untagged(self._active_session.id)
        if not untagged:
            QMessageBox.information(
                self, "Tidak Ada Foto Untagged", "Semua foto yang sudah dipindai memiliki tag."
            )
            return
        self._launch_scan_worker(untagged, force_deep=True)

    def _reset_and_rescan_all(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        n = self.photo_repo.reset_scan_status(self._active_session.id, only_untagged=False)
        if n > 0:
            pending = self.photo_repo.list_pending(self._active_session.id)
            self._launch_scan_worker(pending, force_deep=False)

    def _toggle_pause_scan(self, paused: bool) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.set_paused(paused)
            self.tb_pause_btn.setText("Resume" if paused else "Pause")
            self.status_left.setText("Scan dijeda (progress sudah tersimpan)." if paused else "Melanjutkan scan...")

    def _stop_scan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_stop()
            self.status_left.setText("Menghentikan scan secara aman...")

    def _on_scan_progress(
        self, done: int, total: int, markers: int, rate: float, fname: str
    ) -> None:
        self.tb_progress.setValue(done)
        rem = max(0, total - done)
        eta_s = int(round(rem / rate)) if rate > 0.05 else 0
        m, s = divmod(eta_s, 60)
        self.status_left.setText(
            f"Scanning {done:,}/{total:,} | Marker: {markers:,} | {rate:.1f} foto/dtk | "
            f"ETA {m:02d}:{s:02d} | {fname}"
        )

    def _on_scan_batch_committed(self, _count: int) -> None:
        self._refresh_stats_and_categories()
        self._reload_gallery()

    def _on_scan_finished(
        self, done: int, total: int, markers: int, errors: int, was_stopped: bool
    ) -> None:
        self._scan_worker = None
        self._update_action_enabled()
        self._refresh_stats_and_categories()
        self._reload_gallery()
        self._on_selection_changed()
        verb = "Scan dihentikan" if was_stopped else "Scan selesai"
        self.status_left.setText(
            f"{verb}: {done:,}/{total:,} foto diproses, {markers:,} marker terdeteksi, {errors:,} error."
        )

    def _on_scan_error(self, err: str) -> None:
        self._scan_worker = None
        self._update_action_enabled()
        QMessageBox.warning(self, "Scan Error", err)

    # --- Manual Tagging & Single-Photo Re-scan ---
    def _resolve_runner_input(self, raw_text: str) -> tuple[str, str, str, int | None, int | None]:
        """Parse 'BIB — Name (Cat)' autocomplete string or plain BIB input."""
        clean = raw_text.strip()
        bib_token = clean.split("—", 1)[0].strip() if "—" in clean else clean
        runner = self._runners_by_bib.get(bib_token.lower())
        if runner is None:
            for r in self._runners_list:
                if r.name.strip().lower() == clean.lower():
                    runner = r
                    break
        if runner is not None:
            return runner.bib, runner.name, runner.category, runner.id, runner.marker_id
        return bib_token, "", "-", None, None

    def _on_add_manual_tag(self, raw_text: str) -> None:
        selected = self._selected_photos()
        if not selected:
            return
        bib, rname, cat, rid, mid = self._resolve_runner_input(raw_text)
        if not bib:
            return
        pids = [p.id for p in selected if p.id is not None]
        self.photo_repo.bulk_add_manual_tag(
            pids, bib=bib, runner_name=rname, category=cat, runner_id=rid, marker_id=mid
        )
        self._after_tag_mutation(pids)

    def _on_remove_tag(self, tag_id: int) -> None:
        selected = self._selected_photos()
        self.photo_repo.remove_tag(tag_id)
        pids = [p.id for p in selected if p.id is not None]
        self._after_tag_mutation(pids)

    def _on_toggle_tag_verified(self, tag_id: int, verified: bool) -> None:
        selected = self._selected_photos()
        self.photo_repo.set_tag_verified(tag_id, verified)
        pids = [p.id for p in selected if p.id is not None]
        self._after_tag_mutation(pids)

    def _on_assign_unknown_marker(self, marker_id: int) -> None:
        dlg = RunnerEditDialog(
            self.runner_repo,
            max_codes=max(1, len(self.dictionary)),
            preset_marker_id=marker_id,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.runner_repo.create(dlg.build_runner())
        except Exception as exc:
            QMessageBox.warning(self, "Error Simpan Runner", str(exc))
            return
        self._reload_runners_cache()
        sid = self._active_session.id if self._active_session else None
        linked = self.photo_repo.relink_runners(sid)
        self._refresh_stats_and_categories()
        self._reload_gallery()
        self._on_selection_changed()
        self._update_status_right()
        self.status_left.setText(
            f"Marker #{marker_id} didaftarkan & {linked:,} tag diperbarui otomatis."
        )

    def _on_set_review_status(self, status: str) -> None:
        selected = self._selected_photos()
        pids = [p.id for p in selected if p.id is not None]
        if not pids:
            return
        self.photo_repo.set_review_status(pids, status)
        self._after_tag_mutation(pids)

    def _after_tag_mutation(self, mutated_ids: list[int]) -> None:
        self._refresh_stats_and_categories()
        for pid in mutated_ids:
            fresh = self.photo_repo.get_by_id(pid)
            if fresh is not None:
                self.grid_model.update_record(fresh)
        if mutated_ids:
            primary = self.photo_repo.get_by_id(mutated_ids[0])
            if primary is not None:
                self.inspector.refresh_tags_only(primary, selected_count=len(mutated_ids))

    def _on_rescan_single_deep(self, photo_id: int) -> None:
        photo = self.photo_repo.get_by_id(photo_id)
        if photo is None:
            return
        item = scan_single_photo(
            photo,
            self.dictionary,
            self._selected_cv_profile(),
            self._runners_by_marker,
            self.paths_cfg.photo_cache_dir,
            force_deep=True,
            thumb_size_px=self.pt_cfg.thumb_size_px,
            thumb_quality=self.pt_cfg.thumb_quality,
        )
        self.photo_repo.commit_scan_batch([item])
        self._after_tag_mutation([photo_id])
        self._on_selection_changed()
        found = len(item.auto_tags or [])
        self.status_left.setText(
            f"Deep Re-scan '{photo.file_name}': {found} marker ({item.scan_ms:.0f} ms)."
        )

    def _on_rescan_single_roi(self, photo_id: int, roi_rect: tuple) -> None:
        photo = self.photo_repo.get_by_id(photo_id)
        if photo is None:
            return
        item = scan_single_photo(
            photo,
            self.dictionary,
            self._selected_cv_profile(),
            self._runners_by_marker,
            self.paths_cfg.photo_cache_dir,
            roi_rect=roi_rect,
            thumb_size_px=self.pt_cfg.thumb_size_px,
            thumb_quality=self.pt_cfg.thumb_quality,
        )
        self.photo_repo.commit_scan_batch([item])
        self._after_tag_mutation([photo_id])
        self._on_selection_changed()
        found = len(item.auto_tags or [])
        self.status_left.setText(
            f"ROI Re-scan '{photo.file_name}': {found} marker ditemukan di ROI ({item.scan_ms:.0f} ms)."
        )

    def _relink_runners(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        self._reload_runners_cache()
        updated = self.photo_repo.relink_runners(self._active_session.id)
        self._refresh_stats_and_categories()
        self._reload_gallery()
        self._on_selection_changed()
        QMessageBox.information(
            self,
            "Re-link Runners Selesai",
            f"Memperbarui {updated:,} tag berdasarkan data pelari terbaru di SQLite.",
        )

    # --- Export, Google Drive Upload & Settings ---
    def _open_export_dialog(self) -> None:
        if self._active_session is None or self._active_session.id is None:
            return
        all_photos = self.photo_repo.list_all_for_export(
            self._active_session.id, exclude_rejected=False
        )
        selected = self._selected_photos()
        dlg = PhotoExportDialog(
            self._active_session,
            all_photos,
            selected,
            self.paths_cfg.photo_exports_dir,
            self,
        )
        dlg.export_finished.connect(self._on_export_finished)
        dlg.upload_to_gdrive_requested.connect(self._open_gdrive_dialog)
        dlg.exec()

    def _on_export_finished(self, dest_dir: str) -> None:
        if self._active_session is not None and self._active_session.id is not None:
            self._active_session.last_export_dir = dest_dir
            self.session_repo.update_last_export_dir(self._active_session.id, dest_dir)
            self.status_left.setText(f"Terakhir diekspor ke: {dest_dir}")

    def _open_gdrive_dialog(self, folder_override: str = "") -> None:
        initial = folder_override or (
            self._active_session.last_export_dir if self._active_session else ""
        )
        suggested_name = self._active_session.name if self._active_session else ""
        sid = self._active_session.id if self._active_session else None
        dlg = GDriveUploadDialog(
            self.db,
            initial_folder=initial,
            session_id=sid,
            suggested_remote_name=suggested_name,
            parent=self,
        )
        dlg.configure_gdrive_requested.connect(lambda: self._open_settings(initial_tab="Google Drive"))
        dlg.exec()

    def _open_settings(self, initial_tab: str = "") -> None:
        dlg = SettingsDialog(
            self.db, self.settings_repo, self.audio_service, len(self.dictionary), self
        )
        if initial_tab:
            dlg.select_tab(initial_tab)
        dlg.settings_applied.connect(self._on_settings_saved)
        dlg.legacy_imported.connect(self._on_settings_saved)
        dlg.exec()

    def _on_settings_saved(self) -> None:
        self.reload_shared_state()
        self.settings_updated.emit()

    # --- Keyboard Shortcuts ---
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        focused = self.focusWidget()
        if isinstance(focused, (QLineEdit, QSpinBox, QComboBox)):
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_T:
            self.inspector.focus_tag_input()
        elif key == Qt.Key.Key_V:
            self._on_set_review_status("verified")
        elif key == Qt.Key.Key_F:
            self._on_set_review_status("flagged")
        elif key == Qt.Key.Key_X:
            self._on_set_review_status("rejected")
        elif key == Qt.Key.Key_Right:
            self._step_selection(1)
        elif key == Qt.Key.Key_Left:
            self._step_selection(-1)
        else:
            super().keyPressEvent(event)

    def _step_selection(self, delta: int) -> None:
        count = self.grid_model.rowCount()
        if count == 0:
            return
        cur = self.gallery_view.currentIndex().row()
        nxt = max(0, min(count - 1, (cur if cur >= 0 else 0) + delta))
        idx = self.grid_model.index(nxt, 0)
        self.gallery_view.setCurrentIndex(idx)
        self.gallery_view.scrollTo(idx)

    # --- Lifecycle ---
    def prepare_leave_to_home(self) -> bool:
        if self._is_scanning():
            ans = QMessageBox.question(
                self,
                "Scan Sedang Berjalan",
                "Proses scan foto masih aktif. Hentikan & simpan progress sebelum kembali ke Home?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False
            self._stop_scan()
            if self._scan_worker is not None:
                self._scan_worker.wait(5000)
                self._scan_worker = None
            self._update_action_enabled()
        return True

    def shutdown(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_stop()
            self._scan_worker.wait(5000)
            self._scan_worker = None
        self.grid_model.shutdown()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.shutdown()
        super().closeEvent(event)
