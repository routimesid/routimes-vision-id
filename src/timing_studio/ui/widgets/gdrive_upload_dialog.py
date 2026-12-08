"""Dialog for uploading exported Photo Tagging folders to Google Drive with resume & retry."""

from __future__ import annotations

from pathlib import Path
import webbrowser
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from timing_studio.domain.models import GDriveUploadJob, GDriveUploadOptions
from timing_studio.persistence import (
    DatabaseManager,
    GDriveUploadRepository,
    SettingsRepository,
)
from timing_studio.services import (
    GDriveAuthManager,
    UploadProgressSnapshot,
    default_token_path,
    export_gdrive_links_manifest,
    parse_drive_folder_id,
    prepare_upload_job,
)
from timing_studio.ui.gdrive_upload_worker import GDriveUploadWorker


def _fmt_bytes(num: int) -> str:
    val = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def _fmt_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    sec = int(round(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class GDriveUploadDialog(QDialog):
    """Upload an exported Photo Tagging folder to Google Drive with resumable job tracking."""

    configure_gdrive_requested = Signal()

    def __init__(
        self,
        db: DatabaseManager,
        *,
        initial_folder: str = "",
        session_id: int | None = None,
        suggested_remote_name: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.session_id = session_id
        self.settings_repo = SettingsRepository(db)
        self.gdrive_repo = GDriveUploadRepository(db)
        self.auth = GDriveAuthManager(default_token_path(db.db_path))
        self._worker: GDriveUploadWorker | None = None
        self._active_job_id: int | None = None

        self.setWindowTitle("Upload Folder Photo Tagging ke Google Drive")
        self.resize(700, 620)
        self._build_ui(initial_folder, suggested_remote_name)
        self.refresh_auth_banner()
        self._reload_jobs_combo()

    def _build_ui(self, initial_folder: str, suggested_remote_name: str) -> None:
        gd_cfg = self.settings_repo.load_gdrive()
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Account status bar
        acc_box = QGroupBox("Akun Google Drive (OAuth 2.0 Desktop)")
        acc_row = QHBoxLayout(acc_box)
        self.auth_lbl = QLabel("Memeriksa status...")
        self.cfg_btn = QPushButton("Konfigurasi / Login Google Drive...")
        self.cfg_btn.clicked.connect(self._on_configure_clicked)
        acc_row.addWidget(self.auth_lbl, 1)
        acc_row.addWidget(self.cfg_btn)
        root.addWidget(acc_box)

        # New / Resume selector
        job_row = QHBoxLayout()
        job_row.addWidget(QLabel("Job:"))
        self.job_combo = QComboBox()
        self.job_combo.currentIndexChanged.connect(self._on_job_combo_changed)
        self.del_job_btn = QPushButton("Hapus Riwayat")
        self.del_job_btn.clicked.connect(self._delete_selected_job)
        job_row.addWidget(self.job_combo, 1)
        job_row.addWidget(self.del_job_btn)
        root.addLayout(job_row)

        # Upload configuration
        self.cfg_box = QGroupBox("Konfigurasi Upload Folder")
        form = QFormLayout(self.cfg_box)

        self.folder_edit = QLineEdit(initial_folder)
        self.folder_edit.setPlaceholderText("Pilih folder hasil ekspor Photo Tagging...")
        self.folder_edit.textChanged.connect(self._sync_default_remote_name)
        fb_btn = QPushButton("Browse...")
        fb_btn.clicked.connect(self._browse_folder)
        f_row = QHBoxLayout()
        f_row.addWidget(self.folder_edit, 1)
        f_row.addWidget(fb_btn)
        form.addRow("Folder Lokal:", f_row)

        default_name = suggested_remote_name or (Path(initial_folder).name if initial_folder else "")
        self.remote_name_edit = QLineEdit(default_name)
        self.remote_name_edit.setPlaceholderText("Nama folder baru di Google Drive")
        form.addRow("Nama Folder Drive:", self.remote_name_edit)

        self.parent_edit = QLineEdit(gd_cfg.default_parent_folder_id)
        self.parent_edit.setPlaceholderText("Kosong = root My Drive, atau paste link/ID folder tujuan")
        form.addRow("Parent Folder (Opsional):", self.parent_edit)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem(
            "Mirror Folder (upload tiap folder BIB — aman untuk Download ZIP)",
            "mirror",
        )
        self.mode_combo.addItem(
            "Single Upload + Drive Shortcut (hemat kuota untuk foto multi-pelari)",
            "shortcut_dedup",
        )
        form.addRow("Mode Multi-Pelari:", self.mode_combo)

        self.quality_combo = QComboBox()
        self.quality_combo.addItem("Original (Full-Res, tanpa re-encode)", "original")
        self.quality_combo.addItem("Web-Ready 2400px (JPEG 85 — hemat kuota & cepat)", "web_2400")
        self.quality_combo.addItem("Web-Ready 2048px (JPEG 85 — paling cepat)", "web_2048")
        form.addRow("Ukuran Gambar:", self.quality_combo)

        self.share_combo = QComboBox()
        self.share_combo.addItem("Private (hanya pemilik / default aman)", "private")
        self.share_combo.addItem("Anyone with link (Viewer) — Folder Root saja", "root_anyone")
        self.share_combo.addItem("Anyone with link (Viewer) — Per Folder BIB", "per_bib_anyone")
        form.addRow("Izin Berbagi:", self.share_combo)

        perf_row = QHBoxLayout()
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 6)
        self.workers_spin.setValue(gd_cfg.max_concurrent_uploads)
        self.chunk_spin = QSpinBox()
        self.chunk_spin.setRange(1, 64)
        self.chunk_spin.setValue(gd_cfg.chunk_size_mb)
        self.chunk_spin.setSuffix(" MB")
        perf_row.addWidget(QLabel("Parallel:"))
        perf_row.addWidget(self.workers_spin)
        perf_row.addSpacing(14)
        perf_row.addWidget(QLabel("Chunk:"))
        perf_row.addWidget(self.chunk_spin)
        perf_row.addStretch(1)
        form.addRow("Performa API:", perf_row)

        self.links_cb = QCheckBox("Otomatis buat manifest gdrive_links.csv & gdrive_links.json")
        self.links_cb.setChecked(True)
        form.addRow(self.links_cb)
        root.addWidget(self.cfg_box)

        # Progress & stats
        prog_box = QGroupBox("Progress Upload")
        p_lay = QVBoxLayout(prog_box)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.stats_lbl = QLabel("Siap mengunggah.")
        self.current_lbl = QLabel("")
        self.current_lbl.setProperty("muted", "true")
        p_lay.addWidget(self.progress_bar)
        p_lay.addWidget(self.stats_lbl)
        p_lay.addWidget(self.current_lbl)
        root.addWidget(prog_box)

        # Failed items table
        self.failed_table = QTableWidget(0, 3)
        self.failed_table.setHorizontalHeaderLabels(["File Gagal", "Retry", "Error"])
        hdr = self.failed_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.failed_table.setMaximumHeight(130)
        root.addWidget(self.failed_table)

        # Action buttons
        b1 = QHBoxLayout()
        self.start_btn = QPushButton("Mulai Upload")
        self.start_btn.setProperty("variant", "success")
        self.start_btn.clicked.connect(self._start_or_resume)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._pause_upload)

        self.retry_btn = QPushButton("Retry Failed")
        self.retry_btn.setProperty("variant", "warning")
        self.retry_btn.setEnabled(False)
        self.retry_btn.clicked.connect(self._retry_failed)

        self.export_links_btn = QPushButton("Export gdrive_links.csv")
        self.export_links_btn.setEnabled(False)
        self.export_links_btn.clicked.connect(self._export_links_csv)

        self.open_drive_btn = QPushButton("Buka di Browser")
        self.open_drive_btn.setEnabled(False)
        self.open_drive_btn.clicked.connect(self._open_remote_folder)

        self.close_btn = QPushButton("Tutup")
        self.close_btn.clicked.connect(self._on_close_clicked)

        b1.addWidget(self.start_btn)
        b1.addWidget(self.pause_btn)
        b1.addWidget(self.retry_btn)
        b1.addWidget(self.export_links_btn)
        b1.addWidget(self.open_drive_btn)
        b1.addStretch(1)
        b1.addWidget(self.close_btn)
        root.addLayout(b1)

    def refresh_auth_banner(self) -> None:
        cfg = self.settings_repo.load_gdrive()
        tok = self.auth.load_token()
        has_secret = bool(cfg.client_secret_path and Path(cfg.client_secret_path).is_file())
        if tok is not None and (tok.access_token or tok.refresh_token):
            email = tok.account_email or cfg.account_email or "Authenticated"
            self.auth_lbl.setText(f"Terhubung: {email}")
        elif has_secret:
            self.auth_lbl.setText("client_secret.json siap — belum login. Klik Konfigurasi untuk login.")
        else:
            self.auth_lbl.setText("Belum dikonfigurasi — pilih client_secret.json & login di Settings.")

    def _on_configure_clicked(self) -> None:
        self.configure_gdrive_requested.emit()
        self.refresh_auth_banner()

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Pilih Folder Hasil Photo Tagging", self.folder_edit.text()
        )
        if folder:
            self.folder_edit.setText(folder)

    def _sync_default_remote_name(self, path_text: str) -> None:
        if not self.remote_name_edit.text().strip() and path_text.strip():
            self.remote_name_edit.setText(Path(path_text.strip()).name)

    def _reload_jobs_combo(self, select_job_id: int | None = None) -> None:
        self.job_combo.blockSignals(True)
        self.job_combo.clear()
        self.job_combo.addItem("+ Buat Upload Job Baru", None)
        for job in self.gdrive_repo.list_jobs(limit=25):
            label = (
                f"#{job.id} [{job.status.upper()}] {job.remote_root_name} "
                f"({job.uploaded_files}/{job.total_files} file, {_fmt_bytes(job.uploaded_bytes)}/{_fmt_bytes(job.total_bytes)})"
            )
            self.job_combo.addItem(label, job.id)
        if select_job_id is not None:
            idx = self.job_combo.findData(select_job_id)
            if idx >= 0:
                self.job_combo.setCurrentIndex(idx)
        self.job_combo.blockSignals(False)
        self._on_job_combo_changed()

    def _on_job_combo_changed(self) -> None:
        jid = self.job_combo.currentData()
        is_new = jid is None
        self.cfg_box.setEnabled(is_new)
        self.del_job_btn.setEnabled(not is_new)
        self._active_job_id = int(jid) if jid is not None else None

        if is_new:
            self.start_btn.setText("Mulai Upload")
            self.start_btn.setEnabled(True)
            self.retry_btn.setEnabled(False)
            self.export_links_btn.setEnabled(False)
            self.open_drive_btn.setEnabled(False)
            self.failed_table.setRowCount(0)
            self.progress_bar.setValue(0)
            self.stats_lbl.setText("Siap membuat job upload baru.")
            self.current_lbl.setText("")
            return

        job = self.gdrive_repo.get_job(self._active_job_id)
        if job is None:
            return
        self._render_job_summary(job)

    def _render_job_summary(self, job: GDriveUploadJob) -> None:
        assert job.id is not None
        pct = (
            int(round((job.uploaded_files / job.total_files) * 100))
            if job.total_files > 0
            else 0
        )
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(pct)
        self.stats_lbl.setText(
            f"Status: {job.status.upper()} | File: {job.uploaded_files:,}/{job.total_files:,} | "
            f"Gagal: {job.failed_files:,} | Data: {_fmt_bytes(job.uploaded_bytes)} / {_fmt_bytes(job.total_bytes)}"
        )
        self.current_lbl.setText(f"Folder lokal: {job.local_root_dir}")
        has_pending = (job.uploaded_files + job.failed_files) < job.total_files
        self.start_btn.setText("Resume Upload" if has_pending else "Selesai")
        self.start_btn.setEnabled(has_pending and job.status != "done")
        self.retry_btn.setEnabled(job.failed_files > 0)
        self.export_links_btn.setEnabled(bool(job.remote_root_folder_id))
        self.open_drive_btn.setEnabled(bool(job.remote_root_url))

        failed_items = self.gdrive_repo.list_items(job.id, status="failed")
        self.failed_table.setRowCount(len(failed_items))
        for r, it in enumerate(failed_items):
            self.failed_table.setItem(r, 0, QTableWidgetItem(it.rel_path))
            self.failed_table.setItem(r, 1, QTableWidgetItem(str(it.retry_count)))
            self.failed_table.setItem(r, 2, QTableWidgetItem(it.last_error))

    def _delete_selected_job(self) -> None:
        if self._active_job_id is None:
            return
        self.gdrive_repo.delete_job(self._active_job_id)
        self._reload_jobs_combo()

    def _ensure_ready_auth(self) -> str | None:
        cfg = self.settings_repo.load_gdrive()
        tok = self.auth.load_token()
        if tok is None or not (tok.access_token or tok.refresh_token):
            ans = QMessageBox.question(
                self,
                "Belum Login Google Drive",
                "Akun Google Drive belum terhubung. Buka Settings → Google Drive sekarang?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._on_configure_clicked()
            return None
        return cfg.client_secret_path

    def _start_or_resume(self) -> None:
        secret_path = self._ensure_ready_auth()
        if secret_path is None:
            return

        if self._active_job_id is None:
            local_dir = self.folder_edit.text().strip()
            if not local_dir or not Path(local_dir).is_dir():
                QMessageBox.warning(
                    self, "Folder Tidak Valid", "Pilih folder hasil ekspor Photo Tagging yang valid."
                )
                return
            try:
                job = prepare_upload_job(
                    self.gdrive_repo,
                    GDriveUploadOptions(
                        local_root_dir=local_dir,
                        session_id=self.session_id,
                        parent_folder_id=parse_drive_folder_id(self.parent_edit.text()),
                        remote_root_name=self.remote_name_edit.text().strip()
                        or Path(local_dir).name,
                        upload_mode=str(self.mode_combo.currentData()),
                        image_quality_mode=str(self.quality_combo.currentData()),
                        share_mode=str(self.share_combo.currentData()),
                        max_concurrent_uploads=int(self.workers_spin.value()),
                        chunk_size_mb=int(self.chunk_spin.value()),
                        export_links_csv=self.links_cb.isChecked(),
                    ),
                )
            except Exception as exc:
                QMessageBox.warning(self, "Gagal Menyiapkan Job", str(exc))
                return
            assert job.id is not None
            self._active_job_id = job.id
            self._reload_jobs_combo(select_job_id=job.id)

        self._launch_worker(self._active_job_id, secret_path)

    def _retry_failed(self) -> None:
        if self._active_job_id is None:
            return
        secret_path = self._ensure_ready_auth()
        if secret_path is None:
            return
        reset_n = self.gdrive_repo.reset_failed_items(self._active_job_id)
        if reset_n == 0:
            return
        self.gdrive_repo.recompute_job_counts(self._active_job_id)
        self._launch_worker(self._active_job_id, secret_path)

    def _launch_worker(self, job_id: int, secret_path: str) -> None:
        self.start_btn.setEnabled(False)
        self.retry_btn.setEnabled(False)
        self.pause_btn.setEnabled(True)
        self.job_combo.setEnabled(False)
        self.del_job_btn.setEnabled(False)
        self.cfg_box.setEnabled(False)
        self.close_btn.setText("Cancel")

        self._worker = GDriveUploadWorker(
            self.db,
            job_id,
            secret_path,
            parent_folder_id=parse_drive_folder_id(self.parent_edit.text()),
            chunk_size_mb=int(self.chunk_spin.value()),
            max_workers=int(self.workers_spin.value()),
            export_links_csv=self.links_cb.isChecked(),
            parent=self,
        )
        self._worker.progress_updated.connect(self._on_progress)
        self._worker.job_finished.connect(self._on_finished)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.start()

    def _on_progress(self, snap: UploadProgressSnapshot) -> None:
        if snap.total_bytes > 0:
            pct = min(100, int(round((snap.uploaded_bytes / snap.total_bytes) * 100)))
        elif snap.total_files > 0:
            pct = min(100, int(round((snap.uploaded_files / snap.total_files) * 100)))
        else:
            pct = 0
        self.progress_bar.setValue(pct)
        spd = f"{snap.speed_bps / (1024.0 * 1024.0):.2f} MB/s"
        self.stats_lbl.setText(
            f"[{snap.phase.upper()}] {snap.uploaded_files:,}/{snap.total_files:,} file | "
            f"{_fmt_bytes(snap.uploaded_bytes)} / {_fmt_bytes(snap.total_bytes)} | "
            f"{spd} | ETA {_fmt_eta(snap.eta_sec)} | Gagal: {snap.failed_files}"
        )
        self.current_lbl.setText(snap.current_label)

    def _on_finished(self, job: GDriveUploadJob) -> None:
        self._unlock_controls()
        self._reload_jobs_combo(select_job_id=job.id)
        if job.status == "done":
            QMessageBox.information(
                self,
                "Upload Google Drive Selesai",
                f"Berhasil mengunggah {job.uploaded_files:,} file ke folder:\n"
                f"{job.remote_root_name}\n\n{job.remote_root_url}",
            )
        elif job.status == "partial_error":
            QMessageBox.warning(
                self,
                "Upload Selesai Sebagian",
                f"{job.uploaded_files:,} berhasil, {job.failed_files:,} gagal.\n"
                "Klik 'Retry Failed' untuk mengulang file yang gagal.",
            )

    def _on_error(self, err: str) -> None:
        self._unlock_controls()
        if self._active_job_id is not None:
            self._reload_jobs_combo(select_job_id=self._active_job_id)
        QMessageBox.warning(self, "Upload Google Drive Error", err)

    def _unlock_controls(self) -> None:
        self.pause_btn.setEnabled(False)
        self.job_combo.setEnabled(True)
        self.close_btn.setText("Tutup")

    def _pause_upload(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self.pause_btn.setEnabled(False)
            self.current_lbl.setText("Menjeda upload setelah chunk aktif selesai...")
            self._worker.request_pause()

    def _export_links_csv(self) -> None:
        if self._active_job_id is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "Simpan gdrive_links.csv ke Folder")
        if not folder:
            return
        csv_p, json_p = export_gdrive_links_manifest(self.gdrive_repo, self._active_job_id, folder)
        QMessageBox.information(
            self,
            "Manifest Link Tersimpan",
            f"Disimpan ke:\n• {csv_p}\n• {json_p}",
        )

    def _open_remote_folder(self) -> None:
        if self._active_job_id is None:
            return
        job = self.gdrive_repo.get_job(self._active_job_id)
        if job and job.remote_root_url:
            webbrowser.open(job.remote_root_url)

    def _on_close_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self.current_lbl.setText("Membatalkan upload...")
            return
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_pause()
            self._worker.wait(5000)
        super().closeEvent(event)
