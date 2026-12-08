"""Repository classes encapsulating all SQLite CRUD queries."""

from __future__ import annotations

from dataclasses import asdict
import json
import secrets
import sqlite3
from typing import Any

from timing_studio.domain.models import (
    AudioConfig,
    CameraConfig,
    CaptureConfig,
    CaptureRecord,
    Checkpoint,
    CVProfile,
    GateConfig,
    GDriveConfig,
    OverlayConfig,
    PathsConfig,
    PhotoTaggingConfig,
    RaceLog,
    Runner,
)
from .database import DatabaseManager
from .schema import BUILTIN_CV_PROFILES, utc_now_iso


class SettingsRepository:
    """Typed access to SQLite app_settings key-value store."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def get_value(self, section: str, key: str, default: Any = None) -> Any:
        row = self.db.get_connection().execute(
            "SELECT value_json FROM app_settings WHERE section = ? AND key = ?",
            (section, key),
        ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except json.JSONDecodeError:
            return default

    def set_value(self, section: str, key: str, value: Any) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (section, key, value_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(section, key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (section, key, json.dumps(value), now),
            )

    def get_section(self, section: str) -> dict[str, Any]:
        rows = self.db.get_connection().execute(
            "SELECT key, value_json FROM app_settings WHERE section = ?",
            (section,),
        ).fetchall()
        out: dict[str, Any] = {}
        for row in rows:
            try:
                out[str(row["key"])] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                continue
        return out

    def save_section(self, section: str, values: dict[str, Any]) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            for key, value in values.items():
                conn.execute(
                    """
                    INSERT INTO app_settings (section, key, value_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(section, key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (section, key, json.dumps(value), now),
                )

    def load_paths(self) -> PathsConfig:
        raw = self.get_section("paths")
        defaults = asdict(PathsConfig())
        defaults.update({k: str(v) for k, v in raw.items() if k in defaults})
        return PathsConfig(**defaults)

    def save_paths(self, cfg: PathsConfig) -> None:
        self.save_section("paths", asdict(cfg))

    def load_camera(self) -> CameraConfig:
        raw = self.get_section("camera")
        defaults = asdict(CameraConfig())
        for k, v in raw.items():
            if k in defaults:
                defaults[k] = v
        return CameraConfig(**defaults)

    def save_camera(self, cfg: CameraConfig) -> None:
        self.save_section("camera", asdict(cfg))

    def load_gate(self) -> GateConfig:
        raw = self.get_section("gate")
        defaults = asdict(GateConfig())
        for k, v in raw.items():
            if k in defaults:
                defaults[k] = v
        return GateConfig(**defaults)

    def save_gate(self, cfg: GateConfig) -> None:
        self.save_section("gate", asdict(cfg))

    def load_overlay(self) -> OverlayConfig:
        raw = self.get_section("overlay")
        defaults = asdict(OverlayConfig())
        for k, v in raw.items():
            if k in defaults:
                if k == "roi_rect" and isinstance(v, (list, tuple)) and len(v) == 4:
                    defaults[k] = tuple(float(x) for x in v)
                else:
                    defaults[k] = v
        return OverlayConfig(**defaults)

    def save_overlay(self, cfg: OverlayConfig) -> None:
        data = asdict(cfg)
        data["roi_rect"] = list(cfg.roi_rect)
        self.save_section("overlay", data)

    def load_capture(self) -> CaptureConfig:
        raw = self.get_section("capture")
        defaults = asdict(CaptureConfig())
        for k, v in raw.items():
            if k in defaults:
                defaults[k] = v
        return CaptureConfig(**defaults)

    def save_capture(self, cfg: CaptureConfig) -> None:
        self.save_section("capture", asdict(cfg))

    def load_audio(self) -> AudioConfig:
        raw = self.get_section("audio")
        defaults = asdict(AudioConfig())
        for k, v in raw.items():
            if k in defaults:
                defaults[k] = v
        return AudioConfig(**defaults)

    def save_audio(self, cfg: AudioConfig) -> None:
        self.save_section("audio", asdict(cfg))

    def load_photo_tagging(self) -> PhotoTaggingConfig:
        raw = self.get_section("photo_tagging")
        defaults = asdict(PhotoTaggingConfig())
        for k, v in raw.items():
            if k in defaults:
                defaults[k] = int(v)
        return PhotoTaggingConfig(**defaults)

    def save_photo_tagging(self, cfg: PhotoTaggingConfig) -> None:
        self.save_section("photo_tagging", asdict(cfg))

    def load_gdrive(self) -> GDriveConfig:
        raw = self.get_section("gdrive")
        defaults = asdict(GDriveConfig())
        for k, v in raw.items():
            if k in defaults:
                defaults[k] = v
        defaults["max_concurrent_uploads"] = max(1, min(6, int(defaults["max_concurrent_uploads"])))
        defaults["chunk_size_mb"] = max(1, min(64, int(defaults["chunk_size_mb"])))
        return GDriveConfig(**defaults)

    def save_gdrive(self, cfg: GDriveConfig) -> None:
        self.save_section("gdrive", asdict(cfg))

    def get_ui_state(self) -> dict[str, Any]:
        return self.get_section("ui")

    def set_ui_state(self, key: str, value: Any) -> None:
        self.set_value("ui", key, value)


class ProfileRepository:
    """CRUD and active-selection management for CV tuning profiles."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_profile(row: sqlite3.Row) -> CVProfile:
        return CVProfile(
            id=int(row["id"]),
            name=str(row["name"]),
            is_builtin=bool(row["is_builtin"]),
            use_adaptive=bool(row["use_adaptive"]),
            use_otsu=bool(row["use_otsu"]),
            at_block_size=int(row["at_block_size"]),
            at_c=float(row["at_c"]),
            min_perim=int(row["min_perim"]),
            poly_eps=float(row["poly_eps"]),
            nested_only=bool(row["nested_only"]),
            subpix_refine=bool(row["subpix_refine"]),
            border_black_ratio=float(row["border_black_ratio"]),
            cell_sample_margin=float(row["cell_sample_margin"]),
            max_hamming=int(row["max_hamming"]),
            face_enabled=bool(row["face_enabled"]),
            face_confidence=float(row["face_confidence"]),
            face_scale=float(row["face_scale"]),
            face_interval=int(row["face_interval"]),
            face_only_with_markers=bool(row["face_only_with_markers"]),
        )

    def list_all(self) -> list[CVProfile]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM cv_profiles ORDER BY is_builtin DESC, id ASC"
        ).fetchall()
        return [self._row_to_profile(r) for r in rows]

    def get_by_id(self, profile_id: int) -> CVProfile | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM cv_profiles WHERE id = ?",
            (profile_id,),
        ).fetchone()
        return self._row_to_profile(row) if row is not None else None

    def get_active(self) -> CVProfile:
        settings = SettingsRepository(self.db)
        active_id = settings.get_value("cv", "active_profile_id")
        if active_id is not None:
            prof = self.get_by_id(int(active_id))
            if prof is not None:
                return prof
        profiles = self.list_all()
        if not profiles:
            raise RuntimeError("No CV profiles exist in database")
        self.set_active(int(profiles[0].id or 1))
        return profiles[0]

    def set_active(self, profile_id: int) -> None:
        if self.get_by_id(profile_id) is None:
            raise ValueError(f"CV profile id={profile_id} not found")
        SettingsRepository(self.db).set_value("cv", "active_profile_id", int(profile_id))

    def save_profile(self, profile: CVProfile) -> CVProfile:
        """Update an existing profile by ID or insert a new one."""
        with self.db.transaction() as conn:
            if profile.id is not None:
                conn.execute(
                    """
                    UPDATE cv_profiles SET
                        name = ?, use_adaptive = ?, use_otsu = ?, at_block_size = ?, at_c = ?,
                        min_perim = ?, poly_eps = ?, nested_only = ?, subpix_refine = ?,
                        border_black_ratio = ?, cell_sample_margin = ?, max_hamming = ?,
                        face_enabled = ?, face_confidence = ?, face_scale = ?, face_interval = ?,
                        face_only_with_markers = ?
                    WHERE id = ?
                    """,
                    (
                        profile.name,
                        int(profile.use_adaptive),
                        int(profile.use_otsu),
                        int(profile.at_block_size),
                        float(profile.at_c),
                        int(profile.min_perim),
                        float(profile.poly_eps),
                        int(profile.nested_only),
                        int(profile.subpix_refine),
                        float(profile.border_black_ratio),
                        float(profile.cell_sample_margin),
                        int(profile.max_hamming),
                        int(profile.face_enabled),
                        float(profile.face_confidence),
                        float(profile.face_scale),
                        int(profile.face_interval),
                        int(profile.face_only_with_markers),
                        int(profile.id),
                    ),
                )
                updated = self.get_by_id(int(profile.id))
                assert updated is not None
                return updated

            cur = conn.execute(
                """
                INSERT INTO cv_profiles (
                    name, is_builtin, use_adaptive, use_otsu, at_block_size, at_c,
                    min_perim, poly_eps, nested_only, subpix_refine,
                    border_black_ratio, cell_sample_margin, max_hamming,
                    face_enabled, face_confidence, face_scale, face_interval,
                    face_only_with_markers
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile.name,
                    int(profile.is_builtin),
                    int(profile.use_adaptive),
                    int(profile.use_otsu),
                    int(profile.at_block_size),
                    float(profile.at_c),
                    int(profile.min_perim),
                    float(profile.poly_eps),
                    int(profile.nested_only),
                    int(profile.subpix_refine),
                    float(profile.border_black_ratio),
                    float(profile.cell_sample_margin),
                    int(profile.max_hamming),
                    int(profile.face_enabled),
                    float(profile.face_confidence),
                    float(profile.face_scale),
                    int(profile.face_interval),
                    int(profile.face_only_with_markers),
                ),
            )
            created = self.get_by_id(int(cur.lastrowid))
            assert created is not None
            return created

    def create_custom_profile(self, name: str, base: CVProfile) -> CVProfile:
        """Create a custom profile cloned from base values and mark it active."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Profile name cannot be empty")
        custom = CVProfile(
            id=None,
            name=clean_name,
            is_builtin=False,
            use_adaptive=base.use_adaptive,
            use_otsu=base.use_otsu,
            at_block_size=base.at_block_size,
            at_c=base.at_c,
            min_perim=base.min_perim,
            poly_eps=base.poly_eps,
            nested_only=base.nested_only,
            subpix_refine=base.subpix_refine,
            border_black_ratio=base.border_black_ratio,
            cell_sample_margin=base.cell_sample_margin,
            max_hamming=base.max_hamming,
            face_enabled=base.face_enabled,
            face_confidence=base.face_confidence,
            face_scale=base.face_scale,
            face_interval=base.face_interval,
            face_only_with_markers=base.face_only_with_markers,
        )
        saved = self.save_profile(custom)
        assert saved.id is not None
        self.set_active(saved.id)
        return saved

    def delete_profile(self, profile_id: int) -> None:
        prof = self.get_by_id(profile_id)
        if prof is None:
            return
        if prof.is_builtin:
            raise ValueError("Built-in profiles cannot be deleted")
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM cv_profiles WHERE id = ?", (profile_id,))
        remaining = self.list_all()
        if remaining and remaining[0].id is not None:
            settings = SettingsRepository(self.db)
            if settings.get_value("cv", "active_profile_id") == profile_id:
                self.set_active(remaining[0].id)

    def reset_builtin_profile(self, profile_id: int) -> CVProfile:
        prof = self.get_by_id(profile_id)
        if prof is None:
            raise ValueError("Profile not found")
        template = next((p for p in BUILTIN_CV_PROFILES if p.name == prof.name), None)
        if template is None:
            raise ValueError("Only built-in profiles can be reset to factory defaults")
        restored = CVProfile(**asdict(template))
        restored.id = prof.id
        restored.is_builtin = True
        return self.save_profile(restored)


class CheckpointRepository:
    """CRUD and active checkpoint tracking."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_cp(row: sqlite3.Row) -> Checkpoint:
        return Checkpoint(
            id=int(row["id"]),
            name=str(row["name"]),
            distance_km=float(row["distance_km"]),
            default_start_time=str(row["default_start_time"]),
            notes=str(row["notes"]),
            is_active=bool(row["is_active"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list_all(self) -> list[Checkpoint]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM checkpoints ORDER BY is_active DESC, id ASC"
        ).fetchall()
        return [self._row_to_cp(r) for r in rows]

    def get_by_id(self, checkpoint_id: int) -> Checkpoint | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM checkpoints WHERE id = ?",
            (checkpoint_id,),
        ).fetchone()
        return self._row_to_cp(row) if row is not None else None

    def get_by_name(self, name: str) -> Checkpoint | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM checkpoints WHERE name = ?",
            (name,),
        ).fetchone()
        return self._row_to_cp(row) if row is not None else None

    def get_active(self) -> Checkpoint:
        row = self.db.get_connection().execute(
            "SELECT * FROM checkpoints WHERE is_active = 1 LIMIT 1"
        ).fetchone()
        if row is not None:
            return self._row_to_cp(row)
        all_cps = self.list_all()
        if not all_cps:
            return self.create(Checkpoint(name="CP 1 - Main Gate", is_active=True))
        assert all_cps[0].id is not None
        self.set_active(all_cps[0].id)
        return self.get_active()

    def set_active(self, checkpoint_id: int) -> None:
        if self.get_by_id(checkpoint_id) is None:
            raise ValueError(f"Checkpoint id={checkpoint_id} not found")
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute("UPDATE checkpoints SET is_active = 0, updated_at = ?", (now,))
            conn.execute(
                "UPDATE checkpoints SET is_active = 1, updated_at = ? WHERE id = ?",
                (now, checkpoint_id),
            )

    def create(self, cp: Checkpoint) -> Checkpoint:
        name = cp.name.strip()
        if not name:
            raise ValueError("Checkpoint name cannot be empty")
        now = utc_now_iso()
        with self.db.transaction() as conn:
            if cp.is_active:
                conn.execute("UPDATE checkpoints SET is_active = 0, updated_at = ?", (now,))
            cur = conn.execute(
                """
                INSERT INTO checkpoints (
                    name, distance_km, default_start_time, notes, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    float(cp.distance_km),
                    cp.default_start_time.strip() or "06:00:00",
                    cp.notes.strip(),
                    int(cp.is_active),
                    now,
                    now,
                ),
            )
            created = self.get_by_id(int(cur.lastrowid))
            assert created is not None
            return created

    def update(self, cp: Checkpoint) -> Checkpoint:
        if cp.id is None:
            raise ValueError("Checkpoint ID is required for update")
        name = cp.name.strip()
        if not name:
            raise ValueError("Checkpoint name cannot be empty")
        now = utc_now_iso()
        with self.db.transaction() as conn:
            if cp.is_active:
                conn.execute("UPDATE checkpoints SET is_active = 0, updated_at = ?", (now,))
            conn.execute(
                """
                UPDATE checkpoints SET
                    name = ?, distance_km = ?, default_start_time = ?,
                    notes = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    float(cp.distance_km),
                    cp.default_start_time.strip() or "06:00:00",
                    cp.notes.strip(),
                    int(cp.is_active),
                    now,
                    int(cp.id),
                ),
            )
        updated = self.get_by_id(int(cp.id))
        assert updated is not None
        return updated

    def delete(self, checkpoint_id: int) -> None:
        cps = self.list_all()
        if len(cps) <= 1:
            raise ValueError("Cannot delete the last remaining checkpoint")
        target = self.get_by_id(checkpoint_id)
        if target is None:
            return
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM checkpoints WHERE id = ?", (checkpoint_id,))
        if target.is_active:
            remaining = self.list_all()
            if remaining and remaining[0].id is not None:
                self.set_active(remaining[0].id)


