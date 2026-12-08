"""Application Settings & SQLite Maintenance dialog."""

from __future__ import annotations

from pathlib import Path
import threading
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from timing_studio.domain.models import AudioConfig, GDriveConfig, PathsConfig
from timing_studio.persistence import (
    CheckpointRepository,
    DatabaseManager,
    RaceLogRepository,
    RunnerRepository,
    SettingsRepository,
    import_legacy_runners,
    import_legacy_settings,
    import_legacy_times,
)
from timing_studio.services import (
    AudioService,
    GDriveAuthManager,
    clear_thumbnail_cache,
    default_token_path,
    parse_drive_folder_id,
)
from timing_studio.vision.face_detector import FaceDetectorService


class _GDriveAuthThread(QThread):
    succeeded = Signal(str, str)  # email, display_name
    failed = Signal(str)

    def __init__(self, auth: GDriveAuthManager, secret_path: str, parent=None) -> None:
        super().__init__(parent)
        self.auth = auth
        self.secret_path = secret_path
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            tok = self.auth.authorize_interactive(
                self.secret_path,
                timeout_sec=180.0,
                cancel_event=self.cancel_event,
            )
            self.succeeded.emit(tok.account_email, tok.account_name)
        except Exception as exc:
            self.failed.emit(str(exc))


class _ModelDownloadThread(QThread):
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, dest: str, parent=None) -> None:
        super().__init__(parent)
        self.dest = dest

    def run(self) -> None:
        try:
            out = FaceDetectorService.download_model(self.dest)
            self.finished_ok.emit(str(out))
        except Exception as exc:
            self.failed.emit(str(exc))


