"""Pure, thread-safe dual-scale 6x6 marker scanning engine for high-res still photos."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import time
import cv2
import numpy as np

from timing_studio.domain.models import (
    CVProfile,
    MarkerDetection,
    PhotoRecord,
    PhotoTag,
    Runner,
)
from timing_studio.persistence.photo_repository import PhotoScanCommitItem
from timing_studio.vision.dictionary import MarkerDictionary
from timing_studio.vision.marker_detector import MarkerDetector
from .photo_io import generate_thumbnail, load_image_bgr_safe


def resolve_worker_count(configured: int = 0) -> int:
    """Resolve optimal worker thread count (bounded to avoid RAM pressure on Hi-Res JPEGs)."""
    if configured and configured > 0:
        return max(1, min(16, int(configured)))
    cpus = os.cpu_count() or 2
    return max(1, min(cpus - 1 if cpus > 1 else 1, 8))


def _resize_long_edge(img: np.ndarray, max_edge: int) -> tuple[np.ndarray, float]:
    h, w = img.shape[:2]
    long_edge = max(h, w, 1)
    if max_edge <= 0 or long_edge <= max_edge:
        return img, 1.0
    scale = max_edge / float(long_edge)
    new_w = max(32, int(round(w * scale)))
    new_h = max(32, int(round(h * scale)))
    resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)
    return resized, scale


def _scaled_profile(profile: CVProfile, work_long_edge: int) -> CVProfile:
    """Keep adaptive threshold block size reasonable when working above 2400px."""
    if work_long_edge <= 2400:
        return profile
    factor = min(2.0, work_long_edge / 1920.0)
    block = max(11, int(round(profile.at_block_size * factor)))
    if block % 2 == 0:
        block += 1
    return replace(profile, at_block_size=block)


def _detect_tiled_2x2(
    detector: MarkerDetector,
    img: np.ndarray,
    dictionary: MarkerDictionary,
    profile: CVProfile,
    overlap: float = 0.15,
) -> list[MarkerDetection]:
    """Scan a 2x2 overlapping grid to recover tiny distant markers in wide group photos."""
    mid_hi = 0.5 + overlap * 0.5
    mid_lo = 0.5 - overlap * 0.5
    tiles = (
        (0.0, 0.0, mid_hi, mid_hi),
        (mid_lo, 0.0, 1.0, mid_hi),
        (0.0, mid_lo, mid_hi, 1.0),
        (mid_lo, mid_lo, 1.0, 1.0),
    )
    by_id: dict[int, MarkerDetection] = {}
    for rect in tiles:
        dets, _ = detector.detect(img, dictionary, profile, roi_rect=rect)
        for d in dets:
            prev = by_id.get(d.marker_id)
            if prev is None or (d.hamming_dist, -d.border_ratio) < (
                prev.hamming_dist,
                -prev.border_ratio,
            ):
                by_id[d.marker_id] = d
    return list(by_id.values())


def _detections_to_tags(
    photo_id: int,
    detections: list[MarkerDetection],
    work_shape: tuple[int, int],
    runners_by_marker: dict[int, Runner],
) -> list[PhotoTag]:
    wh, ww = work_shape
    inv_w = 1.0 / float(max(1, ww))
    inv_h = 1.0 / float(max(1, wh))
    tags: list[PhotoTag] = []
    for d in detections:
        runner = runners_by_marker.get(d.marker_id)
        pts = d.corners.reshape(4, 2)
        corners_norm = [
            [
                round(max(0.0, min(1.0, float(x) * inv_w)), 5),
                round(max(0.0, min(1.0, float(y) * inv_h)), 5),
            ]
            for x, y in pts
        ]
        tags.append(
            PhotoTag(
                photo_id=photo_id,
                runner_id=runner.id if runner is not None else None,
                marker_id=int(d.marker_id),
                bib=runner.bib if runner is not None else "",
                runner_name=runner.name if runner is not None else "",
                category=(runner.category if runner is not None else "-") or "-",
                tag_source="auto",
                hamming_dist=int(d.hamming_dist),
                border_ratio=round(float(d.border_ratio), 4),
                source_pass=str(d.source_pass),
                corners_norm=corners_norm,
                is_verified=False,
            )
        )
    return tags


def scan_single_photo(
    photo: PhotoRecord,
    dictionary: MarkerDictionary,
    profile: CVProfile,
    runners_by_marker: dict[int, Runner],
    cache_dir: str | Path,
    max_edge: int = 2048,
    deep_fallback: bool = True,
    thumb_size_px: int = 320,
    thumb_quality: int = 78,
    roi_rect: tuple[float, float, float, float] | None = None,
    force_deep: bool = False,
) -> PhotoScanCommitItem:
    """Scan a single still image for 6x6 markers and generate its disk thumbnail."""
    assert photo.id is not None
    t0 = time.perf_counter()
    fpath = Path(photo.file_path)
    if not fpath.is_file():
        return PhotoScanCommitItem(
            photo_id=photo.id,
            scan_status="missing",
            scan_error=f"File not found: {fpath}",
        )

    img = None
    work_img = None
    try:
        img, exif = load_image_bgr_safe(fpath, apply_exif=True)
        orig_h, orig_w = img.shape[:2]
        orig_long = max(orig_h, orig_w)

        thumb_rel = photo.thumb_rel_path
        thumb_path = Path(cache_dir) / thumb_rel if thumb_rel else None
        if thumb_path is None or not thumb_path.is_file():
            thumb_rel = generate_thumbnail(
                img,
                cache_dir=cache_dir,
                session_id=photo.session_id,
                rel_path=photo.rel_path or photo.file_name,
                max_edge=thumb_size_px,
                quality=thumb_quality,
            )

        detector = MarkerDetector()
        detections: list[MarkerDetection] = []
        used_scale_px = orig_long
        work_shape = (orig_h, orig_w)
        replace_auto = True

        if roi_rect is not None:
            # Manual ROI re-scan always operates on full resolution and merges newly found IDs.
            dets, _ = detector.detect(
                img,
                dictionary,
                _scaled_profile(profile, orig_long),
                roi_rect=roi_rect,
            )
            detections = dets
            used_scale_px = orig_long
            work_shape = (orig_h, orig_w)
            replace_auto = False
        elif force_deep:
            target = min(orig_long, 4096)
            work_img, _ = _resize_long_edge(img, target)
            wh, ww = work_img.shape[:2]
            work_long = max(wh, ww)
            prof_deep = _scaled_profile(profile, work_long)
            detections, _ = detector.detect(work_img, dictionary, prof_deep)
            if not detections and work_long >= 1600:
                detections = _detect_tiled_2x2(detector, work_img, dictionary, prof_deep)
            used_scale_px = work_long
            work_shape = (wh, ww)
        else:
            # Pass 1: Fast scan at max_edge (e.g. 2048px)
            work_img, _ = _resize_long_edge(img, max(640, int(max_edge)))
            wh, ww = work_img.shape[:2]
            work_long = max(wh, ww)
            detections, _ = detector.detect(
                work_img, dictionary, _scaled_profile(profile, work_long)
            )
            used_scale_px = work_long
            work_shape = (wh, ww)

            # Pass 2: Deep fallback if 0 markers and original image has higher resolution
            if not detections and deep_fallback and orig_long > work_long + 128:
                del work_img
                deep_target = orig_long if orig_long <= 3600 else 3200
                work_img, _ = _resize_long_edge(img, deep_target)
                dwh, dww = work_img.shape[:2]
                dlong = max(dwh, dww)
                prof_deep = _scaled_profile(profile, dlong)
                detections, _ = detector.detect(work_img, dictionary, prof_deep)
                if not detections and dlong >= 2400:
                    detections = _detect_tiled_2x2(detector, work_img, dictionary, prof_deep)
                used_scale_px = dlong
                work_shape = (dwh, dww)

        auto_tags = _detections_to_tags(photo.id, detections, work_shape, runners_by_marker)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return PhotoScanCommitItem(
            photo_id=photo.id,
            scan_status="done",
            width=orig_w,
            height=orig_h,
            exif_orientation=exif.orientation,
            captured_at_iso=exif.captured_at_iso,
            captured_at_epoch=exif.captured_at_epoch,
            camera_model=exif.camera_model,
            thumb_rel_path=thumb_rel,
            scan_scale_px=used_scale_px,
            scan_ms=round(elapsed_ms, 2),
            scan_error="",
            auto_tags=auto_tags,
            replace_auto_tags=replace_auto,
        )
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return PhotoScanCommitItem(
            photo_id=photo.id,
            scan_status="error",
            scan_ms=round(elapsed_ms, 2),
            scan_error=str(exc)[:400],
        )
    finally:
        del work_img
        del img
