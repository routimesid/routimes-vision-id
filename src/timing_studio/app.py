"""Application bootstrapper for ROUTIMES VISION ID GUI."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from PySide6.QtWidgets import QApplication

from timing_studio.persistence import DatabaseManager, SettingsRepository
from timing_studio.ui.shell_window import StudioShellWindow
from timing_studio.ui.theme import apply_theme


def default_project_root() -> Path:
    """Resolve the application root directory."""
    return Path(__file__).resolve().parents[2]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    project_root = default_project_root()
    parser = argparse.ArgumentParser(
        prog="timing-studio",
        description="Launch ROUTIMES VISION ID GUI (SQLite + PySide6).",
    )
    parser.add_argument(
        "--db",
        type=str,
        default=str(project_root / "data" / "timing_studio.db"),
        help="Path to SQLite database file.",
    )
    parser.add_argument(
        "--mode",
        choices=("home", "timing", "tagging"),
        default="home",
        help="Initial view to show on load (default: home).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    project_root = default_project_root()

    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(sys.argv if argv is None else ["timing-studio", *argv])
    app.setApplicationName("ROUTIMES VISION ID")
    app.setStyle("Fusion")

    with DatabaseManager(args.db, project_root=project_root) as db:
        saved_theme = SettingsRepository(db).get_ui_state().get("theme", "dark")
        apply_theme(str(saved_theme), app)
        win = StudioShellWindow(db, initial_mode=args.mode)
        win.show()
        exit_code = app.exec() if owns_app else 0
        win.close()
        return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
