"""Tests for 6x6 MarkerDictionary O(1) lookup, Hamming correction, and MarkerDetector."""

from __future__ import annotations

from pathlib import Path
import cv2
import numpy as np
import pytest

from timing_studio.domain.models import CVProfile
from timing_studio.vision.dictionary import MarkerDictionary, render_marker, rotate90
from timing_studio.vision.marker_detector import MarkerDetector


@pytest.fixture(scope="module")
def workspace_dict() -> MarkerDictionary:
    dict_path = Path(__file__).resolve().parents[1] / "data" / "dict_6x6.json"
    if not dict_path.exists():
        pytest.skip("dict_6x6.json not present in data/")
    return MarkerDictionary.from_json(dict_path)


def test_exact_lookup_and_error_correction_all_rotations(
    workspace_dict: MarkerDictionary,
) -> None:
    target_id = 894
    code = workspace_dict.get_code(target_id)

    # All 4 rotations must decode with Hamming distance 0
    r = code
    for expected_turn_back in (0, 3, 2, 1):
        res = workspace_dict.decode(r, max_hamming=2)
        assert res == (target_id, expected_turn_back, 0)
        r = rotate90(r)

    # Corrupt 1 bit and 2 bits -> still decodes via SWAR fallback
    corrupted_1 = code ^ (1 << 5)
    res1 = workspace_dict.decode(corrupted_1, max_hamming=2)
    assert res1 == (target_id, 0, 1)

    corrupted_2 = code ^ (1 << 5) ^ (1 << 22)
    res2 = workspace_dict.decode(corrupted_2, max_hamming=2)
    assert res2 == (target_id, 0, 2)

    # With max_hamming=0, corrupted code must be rejected
    assert workspace_dict.decode(corrupted_1, max_hamming=0) is None


def test_synthetic_marker_detection_and_roi_translation(
    workspace_dict: MarkerDictionary,
) -> None:
    detector = MarkerDetector()
    profile = CVProfile()

    canvas = np.full((600, 800, 3), 240, dtype=np.uint8)
    marker_gray = render_marker(workspace_dict.get_code(256), pixel_size=200)
    marker_bgr = cv2.cvtColor(marker_gray, cv2.COLOR_GRAY2BGR)
    canvas[180:380, 420:620] = marker_bgr

    dets, dbg = detector.detect(canvas, workspace_dict, profile, collect_debug=True)
    assert len(dets) == 1
    assert dets[0].marker_id == 256
    assert dets[0].hamming_dist == 0
    assert dets[0].border_ratio >= 0.85
    assert dbg is not None and dbg.adaptive_bin is not None

    # ROI covering right half should still detect marker and translate corners to full frame
    dets_roi, _ = detector.detect(
        canvas, workspace_dict, profile, roi_rect=(0.45, 0.2, 0.9, 0.8)
    )
    assert len(dets_roi) == 1
    assert dets_roi[0].marker_id == 256
    assert float(dets_roi[0].corners[:, 0].mean()) == pytest.approx(520.0, abs=8.0)
    assert float(dets_roi[0].corners[:, 1].mean()) == pytest.approx(280.0, abs=8.0)

    # ROI on empty left side should detect nothing
    dets_empty, _ = detector.detect(
        canvas, workspace_dict, profile, roi_rect=(0.0, 0.0, 0.35, 0.5)
    )
    assert dets_empty == []


def test_real_image_b_jpg_matches_baseline(workspace_dict: MarkerDictionary) -> None:
    img_path = Path(__file__).resolve().parent / "fixtures" / "b.jpg"
    if not img_path.exists():
        pytest.skip("tests/fixtures/b.jpg not present")
    frame = cv2.imread(str(img_path))
    assert frame is not None

    detector = MarkerDetector()
    dets, _ = detector.detect(frame, workspace_dict, CVProfile())
    detected_ids = {d.marker_id for d in dets}
    assert detected_ids == {256, 894}
