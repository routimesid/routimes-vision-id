"""Non-destructive importers for legacy JSON files and participant CSVs."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path

from timing_studio.domain.models import Checkpoint, RaceLog, Runner
from .database import DatabaseManager
from .repositories import CheckpointRepository, RaceLogRepository, RunnerRepository


@dataclass(slots=True)
class ImportResult:
    """Summary of an import operation with non-fatal warnings."""

    imported_count: int = 0
    warnings: list[str] = field(default_factory=list)


def import_legacy_settings(path: str | Path, cp_repo: CheckpointRepository) -> ImportResult:
    """Import legacy settings.json into checkpoints table without modifying source."""
    file_path = Path(path)
    result = ImportResult()
    if not file_path.exists():
        result.warnings.append(f"Legacy settings file not found: {file_path}")
        return result
    raw = file_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        result.warnings.append(f"Legacy settings file is empty: {file_path}")
        return result
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        result.warnings.append(f"Invalid JSON in {file_path.name}: {exc}")
        return result

    cp_name = str(data.get("checkpoint_name", "")).strip()
    if not cp_name:
        result.warnings.append("No checkpoint_name found in legacy settings.json")
        return result
    distance_km = float(data.get("distance_km", 0.0) or 0.0)
    existing = cp_repo.get_by_name(cp_name)
    if existing is not None:
        existing.distance_km = distance_km
        existing.is_active = True
        cp_repo.update(existing)
    else:
        cp_repo.create(
            Checkpoint(
                name=cp_name,
                distance_km=distance_km,
                default_start_time="06:00:00",
                notes="Imported from settings.json",
                is_active=True,
            )
        )
    result.imported_count = 1
    return result


def import_legacy_runners(path: str | Path, runner_repo: RunnerRepository) -> ImportResult:
    """Import legacy runner.json ({marker_id: {BIB, name, ...}}) into runners table."""
    file_path = Path(path)
    result = ImportResult()
    if not file_path.exists():
        result.warnings.append(f"Legacy runners file not found: {file_path}")
        return result
    raw = file_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        result.warnings.append(f"Legacy runners file is empty: {file_path}")
        return result
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        result.warnings.append(f"Invalid JSON in {file_path.name}: {exc}")
        return result
    if not isinstance(data, dict):
        result.warnings.append(f"Unexpected root type in {file_path.name}; expected object")
        return result

    runners: list[Runner] = []
    for key, val in data.items():
        try:
            marker_id = int(key)
        except (TypeError, ValueError):
            result.warnings.append(f"Skipped non-numeric marker key: {key!r}")
            continue
        if isinstance(val, str):
            val = {"BIB": val, "name": val}
        if not isinstance(val, dict):
            result.warnings.append(f"Skipped invalid entry for marker {marker_id}")
            continue
        bib = str(val.get("BIB") or val.get("bib") or f"ID-{marker_id}").strip()
        name = str(val.get("name") or f"Runner {bib}").strip()
        runners.append(
            Runner(
                marker_id=marker_id,
                bib=bib,
                name=name,
                nationality=str(val.get("nationality", "INA") or "INA"),
                gender=str(val.get("gender", "-") or "-"),
                category=str(val.get("category", "-") or "-"),
                team=str(val.get("team", "") or ""),
                start_time=str(val.get("start_time", "06:00:00") or "06:00:00"),
            )
        )

    result.imported_count = runner_repo.bulk_upsert(runners)
    return result


def import_legacy_times(
    path: str | Path,
    cp_repo: CheckpointRepository,
    runner_repo: RunnerRepository,
    log_repo: RaceLogRepository,
) -> ImportResult:
    """Safely import legacy times.json; tolerates 0-byte, empty, or corrupt files."""
    file_path = Path(path)
    result = ImportResult()
    if not file_path.exists():
        result.warnings.append(f"Legacy times file not found: {file_path}")
        return result
    raw = file_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        result.warnings.append(f"Legacy times file is empty (0 records): {file_path.name}")
        return result
    try:
        records = json.loads(raw)
    except json.JSONDecodeError as exc:
        result.warnings.append(f"Could not parse {file_path.name} ({exc}); skipped safely")
        return result
    if not isinstance(records, list):
        result.warnings.append(f"Unexpected root type in {file_path.name}; expected list")
        return result

    active_cp = cp_repo.get_active()
    for item in records:
        if not isinstance(item, dict):
            continue
        bib = str(item.get("bib", "")).strip()
        ts = item.get("time")
        if not bib or ts is None:
            continue
        try:
            epoch = float(ts)
        except (TypeError, ValueError):
            continue
        cp_name = str(item.get("CP") or "").strip()
        if cp_name:
            cp = cp_repo.get_by_name(cp_name)
            if cp is None:
                cp = cp_repo.create(
                    Checkpoint(name=cp_name, distance_km=active_cp.distance_km, is_active=False)
                )
        else:
            cp = active_cp
        assert cp.id is not None

        runner = runner_repo.get_by_bib(bib)
        crossed_iso = datetime.fromtimestamp(epoch).isoformat(timespec="milliseconds")
        log_repo.insert(
            RaceLog(
                checkpoint_id=cp.id,
                checkpoint_name=cp.name,
                runner_id=runner.id if runner else None,
                marker_id=runner.marker_id if runner else -1,
                bib=bib,
                runner_name=runner.name if runner else "IMPORTED RUNNER",
                category=runner.category if runner else "-",
                crossed_at_epoch=epoch,
                crossed_at_iso=crossed_iso,
                elapsed_sec=None,
                pace_sec_per_km=None,
                hamming_dist=0,
                lap_number=log_repo.count_laps(cp.id, bib) + 1,
                source_type="legacy_import",
                notes="Imported from times.json",
            )
        )
        result.imported_count += 1
    return result


def import_runners_csv(
    path: str | Path,
    runner_repo: RunnerRepository,
    max_codes: int = 22000,
) -> ImportResult:
    """Import runners from CSV, auto-assigning unused random marker IDs when omitted."""
    file_path = Path(path)
    result = ImportResult()
    if not file_path.exists():
        result.warnings.append(f"CSV file not found: {file_path}")
        return result

    with file_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            result.warnings.append("CSV file has no header row")
            return result

        # Normalize header lookup case-insensitively.
        runners: list[Runner] = []
        used_ids = {r.marker_id for r in runner_repo.list_all()}
        for row_num, raw_row in enumerate(reader, start=2):
            row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items() if k}
            bib = row.get("bib", "")
            name = row.get("name", "")
            if not bib or not name:
                result.warnings.append(f"Row {row_num}: skipped missing bib or name")
                continue

            mid_str = row.get("marker_id", "")
            if mid_str:
                try:
                    marker_id = int(mid_str)
                except ValueError:
                    result.warnings.append(f"Row {row_num}: invalid marker_id {mid_str!r}")
                    continue
            else:
                existing = runner_repo.get_by_bib(bib)
                if existing is not None:
                    marker_id = existing.marker_id
                else:
                    marker_id = runner_repo.next_random_unused_marker_id(max_codes)
                    while marker_id in used_ids:
                        marker_id = (marker_id + 1) % max_codes
            used_ids.add(marker_id)
            runners.append(
                Runner(
                    marker_id=marker_id,
                    bib=bib,
                    name=name,
                    nationality=row.get("nationality", "") or "INA",
                    gender=row.get("gender", "") or "-",
                    category=row.get("category", "") or "-",
                    team=row.get("team", ""),
                    start_time=row.get("start_time", "") or "06:00:00",
                )
            )
    result.imported_count = runner_repo.bulk_upsert(runners)
    return result


def auto_import_workspace_legacy_if_fresh(db: DatabaseManager, parent_dir: Path) -> ImportResult:
    """Import workspace settings.json/runner.json/times.json once on brand-new DB."""
    combined = ImportResult()
    if db.get_meta("legacy_imported") == "true":
        return combined

    runner_repo = RunnerRepository(db)
    cp_repo = CheckpointRepository(db)
    log_repo = RaceLogRepository(db)

    if runner_repo.list_all():
        db.set_meta("legacy_imported", "true")
        return combined

    settings_file = parent_dir / "settings.json"
    if settings_file.exists():
        res = import_legacy_settings(settings_file, cp_repo)
        combined.imported_count += res.imported_count
        combined.warnings.extend(res.warnings)

    runner_file = parent_dir / "runner.json"
    if runner_file.exists():
        res = import_legacy_runners(runner_file, runner_repo)
        combined.imported_count += res.imported_count
        combined.warnings.extend(res.warnings)

    times_file = parent_dir / "times.json"
    if times_file.exists():
        res = import_legacy_times(times_file, cp_repo, runner_repo, log_repo)
        combined.imported_count += res.imported_count
        combined.warnings.extend(res.warnings)

    db.set_meta("legacy_imported", "true")
    return combined
