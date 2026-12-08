"""Unicode-safe image I/O, EXIF orientation parsing/transpose, and disk thumbnail cache."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from io import BytesIO
from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageOps

_EXIF_MAKE = 271
_EXIF_MODEL = 272
_EXIF_ORIENTATION = 274
_EXIF_DATETIME = 306
_EXIF_IFD_POINTER = 34665
_EXIF_DATETIME_ORIGINAL = 36867
_EXIF_DATETIME_DIGITIZED = 36868


@dataclass(slots=True)
class ExifInfo:
    """Lightweight EXIF metadata extracted without full pixel decode."""

    orientation: int = 1
    captured_at_iso: str = ""
    captured_at_epoch: float | None = None
    camera_model: str = ""


def _parse_exif_datetime(raw: object) -> tuple[str, float | None]:
    if not raw:
        return "", None
    text = str(raw).strip().replace("\x00", "")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text[:19], fmt)
            return dt.isoformat(timespec="seconds"), dt.timestamp()
        except ValueError:
            continue
    return "", None


def read_exif_info(path: str | Path) -> ExifInfo:
    """Extract orientation, capture timestamp, and camera model safely via Pillow."""
    info = ExifInfo()
    try:
        with Image.open(path) as pil_img:
            exif = pil_img.getexif()
            if not exif:
                return info
            orient = exif.get(_EXIF_ORIENTATION, 1)
            try:
                orient_int = int(orient)
                info.orientation = orient_int if 1 <= orient_int <= 8 else 1
            except (TypeError, ValueError):
                info.orientation = 1

            make = str(exif.get(_EXIF_MAKE, "") or "").strip().replace("\x00", "")
            model = str(exif.get(_EXIF_MODEL, "") or "").strip().replace("\x00", "")
            if model and make and not model.lower().startswith(make.lower()):
                info.camera_model = f"{make} {model}".strip()
            else:
                info.camera_model = (model or make).strip()

            dt_raw = None
            try:
                sub_ifd = exif.get_ifd(_EXIF_IFD_POINTER)
                if sub_ifd:
                    dt_raw = sub_ifd.get(_EXIF_DATETIME_ORIGINAL) or sub_ifd.get(
                        _EXIF_DATETIME_DIGITIZED
                    )
            except Exception:
                pass
            if not dt_raw:
                dt_raw = exif.get(_EXIF_DATETIME_ORIGINAL) or exif.get(_EXIF_DATETIME)
            iso, epoch = _parse_exif_datetime(dt_raw)
            info.captured_at_iso = iso
            info.captured_at_epoch = epoch
    except Exception:
        return info
    return info


def apply_exif_orientation_bgr(img: np.ndarray, orientation: int) -> np.ndarray:
    """Apply EXIF orientation tag (1..8) to a BGR ndarray exactly once."""
    if orientation == 2:
        return cv2.flip(img, 1)
    if orientation == 3:
        return cv2.rotate(img, cv2.ROTATE_180)
    if orientation == 4:
        return cv2.flip(img, 0)
    if orientation == 5:
        return cv2.flip(cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE), 1)
    if orientation == 6:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if orientation == 7:
        return cv2.flip(cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE), 1)
    if orientation == 8:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def load_image_bgr_safe(
    path: str | Path,
    apply_exif: bool = True,
) -> tuple[np.ndarray, ExifInfo]:
    """Decode an image with Unicode path safety on Windows and consistent EXIF transpose."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Image file not found: {file_path}")

    exif = read_exif_info(file_path)
    raw = np.fromfile(str(file_path), dtype=np.uint8)
    flags = cv2.IMREAD_COLOR | getattr(cv2, "IMREAD_IGNORE_ORIENTATION", 0)
    img = cv2.imdecode(raw, flags) if raw.size > 0 else None

    if img is not None and img.size > 0:
        if apply_exif and exif.orientation != 1:
            img = apply_exif_orientation_bgr(img, exif.orientation)
        return img, exif

    # Fallback via Pillow for edge-case encodings / formats
    with Image.open(file_path) as pil_img:
        if apply_exif:
            pil_img = ImageOps.exif_transpose(pil_img)
        rgb = np.asarray(pil_img.convert("RGB"), dtype=np.uint8)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), exif


def write_jpeg_safe(dest: str | Path, img_bgr: np.ndarray, quality: int = 90) -> Path:
    """Write a BGR ndarray to JPEG supporting Unicode Windows paths."""
    out = Path(dest)
    out.parent.mkdir(parents=True, exist_ok=True)
    q = max(30, min(100, int(quality)))
    ok, buf = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, q])
    if not ok:
        raise RuntimeError(f"Failed to encode JPEG for {out}")
    out.write_bytes(buf.tobytes())
    return out


def thumbnail_rel_path(session_id: int, rel_path: str) -> str:
    """Compute deterministic relative path for a cached session thumbnail."""
    digest = hashlib.sha1(rel_path.encode("utf-8", errors="replace")).hexdigest()[:20]
    return f"thumbs/{int(session_id)}/{digest}.jpg"


def generate_thumbnail(
    img_bgr: np.ndarray,
    cache_dir: str | Path,
    session_id: int,
    rel_path: str,
    max_edge: int = 320,
    quality: int = 78,
) -> str:
    """Resize oriented BGR image and save JPEG thumbnail inside photo cache dir."""
    h, w = img_bgr.shape[:2]
    long_edge = max(h, w, 1)
    target = max(96, int(max_edge))
    if long_edge > target:
        scale = target / float(long_edge)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        thumb = cv2.resize(img_bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)
    else:
        thumb = img_bgr

    rel_thumb = thumbnail_rel_path(session_id, rel_path)
    dest = Path(cache_dir) / rel_thumb
    write_jpeg_safe(dest, thumb, quality=quality)
    return rel_thumb


def clear_thumbnail_cache(
    cache_dir: str | Path,
    session_id: int | None = None,
) -> tuple[int, int]:
    """Delete cached JPEG thumbnails. Returns (files_deleted, bytes_freed)."""
    root = Path(cache_dir) / "thumbs"
    if session_id is not None:
        root = root / str(int(session_id))
    if not root.exists():
        return 0, 0
    files_removed = 0
    bytes_freed = 0
    for path in sorted(root.rglob("*"), reverse=True):
        try:
            if path.is_file():
                bytes_freed += path.stat().st_size
                path.unlink()
                files_removed += 1
            elif path.is_dir():
                path.rmdir()
        except OSError:
            continue
    return files_removed, bytes_freed


def encode_web_ready_jpeg(
    path: str | Path,
    max_edge: int = 2048,
    quality: int = 85,
) -> bytes:
    """Create a web-optimized oriented JPEG byte buffer without touching the original file."""
    with Image.open(path) as pil_img:
        pil_img = ImageOps.exif_transpose(pil_img)
        w, h = pil_img.size
        long_edge = max(w, h, 1)
        if long_edge > max_edge:
            scale = max_edge / float(long_edge)
            pil_img = pil_img.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.LANCZOS,
            )
        if pil_img.mode not in ("RGB", "L"):
            pil_img = pil_img.convert("RGB")
        buf = BytesIO()
        pil_img.save(
            buf,
            format="JPEG",
            quality=max(50, min(98, int(quality))),
            optimize=True,
        )
        return buf.getvalue()
