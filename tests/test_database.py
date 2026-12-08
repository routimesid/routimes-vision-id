"""Tests for SQLite schema seeding, repositories, WAL mode, and legacy importers."""

from __future__ import annotations

from pathlib import Path
import pytest

from timing_studio.domain.models import Checkpoint, CVProfile, Runner
from timing_studio.persistence import (
    CaptureRepository,
    CheckpointRepository,
    DatabaseManager,
    ProfileRepository,
    RaceLogRepository,
    RunnerRepository,
    SettingsRepository,
    auto_import_workspace_legacy_if_fresh,
    import_legacy_runners,
    import_legacy_settings,
    import_legacy_times,
    import_runners_csv,
)


def test_schema_seeding_and_wal_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "studio.db"
    with DatabaseManager(db_path) as db:
        mode = db.get_connection().execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"

        profiles = ProfileRepository(db).list_all()
        assert len(profiles) == 5
        assert profiles[0].is_builtin is True

        active_profile = ProfileRepository(db).get_active()
        assert active_profile.name == "Balanced (Default)"

        active_cp = CheckpointRepository(db).get_active()
        assert active_cp.name == "CP 1 - Main Gate"
        assert active_cp.is_active is True

        gate_cfg = SettingsRepository(db).load_gate()
        assert gate_cfg.armed is False
        assert gate_cfg.position_ratio == pytest.approx(0.75)


def test_settings_and_profile_persistence_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "studio.db"
    with DatabaseManager(db_path) as db:
        settings_repo = SettingsRepository(db)
        gate = settings_repo.load_gate()
        gate.armed = True
        gate.position_ratio = 0.62
        gate.confirm_frames = 4
        settings_repo.save_gate(gate)

        overlay = settings_repo.load_overlay()
        overlay.roi_enabled = True
        overlay.roi_rect = (0.1, 0.2, 0.8, 0.9)
        settings_repo.save_overlay(overlay)

        prof_repo = ProfileRepository(db)
        custom = prof_repo.create_custom_profile(
            "Night Ultra",
            CVProfile(
                at_block_size=37,
                at_c=6.5,
                nested_only=True,
                max_hamming=1,
            ),
        )
        assert custom.id is not None

    # Reopen DB to verify full persistence.
    with DatabaseManager(db_path) as db2:
        gate2 = SettingsRepository(db2).load_gate()
        assert gate2.armed is True
        assert gate2.position_ratio == pytest.approx(0.62)
        assert gate2.confirm_frames == 4

        overlay2 = SettingsRepository(db2).load_overlay()
        assert overlay2.roi_enabled is True
        assert overlay2.roi_rect == pytest.approx((0.1, 0.2, 0.8, 0.9))

        active_prof = ProfileRepository(db2).get_active()
        assert active_prof.name == "Night Ultra"
        assert active_prof.at_block_size == 37
        assert active_prof.nested_only is True


def test_runners_checkpoints_and_captures_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "studio.db"
    with DatabaseManager(db_path) as db:
        cp_repo = CheckpointRepository(db)
        cp2 = cp_repo.create(
            Checkpoint(name="CP 2 - Summit", distance_km=21.1, is_active=True)
        )
        assert cp2.id is not None
        assert cp_repo.get_active().name == "CP 2 - Summit"

        runner_repo = RunnerRepository(db)
        mid = runner_repo.next_random_unused_marker_id(22000)
        assert 0 <= mid < 22000
        created = runner_repo.create(
            Runner(
                marker_id=mid,
                bib="B-100",
                name="Siti Aminah",
                category="21K",
                start_time="05:30:00",
            )
        )
        assert created.id is not None
        assert runner_repo.get_by_marker_id(mid).bib == "B-100"

        cap_repo = CaptureRepository(db)
        cap = cap_repo.insert(
            file_path=str(tmp_path / "snap.jpg"),
            checkpoint_id=cp2.id,
            detected_markers=[mid],
        )
        assert cap.id is not None
        assert len(cap_repo.list_recent()) == 1


def test_legacy_importers_handle_workspace_and_zero_byte_times(tmp_path: Path) -> None:
    legacy_dir = tmp_path / "legacy_src"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "settings.json").write_text(
        '{"checkpoint_name": "CP 1 - Mongkrang", "distance_km": 10.5}\n',
        encoding="utf-8",
    )
    (legacy_dir / "runner.json").write_text(
        '{"10248": {"BIB": "A-45023", "name": "Andi"}, "894": {"BIB": "A-45024", "name": "Sari"}}\n',
        encoding="utf-8",
    )
    (legacy_dir / "times.json").write_bytes(b"")

    db_path = tmp_path / "legacy.db"
    with DatabaseManager(db_path) as db:
        cp_repo = CheckpointRepository(db)
        runner_repo = RunnerRepository(db)
        log_repo = RaceLogRepository(db)

        res_s = import_legacy_settings(legacy_dir / "settings.json", cp_repo)
        assert res_s.imported_count == 1
        assert cp_repo.get_active().name == "CP 1 - Mongkrang"
        assert cp_repo.get_active().distance_km == pytest.approx(10.5)

        res_r = import_legacy_runners(legacy_dir / "runner.json", runner_repo)
        assert res_r.imported_count >= 2
        assert runner_repo.get_by_marker_id(10248).bib == "A-45023"

        # 0-byte times.json must not crash!
        res_t = import_legacy_times(
            legacy_dir / "times.json", cp_repo, runner_repo, log_repo
        )
        assert res_t.imported_count == 0
        assert len(res_t.warnings) >= 1

        # CSV import with auto marker assignment
        csv_file = tmp_path / "runners.csv"
        csv_file.write_text(
            "bib,name,category,nationality,gender,start_time\n"
            "C-001,Budi Hartono,10K,INA,Male,06:00:00\n",
            encoding="utf-8",
        )
        res_csv = import_runners_csv(csv_file, runner_repo, max_codes=22000)
        assert res_csv.imported_count == 1
        budi = runner_repo.get_by_bib("C-001")
        assert budi is not None
        assert 0 <= budi.marker_id < 22000

    # Auto-import on fresh DB
    db2_path = tmp_path / "fresh_auto.db"
    with DatabaseManager(db2_path) as db2:
        auto_import_workspace_legacy_if_fresh(db2, legacy_dir)
        assert db2.get_meta("legacy_imported") == "true"
        assert len(RunnerRepository(db2).list_all()) >= 2