class RunnerRepository:
    """CRUD and marker assignment queries for registered runners."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_runner(row: sqlite3.Row) -> Runner:
        return Runner(
            id=int(row["id"]),
            marker_id=int(row["marker_id"]),
            bib=str(row["bib"]),
            name=str(row["name"]),
            nationality=str(row["nationality"]),
            gender=str(row["gender"]),
            category=str(row["category"]),
            team=str(row["team"]),
            start_time=str(row["start_time"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list_all(self, search: str = "") -> list[Runner]:
        conn = self.db.get_connection()
        term = search.strip()
        if term:
            like = f"%{term}%"
            rows = conn.execute(
                """
                SELECT * FROM runners
                WHERE bib LIKE ? OR name LIKE ? OR category LIKE ? OR team LIKE ?
                      OR CAST(marker_id AS TEXT) LIKE ?
                ORDER BY bib ASC
                """,
                (like, like, like, like, like),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM runners ORDER BY bib ASC").fetchall()
        return [self._row_to_runner(r) for r in rows]

    def get_by_id(self, runner_id: int) -> Runner | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM runners WHERE id = ?",
            (runner_id,),
        ).fetchone()
        return self._row_to_runner(row) if row is not None else None

    def get_by_marker_id(self, marker_id: int) -> Runner | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM runners WHERE marker_id = ?",
            (marker_id,),
        ).fetchone()
        return self._row_to_runner(row) if row is not None else None

    def get_by_bib(self, bib: str) -> Runner | None:
        row = self.db.get_connection().execute(
            "SELECT * FROM runners WHERE bib = ?",
            (bib.strip(),),
        ).fetchone()
        return self._row_to_runner(row) if row is not None else None

    def get_map_by_marker_id(self) -> dict[int, Runner]:
        return {r.marker_id: r for r in self.list_all()}

    def create(self, runner: Runner) -> Runner:
        bib = runner.bib.strip()
        name = runner.name.strip()
        if not bib or not name:
            raise ValueError("Runner BIB and Name are required")
        now = utc_now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO runners (
                    marker_id, bib, name, nationality, gender, category, team,
                    start_time, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(runner.marker_id),
                    bib,
                    name,
                    runner.nationality.strip() or "INA",
                    runner.gender.strip() or "-",
                    runner.category.strip() or "-",
                    runner.team.strip(),
                    runner.start_time.strip() or "06:00:00",
                    now,
                    now,
                ),
            )
            created = self.get_by_id(int(cur.lastrowid))
            assert created is not None
            return created

    def update(self, runner: Runner) -> Runner:
        if runner.id is None:
            raise ValueError("Runner ID is required for update")
        bib = runner.bib.strip()
        name = runner.name.strip()
        if not bib or not name:
            raise ValueError("Runner BIB and Name are required")
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE runners SET
                    marker_id = ?, bib = ?, name = ?, nationality = ?,
                    gender = ?, category = ?, team = ?, start_time = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    int(runner.marker_id),
                    bib,
                    name,
                    runner.nationality.strip() or "INA",
                    runner.gender.strip() or "-",
                    runner.category.strip() or "-",
                    runner.team.strip(),
                    runner.start_time.strip() or "06:00:00",
                    now,
                    int(runner.id),
                ),
            )
        updated = self.get_by_id(int(runner.id))
        assert updated is not None
        return updated

    def delete(self, runner_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM runners WHERE id = ?", (runner_id,))

    def next_random_unused_marker_id(self, max_codes: int = 22000) -> int:
        if max_codes <= 0:
            raise ValueError("Dictionary size must be positive")
        used_rows = self.db.get_connection().execute(
            "SELECT marker_id FROM runners"
        ).fetchall()
        used = {int(r["marker_id"]) for r in used_rows}
        if len(used) >= max_codes:
            raise RuntimeError("All marker IDs in dictionary are already assigned")
        if max_codes - len(used) > 256:
            for _ in range(500):
                candidate = secrets.randbelow(max_codes)
                if candidate not in used:
                    return candidate
        available = [i for i in range(max_codes) if i not in used]
        return secrets.choice(available)

    def bulk_upsert(self, runners: list[Runner]) -> int:
        """Upsert runners matched by bib or marker_id inside one transaction."""
        now = utc_now_iso()
        count = 0
        with self.db.transaction() as conn:
            for r in runners:
                bib = r.bib.strip()
                name = r.name.strip()
                if not bib or not name:
                    continue
                existing = conn.execute(
                    "SELECT id FROM runners WHERE marker_id = ? OR bib = ? LIMIT 1",
                    (int(r.marker_id), bib),
                ).fetchone()
                if existing is not None:
                    conn.execute(
                        """
                        UPDATE runners SET
                            marker_id = ?, bib = ?, name = ?, nationality = ?,
                            gender = ?, category = ?, team = ?, start_time = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            int(r.marker_id),
                            bib,
                            name,
                            r.nationality.strip() or "INA",
                            r.gender.strip() or "-",
                            r.category.strip() or "-",
                            r.team.strip(),
                            r.start_time.strip() or "06:00:00",
                            now,
                            int(existing["id"]),
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO runners (
                            marker_id, bib, name, nationality, gender, category,
                            team, start_time, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(r.marker_id),
                            bib,
                            name,
                            r.nationality.strip() or "INA",
                            r.gender.strip() or "-",
                            r.category.strip() or "-",
                            r.team.strip(),
                            r.start_time.strip() or "06:00:00",
                            now,
                            now,
                        ),
                    )
                count += 1
        return count


