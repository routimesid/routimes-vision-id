"""6x6 marker dictionary loader, O(1) rotation lookup, SWAR decoder, and PNG renderer."""

from __future__ import annotations

import json
from pathlib import Path
import cv2
import numpy as np
from PIL import Image

GRID = 6
NBITS = GRID * GRID
BORDER = 1
QUIET = 1
TOTAL_BLOCKS_WITH_BORDER = GRID + 2 * BORDER  # 8
TOTAL_BLOCKS_WITH_QUIET = GRID + 2 * BORDER + 2 * QUIET  # 10
WARP_SIZE = TOTAL_BLOCKS_WITH_BORDER * 20  # 160 px
CELL_PX = WARP_SIZE // TOTAL_BLOCKS_WITH_BORDER  # 20 px


def _build_rot90_perm() -> np.ndarray:
    """(r, c) -> (c, 5 - r) in row-major bit order."""
    perm = np.empty(NBITS, dtype=np.int32)
    for r in range(GRID):
        for c in range(GRID):
            perm[r * GRID + c] = c * GRID + (GRID - 1 - r)
    return perm


_ROT90_PERM = _build_rot90_perm()
_ROT90_MASKS = [1 << i for i in range(NBITS)]
_ROT90_TARGETS = [1 << int(_ROT90_PERM[i]) for i in range(NBITS)]


def rotate90(code: int) -> int:
    """Rotate a 36-bit marker code 90 degrees clockwise."""
    out = 0
    for src_mask, dst_mask in zip(_ROT90_MASKS, _ROT90_TARGETS):
        if code & src_mask:
            out |= dst_mask
    return out


def all_rotations(code: int) -> tuple[int, int, int, int]:
    """Return (0deg, 90deg, 180deg, 270deg) clockwise rotations of a 36-bit code."""
    r0 = int(code)
    r1 = rotate90(r0)
    r2 = rotate90(r1)
    r3 = rotate90(r2)
    return r0, r1, r2, r3


def code_to_grid(code: int) -> np.ndarray:
    """Convert a 36-bit integer into a 6x6 uint8 matrix (1=black, 0=white)."""
    grid = np.zeros((GRID, GRID), dtype=np.uint8)
    for r in range(GRID):
        for c in range(GRID):
            if code & (1 << (r * GRID + c)):
                grid[r, c] = 1
    return grid


