"""Direct launcher for ROUTIMES VISION ID without requiring editable install."""

from __future__ import annotations

import sys
from pathlib import Path


def _bootstrap_src() -> None:
    root = Path(__file__).resolve().parent
    src_dir = root / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))


if __name__ == "__main__":
    _bootstrap_src()
    from timing_studio.app import main

    raise SystemExit(main())
