"""Background QThread video/image processing pipeline worker."""

from __future__ import annotations

from pathlib import Path
import sys
import threading
import time
import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from timing_studio.domain.models import (
    CameraConfig,
    FaceBox,
    FrameTelemetry,
    MarkerDetection,
    PathsConfig,
    RaceLog,
    Runner,
    RuntimePipelineConfig,
)
from timing_studio.services import AudioService, CaptureService, TimingService, VideoRecorder
from timing_studio.vision import (
    FaceDetectorService,
    FrameRenderer,
    MarkerDetector,
    MarkerDictionary,
    MarkerTracker,
)


def bgr_to_qimage(frame_bgr: np.ndarray) -> QImage:
    """Convert an OpenCV BGR ndarray into an owned RGB QImage."""
    rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
    h, w, ch = rgb.shape
    return QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()


def apply_camera_transforms(frame: np.ndarray, cam_cfg: CameraConfig) -> np.ndarray:
    """Apply flip and 90-degree step rotation transforms configured for source feed."""
    out = frame
    if cam_cfg.flip_h and cam_cfg.flip_v:
        out = cv2.flip(out, -1)
    elif cam_cfg.flip_h:
        out = cv2.flip(out, 1)
    elif cam_cfg.flip_v:
        out = cv2.flip(out, 0)

    rot = int(cam_cfg.rotate_deg) % 360
    if rot == 90:
        out = cv2.rotate(out, cv2.ROTATE_90_CLOCKWISE)
    elif rot == 180:
        out = cv2.rotate(out, cv2.ROTATE_180)
    elif rot == 270:
        out = cv2.rotate(out, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return out


def candidate_camera_backends(backend: str) -> list[tuple[str, int]]:
    """Return ordered (label, cv2_flag) pairs avoiding Windows MSMF failures."""
    dshow = getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY)
    msmf = getattr(cv2, "CAP_MSMF", cv2.CAP_ANY)
    if sys.platform != "win32":
        return [("any", cv2.CAP_ANY)]
    if backend == "dshow":
        return [("dshow", dshow), ("any", cv2.CAP_ANY)]
    if backend == "msmf":
        return [("msmf", msmf), ("dshow", dshow), ("any", cv2.CAP_ANY)]
    return [("dshow", dshow), ("msmf", msmf), ("any", cv2.CAP_ANY)]


def scan_camera_devices(max_index: int = 5) -> list[int]:
    """Probe available local camera device indices safely."""
    found: list[int] = []
    prefer_backend = getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY) if sys.platform == "win32" else cv2.CAP_ANY
    for idx in range(max_index):
        cap = cv2.VideoCapture(idx, prefer_backend)
        if not cap.isOpened() and prefer_backend != cv2.CAP_ANY:
            cap.release()
            cap = cv2.VideoCapture(idx, cv2.CAP_ANY)
        if cap.isOpened():
            try:
                ret, frame = cap.read()
                if ret and frame is not None and frame.size > 0:
                    found.append(idx)
            except cv2.error:
                pass
        cap.release()
    return found


