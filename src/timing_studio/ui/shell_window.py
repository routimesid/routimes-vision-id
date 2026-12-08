"""Single-window StudioShellWindow hosting Home Screen, Vision Timing, and Photo Tagging."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
)

from timing_studio.persistence import (
    DatabaseManager,
    RunnerRepository,
    SettingsRepository,
    import_runners_csv,
)
from timing_studio.services import AudioService
from timing_studio.ui.home_screen import HomeScreen
from timing_studio.ui.main_window import MainWindow
from timing_studio.ui.theme import apply_theme
from timing_studio.ui.widgets.settings_dialog import SettingsDialog
from timing_studio.vision import MarkerDictionary


class StudioShellWindow(QMainWindow):
    """Top-level window switching smoothly between Home, Vision Timing, and Photo Tagging."""

    def __init__(
        self,
        db: DatabaseManager,
        initial_mode: str = "home",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.settings_repo = SettingsRepository(db)
        self.audio_service = AudioService()
        self._shared_dict: MarkerDictionary | None = None
        self._shared_dict_path: str = ""
        self._theme: str = "dark"

        self.setWindowTitle("ROUTIMES VISION ID")
        self.resize(1460, 880)

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        self.home_screen = HomeScreen(db, self)
        self.stack.addWidget(self.home_screen)

        self.timing_window: MainWindow | None = None
        self.tagging_window = None  # lazy PhotoTaggingWindow

        self.home_screen.open_vision_timing.connect(self.show_vision_timing)
        self.home_screen.open_photo_tagging.connect(self.show_photo_tagging)
        self.home_screen.resume_last_photo_session.connect(
            lambda sid: self.show_photo_tagging(session_id=sid)
        )
        self.home_screen.open_settings_requested.connect(self.open_settings_dialog)
        self.home_screen.theme_toggle_requested.connect(self._on_theme_toggled)
        self.home_screen.import_runners_csv_requested.connect(self._import_runners_csv)
        self.home_screen.backup_db_requested.connect(self._backup_database)

        ui_state = self.settings_repo.get_ui_state()
        self._apply_theme(str(ui_state.get("theme", "dark")), persist=False)
        geom_b64 = ui_state.get("window_geometry_b64", "")
        if geom_b64:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geom_b64.encode("ascii")))
            except Exception:
                pass

        mode = (initial_mode or "home").strip().lower()
        if mode == "timing":
            self.show_vision_timing()
        elif mode == "tagging":
            self.show_photo_tagging()
        else:
            self.show_home()

    @property
    def current_mode(self) -> str:
        cur = self.stack.currentWidget()
        if cur is self.timing_window and self.timing_window is not None:
            return "timing"
        if cur is self.tagging_window and self.tagging_window is not None:
            return "tagging"
        return "home"

    def get_shared_dictionary(self, force_reload: bool = False) -> MarkerDictionary:
        """Lazily load and share MarkerDictionary across Vision Timing and Photo Tagging."""
        dict_path = self.settings_repo.load_paths().dict_path
        if (
            not force_reload
            and self._shared_dict is not None
            and self._shared_dict_path == dict_path
        ):
            return self._shared_dict
        if dict_path and Path(dict_path).is_file():
            try:
                self._shared_dict = MarkerDictionary.from_json(dict_path)
                self._shared_dict_path = dict_path
                return self._shared_dict
            except Exception as exc:
                QMessageBox.warning(self, "Dictionary Error", f"Gagal memuat {dict_path}:\n{exc}")
        self._shared_dict = MarkerDictionary([], source_path=dict_path)
        self._shared_dict_path = dict_path
        return self._shared_dict

    def _apply_theme(self, theme: str, persist: bool = True) -> None:
        normalized = apply_theme(theme)
        self._theme = normalized
        self.home_screen.sync_theme_button(normalized)
        if self.timing_window is not None:
            self.timing_window.sync_theme_button(normalized)
        if self.tagging_window is not None:
            self.tagging_window.sync_theme_button(normalized)
        if persist:
            self.settings_repo.set_ui_state("theme", normalized)

    def _on_theme_toggled(self, checked: bool) -> None:
        self._apply_theme("light" if checked else "dark", persist=True)

    def _on_child_theme_changed(self, theme: str) -> None:
        self._theme = theme
        self.home_screen.sync_theme_button(theme)
        if self.timing_window is not None:
            self.timing_window.sync_theme_button(theme)
        if self.tagging_window is not None:
            self.tagging_window.sync_theme_button(theme)

    def show_home(self) -> bool:
        """Navigate back to Home Screen with safety guards for active workers/recordings."""
        cur = self.stack.currentWidget()
        if cur is self.timing_window and self.timing_window is not None:
            if not self.timing_window.prepare_leave_to_home():
                return False
        elif cur is self.tagging_window and self.tagging_window is not None:
            if not self.tagging_window.prepare_leave_to_home():
                return False

        dict_count = len(self._shared_dict) if self._shared_dict is not None else None
        self.home_screen.refresh_stats(dict_count=dict_count)
        self.home_screen.sync_theme_button(self._theme)
        self.stack.setCurrentWidget(self.home_screen)
        self.setWindowTitle("ROUTIMES VISION ID — Home")
        return True

    def show_vision_timing(self) -> None:
        """Lazily initialize and activate the Vision Timing control room."""
        dictionary = self.get_shared_dictionary()
        if self.timing_window is None:
            win = MainWindow(
                self.db,
                parent=self.stack,
                show_home_button=True,
                shared_dictionary=dictionary,
            )
            win.setWindowFlags(Qt.WindowType.Widget)
            win.home_requested.connect(self.show_home)
            win.theme_changed.connect(self._on_child_theme_changed)
            self.timing_window = win
            self.stack.addWidget(win)
        else:
            self.timing_window.reload_shared_state(shared_dictionary=dictionary)
        self.timing_window.sync_theme_button(self._theme)
        self.stack.setCurrentWidget(self.timing_window)
        self.setWindowTitle("ROUTIMES VISION ID — Vision Timing")

    def show_photo_tagging(self, session_id: int | None = None) -> None:
        """Lazily initialize and activate the Photo Tagging Studio view."""
        from timing_studio.ui.photo_tagging_window import PhotoTaggingWindow

        dictionary = self.get_shared_dictionary()
        if self.tagging_window is None:
            win = PhotoTaggingWindow(
                self.db,
                parent=self.stack,
                show_home_button=True,
                shared_dictionary=dictionary,
            )
            win.setWindowFlags(Qt.WindowType.Widget)
            win.home_requested.connect(self.show_home)
            win.theme_changed.connect(self._on_child_theme_changed)
            win.settings_updated.connect(self._on_settings_applied)
            self.tagging_window = win
            self.stack.addWidget(win)
        else:
            self.tagging_window.reload_shared_state(shared_dictionary=dictionary)
        if session_id is not None:
            self.tagging_window.select_session(session_id)
        self.tagging_window.sync_theme_button(self._theme)
        self.stack.setCurrentWidget(self.tagging_window)
        self.setWindowTitle("ROUTIMES VISION ID — Photo Tagging")

    def open_settings_dialog(self, initial_tab: str = "") -> None:
        dict_count = len(self._shared_dict) if self._shared_dict is not None else 0
        dlg = SettingsDialog(
            self.db, self.settings_repo, self.audio_service, dict_count, self
        )
        if initial_tab:
            dlg.select_tab(initial_tab)
        dlg.settings_applied.connect(self._on_settings_applied)
        dlg.legacy_imported.connect(self._on_settings_applied)
        dlg.exec()

    def _on_settings_applied(self) -> None:
        new_dict_path = self.settings_repo.load_paths().dict_path
        if self._shared_dict is not None and new_dict_path != self._shared_dict_path:
            self.get_shared_dictionary(force_reload=True)
        if self.timing_window is not None:
            self.timing_window.reload_shared_state(shared_dictionary=self._shared_dict)
        if self.tagging_window is not None:
            self.tagging_window.reload_shared_state(shared_dictionary=self._shared_dict)
        dict_count = len(self._shared_dict) if self._shared_dict is not None else None
        self.home_screen.refresh_stats(dict_count=dict_count)

    def _import_runners_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Runners CSV", "", "CSV Files (*.csv)"
        )
        if not path:
            return
        max_codes = max(1, len(self.get_shared_dictionary()))
        res = import_runners_csv(path, RunnerRepository(self.db), max_codes=max_codes)
        self._on_settings_applied()
        msg = f"Imported/updated {res.imported_count} runner(s)."
        if res.warnings:
            msg += "\n\nWarnings:\n" + "\n".join(res.warnings[:10])
        QMessageBox.information(self, "CSV Import", msg)

    def _backup_database(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save SQLite Backup", "timing_studio_backup.db", "SQLite DB (*.db)"
        )
        if not dest:
            return
        self.db.backup_to(dest)
        QMessageBox.information(self, "Backup Created", f"Database backed up to:\n{dest}")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.timing_window is not None:
            self.timing_window.close()
        if self.tagging_window is not None:
            self.tagging_window.shutdown()
        self.settings_repo.set_ui_state(
            "window_geometry_b64", bytes(self.saveGeometry().toBase64()).decode("ascii")
        )
        super().closeEvent(event)
