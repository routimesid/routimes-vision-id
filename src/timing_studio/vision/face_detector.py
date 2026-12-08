"""Lazy-initialized MediaPipe face detector with downscaling and explicit download."""

from __future__ import annotations

from pathlib import Path
from typing import Callable
import urllib.request
import cv2
import mediapipe as mp
import numpy as np

from timing_studio.domain.models import FaceBox

DEFAULT_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_detector/"
    "blaze_face_short_range/float16/1/blaze_face_short_range.tflite"
)


def default_model_url() -> str:
    """Return official MediaPipe short-range face detector model URL."""
    return DEFAULT_MODEL_URL


class FaceDetectorService:
    """Thread-affine lazy wrapper around MediaPipe Tasks FaceDetector."""

    def __init__(self) -> None:
        self._detector = None
        self._loaded_model_path: str = ""
        self._loaded_confidence: float = -1.0

    @staticmethod
    def download_model(
        dest_path: str | Path,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> Path:
        """Explicitly download the BlazeFace TFLite model (never called on import)."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tflite.tmp")

        def _hook(block_num: int, block_size: int, total_size: int) -> None:
            if progress_cb is not None:
                progress_cb(min(block_num * block_size, max(total_size, 0)), total_size)

        urllib.request.urlretrieve(DEFAULT_MODEL_URL, str(tmp), reporthook=_hook)
        tmp.replace(dest)
        return dest

    def _ensure_loaded(self, model_path: str, confidence: float) -> bool:
        path = Path(model_path) if model_path else None
        if path is None or not path.exists():
            self.close()
            return False

        if (
            self._detector is not None
            and self._loaded_model_path == str(path)
            and abs(self._loaded_confidence - confidence) < 1e-4
        ):
            return True

        self.close()
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision as mp_vision

        base_options = mp_python.BaseOptions(model_asset_path=str(path))
        options = mp_vision.FaceDetectorOptions(
            base_options=base_options,
            min_detection_confidence=float(confidence),
        )
        self._detector = mp_vision.FaceDetector.create_from_options(options)
        self._loaded_model_path = str(path)
        self._loaded_confidence = float(confidence)
        return True

    def detect(
        self,
        frame_bgr: np.ndarray,
        model_path: str,
        confidence: float = 0.5,
        scale: float = 0.5,
    ) -> list[FaceBox]:
        """Detect faces in BGR image, scaling down first for real-time speed."""
        if frame_bgr is None or frame_bgr.size == 0:
            return []
        if not self._ensure_loaded(model_path, confidence):
            return []

        scale = max(0.15, min(1.0, float(scale)))
        if scale < 0.99:
            work = cv2.resize(
                frame_bgr, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
            inv_scale = 1.0 / scale
        else:
            work = frame_bgr
            inv_scale = 1.0

        frame_rgb = cv2.cvtColor(work, cv2.COLOR_BGR2RGB)
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
        assert self._detector is not None
        result = self._detector.detect(mp_image)

        faces: list[FaceBox] = []
        if result.detections:
            for det in result.detections:
                bbox = det.bounding_box
                x = float(bbox.origin_x) * inv_scale
                y = float(bbox.origin_y) * inv_scale
                w = float(bbox.width) * inv_scale
                h = float(bbox.height) * inv_scale
                score = float(det.categories[0].score) if det.categories else 0.0
                faces.append(
                    FaceBox(
                        x=x,
                        y=y,
                        w=w,
                        h=h,
                        cx=x + w * 0.5,
                        cy=y + h * 0.5,
                        eye_y=y + h * 0.3,
                        score=score,
                    )
                )
        return faces

    def close(self) -> None:
        """Release native MediaPipe FaceDetector resources."""
        if self._detector is not None:
            try:
                self._detector.close()
            except Exception:
                pass
            self._detector = None
            self._loaded_model_path = ""
            self._loaded_confidence = -1.0