class SettingsDialog(QDialog):
    """GUI management for all SQLite paths, audio settings, DB backup, and legacy imports."""

    settings_applied = Signal()
    legacy_imported = Signal()

    def __init__(
        self,
        db: DatabaseManager,
        settings_repo: SettingsRepository,
        audio_service: AudioService,
        dict_count: int = 0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Studio Settings & SQLite Maintenance")
        self.resize(680, 520)
        self.db = db
        self.settings_repo = settings_repo
        self.audio_service = audio_service
        self._dl_thread: _ModelDownloadThread | None = None
        self._gd_auth_thread: _GDriveAuthThread | None = None
        self._gd_auth = GDriveAuthManager(default_token_path(db.db_path))

        paths = settings_repo.load_paths()
        audio = settings_repo.load_audio()
        gdrive = settings_repo.load_gdrive()

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        # --- Tab 1: Paths & Assets ---
        paths_tab = QWidget()
        p_form = QFormLayout(paths_tab)

        self.dict_edit = QLineEdit(paths.dict_path)
        dict_btn = QPushButton("Browse...")
        dict_btn.clicked.connect(lambda: self._browse_file(self.dict_edit, "JSON (*.json)"))
        p_form.addRow("Dictionary JSON:", self._row_with_btn(self.dict_edit, dict_btn))
        p_form.addRow("Loaded Codes:", QLabel(f"{dict_count:,} canonical 6x6 codes"))

        self.model_edit = QLineEdit(paths.face_model_path)
        model_browse = QPushButton("Browse...")
        model_browse.clicked.connect(lambda: self._browse_file(self.model_edit, "TFLite (*.tflite)"))
        self.dl_btn = QPushButton("Download Model")
        self.dl_btn.clicked.connect(self._download_model)
        m_row = QHBoxLayout()
        m_row.addWidget(self.model_edit, 1)
        m_row.addWidget(model_browse)
        m_row.addWidget(self.dl_btn)
        p_form.addRow("Face TFLite Model:", m_row)

        self.captures_edit = QLineEdit(paths.captures_dir)
        cap_btn = QPushButton("Browse...")
        cap_btn.clicked.connect(lambda: self._browse_dir(self.captures_edit))
        p_form.addRow("Captures Folder:", self._row_with_btn(self.captures_edit, cap_btn))

        self.recordings_edit = QLineEdit(paths.recordings_dir)
        rec_btn = QPushButton("Browse...")
        rec_btn.clicked.connect(lambda: self._browse_dir(self.recordings_edit))
        p_form.addRow("Recordings Folder:", self._row_with_btn(self.recordings_edit, rec_btn))

        self.photo_cache_edit = QLineEdit(paths.photo_cache_dir)
        pc_browse = QPushButton("Browse...")
        pc_browse.clicked.connect(lambda: self._browse_dir(self.photo_cache_edit))
        pc_clear = QPushButton("Clear Cache")
        pc_clear.clicked.connect(self._clear_photo_cache)
        pc_row = QHBoxLayout()
        pc_row.addWidget(self.photo_cache_edit, 1)
        pc_row.addWidget(pc_browse)
        pc_row.addWidget(pc_clear)
        p_form.addRow("Photo Thumb Cache:", pc_row)

        self.photo_exports_edit = QLineEdit(paths.photo_exports_dir)
        pe_btn = QPushButton("Browse...")
        pe_btn.clicked.connect(lambda: self._browse_dir(self.photo_exports_edit))
        p_form.addRow("Photo Exports Folder:", self._row_with_btn(self.photo_exports_edit, pe_btn))
        tabs.addTab(paths_tab, "Paths & Models")

        # --- Tab 2: Audio ---
        audio_tab = QWidget()
        a_form = QFormLayout(audio_tab)
        self.beep_cb = QCheckBox("Enable audible crossing cues")
        self.beep_cb.setChecked(audio.beep_enabled)
        a_form.addRow(self.beep_cb)

        self.reg_freq = QSpinBox()
        self.reg_freq.setRange(100, 8000)
        self.reg_freq.setValue(audio.registered_freq_hz)
        a_form.addRow("Registered Runner Freq (Hz):", self.reg_freq)

        self.unk_freq = QSpinBox()
        self.unk_freq.setRange(100, 8000)
        self.unk_freq.setValue(audio.unknown_freq_hz)
        a_form.addRow("Unknown Marker Freq (Hz):", self.unk_freq)

        self.beep_dur = QSpinBox()
        self.beep_dur.setRange(20, 1000)
        self.beep_dur.setValue(audio.beep_duration_ms)
        a_form.addRow("Beep Duration (ms):", self.beep_dur)

        test_row = QHBoxLayout()
        t_reg = QPushButton("Test Registered Cue")
        t_reg.clicked.connect(lambda: self._test_audio(True))
        t_unk = QPushButton("Test Unknown Cue")
        t_unk.clicked.connect(lambda: self._test_audio(False))
        test_row.addWidget(t_reg)
        test_row.addWidget(t_unk)
        a_form.addRow("Test:", test_row)
        tabs.addTab(audio_tab, "Audio Cues")

        # --- Tab 3: SQLite & Legacy Migration ---
        db_tab = QWidget()
        db_layout = QVBoxLayout(db_tab)

        info_box = QGroupBox("SQLite Database")
        info_form = QFormLayout(info_box)
        info_form.addRow("Database File:", QLabel(str(db.db_path)))
        self.db_size_lbl = QLabel(f"{db.file_size_bytes() / 1024:.1f} KB")
        info_form.addRow("File Size:", self.db_size_lbl)
        db_btns = QHBoxLayout()
        backup_btn = QPushButton("Backup Database...")
        backup_btn.clicked.connect(self._backup_db)
        vacuum_btn = QPushButton("Vacuum / Optimize")
        vacuum_btn.clicked.connect(self._vacuum_db)
        db_btns.addWidget(backup_btn)
        db_btns.addWidget(vacuum_btn)
        info_form.addRow(db_btns)
        db_layout.addWidget(info_box)

        leg_box = QGroupBox("Import Legacy JSON Files (Non-Destructive)")
        leg_row = QHBoxLayout(leg_box)
        imp_r = QPushButton("Import runner.json...")
        imp_r.clicked.connect(self._import_runners)
        imp_s = QPushButton("Import settings.json...")
        imp_s.clicked.connect(self._import_settings)
        imp_t = QPushButton("Import times.json...")
        imp_t.clicked.connect(self._import_times)
        leg_row.addWidget(imp_r)
        leg_row.addWidget(imp_s)
        leg_row.addWidget(imp_t)
        db_layout.addWidget(leg_box)
        db_layout.addStretch(1)
        tabs.addTab(db_tab, "Database & Import")

        # --- Tab 4: Google Drive ---
        gd_tab = QWidget()
        gd_layout = QVBoxLayout(gd_tab)

        oauth_box = QGroupBox("OAuth 2.0 Desktop (Scope Minimal: drive.file)")
        gd_form = QFormLayout(oauth_box)

        self.gd_secret_edit = QLineEdit(gdrive.client_secret_path)
        self.gd_secret_edit.setPlaceholderText("Pilih file client_secret.json dari Google Cloud Console...")
        gd_sec_btn = QPushButton("Browse...")
        gd_sec_btn.clicked.connect(lambda: self._browse_file(self.gd_secret_edit, "JSON (*.json)"))
        gd_form.addRow("Client Secret JSON:", self._row_with_btn(self.gd_secret_edit, gd_sec_btn))

        self._gd_email = gdrive.account_email
        self.gd_status_lbl = QLabel()
        gd_form.addRow("Status Akun:", self.gd_status_lbl)

        gd_btn_row = QHBoxLayout()
        self.gd_connect_btn = QPushButton("Connect Google Drive")
        self.gd_connect_btn.setProperty("variant", "primary")
        self.gd_connect_btn.clicked.connect(self._connect_gdrive)
        self.gd_test_btn = QPushButton("Test Connection")
        self.gd_test_btn.clicked.connect(self._test_gdrive)
        self.gd_signout_btn = QPushButton("Sign Out")
        self.gd_signout_btn.clicked.connect(self._signout_gdrive)
        gd_btn_row.addWidget(self.gd_connect_btn)
        gd_btn_row.addWidget(self.gd_test_btn)
        gd_btn_row.addWidget(self.gd_signout_btn)
        gd_form.addRow(gd_btn_row)

        gd_hint = QLabel(
            "Token disimpan terenkripsi dengan Windows DPAPI di luar file SQLite "
            "(data/.secrets/gdrive_token.bin). Mendukung My Drive pribadi maupun Shared Drive."
        )
        gd_hint.setWordWrap(True)
        gd_hint.setProperty("muted", "true")
        gd_form.addRow(gd_hint)
        gd_layout.addWidget(oauth_box)

        up_box = QGroupBox("Default Upload Options")
        up_form = QFormLayout(up_box)
        self.gd_parent_edit = QLineEdit(gdrive.default_parent_folder_id)
        self.gd_parent_edit.setPlaceholderText("Kosong = root My Drive, atau paste link/ID folder Drive")
        up_form.addRow("Default Target Folder:", self.gd_parent_edit)

        self.gd_workers_spin = QSpinBox()
        self.gd_workers_spin.setRange(1, 6)
        self.gd_workers_spin.setValue(gdrive.max_concurrent_uploads)
        up_form.addRow("Concurrent Uploads:", self.gd_workers_spin)

        self.gd_chunk_spin = QSpinBox()
        self.gd_chunk_spin.setRange(1, 64)
        self.gd_chunk_spin.setValue(gdrive.chunk_size_mb)
        self.gd_chunk_spin.setSuffix(" MB")
        up_form.addRow("Resumable Chunk Size:", self.gd_chunk_spin)
        gd_layout.addWidget(up_box)
        gd_layout.addStretch(1)
        tabs.addTab(gd_tab, "Google Drive")
        self._tabs = tabs
        self._refresh_gdrive_status()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @staticmethod
    def _row_with_btn(edit: QLineEdit, btn: QPushButton) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        row.addWidget(btn)
        return row

    def _browse_file(self, target: QLineEdit, filt: str) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select File", target.text(), filt)
        if path:
            target.setText(path)

    def _browse_dir(self, target: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select Folder", target.text())
        if path:
            target.setText(path)

    def _download_model(self) -> None:
        dest = self.model_edit.text().strip()
        if not dest:
            dest = str(Path.cwd() / "data" / "blaze_face_short_range.tflite")
            self.model_edit.setText(dest)
        self.dl_btn.setEnabled(False)
        self.dl_btn.setText("Downloading...")
        self._dl_thread = _ModelDownloadThread(dest, self)
        self._dl_thread.finished_ok.connect(self._on_dl_ok)
        self._dl_thread.failed.connect(self._on_dl_err)
        self._dl_thread.start()

    def _on_dl_ok(self, out_path: str) -> None:
        self.dl_btn.setEnabled(True)
        self.dl_btn.setText("Download Model")
        QMessageBox.information(self, "Model Ready", f"Downloaded face model to:\n{out_path}")

    def _on_dl_err(self, err: str) -> None:
        self.dl_btn.setEnabled(True)
        self.dl_btn.setText("Download Model")
        QMessageBox.warning(self, "Download Failed", err)

    def _current_audio(self) -> AudioConfig:
        return AudioConfig(
            beep_enabled=self.beep_cb.isChecked(),
            registered_freq_hz=self.reg_freq.value(),
            unknown_freq_hz=self.unk_freq.value(),
            beep_duration_ms=self.beep_dur.value(),
        )

    def _test_audio(self, registered: bool) -> None:
        cfg = self._current_audio()
        cfg.beep_enabled = True
        self.audio_service.play_crossing_cue(registered, cfg)

    def _backup_db(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save SQLite Backup", "timing_studio_backup.db", "SQLite DB (*.db)"
        )
        if not dest:
            return
        self.db.backup_to(dest)
        QMessageBox.information(self, "Backup Created", f"Database backed up to:\n{dest}")

    def _vacuum_db(self) -> None:
        self.db.vacuum()
        self.db_size_lbl.setText(f"{self.db.file_size_bytes() / 1024:.1f} KB")
        QMessageBox.information(self, "Database Optimized", "SQLite VACUUM & WAL checkpoint complete.")

    def _import_runners(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import runner.json", "", "JSON (*.json)")
        if not path:
            return
        res = import_legacy_runners(path, RunnerRepository(self.db))
        self.legacy_imported.emit()
        msg = f"Imported/updated {res.imported_count} runner(s)."
        if res.warnings:
            msg += "\n\nWarnings:\n" + "\n".join(res.warnings[:8])
        QMessageBox.information(self, "Legacy Runner Import", msg)

    def _import_settings(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import settings.json", "", "JSON (*.json)")
        if not path:
            return
        res = import_legacy_settings(path, CheckpointRepository(self.db))
        self.legacy_imported.emit()
        msg = f"Imported {res.imported_count} checkpoint(s)."
        if res.warnings:
            msg += "\n\nWarnings:\n" + "\n".join(res.warnings[:8])
        QMessageBox.information(self, "Legacy Settings Import", msg)

    def _import_times(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import times.json", "", "JSON (*.json)")
        if not path:
            return
        res = import_legacy_times(
            path,
            CheckpointRepository(self.db),
            RunnerRepository(self.db),
            RaceLogRepository(self.db),
        )
        self.legacy_imported.emit()
        msg = f"Imported {res.imported_count} timing record(s)."
        if res.warnings:
            msg += "\n\nWarnings:\n" + "\n".join(res.warnings[:8])
        QMessageBox.information(self, "Legacy Times Import", msg)

    def select_tab(self, name: str) -> None:
        key = name.strip().lower()
        for i in range(self._tabs.count()):
            if key in self._tabs.tabText(i).lower():
                self._tabs.setCurrentIndex(i)
                break

    def _clear_photo_cache(self) -> None:
        cache_dir = self.photo_cache_edit.text().strip()
        if not cache_dir:
            return
        removed, freed = clear_thumbnail_cache(cache_dir)
        mb = freed / (1024.0 * 1024.0)
        QMessageBox.information(
            self,
            "Thumbnail Cache Cleared",
            f"Menghapus {removed:,} thumbnail ({mb:.2f} MB dibebaskan).",
        )

    def _refresh_gdrive_status(self) -> None:
        tok = self._gd_auth.load_token()
        if tok is not None and (tok.access_token or tok.refresh_token):
            email = tok.account_email or self._gd_email or "(authenticated)"
            self._gd_email = tok.account_email or self._gd_email
            self.gd_status_lbl.setText(f"Terhubung: {email}")
            self.gd_test_btn.setEnabled(True)
            self.gd_signout_btn.setEnabled(True)
        else:
            self.gd_status_lbl.setText("Belum terhubung")
            self.gd_test_btn.setEnabled(False)
            self.gd_signout_btn.setEnabled(False)

    def _connect_gdrive(self) -> None:
        if self._gd_auth_thread is not None and self._gd_auth_thread.isRunning():
            self._gd_auth_thread.cancel_event.set()
            return
        secret = self.gd_secret_edit.text().strip()
        if not secret or not Path(secret).is_file():
            QMessageBox.warning(
                self,
                "Client Secret Diperlukan",
                "Pilih file client_secret.json (OAuth 2.0 Desktop App) terlebih dahulu.",
            )
            return
        self.gd_connect_btn.setText("Menunggu Browser... (Klik Batal)")
        self._gd_auth_thread = _GDriveAuthThread(self._gd_auth, secret, self)
        self._gd_auth_thread.succeeded.connect(self._on_gdrive_auth_ok)
        self._gd_auth_thread.failed.connect(self._on_gdrive_auth_err)
        self._gd_auth_thread.start()

    def _on_gdrive_auth_ok(self, email: str, display_name: str) -> None:
        self.gd_connect_btn.setText("Connect Google Drive")
        self._gd_email = email
        self._refresh_gdrive_status()
        label = f"{display_name} ({email})" if display_name and email else (email or "Google Drive")
        QMessageBox.information(self, "Google Drive Terhubung", f"Berhasil login sebagai:\n{label}")

    def _on_gdrive_auth_err(self, err: str) -> None:
        self.gd_connect_btn.setText("Connect Google Drive")
        self._refresh_gdrive_status()
        QMessageBox.warning(self, "Login Google Drive Gagal", err)

    def _test_gdrive(self) -> None:
        try:
            token = self._gd_auth.get_valid_access_token(self.gd_secret_edit.text().strip())
            info = self._gd_auth.fetch_account_info(token)
            user = info.get("user") or {}
            quota = info.get("storageQuota") or {}
            email = user.get("emailAddress", "") if isinstance(user, dict) else ""
            if email:
                self._gd_email = str(email)
            usage = int(quota.get("usage", 0)) if isinstance(quota, dict) and quota.get("usage") else 0
            limit = int(quota.get("limit", 0)) if isinstance(quota, dict) and quota.get("limit") else 0
            q_str = (
                f"{usage / (1024**3):.2f} GB / {limit / (1024**3):.2f} GB"
                if limit > 0
                else f"{usage / (1024**3):.2f} GB (unlimited/shared)"
            )
            self._refresh_gdrive_status()
            QMessageBox.information(
                self,
                "Koneksi Google Drive OK",
                f"Akun: {email or '-'}\nPenyimpanan terpakai: {q_str}",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Tes Koneksi Gagal", str(exc))

    def _signout_gdrive(self) -> None:
        self._gd_auth.sign_out()
        self._gd_email = ""
        self._refresh_gdrive_status()
        QMessageBox.information(self, "Signed Out", "Token Google Drive lokal telah dihapus.")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._gd_auth_thread is not None and self._gd_auth_thread.isRunning():
            self._gd_auth_thread.cancel_event.set()
            self._gd_auth_thread.wait(2000)
        super().closeEvent(event)

    def _save_and_accept(self) -> None:
        self.settings_repo.save_paths(
            PathsConfig(
                dict_path=self.dict_edit.text().strip(),
                face_model_path=self.model_edit.text().strip(),
                captures_dir=self.captures_edit.text().strip(),
                recordings_dir=self.recordings_edit.text().strip(),
                photo_cache_dir=self.photo_cache_edit.text().strip(),
                photo_exports_dir=self.photo_exports_edit.text().strip(),
            )
        )
        self.settings_repo.save_audio(self._current_audio())
        self.settings_repo.save_gdrive(
            GDriveConfig(
                client_secret_path=self.gd_secret_edit.text().strip(),
                default_parent_folder_id=parse_drive_folder_id(self.gd_parent_edit.text()),
                account_email=self._gd_email,
                max_concurrent_uploads=int(self.gd_workers_spin.value()),
                chunk_size_mb=int(self.gd_chunk_spin.value()),
            )
        )
        self.settings_applied.emit()
        self.accept()
