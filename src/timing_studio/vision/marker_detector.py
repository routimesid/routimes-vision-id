"""6x6 marker detector with ROI support, dual-pass dedup, and debug artifacts."""

from __future__ import annotations

import math
import cv2
import numpy as np

from timing_studio.domain.models import CVProfile, DebugArtifacts, MarkerDetection
from .dictionary import (
    BORDER,
    CELL_PX,
    GRID,
    TOTAL_BLOCKS_WITH_BORDER,
    WARP_SIZE,
    MarkerDictionary,
)


def order_corners(pts: np.ndarray) -> np.ndarray:
    """Order 4 corner points as [top-left, top-right, bottom-right, bottom-left]."""
    pts = pts.reshape(4, 2)
    centroid = pts.mean(axis=0)
    angles = np.arctan2(pts[:, 1] - centroid[1], pts[:, 0] - centroid[0])
    pts = pts[np.argsort(angles)]
    tl_idx = int(np.argmin(pts.sum(axis=1)))
    return np.roll(pts, -tl_idx, axis=0).astype(np.float32)


def _find_quad_candidates(
    binary: np.ndarray,
    min_perim: int,
    poly_eps: float,
    nested_only: bool,
) -> tuple[list[np.ndarray], list[np.ndarray], list[tuple[np.ndarray, bool]]]:
    contours, hierarchy = cv2.findContours(
        binary, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
    )
    if hierarchy is None:
        return [], [], []

    hier = hierarchy[0]
    h, w = binary.shape[:2]
    img_perim = 2.0 * (h + w)

    quad_map: dict[int, np.ndarray] = {}
    for i, cnt in enumerate(contours):
        perim = cv2.arcLength(cnt, True)
        if perim < min_perim or perim > img_perim * 0.9:
            continue
        approx = cv2.approxPolyDP(cnt, poly_eps * perim, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            quad_map[i] = approx.astype(np.float32)

    nested_quads: list[np.ndarray] = []
    standalone_quads: list[np.ndarray] = []
    ordered_candidates: list[tuple[np.ndarray, bool]] = []

    for idx, approx in quad_map.items():
        parent_idx = int(hier[idx][3])
        if parent_idx >= 0 and parent_idx in quad_map:
            nested_quads.append(approx)
        else:
            standalone_quads.append(approx)

    for q in nested_quads:
        ordered_candidates.append((q, True))
    if not nested_only:
        for q in standalone_quads:
            ordered_candidates.append((q, False))

    return nested_quads, standalone_quads, ordered_candidates


def _refine_corners(gray: np.ndarray, quad: np.ndarray) -> np.ndarray:
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01)
    corners = quad.reshape(-1, 1, 2).astype(np.float32)
    try:
        cv2.cornerSubPix(gray, corners, (3, 3), (-1, -1), criteria)
    except cv2.error:
        pass
    return corners


