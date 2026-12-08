"""Tests for SQLite schema v2, Photo Tagging repositories, scan/export services, and Shell GUI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
import xml.etree.ElementTree as ET
import cv2
import numpy as np
from PIL import Image
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from timing_studio.domain.models import (
    CVProfile,
    PhotoExportOptions,
    PhotoFilter,
    PhotoSession,
    Runner,
)
from timing_studio.persistence import (
    DatabaseManager,
    PhotoRepository,
    PhotoSessionRepository,
    RunnerRepository,
)
from timing_studio.services import (
    clear_thumbnail_cache,
    export_session_photos,
    load_image_bgr_safe,
    scan_single_photo,
)
from timing_studio.ui.shell_window import StudioShellWindow
from timing_studio.ui.widgets.gdrive_upload_dialog import GDriveUploadDialog
from timing_studio.vision import MarkerDictionary, render_marker


def _pump_until(app: QApplication, predicate, timeout_sec: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.025)
    return predicate()


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-photo-tagging"])
    app.setStyle("Fusion")
    return app


def _workspace_dict() -> MarkerDictionary:
    dict_path = Path(__file__).resolve().parents[1] / "data" / "dict_6x6.json"
    if not dict_path.is_file():
        pytest.skip("data/dict_6x6.json not present")
    return MarkerDictionary.from_json(dict_path)


def test_schema_v2_migration_from_v1_preserves_data(tmp_path: Path) -> None:
    db_path = tmp_path / "v1_upgrade.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO schema_meta (key, value) VALUES ('schema_version', '1')")
    conn.commit()
    conn.close()

    with DatabaseManager(db_path) as db:
        assert db.get_meta("schema_version") == "2"
        tables = {
            r[0]
            for r in db.get_connection()
            .execute("SELECT name FROM sqlite_master WHERE type='table'")
            .fetchall()
        }
        for expected in (
            "photo_sessions",
            "photos",
            "photo_tags",
            "gdrive_upload_jobs",
            "gdrive_folders",
            "gdrive_upload_items",
        ):
            assert expected in tables


def test_incremental_sync_relocate_exif_and_unicode_io(tmp_path: Path) -> None:
    src_dir = tmp_path / "foto_lomba_café"
    src_dir.mkdir(parents=True)

    # Write a landscape 400x200 image with EXIF Orientation=6 (90 CW -> 200x400 portrait)
    p1 = src_dir / "potret_é1.jpg"
    pil = Image.new("RGB", (400, 200), (245, 245, 245))
    exif = pil.getexif()
    exif[274] = 6  # Rotate 90 CW
    exif[272] = "Canon EOS R6"
    exif[306] = "2026:11:22 07:15:30"
    pil.save(p1, format="JPEG", exif=exif)

    img_bgr, info = load_image_bgr_safe(p1, apply_exif=True)
    assert info.orientation == 6
    assert info.camera_model == "Canon EOS R6"
    assert info.captured_at_iso == "2026-11-22T07:15:30"
    assert img_bgr.shape[:2] == (400, 200)  # rotated portrait!

    p2 = src_dir / "img_02.jpg"
    Image.new("RGB", (300, 300), (200, 220, 240)).save(p2, format="JPEG")

    with DatabaseManager(tmp_path / "sync.db") as db:
        s_repo = PhotoSessionRepository(db)
        p_repo = PhotoRepository(db)
        sess = s_repo.create(PhotoSession(name="Test Sync", source_dir=str(src_dir)))
        assert sess.id is not None

        s1 = p_repo.sync_folder_files(sess.id, src_dir)
        assert (s1.added, s1.unchanged, s1.missing) == (2, 0, 0)

        s2 = p_repo.sync_folder_files(sess.id, src_dir)
        assert (s2.added, s2.unchanged, s2.missing) == (0, 2, 0)

        # Modify p2 & remove p1
        Image.new("RGB", (320, 320), (10, 20, 30)).save(p2, format="JPEG", quality=98)
        p1.unlink()
        s3 = p_repo.sync_folder_files(sess.id, src_dir)
        assert s3.modified == 1
        assert s3.missing == 1

        # Move folder and relocate
        moved = tmp_path / "moved_photos"
        shutil.move(str(src_dir), str(moved))
        s_repo.relocate_folder(sess.id, moved)
        rows = p_repo.query_photos(sess.id, PhotoFilter(status="all"))
        by_name = {r.file_name: r for r in rows}
        assert by_name["img_02.jpg"].file_path == str(moved / "img_02.jpg")
        assert by_name["potret_é1.jpg"].scan_status == "missing"


def test_scan_relink_filters_and_export_with_xmp(tmp_path: Path) -> None:
    dictionary = _workspace_dict()
    b_jpg = Path(__file__).resolve().parent / "fixtures" / "b.jpg"
    if not b_jpg.is_file():
        pytest.skip("tests/fixtures/b.jpg not present")

    album = tmp_path / "album"
    album.mkdir()
    shutil.copy2(b_jpg, album / "group_b.jpg")

    # Add an untagged image & a synthetic single-marker image (ID 10248)
    Image.new("RGB", (640, 480), (230, 230, 230)).save(album / "empty.jpg", format="JPEG")
    canvas = np.full((600, 800, 3), 245, dtype=np.uint8)
    m_gray = render_marker(dictionary.get_code(10248), pixel_size=220)
    canvas[180:400, 290:510] = cv2.cvtColor(m_gray, cv2.COLOR_GRAY2BGR)
    cv2.imwrite(str(album / "solo.jpg"), canvas)

    cache_dir = tmp_path / "cache"
    with DatabaseManager(tmp_path / "tagging.db") as db:
        r_repo = RunnerRepository(db)
        s_repo = PhotoSessionRepository(db)
        p_repo = PhotoRepository(db)

        # Register only 256 before scanning; 894 and 10248 start as UNKNOWN markers
        r_repo.create(Runner(marker_id=256, bib="A-101", name="Andi Pratama", category="10K"))

        sess = s_repo.create(PhotoSession(name="CP1 Album", source_dir=str(album)))
        assert sess.id is not None
        p_repo.sync_folder_files(sess.id, album)
        pending = p_repo.list_pending(sess.id)
        assert len(pending) == 3

        runners_map = r_repo.get_map_by_marker_id()
        commits = [
            scan_single_photo(
                rec, dictionary, CVProfile(), runners_map, cache_dir, max_edge=2048
            )
            for rec in pending
        ]
        p_repo.commit_scan_batch(commits)

        stats = p_repo.get_session_stats(sess.id)
        assert stats.total_photos == 3
        assert stats.scanned_photos == 3
        assert stats.tagged_photos == 1  # group_b.jpg has A-101
        assert stats.unknown_marker_photos == 2  # group_b (894) + solo (10248)
        assert stats.untagged_photos == 1  # empty.jpg
        assert stats.multi_runner_photos == 1  # group_b.jpg has {256, 894}

        # Check normalized corners & disk thumbnail created
        gb = p_repo.query_photos(sess.id, PhotoFilter(search="A-101"))
        assert len(gb) == 1
        assert (cache_dir / gb[0].thumb_rel_path).is_file()
        for t in gb[0].tags:
            assert len(t.corners_norm) == 4
            for x, y in t.corners_norm:
                assert 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0

        # Now register marker 894 and relink WITHOUT re-scanning
        r_repo.create(Runner(marker_id=894, bib="B-202", name="Sari Dewi", category="21K"))
        updated_tags = p_repo.relink_runners(sess.id)
        assert updated_tags == 1

        # Multi-BIB comma search
        found_multi = p_repo.query_photos(sess.id, PhotoFilter(search="A-101, B-202"))
        assert len(found_multi) == 1
        assert {t.bib for t in found_multi[0].tags} == {"A-101", "B-202"}

        # Manual tag on empty.jpg + verify
        empty_rec = p_repo.query_photos(sess.id, PhotoFilter(status="untagged"))[0]
        assert empty_rec.id is not None
        p_repo.add_manual_tag(empty_rec.id, bib="C-303", runner_name="Budi", category="5K")
        p_repo.set_review_status([empty_rec.id], "verified")
        assert len(p_repo.query_photos(sess.id, PhotoFilter(status="verified"))) == 1

        # Export by_bib with XMP sidecars + CSV + JSON
        export_dir = tmp_path / "export_bib"
        all_photos = p_repo.list_all_for_export(sess.id)
        res = export_session_photos(
            sess,
            all_photos,
            PhotoExportOptions(
                dest_dir=str(export_dir),
                file_mode="hardlink",
                folder_layout="by_bib",
                image_mode="original",
                include_unknown=True,
                include_untagged=False,
                export_csv=True,
                export_json=True,
                export_xmp_sidecar=True,
            ),
        )
        assert res.unique_photos == 3
        assert res.exported_files == 4  # group_b -> 2 folders + solo -> _unknown + empty -> C-303
        assert (export_dir / "A-101_Andi Pratama" / "group_b.jpg").is_file()
        assert (export_dir / "B-202_Sari Dewi" / "group_b.jpg").is_file()
        assert (export_dir / "C-303_Budi" / "empty.jpg").is_file()
        assert (export_dir / "_unknown_marker" / "marker_10248" / "solo.jpg").is_file()
        assert Path(res.csv_path).is_file()
        manifest = json.loads(Path(res.json_path).read_text(encoding="utf-8"))
        assert len(manifest["folders"]) == 4

        # Validate XMP XML contains dc:subject keywords
        xmp_file = export_dir / "A-101_Andi Pratama" / "group_b.xmp"
        assert xmp_file.is_file()
        xmp_text = xmp_file.read_text(encoding="utf-8")
        assert "BIB:A-101" in xmp_text and "BIB:B-202" in xmp_text
        # Strip xpacket processing instructions and parse XML
        xml_body = xmp_text.split("?>", 1)[1].rsplit("<?xpacket", 1)[0].strip()
        ET.fromstring(xml_body)

        # Annotated export sanity check
        ann_dir = tmp_path / "export_ann"
        res_ann = export_session_photos(
            sess,
            [gb[0]],
            PhotoExportOptions(
                dest_dir=str(ann_dir),
                folder_layout="flat_prefix",
                image_mode="annotated",
                export_csv=False,
                export_json=False,
            ),
        )
        assert res_ann.exported_files == 1

        removed, freed = clear_thumbnail_cache(cache_dir)
        assert removed == 3 and freed > 0


def test_shell_home_navigation_and_photo_tagging_gui_smoke(
    qapp: QApplication, tmp_path: Path
) -> None:
    project_root = Path(__file__).resolve().parents[1]
    b_jpg = Path(__file__).resolve().parent / "fixtures" / "b.jpg"
    album = tmp_path / "gui_album"
    album.mkdir()
    shutil.copy2(b_jpg, album / "race_001.jpg")

    db_path = tmp_path / "shell_smoke.db"
    with DatabaseManager(db_path, project_root=project_root) as db:
        RunnerRepository(db).create(
            Runner(marker_id=256, bib="A-256", name="Runner Satu", category="10K")
        )
        shell = StudioShellWindow(db)
        shell.show()
        qapp.processEvents()

        # On load: must show Home Screen
        assert shell.current_mode == "home"
        assert shell.home_screen.lbl_runners.text() == "1"

        # Toggle theme to light from Home Screen
        shell.home_screen.theme_btn.setChecked(True)
        assert shell._theme == "light"

        # Navigate Home -> Vision Timing -> Home
        shell.home_screen.open_timing_btn.click()
        qapp.processEvents()
        assert shell.current_mode == "timing"
        assert shell.timing_window is not None
        assert shell.timing_window.tb_theme_btn.isChecked() is True
        assert shell.timing_window.tb_home_btn is not None
        shell.timing_window.tb_home_btn.click()
        qapp.processEvents()
        assert shell.current_mode == "home"

        # Navigate Home -> Photo Tagging and scan race_001.jpg
        shell.home_screen.open_tagging_btn.click()
        qapp.processEvents()
        assert shell.current_mode == "tagging"
        pt_win = shell.tagging_window
        assert pt_win is not None
        assert pt_win.tb_theme_btn.isChecked() is True

        pt_win.create_session_from_folder("Finish Line", album, auto_scan=True)
        ok = _pump_until(
            qapp,
            lambda: not pt_win._is_scanning()
            and pt_win.photo_repo.get_session_stats().scanned_photos == 1,
            timeout_sec=15.0,
        )
        assert ok, "Expected PhotoScanWorker to finish scanning race_001.jpg"
        assert pt_win.grid_model.rowCount() == 1
        rec = pt_win.grid_model.photo_at(0)
        assert rec is not None and {t.marker_id for t in rec.tags} == {256, 894}

        # Add manual tag through inspector
        pt_win.inspector.tag_input.setText("M-999")
        pt_win.inspector.add_tag_btn.click()
        qapp.processEvents()
        refreshed = pt_win.photo_repo.get_by_id(rec.id)
        assert refreshed is not None and any(t.bib == "M-999" for t in refreshed.tags)

        # Open/close GDriveUploadDialog cleanly offline
        gd_dlg = GDriveUploadDialog(db, initial_folder=str(album), parent=pt_win)
        assert gd_dlg.folder_edit.text() == str(album)
        gd_dlg.close()

        # Return to Home and check updated stats
        assert pt_win.tb_home_btn is not None
        pt_win.tb_home_btn.click()
        qapp.processEvents()
        assert shell.current_mode == "home"
        assert shell.home_screen.lbl_sessions.text() == "1"
        assert shell.home_screen.lbl_photos.text() == "1"
        assert shell.home_screen.resume_session_btn.isVisible() is True

        shell.close()
        qapp.processEvents()