def render_marker(code: int, pixel_size: int = 500) -> np.ndarray:
    """Render a single 6x6 marker with 1-block black border and 1-block white quiet zone."""
    block_grid = np.ones((TOTAL_BLOCKS_WITH_QUIET, TOTAL_BLOCKS_WITH_QUIET), dtype=np.uint8) * 255
    block_grid[
        QUIET : QUIET + TOTAL_BLOCKS_WITH_BORDER,
        QUIET : QUIET + TOTAL_BLOCKS_WITH_BORDER,
    ] = 0

    data = code_to_grid(code)
    for r in range(GRID):
        for c in range(GRID):
            block_grid[QUIET + BORDER + r, QUIET + BORDER + c] = 0 if data[r, c] else 255

    block_px = max(1, pixel_size // TOTAL_BLOCKS_WITH_QUIET)
    img = np.repeat(np.repeat(block_grid, block_px, axis=0), block_px, axis=1)

    h, w = img.shape
    if h < pixel_size or w < pixel_size:
        padded = np.ones((pixel_size, pixel_size), dtype=np.uint8) * 255
        pad_y = (pixel_size - h) // 2
        pad_x = (pixel_size - w) // 2
        padded[pad_y : pad_y + h, pad_x : pad_x + w] = img
        img = padded
    elif h > pixel_size or w > pixel_size:
        img = cv2.resize(img, (pixel_size, pixel_size), interpolation=cv2.INTER_NEAREST)

    return img


def save_marker_png(code: int, output_path: str | Path, pixel_size: int = 500) -> Path:
    """Render and write a marker image PNG to disk."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    img = render_marker(code, pixel_size=pixel_size)
    Image.fromarray(img, mode="L").save(dest)
    return dest


class MarkerDictionary:
    """6x6 marker dictionary with O(1) exact hash-map and SWAR Hamming fallback."""

    _MASK_1 = np.uint64(0x5555555555555555)
    _MASK_2 = np.uint64(0x3333333333333333)
    _MASK_4 = np.uint64(0x0F0F0F0F0F0F0F0F)
    _MULT = np.uint64(0x0101010101010101)
    _SHIFT = np.uint64(56)

    def __init__(
        self,
        codes: list[int] | np.ndarray,
        grid_size: int = GRID,
        min_hamming_distance: int = 7,
        source_path: str = "",
    ) -> None:
        self.grid_size = int(grid_size)
        self.min_hamming_distance = int(min_hamming_distance)
        self.source_path = source_path
        self.codes_arr = np.asarray(codes, dtype=np.uint64)
        self.exact_lookup: dict[int, tuple[int, int]] = {}
        self._build_exact_lookup()

    def _build_exact_lookup(self) -> None:
        lookup: dict[int, tuple[int, int]] = {}
        for marker_id, code in enumerate(self.codes_arr.tolist()):
            for ri, rot_code in enumerate(all_rotations(int(code))):
                # Observed code rotated clockwise by (4 - ri) % 4 matches dictionary code.
                rot_idx = (4 - ri) % 4
                if rot_code not in lookup:
                    lookup[rot_code] = (marker_id, rot_idx)
        self.exact_lookup = lookup

    @classmethod
    def from_json(cls, path: str | Path) -> "MarkerDictionary":
        """Load dictionary JSON file from disk."""
        file_path = Path(path)
        if not file_path.exists():
            raise FileNotFoundError(f"Dictionary file not found: {file_path}")
        with file_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        codes = data["codes"]
        return cls(
            codes=codes,
            grid_size=int(data.get("grid_size", GRID)),
            min_hamming_distance=int(data.get("min_hamming_distance", 7)),
            source_path=str(file_path),
        )

    def __len__(self) -> int:
        return int(len(self.codes_arr))

    def get_code(self, marker_id: int) -> int:
        """Return canonical 36-bit integer code for a marker ID."""
        if marker_id < 0 or marker_id >= len(self.codes_arr):
            raise IndexError(f"Marker ID {marker_id} out of range 0..{len(self.codes_arr) - 1}")
        return int(self.codes_arr[marker_id])

    def render_marker_image(self, marker_id: int, pixel_size: int = 500) -> np.ndarray:
        """Render a marker image for a given canonical marker ID."""
        return render_marker(self.get_code(marker_id), pixel_size=pixel_size)

    def decode(self, code: int, max_hamming: int = 2) -> tuple[int, int, int] | None:
        """Decode a 36-bit code. Returns (marker_id, rotation_idx, hamming_dist) or None."""
        if code <= 0:
            return None

        exact = self.exact_lookup.get(code)
        if exact is not None:
            return exact[0], exact[1], 0

        if max_hamming <= 0 or len(self.codes_arr) == 0:
            return None

        best_id = -1
        best_d = 999
        best_rot = -1

        for rot_idx, r_code in enumerate(all_rotations(code)):
            x = self.codes_arr ^ np.uint64(r_code)
            x = x - ((x >> np.uint64(1)) & self._MASK_1)
            x = (x & self._MASK_2) + ((x >> np.uint64(2)) & self._MASK_2)
            x = (x + (x >> np.uint64(4))) & self._MASK_4
            dists = (x * self._MULT) >> self._SHIFT

            min_d = int(dists.min())
            if min_d < best_d:
                best_d = min_d
                best_id = int(dists.argmin())
                best_rot = rot_idx
                if best_d <= 1:
                    break

        if best_d <= max_hamming and best_id >= 0:
            return best_id, best_rot, best_d
        return None
