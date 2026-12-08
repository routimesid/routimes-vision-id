"""SQLite schema DDL, default settings, and built-in CV profile seeds."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from timing_studio.domain.models import (
    AudioConfig,
    CameraConfig,
    CaptureConfig,
    CVProfile,
    GateConfig,
    GDriveConfig,
    OverlayConfig,
    PathsConfig,
    PhotoTaggingConfig,
)

SCHEMA_VERSION = "2"

DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS app_settings (
        section    TEXT NOT NULL,
        key        TEXT NOT NULL,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (section, key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cv_profiles (
        id                     INTEGER PRIMARY KEY AUTOINCREMENT,
        name                   TEXT NOT NULL UNIQUE,
        is_builtin             INTEGER NOT NULL DEFAULT 0,
        use_adaptive           INTEGER NOT NULL DEFAULT 1,
        use_otsu               INTEGER NOT NULL DEFAULT 1,
        at_block_size          INTEGER NOT NULL DEFAULT 51,
        at_c                   REAL NOT NULL DEFAULT 11.0,
        min_perim              INTEGER NOT NULL DEFAULT 40,
        poly_eps               REAL NOT NULL DEFAULT 0.04,
        nested_only            INTEGER NOT NULL DEFAULT 0,
        subpix_refine          INTEGER NOT NULL DEFAULT 1,
        border_black_ratio     REAL NOT NULL DEFAULT 0.60,
        cell_sample_margin     REAL NOT NULL DEFAULT 0.30,
        max_hamming            INTEGER NOT NULL DEFAULT 2,
        face_enabled           INTEGER NOT NULL DEFAULT 1,
        face_confidence        REAL NOT NULL DEFAULT 0.50,
        face_scale             REAL NOT NULL DEFAULT 0.50,
        face_interval          INTEGER NOT NULL DEFAULT 2,
        face_only_with_markers INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS checkpoints (
        id                 INTEGER PRIMARY KEY AUTOINCREMENT,
        name               TEXT NOT NULL UNIQUE,
        distance_km        REAL NOT NULL DEFAULT 0.0,
        default_start_time TEXT NOT NULL DEFAULT '06:00:00',
        notes              TEXT NOT NULL DEFAULT '',
        is_active          INTEGER NOT NULL DEFAULT 0,
        created_at         TEXT NOT NULL,
        updated_at         TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runners (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        marker_id   INTEGER NOT NULL UNIQUE,
        bib         TEXT NOT NULL UNIQUE,
        name        TEXT NOT NULL,
        nationality TEXT NOT NULL DEFAULT 'INA',
        gender      TEXT NOT NULL DEFAULT '-',
        category    TEXT NOT NULL DEFAULT '-',
        team        TEXT NOT NULL DEFAULT '',
        start_time  TEXT NOT NULL DEFAULT '06:00:00',
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_runners_marker_id ON runners(marker_id)",
    "CREATE INDEX IF NOT EXISTS idx_runners_bib ON runners(bib)",
    """
    CREATE TABLE IF NOT EXISTS race_logs (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        checkpoint_id    INTEGER NOT NULL REFERENCES checkpoints(id) ON DELETE CASCADE,
        runner_id        INTEGER REFERENCES runners(id) ON DELETE SET NULL,
        marker_id        INTEGER NOT NULL,
        bib              TEXT NOT NULL,
        runner_name      TEXT NOT NULL,
        category         TEXT NOT NULL DEFAULT '-',
        crossed_at_epoch REAL NOT NULL,
        crossed_at_iso   TEXT NOT NULL,
        elapsed_sec      REAL,
        pace_sec_per_km  REAL,
        hamming_dist     INTEGER NOT NULL DEFAULT 0,
        lap_number       INTEGER NOT NULL DEFAULT 1,
        source_type      TEXT NOT NULL DEFAULT 'camera',
        snapshot_path    TEXT NOT NULL DEFAULT '',
        notes            TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_race_logs_cp_bib_epoch
        ON race_logs(checkpoint_id, bib, crossed_at_epoch)
    """,
    """
    CREATE TABLE IF NOT EXISTS captures (
        id                    INTEGER PRIMARY KEY AUTOINCREMENT,
        race_log_id           INTEGER REFERENCES race_logs(id) ON DELETE SET NULL,
        checkpoint_id         INTEGER REFERENCES checkpoints(id) ON DELETE SET NULL,
        file_path             TEXT NOT NULL,
        raw_file_path         TEXT NOT NULL DEFAULT '',
        detected_markers_json TEXT NOT NULL DEFAULT '[]',
        captured_at           TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS photo_sessions (
        id                      INTEGER PRIMARY KEY AUTOINCREMENT,
        name                    TEXT NOT NULL,
        source_dir              TEXT NOT NULL,
        include_subfolders      INTEGER NOT NULL DEFAULT 1,
        checkpoint_id           INTEGER REFERENCES checkpoints(id) ON DELETE SET NULL,
        cv_profile_id           INTEGER REFERENCES cv_profiles(id) ON DELETE SET NULL,
        scan_max_edge           INTEGER NOT NULL DEFAULT 2048,
        deep_fallback           INTEGER NOT NULL DEFAULT 1,
        camera_clock_offset_sec REAL NOT NULL DEFAULT 0.0,
        notes                   TEXT NOT NULL DEFAULT '',
        last_export_dir         TEXT NOT NULL DEFAULT '',
        created_at              TEXT NOT NULL,
        updated_at              TEXT NOT NULL,
        last_scanned_at         TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS photos (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id        INTEGER NOT NULL REFERENCES photo_sessions(id) ON DELETE CASCADE,
        file_path         TEXT NOT NULL,
        rel_path          TEXT NOT NULL,
        file_name         TEXT NOT NULL,
        file_size         INTEGER NOT NULL DEFAULT 0,
        mtime_ns          INTEGER NOT NULL DEFAULT 0,
        width             INTEGER NOT NULL DEFAULT 0,
        height            INTEGER NOT NULL DEFAULT 0,
        exif_orientation  INTEGER NOT NULL DEFAULT 1,
        captured_at_iso   TEXT NOT NULL DEFAULT '',
        captured_at_epoch REAL,
        camera_model      TEXT NOT NULL DEFAULT '',
        thumb_rel_path    TEXT NOT NULL DEFAULT '',
        scan_status       TEXT NOT NULL DEFAULT 'pending',
        scan_scale_px     INTEGER NOT NULL DEFAULT 0,
        scan_ms           REAL NOT NULL DEFAULT 0.0,
        scan_error        TEXT NOT NULL DEFAULT '',
        review_status     TEXT NOT NULL DEFAULT 'unreviewed',
        updated_at        TEXT NOT NULL,
        UNIQUE(session_id, file_path)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_photos_session_status
        ON photos(session_id, scan_status, review_status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_photos_session_captured
        ON photos(session_id, captured_at_epoch)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_photos_session_filename
        ON photos(session_id, file_name)
    """,
    """
    CREATE TABLE IF NOT EXISTS photo_tags (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        photo_id          INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
        runner_id         INTEGER REFERENCES runners(id) ON DELETE SET NULL,
        marker_id         INTEGER,
        bib               TEXT NOT NULL DEFAULT '',
        runner_name       TEXT NOT NULL DEFAULT '',
        category          TEXT NOT NULL DEFAULT '-',
        tag_source        TEXT NOT NULL DEFAULT 'auto',
        hamming_dist      INTEGER,
        border_ratio      REAL,
        source_pass       TEXT NOT NULL DEFAULT '',
        corners_norm_json TEXT NOT NULL DEFAULT '[]',
        is_verified       INTEGER NOT NULL DEFAULT 0,
        created_at        TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_photo_tags_photo ON photo_tags(photo_id)",
    "CREATE INDEX IF NOT EXISTS idx_photo_tags_bib ON photo_tags(bib)",
    "CREATE INDEX IF NOT EXISTS idx_photo_tags_marker ON photo_tags(marker_id)",
    "CREATE INDEX IF NOT EXISTS idx_photo_tags_runner ON photo_tags(runner_id)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_photo_tags_unique_marker
        ON photo_tags(photo_id, marker_id)
        WHERE marker_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS gdrive_upload_jobs (
        id                    INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id            INTEGER REFERENCES photo_sessions(id) ON DELETE SET NULL,
        local_root_dir        TEXT NOT NULL,
        remote_root_folder_id TEXT NOT NULL DEFAULT '',
        remote_root_name      TEXT NOT NULL DEFAULT '',
        remote_root_url       TEXT NOT NULL DEFAULT '',
        upload_mode           TEXT NOT NULL DEFAULT 'mirror',
        image_quality_mode    TEXT NOT NULL DEFAULT 'original',
        share_mode            TEXT NOT NULL DEFAULT 'private',
        total_files           INTEGER NOT NULL DEFAULT 0,
        total_bytes           INTEGER NOT NULL DEFAULT 0,
        uploaded_files        INTEGER NOT NULL DEFAULT 0,
        uploaded_bytes        INTEGER NOT NULL DEFAULT 0,
        failed_files          INTEGER NOT NULL DEFAULT 0,
        status                TEXT NOT NULL DEFAULT 'queued',
        created_at            TEXT NOT NULL,
        updated_at            TEXT NOT NULL,
        completed_at          TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS gdrive_folders (
        job_id           INTEGER NOT NULL REFERENCES gdrive_upload_jobs(id) ON DELETE CASCADE,
        rel_dir          TEXT NOT NULL,
        remote_folder_id TEXT NOT NULL,
        remote_web_link  TEXT NOT NULL DEFAULT '',
        bib              TEXT NOT NULL DEFAULT '',
        runner_name      TEXT NOT NULL DEFAULT '',
        category         TEXT NOT NULL DEFAULT '',
        photo_count      INTEGER NOT NULL DEFAULT 0,
        share_enabled    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (job_id, rel_dir)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS gdrive_upload_items (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id           INTEGER NOT NULL REFERENCES gdrive_upload_jobs(id) ON DELETE CASCADE,
        source_photo_id  INTEGER REFERENCES photos(id) ON DELETE SET NULL,
        content_key      TEXT NOT NULL DEFAULT '',
        local_path       TEXT NOT NULL,
        rel_path         TEXT NOT NULL,
        rel_dir          TEXT NOT NULL DEFAULT '',
        file_name        TEXT NOT NULL,
        file_size        INTEGER NOT NULL DEFAULT 0,
        mtime_ns         INTEGER NOT NULL DEFAULT 0,
        remote_folder_id TEXT NOT NULL DEFAULT '',
        remote_file_id   TEXT NOT NULL DEFAULT '',
        remote_web_link  TEXT NOT NULL DEFAULT '',
        is_shortcut      INTEGER NOT NULL DEFAULT 0,
        resumable_uri    TEXT NOT NULL DEFAULT '',
        bytes_uploaded   INTEGER NOT NULL DEFAULT 0,
        status           TEXT NOT NULL DEFAULT 'pending',
        retry_count      INTEGER NOT NULL DEFAULT 0,
        last_error       TEXT NOT NULL DEFAULT '',
        updated_at       TEXT NOT NULL,
        UNIQUE(job_id, rel_path)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_gdrive_items_job_status
        ON gdrive_upload_items(job_id, status)
    """,
)


BUILTIN_CV_PROFILES: tuple[CVProfile, ...] = (
    CVProfile(
        name="Balanced (Default)",
        is_builtin=True,
        use_adaptive=True,
        use_otsu=True,
        at_block_size=51,
        at_c=11.0,
        min_perim=40,
        poly_eps=0.04,
        nested_only=False,
        subpix_refine=True,
        border_black_ratio=0.60,
        cell_sample_margin=0.30,
        max_hamming=2,
        face_enabled=True,
        face_confidence=0.50,
        face_scale=0.50,
        face_interval=2,
        face_only_with_markers=True,
    ),
    CVProfile(
        name="Outdoor Bright",
        is_builtin=True,
        use_adaptive=True,
        use_otsu=False,
        at_block_size=65,
        at_c=15.0,
        min_perim=45,
        poly_eps=0.04,
        nested_only=True,
        subpix_refine=True,
        border_black_ratio=0.65,
        cell_sample_margin=0.30,
        max_hamming=2,
        face_enabled=True,
        face_confidence=0.55,
        face_scale=0.50,
        face_interval=3,
        face_only_with_markers=True,
    ),
    CVProfile(
        name="Low Light / Night",
        is_builtin=True,
        use_adaptive=True,
        use_otsu=True,
        at_block_size=35,
        at_c=5.0,
        min_perim=32,
        poly_eps=0.05,
        nested_only=False,
        subpix_refine=True,
        border_black_ratio=0.55,
        cell_sample_margin=0.28,
        max_hamming=2,
        face_enabled=True,
        face_confidence=0.40,
        face_scale=0.50,
        face_interval=2,
        face_only_with_markers=True,
    ),
    CVProfile(
        name="High-Speed Timing",
        is_builtin=True,
        use_adaptive=True,
        use_otsu=False,
        at_block_size=45,
        at_c=11.0,
        min_perim=45,
        poly_eps=0.04,
        nested_only=True,
        subpix_refine=False,
        border_black_ratio=0.60,
        cell_sample_margin=0.30,
        max_hamming=2,
        face_enabled=False,
        face_confidence=0.50,
        face_scale=0.50,
        face_interval=4,
        face_only_with_markers=True,
    ),
    CVProfile(
        name="Clean / Synthetic",
        is_builtin=True,
        use_adaptive=False,
        use_otsu=True,
        at_block_size=51,
        at_c=11.0,
        min_perim=30,
        poly_eps=0.035,
        nested_only=False,
        subpix_refine=True,
        border_black_ratio=0.70,
        cell_sample_margin=0.30,
        max_hamming=1,
        face_enabled=True,
        face_confidence=0.50,
        face_scale=0.50,
        face_interval=1,
        face_only_with_markers=False,
    ),
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_paths_config(project_root: Path | None = None) -> PathsConfig:
    """Resolve default asset and output paths relative to workspace/project root."""
    if project_root is None:
        # .../routimes-vision-id/src/timing_studio/persistence/schema.py -> routimes-vision-id
        project_root = Path(__file__).resolve().parents[3]

    dict_candidate = project_root / "data" / "dict_6x6.json"
    model_candidate = project_root / "data" / "blaze_face_short_range.tflite"
    captures_dir = project_root / "data" / "captures"
    recordings_dir = project_root / "data" / "recordings"
    photo_cache_dir = project_root / "data" / "photo_cache"
    photo_exports_dir = project_root / "data" / "photo_exports"

    return PathsConfig(
        dict_path=str(dict_candidate),
        face_model_path=str(model_candidate),
        captures_dir=str(captures_dir),
        recordings_dir=str(recordings_dir),
        photo_cache_dir=str(photo_cache_dir),
        photo_exports_dir=str(photo_exports_dir),
    )


def default_settings_sections(project_root: Path | None = None) -> dict[str, dict[str, object]]:
    """Build default app_settings section dictionaries."""
    paths = asdict(default_paths_config(project_root))
    overlay = asdict(OverlayConfig())
    overlay["roi_rect"] = list(overlay["roi_rect"])
    return {
        "paths": paths,
        "camera": asdict(CameraConfig()),
        "gate": asdict(GateConfig()),
        "overlay": overlay,
        "capture": asdict(CaptureConfig()),
        "audio": asdict(AudioConfig()),
        "photo_tagging": asdict(PhotoTaggingConfig()),
        "gdrive": asdict(GDriveConfig()),
        "ui": {
            "window_geometry_b64": "",
            "window_state_b64": "",
            "last_source_mode": "camera",
            "last_video_path": "",
            "last_image_path": "",
            "last_batch_dir": "",
            "theme": "dark",
            "last_photo_session_id": None,
        },
    }


def init_schema_and_seed(conn: sqlite3.Connection, project_root: Path | None = None) -> None:
    """Create schema tables, indexes, and idempotently seed initial defaults."""
    for ddl in DDL_STATEMENTS:
        conn.execute(ddl)

    conn.execute(
        "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
        ("schema_version", SCHEMA_VERSION),
    )

    now = utc_now_iso()

    # Seed app_settings without overwriting user modifications.
    for section, mapping in default_settings_sections(project_root).items():
        for key, value in mapping.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (section, key, value_json, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (section, key, json.dumps(value), now),
            )

    # Seed built-in CV profiles if missing.
    for profile in BUILTIN_CV_PROFILES:
        conn.execute(
            """
            INSERT OR IGNORE INTO cv_profiles (
                name, is_builtin, use_adaptive, use_otsu, at_block_size, at_c,
                min_perim, poly_eps, nested_only, subpix_refine,
                border_black_ratio, cell_sample_margin, max_hamming,
                face_enabled, face_confidence, face_scale, face_interval,
                face_only_with_markers
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile.name,
                1,
                int(profile.use_adaptive),
                int(profile.use_otsu),
                profile.at_block_size,
                profile.at_c,
                profile.min_perim,
                profile.poly_eps,
                int(profile.nested_only),
                int(profile.subpix_refine),
                profile.border_black_ratio,
                profile.cell_sample_margin,
                profile.max_hamming,
                int(profile.face_enabled),
                profile.face_confidence,
                profile.face_scale,
                profile.face_interval,
                int(profile.face_only_with_markers),
            ),
        )

    # Ensure active_profile_id points to a valid profile.
    row = conn.execute(
        "SELECT id FROM cv_profiles WHERE name = ?",
        (BUILTIN_CV_PROFILES[0].name,),
    ).fetchone()
    if row is not None:
        conn.execute(
            """
            INSERT OR IGNORE INTO app_settings (section, key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            ("cv", "active_profile_id", json.dumps(int(row["id"])), now),
        )

    # Seed default checkpoint only when checkpoints table is empty.
    cp_count = conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
    if cp_count == 0:
        conn.execute(
            """
            INSERT INTO checkpoints (
                name, distance_km, default_start_time, notes, is_active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("CP 1 - Main Gate", 0.0, "06:00:00", "Default timing gate", 1, now, now),
        )