class PipelineWorker(QThread):
    """Runs frame grab, marker CV, face AI, tracking, timing, capture, and rendering."""

    frame_ready = Signal(QImage, QImage)  # (display_image, broadcast_ar_image)
    telemetry_updated = Signal(object)  # FrameTelemetry
    crossings_recorded = Signal(list)  # list[RaceLog]
    inspector_updated = Signal(list)  # list[MarkerDetection]
    video_progress = Signal(int, int, float)  # (frame_idx, total_frames, fps)
    snapshot_saved = Signal(str)  # path
    error_occurred = Signal(str)
    source_state_changed = Signal(str)  # "running" | "paused" | "stopped" | "eof"

    def __init__(
        self,
        dictionary: MarkerDictionary,
        initial_config: RuntimePipelineConfig,
        paths: PathsConfig,
        runners_by_marker: dict[int, Runner],
        timing_service: TimingService,
        capture_service: CaptureService,
        audio_service: AudioService,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._lock = threading.RLock()
        self._dictionary = dictionary
        self._config = initial_config
        self._paths = paths
        self._runners = dict(runners_by_marker)
        self._timing_service = timing_service
        self._capture_service = capture_service
        self._audio_service = audio_service

        self._marker_detector = MarkerDetector()
        self._face_detector = FaceDetectorService()
        self._tracker = MarkerTracker(grace_frames=5)
        self._renderer = FrameRenderer()
        self._recorder = VideoRecorder()

        self._source_mode = "camera"
        self._source_value: int | str = 0
        self._running = False
        self._paused = False
        self._loop = True
        self._speed = 1.0
        self._seek_frame: int | None = None
        self._step_delta = 0
        self._reopen_camera = False
        self._dirty_static_render = True
        self._manual_snapshot = False
        self._record_requested = False
        self._record_active = False

        self._cached_faces: list[FaceBox] = []
        self._last_inspector_emit = 0.0
        self._fps_avg = 0.0

    def set_dictionary(self, dictionary: MarkerDictionary) -> None:
        with self._lock:
            self._dictionary = dictionary
            self._dirty_static_render = True

    def update_config(self, cfg: RuntimePipelineConfig, paths: PathsConfig | None = None) -> None:
        with self._lock:
            cam_changed = (
                cfg.camera.device_index != self._config.camera.device_index
                or cfg.camera.backend != self._config.camera.backend
                or cfg.camera.width != self._config.camera.width
                or cfg.camera.height != self._config.camera.height
                or cfg.camera.target_fps != self._config.camera.target_fps
                or cfg.camera.exposure_auto != self._config.camera.exposure_auto
                or abs(cfg.camera.exposure_val - self._config.camera.exposure_val) > 1e-3
                or abs(cfg.camera.brightness - self._config.camera.brightness) > 1e-3
            )
            self._config = cfg
            if paths is not None:
                self._paths = paths
            if cam_changed and self._source_mode == "camera":
                self._reopen_camera = True
            self._dirty_static_render = True

    def update_runners(self, runners_by_marker: dict[int, Runner]) -> None:
        with self._lock:
            self._runners = dict(runners_by_marker)
            self._dirty_static_render = True

    def configure_source(self, mode: str, value: int | str) -> None:
        with self._lock:
            self._source_mode = mode
            self._source_value = value
            self._paused = False
            self._seek_frame = None
            self._step_delta = 0
            self._dirty_static_render = True

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused

    def step_frame(self, delta: int) -> None:
        with self._lock:
            self._paused = True
            self._step_delta += int(delta)
            self._dirty_static_render = True

    def seek_frame(self, frame_idx: int) -> None:
        with self._lock:
            self._seek_frame = max(0, int(frame_idx))
            self._dirty_static_render = True

    def set_loop(self, loop: bool) -> None:
        with self._lock:
            self._loop = bool(loop)

    def set_playback_speed(self, speed: float) -> None:
        with self._lock:
            self._speed = max(0.1, min(4.0, float(speed)))

    def request_manual_snapshot(self) -> None:
        with self._lock:
            self._manual_snapshot = True
            self._dirty_static_render = True

    def set_recording(self, enabled: bool) -> None:
        with self._lock:
            self._record_requested = bool(enabled)

    def stop_worker(self, timeout_ms: int = 1500) -> bool:
        """Signal loop exit and wait up to timeout_ms; returns True if finished."""
        with self._lock:
            self._running = False
        return self.wait(timeout_ms)

    def _apply_camera_properties(self, cap: cv2.VideoCapture, cam_cfg: CameraConfig) -> None:
        props: list[tuple[int, float]] = [
            (cv2.CAP_PROP_FRAME_WIDTH, float(cam_cfg.width)),
            (cv2.CAP_PROP_FRAME_HEIGHT, float(cam_cfg.height)),
            (cv2.CAP_PROP_FPS, float(cam_cfg.target_fps)),
            (cv2.CAP_PROP_BUFFERSIZE, 1.0),
        ]
        if not cam_cfg.exposure_auto:
            props.append((cv2.CAP_PROP_AUTO_EXPOSURE, 0.25))
            props.append((cv2.CAP_PROP_EXPOSURE, float(cam_cfg.exposure_val)))
        if abs(cam_cfg.brightness) > 1e-3:
            props.append((cv2.CAP_PROP_BRIGHTNESS, float(cam_cfg.brightness)))

        for prop_id, val in props:
            try:
                cap.set(prop_id, val)
            except Exception:
                pass

    def _probe_camera_read(self, cap: cv2.VideoCapture, attempts: int = 5) -> np.ndarray | None:
        for _ in range(attempts):
            with self._lock:
                if not self._running:
                    return None
            try:
                ok, frame = cap.read()
                if ok and frame is not None and frame.size > 0:
                    return frame
            except cv2.error:
                return None
            self.msleep(40)
        return None

    def _open_camera(
        self, cam_cfg: CameraConfig
    ) -> tuple[cv2.VideoCapture | None, str, np.ndarray | None]:
        for bname, flag in candidate_camera_backends(cam_cfg.backend):
            with self._lock:
                if not self._running:
                    return None, "", None
            cap: cv2.VideoCapture | None = None
            try:
                cap = cv2.VideoCapture(int(cam_cfg.device_index), flag)
                if not cap.isOpened():
                    cap.release()
                    continue
                self._apply_camera_properties(cap, cam_cfg)
                first_frame = self._probe_camera_read(cap)
                if first_frame is not None:
                    return cap, bname, first_frame
                cap.release()
            except Exception:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
        return None, "", None

    def run(self) -> None:
        with self._lock:
            self._running = True
            mode = self._source_mode
            value = self._source_value
            cfg = self._config
            self._tracker.reset()
            self._cached_faces = []

        self.source_state_changed.emit("running")
        cap: cv2.VideoCapture | None = None
        still_frame: np.ndarray | None = None
        first_cam_frame: np.ndarray | None = None
        total_frames = 0
        video_fps = 30.0
        frame_idx = 0
        consec_read_errors = 0
        last_raw_frame: np.ndarray | None = None

        try:
            if mode == "camera":
                cap, used_backend, first_cam_frame = self._open_camera(cfg.camera)
                with self._lock:
                    if not self._running:
                        return
                if cap is None:
                    self.error_occurred.emit(
                        f"Cannot open camera index {cfg.camera.device_index} (all backends failed)"
                    )
                    return
                source_label = f"Camera #{cfg.camera.device_index} [{used_backend.upper()}]"
            elif mode == "video":
                cap = cv2.VideoCapture(str(value))
                if not cap.isOpened():
                    self.error_occurred.emit(f"Cannot open video file: {value}")
                    return
                total_frames = max(0, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
                fps_prop = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
                video_fps = fps_prop if fps_prop > 1.0 else 30.0
                source_label = Path(str(value)).name
            elif mode == "image":
                still_frame = cv2.imread(str(value))
                if still_frame is None:
                    self.error_occurred.emit(f"Cannot load image: {value}")
                    return
                source_label = Path(str(value)).name
            else:
                self.error_occurred.emit(f"Unknown source mode: {mode}")
                return

            while True:
                with self._lock:
                    if not self._running:
                        break
                    cfg = self._config
                    paths = self._paths
                    dictionary = self._dictionary
                    runners = self._runners
                    paused = self._paused
                    loop = self._loop
                    speed = self._speed
                    seek_target = self._seek_frame
                    self._seek_frame = None
                    step_delta = self._step_delta
                    self._step_delta = 0
                    reopen_cam = self._reopen_camera
                    self._reopen_camera = False
                    dirty_static = self._dirty_static_render
                    self._dirty_static_render = False
                    manual_snap = self._manual_snapshot
                    self._manual_snapshot = False
                    rec_req = self._record_requested

                if reopen_cam and mode == "camera" and cap is not None:
                    cap.release()
                    cap, used_backend, first_cam_frame = self._open_camera(cfg.camera)
                    with self._lock:
                        if not self._running:
                            break
                    if cap is None:
                        self.error_occurred.emit(
                            f"Failed reopening camera #{cfg.camera.device_index}"
                        )
                        break
                    source_label = f"Camera #{cfg.camera.device_index} [{used_backend.upper()}]"
                    consec_read_errors = 0

                loop_t0 = time.perf_counter()
                grab_t0 = loop_t0
                raw_frame: np.ndarray | None = None

                if mode == "image":
                    if not dirty_static and not manual_snap and last_raw_frame is not None:
                        self.msleep(35)
                        continue
                    assert still_frame is not None
                    raw_frame = apply_camera_transforms(still_frame, cfg.camera)
                elif mode == "camera":
                    assert cap is not None
                    if paused and last_raw_frame is not None:
                        if not dirty_static and not manual_snap:
                            self.msleep(35)
                            continue
                        raw_frame = last_raw_frame
                    elif first_cam_frame is not None:
                        raw_frame = apply_camera_transforms(first_cam_frame, cfg.camera)
                        first_cam_frame = None
                        frame_idx += 1
                        consec_read_errors = 0
                    else:
                        ok, grabbed = False, None
                        try:
                            ok, grabbed = cap.read()
                        except cv2.error:
                            ok, grabbed = False, None
                        if not ok or grabbed is None or grabbed.size == 0:
                            consec_read_errors += 1
                            if consec_read_errors >= 15:
                                self.error_occurred.emit(
                                    "Camera frame read failed (stream disconnected)"
                                )
                                break
                            self.msleep(20)
                            continue
                        consec_read_errors = 0
                        raw_frame = apply_camera_transforms(grabbed, cfg.camera)
                        frame_idx += 1
                elif mode == "video":
                    assert cap is not None
                    try:
                        if seek_target is not None:
                            cap.set(cv2.CAP_PROP_POS_FRAMES, seek_target)
                            ok, grabbed = cap.read()
                            if ok and grabbed is not None:
                                raw_frame = apply_camera_transforms(grabbed, cfg.camera)
                                frame_idx = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                        elif step_delta != 0:
                            curr_pos = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                            target = max(0, curr_pos - 1 + step_delta)
                            if total_frames > 0:
                                target = min(total_frames - 1, target)
                            cap.set(cv2.CAP_PROP_POS_FRAMES, target)
                            ok, grabbed = cap.read()
                            if ok and grabbed is not None:
                                raw_frame = apply_camera_transforms(grabbed, cfg.camera)
                                frame_idx = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                        elif paused:
                            if not dirty_static and not manual_snap and last_raw_frame is not None:
                                self.msleep(35)
                                continue
                            raw_frame = last_raw_frame
                        else:
                            ok, grabbed = cap.read()
                            if not ok or grabbed is None:
                                if loop:
                                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                                    self._tracker.reset()
                                    ok, grabbed = cap.read()
                                if not ok or grabbed is None:
                                    self.source_state_changed.emit("eof")
                                    with self._lock:
                                        self._paused = True
                                    self.msleep(50)
                                    continue
                            raw_frame = apply_camera_transforms(grabbed, cfg.camera)
                            frame_idx = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                            self.video_progress.emit(frame_idx, total_frames, video_fps)
                    except cv2.error as exc:
                        self.error_occurred.emit(f"Video decode error: {exc}")
                        break

                if raw_frame is None:
                    self.msleep(20)
                    continue

                last_raw_frame = raw_frame
                grab_ms = (time.perf_counter() - grab_t0) * 1000.0

                # --- Stage 1: Marker Detection ---
                cv_t0 = time.perf_counter()
                need_debug = cfg.overlay.view_mode in ("adaptive", "otsu", "quads", "split")
                roi = cfg.overlay.roi_rect if cfg.overlay.roi_enabled else None
                detections, debug_artifacts = self._marker_detector.detect(
                    raw_frame,
                    dictionary,
                    cfg.cv,
                    roi_rect=roi,
                    collect_debug=need_debug,
                )
                marker_ms = (time.perf_counter() - cv_t0) * 1000.0

                # --- Stage 2: Face Detection (throttled / on-demand) ---
                face_t0 = time.perf_counter()
                faces: list[FaceBox] = self._cached_faces
                if not cfg.cv.face_enabled:
                    faces = []
                    self._cached_faces = []
                else:
                    should_run_face = (
                        not cfg.cv.face_only_with_markers or len(detections) > 0
                    )
                    if should_run_face and (
                        mode == "image"
                        or paused
                        or (frame_idx % max(1, int(cfg.cv.face_interval)) == 0)
                        or not self._cached_faces
                    ):
                        try:
                            faces = self._face_detector.detect(
                                raw_frame,
                                model_path=paths.face_model_path,
                                confidence=cfg.cv.face_confidence,
                                scale=cfg.cv.face_scale,
                            )
                            self._cached_faces = faces
                        except Exception as exc:
                            faces = []
                            self._cached_faces = []
                            self.error_occurred.emit(f"Face AI warning: {exc}")
                    elif cfg.cv.face_only_with_markers and len(detections) == 0:
                        faces = []
                        self._cached_faces = []
                face_ms = (time.perf_counter() - face_t0) * 1000.0

                # --- Stage 3: Tracking & Timing Gate Evaluation ---
                tracked = self._tracker.update(
                    detections,
                    raw_frame.shape[:2],
                    cfg.gate,
                    smoothing_alpha=cfg.overlay.smoothing_alpha,
                )

                now_epoch = time.time()
                new_logs: list[RaceLog] = []
                if not (mode == "image" and not cfg.gate.armed):
                    if not paused or mode == "image":
                        new_logs = self._timing_service.evaluate_crossings(
                            tracked,
                            cfg.gate,
                            cfg.checkpoint,
                            runners,
                            now_epoch=now_epoch,
                            source_type=mode,
                        )

                if new_logs:
                    self._renderer.trigger_gate_flash()
                    for log in new_logs:
                        self._audio_service.play_crossing_cue(
                            log.runner_id is not None, cfg.audio
                        )

                cp_id = cfg.checkpoint.id or 0
                recorded_times = self._timing_service.get_recorded_times_for_checkpoint(cp_id)

                # --- Stage 4: Rendering ---
                rend_t0 = time.perf_counter()
                total_elapsed_ms = (time.perf_counter() - loop_t0) * 1000.0
                inst_fps = 1000.0 / max(total_elapsed_ms, 0.5)
                self._fps_avg = (
                    0.15 * inst_fps + 0.85 * self._fps_avg if self._fps_avg > 0 else inst_fps
                )

                h, w = raw_frame.shape[:2]
                telemetry = FrameTelemetry(
                    grab_ms=grab_ms,
                    marker_ms=marker_ms,
                    face_ms=face_ms,
                    render_ms=0.0,
                    total_ms=total_elapsed_ms,
                    fps=self._fps_avg,
                    marker_count=len(detections),
                    face_count=len(faces),
                    frame_width=w,
                    frame_height=h,
                    source_label=source_label,
                )

                ar_frame = self._renderer.render(
                    raw_frame,
                    tracked,
                    faces,
                    runners,
                    recorded_times,
                    cfg.checkpoint,
                    cfg.gate,
                    cfg.overlay,
                    tracker=self._tracker,
                    debug=debug_artifacts,
                    telemetry=telemetry,
                    now_epoch=now_epoch,
                    force_ar_mode=True,
                )
                if cfg.overlay.view_mode == "ar":
                    display_frame = ar_frame
                else:
                    display_frame = self._renderer.render(
                        raw_frame,
                        tracked,
                        faces,
                        runners,
                        recorded_times,
                        cfg.checkpoint,
                        cfg.gate,
                        cfg.overlay,
                        tracker=self._tracker,
                        debug=debug_artifacts,
                        telemetry=telemetry,
                        now_epoch=now_epoch,
                        force_ar_mode=False,
                    )
                render_ms = (time.perf_counter() - rend_t0) * 1000.0
                telemetry.render_ms = render_ms
                telemetry.total_ms = (time.perf_counter() - loop_t0) * 1000.0

                # --- Stage 5: Crossing Auto-Snapshots, Manual Snapshots, Video Recording ---
                if new_logs and cfg.capture.auto_capture_on_cross:
                    for log in new_logs:
                        try:
                            snap = self._capture_service.save_crossing_snapshot(
                                raw_frame,
                                ar_frame,
                                log,
                                cfg.capture,
                                paths,
                                cfg.checkpoint.name,
                            )
                            log.snapshot_path = snap
                            self.snapshot_saved.emit(snap)
                        except Exception as exc:
                            self.error_occurred.emit(f"Auto-capture error: {exc}")

                if manual_snap:
                    try:
                        snap = self._capture_service.save_manual_snapshot(
                            ar_frame,
                            paths,
                            jpeg_quality=cfg.capture.jpeg_quality,
                        )
                        self.snapshot_saved.emit(snap)
                    except Exception as exc:
                        self.error_occurred.emit(f"Manual snapshot error: {exc}")

                if rec_req and not self._record_active:
                    try:
                        rec_name = f"rec_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
                        rec_path = Path(paths.recordings_dir) / rec_name
                        self._recorder.start(rec_path, video_fps if mode == "video" else cfg.camera.target_fps, (w, h))
                        self._record_active = True
                    except Exception as exc:
                        self.error_occurred.emit(f"Video recorder start failed: {exc}")
                        with self._lock:
                            self._record_requested = False
                elif not rec_req and self._record_active:
                    stopped_path = self._recorder.stop()
                    self._record_active = False
                    if stopped_path:
                        self.snapshot_saved.emit(stopped_path)

                if self._record_active:
                    self._recorder.write(ar_frame if cfg.capture.record_with_overlay else raw_frame)

                # --- Stage 6: Emit Qt Signals ---
                self.frame_ready.emit(bgr_to_qimage(display_frame), bgr_to_qimage(ar_frame))
                self.telemetry_updated.emit(telemetry)
                if new_logs:
                    self.crossings_recorded.emit(new_logs)

                now_mono = time.monotonic()
                if (now_mono - self._last_inspector_emit) >= 0.12 or mode == "image" or paused:
                    self._last_inspector_emit = now_mono
                    self.inspector_updated.emit(detections)

                if mode == "video" and not paused and seek_target is None and step_delta == 0:
                    target_frame_ms = 1000.0 / max(1.0, video_fps * speed)
                    remaining = target_frame_ms - telemetry.total_ms
                    if remaining > 2.0:
                        self.msleep(int(min(remaining, 250.0)))
        except Exception as exc:
            self.error_occurred.emit(f"Pipeline error: {exc}")
        finally:
            if self._record_active:
                self._recorder.stop()
                self._record_active = False
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            self._face_detector.close()
            self.source_state_changed.emit("stopped")