class RaceLogRepository:
    """SQLite persistence for checkpoint crossing logs."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_log(row: sqlite3.Row) -> RaceLog:
        return RaceLog(
            id=int(row["id"]),
            checkpoint_id=int(row["checkpoint_id"]),
            checkpoint_name=str(row["checkpoint_name"]),
            runner_id=int(row["runner_id"]) if row["runner_id"] is not None else None,
            marker_id=int(row["marker_id"]),
            bib=str(row["bib"]),
            runner_name=str(row["runner_name"]),
            category=str(row["category"]),
            crossed_at_epoch=float(row["crossed_at_epoch"]),
            crossed_at_iso=str(row["crossed_at_iso"]),
            elapsed_sec=float(row["elapsed_sec"]) if row["elapsed_sec"] is not None else None,
            pace_sec_per_km=(
                float(row["pace_sec_per_km"])
                if row["pace_sec_per_km"] is not None
                else None
            ),
            hamming_dist=int(row["hamming_dist"]),
            lap_number=int(row["lap_number"]),
            source_type=str(row["source_type"]),
            snapshot_path=str(row["snapshot_path"]),
            notes=str(row["notes"]),
        )

    def insert(self, log: RaceLog) -> RaceLog:
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO race_logs (
                    checkpoint_id, runner_id, marker_id, bib, runner_name, category,
                    crossed_at_epoch, crossed_at_iso, elapsed_sec, pace_sec_per_km,
                    hamming_dist, lap_number, source_type, snapshot_path, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(log.checkpoint_id),
                    int(log.runner_id) if log.runner_id is not None else None,
                    int(log.marker_id),
                    log.bib,
                    log.runner_name,
                    log.category,
                    float(log.crossed_at_epoch),
                    log.crossed_at_iso,
                    float(log.elapsed_sec) if log.elapsed_sec is not None else None,
                    (
                        float(log.pace_sec_per_km)
                        if log.pace_sec_per_km is not None
                        else None
                    ),
                    int(log.hamming_dist),
                    int(log.lap_number),
                    log.source_type,
                    log.snapshot_path,
                    log.notes,
                ),
            )
            log_id = int(cur.lastrowid)
        row = self.db.get_connection().execute(
            """
            SELECT l.*, c.name AS checkpoint_name
            FROM race_logs l
            JOIN checkpoints c ON c.id = l.checkpoint_id
            WHERE l.id = ?
            """,
            (log_id,),
        ).fetchone()
        assert row is not None
        return self._row_to_log(row)

    def list_logs(
        self,
        checkpoint_id: int | None = None,
        search: str = "",
        category: str = "",
    ) -> list[RaceLog]:
        clauses: list[str] = []
        params: list[Any] = []
        if checkpoint_id is not None:
            clauses.append("l.checkpoint_id = ?")
            params.append(int(checkpoint_id))
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append("(l.bib LIKE ? OR l.runner_name LIKE ? OR CAST(l.marker_id AS TEXT) LIKE ?)")
            params.extend([like, like, like])
        if category.strip():
            clauses.append("l.category = ?")
            params.append(category.strip())

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT l.*, c.name AS checkpoint_name
            FROM race_logs l
            JOIN checkpoints c ON c.id = l.checkpoint_id
            {where}
            ORDER BY l.crossed_at_epoch DESC, l.id DESC
        """
        rows = self.db.get_connection().execute(sql, params).fetchall()
        return [self._row_to_log(r) for r in rows]

    def get_latest_for_bib(self, checkpoint_id: int, bib: str) -> RaceLog | None:
        row = self.db.get_connection().execute(
            """
            SELECT l.*, c.name AS checkpoint_name
            FROM race_logs l
            JOIN checkpoints c ON c.id = l.checkpoint_id
            WHERE l.checkpoint_id = ? AND l.bib = ?
            ORDER BY l.crossed_at_epoch DESC, l.id DESC
            LIMIT 1
            """,
            (checkpoint_id, bib),
        ).fetchone()
        return self._row_to_log(row) if row is not None else None

    def count_laps(self, checkpoint_id: int, bib: str) -> int:
        row = self.db.get_connection().execute(
            "SELECT COUNT(*) FROM race_logs WHERE checkpoint_id = ? AND bib = ?",
            (checkpoint_id, bib),
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def update_snapshot_path(self, log_id: int, snapshot_path: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE race_logs SET snapshot_path = ? WHERE id = ?",
                (snapshot_path, int(log_id)),
            )

    def delete(self, log_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM race_logs WHERE id = ?", (int(log_id),))

    def clear_checkpoint(self, checkpoint_id: int) -> int:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM race_logs WHERE checkpoint_id = ?",
                (int(checkpoint_id),),
            )
            return int(cur.rowcount)


class CaptureRepository:
    """SQLite persistence for captured frame snapshots."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def insert(
        self,
        file_path: str,
        raw_file_path: str = "",
        race_log_id: int | None = None,
        checkpoint_id: int | None = None,
        detected_markers: list[int] | None = None,
    ) -> CaptureRecord:
        now = utc_now_iso()
        markers_json = json.dumps(detected_markers or [])
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO captures (
                    race_log_id, checkpoint_id, file_path, raw_file_path,
                    detected_markers_json, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(race_log_id) if race_log_id is not None else None,
                    int(checkpoint_id) if checkpoint_id is not None else None,
                    file_path,
                    raw_file_path,
                    markers_json,
                    now,
                ),
            )
            cap_id = int(cur.lastrowid)
        return CaptureRecord(
            id=cap_id,
            race_log_id=race_log_id,
            checkpoint_id=checkpoint_id,
            file_path=file_path,
            raw_file_path=raw_file_path,
            detected_markers_json=markers_json,
            captured_at=now,
        )

    def list_recent(self, limit: int = 50) -> list[CaptureRecord]:
        rows = self.db.get_connection().execute(
            "SELECT * FROM captures ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [
            CaptureRecord(
                id=int(r["id"]),
                race_log_id=int(r["race_log_id"]) if r["race_log_id"] is not None else None,
                checkpoint_id=(
                    int(r["checkpoint_id"]) if r["checkpoint_id"] is not None else None
                ),
                file_path=str(r["file_path"]),
                raw_file_path=str(r["raw_file_path"]),
                detected_markers_json=str(r["detected_markers_json"]),
                captured_at=str(r["captured_at"]),
            )
            for r in rows
        ]
