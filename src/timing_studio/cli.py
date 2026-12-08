"""Headless CLI entrypoint sharing the SQLite and Vision core with the Studio GUI."""

from __future__ import annotations

import argparse
from pathlib import Path
import time
import cv2

from timing_studio.persistence import (
    CheckpointRepository,
    DatabaseManager,
    ProfileRepository,
    RaceLogRepository,
    RunnerRepository,
    SettingsRepository,
)
from timing_studio.services import TimingService
from timing_studio.vision import MarkerDetector, MarkerDictionary


def build_parser() -> argparse.ArgumentParser:
    project_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(
        prog="timing-studio-cli",
        description="Headless CLI for ROUTIMES VISION ID (SQLite-backed).",
    )
    parser.add_argument(
        "--db",
        type=str,
        default=str(project_root / "data" / "timing_studio.db"),
        help="Path to SQLite database file.",
    )
    parser.add_argument(
        "--image",
        nargs="+",
        default=None,
        help="Image file(s) to detect markers on.",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="Print SQLite database configuration summary.",
    )
    parser.add_argument(
        "--export-csv",
        type=str,
        default=None,
        help="Export race logs for active checkpoint to CSV.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    project_root = Path(__file__).resolve().parents[2]

    with DatabaseManager(args.db, project_root=project_root) as db:
        settings_repo = SettingsRepository(db)
        profile_repo = ProfileRepository(db)
        cp_repo = CheckpointRepository(db)
        runner_repo = RunnerRepository(db)
        log_repo = RaceLogRepository(db)

        paths = settings_repo.load_paths()
        profile = profile_repo.get_active()
        active_cp = cp_repo.get_active()
        runners = runner_repo.get_map_by_marker_id()

        if args.info:
            print(f"Database      : {db.db_path}")
            print(f"Dictionary    : {paths.dict_path}")
            print(f"Active Profile: {profile.name} (block={profile.at_block_size}, C={profile.at_c})")
            print(f"Active CP     : {active_cp.name} ({active_cp.distance_km} km)")
            print(f"Runners       : {len(runners)}")
            print(f"Race Logs     : {len(log_repo.list_logs())}")

        if args.export_csv:
            out = TimingService(log_repo).export_csv(args.export_csv, active_cp.id)
            print(f"Exported CSV to {out}")

        if args.image:
            dictionary = MarkerDictionary.from_json(paths.dict_path)
            detector = MarkerDetector()
            for img_path in args.image:
                frame = cv2.imread(img_path)
                if frame is None:
                    print(f"ERROR: cannot read image {img_path}")
                    continue
                t0 = time.perf_counter()
                dets, _ = detector.detect(frame, dictionary, profile)
                ms = (time.perf_counter() - t0) * 1000.0
                print(f"[{img_path}] {len(dets)} marker(s) in {ms:.1f} ms")
                for d in dets:
                    r = runners.get(d.marker_id)
                    label = f"{r.bib} ({r.name})" if r else "UNREGISTERED"
                    print(
                        f"  ID={d.marker_id:<6} rot={d.rotation*90:>3}deg "
                        f"d={d.hamming_dist} pass={d.source_pass:<8} -> {label}"
                    )

        if not (args.info or args.export_csv or args.image):
            build_parser().print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