def _extract_warped(gray: np.ndarray, corners: np.ndarray) -> np.ndarray:
    src = order_corners(corners)
    dst = np.array(
        [
            [0, 0],
            [WARP_SIZE - 1, 0],
            [WARP_SIZE - 1, WARP_SIZE - 1],
            [0, WARP_SIZE - 1],
        ],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(
        gray, matrix, (WARP_SIZE, WARP_SIZE), flags=cv2.INTER_LINEAR
    )


def _compute_border_ratio(warped: np.ndarray, cell_sample_margin: float) -> float:
    margin = min(int(CELL_PX * cell_sample_margin), (CELL_PX // 2) - 1)
    margin = max(0, margin)
    black_cells = 0
    total_cells = 0
    for br in range(TOTAL_BLOCKS_WITH_BORDER):
        for bc in range(TOTAL_BLOCKS_WITH_BORDER):
            if 0 < br < TOTAL_BLOCKS_WITH_BORDER - 1 and 0 < bc < TOTAL_BLOCKS_WITH_BORDER - 1:
                continue
            total_cells += 1
            y0 = br * CELL_PX + margin
            y1 = (br + 1) * CELL_PX - margin
            x0 = bc * CELL_PX + margin
            x1 = (bc + 1) * CELL_PX - margin
            if warped[y0:y1, x0:x1].mean() < 128.0:
                black_cells += 1
    return black_cells / max(1, total_cells)


def _extract_bits(warped: np.ndarray, cell_sample_margin: float) -> tuple[int, np.ndarray]:
    margin = min(int(CELL_PX * cell_sample_margin), (CELL_PX // 2) - 1)
    margin = max(0, margin)
    y_start = BORDER * CELL_PX
    x_start = BORDER * CELL_PX
    patch = warped[
        y_start : y_start + GRID * CELL_PX,
        x_start : x_start + GRID * CELL_PX,
    ]
    _, patch_bin = cv2.threshold(
        patch, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )

    code = 0
    bit_grid = np.zeros((GRID, GRID), dtype=np.uint8)
    for r in range(GRID):
        for c in range(GRID):
            cy0 = r * CELL_PX + margin
            cy1 = (r + 1) * CELL_PX - margin
            cx0 = c * CELL_PX + margin
            cx1 = (c + 1) * CELL_PX - margin
            if patch_bin[cy0:cy1, cx0:cx1].mean() < 128.0:
                code |= 1 << (r * GRID + c)
                bit_grid[r, c] = 1
    return code, bit_grid


class MarkerDetector:
    """Stateless 6x6 marker detector driven by CVProfile settings."""

    def detect(
        self,
        frame: np.ndarray,
        dictionary: MarkerDictionary,
        profile: CVProfile,
        roi_rect: tuple[float, float, float, float] | None = None,
        collect_debug: bool = False,
    ) -> tuple[list[MarkerDetection], DebugArtifacts | None]:
        """Run configured binarization passes and decode 6x6 markers."""
        if frame is None or frame.size == 0:
            return [], None

        if frame.ndim == 3:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        else:
            gray = frame

        h, w = gray.shape[:2]
        offset_x, offset_y = 0, 0
        work_gray = gray

        if roi_rect is not None:
            nx0, ny0, nx1, ny1 = roi_rect
            rx0 = max(0, min(w - 32, int(round(min(nx0, nx1) * w))))
            ry0 = max(0, min(h - 32, int(round(min(ny0, ny1) * h))))
            rx1 = max(rx0 + 32, min(w, int(round(max(nx0, nx1) * w))))
            ry1 = max(ry0 + 32, min(h, int(round(max(ny0, ny1) * h))))
            work_gray = gray[ry0:ry1, rx0:rx1]
            offset_x, offset_y = rx0, ry0

        passes: list[tuple[str, np.ndarray]] = []
        debug = DebugArtifacts() if collect_debug else None

        if profile.use_adaptive:
            block_size = max(3, int(profile.at_block_size))
            if block_size % 2 == 0:
                block_size += 1
            binary_adapt = cv2.adaptiveThreshold(
                work_gray,
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY_INV,
                block_size,
                float(profile.at_c),
            )
            passes.append(("adaptive", binary_adapt))
            if debug is not None:
                debug.adaptive_bin = binary_adapt

        if profile.use_otsu:
            _, binary_otsu = cv2.threshold(
                work_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
            )
            passes.append(("otsu", binary_otsu))
            if debug is not None:
                debug.otsu_bin = binary_otsu

        detections: list[MarkerDetection] = []
        seen_ids: set[int] = set()
        accepted_regions: list[tuple[float, float, float]] = []  # (cx, cy, radius)

        offset_vec = (
            np.array([[[offset_x, offset_y]]], dtype=np.float32)
            if (offset_x or offset_y)
            else None
        )

        for pass_name, binary in passes:
            nested_q, standalone_q, candidates = _find_quad_candidates(
                binary,
                min_perim=int(profile.min_perim),
                poly_eps=float(profile.poly_eps),
                nested_only=bool(profile.nested_only),
            )

            if debug is not None:
                for q in nested_q:
                    debug.nested_quads.append(q + offset_vec if offset_vec is not None else q)
                for q in standalone_q:
                    debug.standalone_quads.append(
                        q + offset_vec if offset_vec is not None else q
                    )

            for quad, is_nested in candidates:
                full_quad = quad + offset_vec if offset_vec is not None else quad

                # Spatial deduplication across passes to avoid duplicate warps/decodes.
                pts2 = full_quad.reshape(4, 2)
                qcx = float(pts2[:, 0].mean())
                qcy = float(pts2[:, 1].mean())
                skip_dup = False
                for acx, acy, arad in accepted_regions:
                    if math.hypot(qcx - acx, qcy - acy) <= 0.45 * arad:
                        skip_dup = True
                        break
                if skip_dup:
                    continue

                corners = (
                    _refine_corners(gray, full_quad)
                    if profile.subpix_refine
                    else full_quad.reshape(-1, 1, 2).astype(np.float32)
                )
                warped = _extract_warped(gray, corners)
                border_ratio = _compute_border_ratio(warped, profile.cell_sample_margin)
                if border_ratio < float(profile.border_black_ratio):
                    if debug is not None:
                        debug.rejected_quads.append(corners)
                    continue

                code, bit_grid = _extract_bits(warped, profile.cell_sample_margin)
                if code == 0:
                    if debug is not None:
                        debug.rejected_quads.append(corners)
                    continue

                decoded = dictionary.decode(code, max_hamming=int(profile.max_hamming))
                if decoded is None:
                    if debug is not None:
                        debug.rejected_quads.append(corners)
                    continue

                marker_id, rot_idx, hamming_d = decoded
                if marker_id in seen_ids:
                    continue

                ordered = order_corners(corners)
                span_x = float(ordered[:, 0].max() - ordered[:, 0].min())
                span_y = float(ordered[:, 1].max() - ordered[:, 1].min())
                rad = max(8.0, 0.5 * max(span_x, span_y))
                accepted_regions.append((float(ordered[:, 0].mean()), float(ordered[:, 1].mean()), rad))
                seen_ids.add(marker_id)

                detections.append(
                    MarkerDetection(
                        marker_id=marker_id,
                        rotation=rot_idx,
                        corners=ordered,
                        code=code,
                        hamming_dist=hamming_d,
                        border_ratio=border_ratio,
                        source_pass=pass_name,
                        is_nested=is_nested,
                        warped=warped,
                        bit_grid=bit_grid,
                    )
                )

        return detections, debug
