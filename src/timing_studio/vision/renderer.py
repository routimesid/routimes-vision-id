"""Pure OpenCV AR and diagnostic frame renderer (decoupled from disk I/O and SQLite)."""

from __future__ import annotations

import time
import cv2
import numpy as np

from timing_studio.domain.models import (
    Checkpoint,
    DebugArtifacts,
    FaceBox,
    FrameTelemetry,
    GateConfig,
    OverlayConfig,
    Runner,
    TrackedMarker,
)
from timing_studio.services.timing_service import compute_elapsed_seconds, format_elapsed, format_pace
from .tracker import MarkerTracker


def _fit_text(text: str, font: int, scale: float, thickness: int, max_width: int) -> str:
    """Truncate text with ellipsis if rendered width exceeds max_width."""
    if max_width <= 20:
        return ""
    (tw, _), _ = cv2.getTextSize(text, font, scale, thickness)
    if tw <= max_width:
        return text
    trimmed = text
    while len(trimmed) > 3:
        trimmed = trimmed[:-1]
        candidate = trimmed + "..."
        (cw, _), _ = cv2.getTextSize(candidate, font, scale, thickness)
        if cw <= max_width:
            return candidate
    return text[:3]


def _draw_clock_icon(frame: np.ndarray, cx: int, cy: int, radius: int, color: tuple[int, int, int]) -> None:
    cv2.circle(frame, (cx, cy), radius, color, 1, cv2.LINE_AA)
    cv2.line(frame, (cx, cy), (cx, cy - radius + 2), color, 1, cv2.LINE_AA)
    cv2.line(frame, (cx, cy), (cx + radius - 2, cy), color, 1, cv2.LINE_AA)


def _draw_person_icon(frame: np.ndarray, cx: int, cy: int, size: int, color: tuple[int, int, int]) -> None:
    cv2.circle(frame, (cx, cy - size // 2), 2, color, -1, cv2.LINE_AA)
    cv2.line(frame, (cx, cy - size // 2 + 2), (cx, cy + size // 2 - 2), color, 1, cv2.LINE_AA)
    cv2.line(frame, (cx - size // 2, cy), (cx + size // 2, cy), color, 1, cv2.LINE_AA)
    cv2.line(frame, (cx, cy + size // 2 - 2), (cx - 4, cy + size), color, 1, cv2.LINE_AA)
    cv2.line(frame, (cx, cy + size // 2 - 2), (cx + 4, cy + size), color, 1, cv2.LINE_AA)


def _draw_card_icon(frame: np.ndarray, cx: int, cy: int, w: int, h: int, color: tuple[int, int, int]) -> None:
    cv2.rectangle(frame, (cx - w // 2, cy - h // 2), (cx + w // 2, cy + h // 2), color, 1, cv2.LINE_AA)
    cv2.line(frame, (cx - w // 2 + 2, cy - h // 2 + 2), (cx + w // 2 - 2, cy - h // 2 + 2), color, 1, cv2.LINE_AA)


def _draw_lightning_icon(frame: np.ndarray, cx: int, cy: int, size: int, color: tuple[int, int, int]) -> None:
    pts = np.array(
        [
            [cx + 2, cy - size // 2],
            [cx - size // 2, cy + 2],
            [cx, cy + 2],
            [cx - 2, cy + size // 2],
            [cx + size // 2, cy - 2],
            [cx, cy - 2],
        ],
        np.int32,
    )
    cv2.polylines(frame, [pts], True, color, 1, cv2.LINE_AA)


class FrameRenderer:
    """Renders AR broadcast overlay and computer-vision diagnostic views."""

    def __init__(self) -> None:
        self._last_flash_ts: float = 0.0

    def trigger_gate_flash(self) -> None:
        """Flash timing gate bright green for 500 ms when a crossing occurs."""
        self._last_flash_ts = time.monotonic()

    def render(
        self,
        frame: np.ndarray,
        tracked_markers: list[TrackedMarker],
        faces: list[FaceBox],
        runners_by_marker: dict[int, Runner],
        recorded_times: dict[str, float],
        checkpoint: Checkpoint,
        gate_cfg: GateConfig,
        overlay_cfg: OverlayConfig,
        tracker: MarkerTracker | None = None,
        debug: DebugArtifacts | None = None,
        telemetry: FrameTelemetry | None = None,
        now_epoch: float | None = None,
        force_ar_mode: bool = False,
    ) -> np.ndarray:
        """Render frame according to selected view mode without mutating timing state."""
        if frame is None or frame.size == 0:
            return frame

        mode = "ar" if force_ar_mode else overlay_cfg.view_mode
        if mode == "raw":
            return frame.copy()

        if mode in ("adaptive", "otsu"):
            return self._render_binary_view(frame, mode, gate_cfg, overlay_cfg, debug)

        if mode == "quads":
            return self._render_quads_view(
                frame, tracked_markers, gate_cfg, overlay_cfg, debug
            )

        if mode == "split":
            ar_img = self._render_ar(
                frame,
                tracked_markers,
                faces,
                runners_by_marker,
                recorded_times,
                checkpoint,
                gate_cfg,
                overlay_cfg,
                tracker,
                telemetry,
                now_epoch,
            )
            bin_img = self._render_quads_view(
                self._render_binary_view(frame, "adaptive", gate_cfg, overlay_cfg, debug),
                tracked_markers,
                gate_cfg,
                overlay_cfg,
                debug,
                draw_overlays=False,
            )
            h, w = ar_img.shape[:2]
            mid = w // 2
            combined = ar_img.copy()
            combined[:, mid:] = bin_img[:, mid:]
            cv2.line(combined, (mid, 0), (mid, h), (0, 222, 230), 2, cv2.LINE_AA)
            cv2.putText(combined, "AR BROADCAST", (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 222, 230), 2, cv2.LINE_AA)
            cv2.putText(combined, "CV BINARY + QUADS", (mid + 14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 160), 2, cv2.LINE_AA)
            return combined

        return self._render_ar(
            frame,
            tracked_markers,
            faces,
            runners_by_marker,
            recorded_times,
            checkpoint,
            gate_cfg,
            overlay_cfg,
            tracker,
            telemetry,
            now_epoch,
        )

    def _draw_roi_and_gate(
        self,
        canvas: np.ndarray,
        gate_cfg: GateConfig,
        overlay_cfg: OverlayConfig,
    ) -> None:
        h, w = canvas.shape[:2]

        if overlay_cfg.roi_enabled:
            nx0, ny0, nx1, ny1 = overlay_cfg.roi_rect
            rx0 = max(0, min(w - 1, int(round(min(nx0, nx1) * w))))
            ry0 = max(0, min(h - 1, int(round(min(ny0, ny1) * h))))
            rx1 = max(rx0 + 1, min(w - 1, int(round(max(nx0, nx1) * w))))
            ry1 = max(ry0 + 1, min(h - 1, int(round(max(ny0, ny1) * h))))
            cv2.rectangle(canvas, (rx0, ry0), (rx1, ry1), (255, 190, 0), 2, cv2.LINE_AA)
            cv2.putText(
                canvas,
                "DETECTION ROI",
                (rx0 + 6, max(18, ry0 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (255, 190, 0),
                1,
                cv2.LINE_AA,
            )

        if overlay_cfg.show_gate and gate_cfg.visible:
            is_flashing = (time.monotonic() - self._last_flash_ts) < 0.5
            if is_flashing:
                gate_color = (0, 255, 80)
                thickness = 3
            elif gate_cfg.armed:
                gate_color = (0, 255, 255)
                thickness = 2
            else:
                gate_color = (0, 165, 255)
                thickness = 2

            status_txt = "TIMING GATE [ARMED]" if gate_cfg.armed else "TIMING GATE [STANDBY]"
            if gate_cfg.orientation == "vertical":
                gx = int(round(gate_cfg.position_ratio * w))
                cv2.line(canvas, (gx, 0), (gx, h), gate_color, thickness, cv2.LINE_AA)
                cv2.putText(
                    canvas,
                    status_txt,
                    (min(w - 210, gx + 8), 26),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    gate_color,
                    1,
                    cv2.LINE_AA,
                )
            else:
                gy = int(round(gate_cfg.position_ratio * h))
                cv2.line(canvas, (0, gy), (w, gy), gate_color, thickness, cv2.LINE_AA)
                cv2.putText(
                    canvas,
                    status_txt,
                    (12, max(20, gy - 10)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    gate_color,
                    1,
                    cv2.LINE_AA,
                )

    def _render_binary_view(
        self,
        frame: np.ndarray,
        mode: str,
        gate_cfg: GateConfig,
        overlay_cfg: OverlayConfig,
        debug: DebugArtifacts | None,
    ) -> np.ndarray:
        h, w = frame.shape[:2]
        out = np.zeros((h, w, 3), dtype=np.uint8)
        bin_img = None
        if debug is not None:
            bin_img = debug.adaptive_bin if mode == "adaptive" else debug.otsu_bin
        if bin_img is None:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
            if mode == "adaptive":
                bin_img = cv2.adaptiveThreshold(
                    gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 51, 11
                )
            else:
                _, bin_img = cv2.threshold(
                    gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
                )

        bh, bw = bin_img.shape[:2]
        bin_bgr = cv2.cvtColor(bin_img, cv2.COLOR_GRAY2BGR)
        if overlay_cfg.roi_enabled and (bh != h or bw != w):
            nx0, ny0, nx1, ny1 = overlay_cfg.roi_rect
            rx0 = max(0, min(w - 1, int(round(min(nx0, nx1) * w))))
            ry0 = max(0, min(h - 1, int(round(min(ny0, ny1) * h))))
            end_x = min(w, rx0 + bw)
            end_y = min(h, ry0 + bh)
            out[ry0:end_y, rx0:end_x] = bin_bgr[: end_y - ry0, : end_x - rx0]
        else:
            out[: min(h, bh), : min(w, bw)] = bin_bgr[: min(h, bh), : min(w, bw)]

        self._draw_roi_and_gate(out, gate_cfg, overlay_cfg)
        return out

    def _render_quads_view(
        self,
        frame: np.ndarray,
        tracked_markers: list[TrackedMarker],
        gate_cfg: GateConfig,
        overlay_cfg: OverlayConfig,
        debug: DebugArtifacts | None,
        draw_overlays: bool = True,
    ) -> np.ndarray:
        out = frame.copy()
        if debug is not None:
            for q in debug.standalone_quads:
                cv2.polylines(out, [q.astype(np.int32).reshape(-1, 1, 2)], True, (0, 220, 255), 1, cv2.LINE_AA)
            for q in debug.rejected_quads:
                cv2.polylines(out, [q.astype(np.int32).reshape(-1, 1, 2)], True, (0, 60, 255), 2, cv2.LINE_AA)
            for q in debug.nested_quads:
                cv2.polylines(out, [q.astype(np.int32).reshape(-1, 1, 2)], True, (0, 255, 120), 2, cv2.LINE_AA)

        for tm in tracked_markers:
            det = tm.detection
            corners = det.corners.astype(np.int32)
            cv2.polylines(out, [corners.reshape(-1, 1, 2)], True, (0, 255, 0), 2, cv2.LINE_AA)
            label = f"ID:{det.marker_id} d={det.hamming_dist} ({det.source_pass[0].upper()})"
            cv2.putText(
                out,
                label,
                (int(corners[0, 0]), max(18, int(corners[0, 1]) - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 0),
                2,
                cv2.LINE_AA,
            )

        if draw_overlays:
            self._draw_roi_and_gate(out, gate_cfg, overlay_cfg)
        return out

    def _render_ar(
        self,
        frame: np.ndarray,
        tracked_markers: list[TrackedMarker],
        faces: list[FaceBox],
        runners_by_marker: dict[int, Runner],
        recorded_times: dict[str, float],
        checkpoint: Checkpoint,
        gate_cfg: GateConfig,
        overlay_cfg: OverlayConfig,
        tracker: MarkerTracker | None,
        telemetry: FrameTelemetry | None,
        now_epoch: float | None,
    ) -> np.ndarray:
        out = frame.copy()
        h, w = out.shape[:2]
        scale = max(0.6, min(1.8, float(overlay_cfg.hud_scale)))
        box_w = int(round(280 * scale))
        box_h = int(round(150 * scale))
        alpha_smooth = max(0.05, min(1.0, float(overlay_cfg.smoothing_alpha)))
        hud_opacity = max(0.15, min(0.95, float(overlay_cfg.hud_opacity)))

        if overlay_cfg.show_face_box:
            for face in faces:
                fx0, fy0 = int(face.x), int(face.y)
                fx1, fy1 = int(face.x + face.w), int(face.y + face.h)
                cv2.rectangle(out, (fx0, fy0), (fx1, fy1), (255, 160, 40), 1, cv2.LINE_AA)

        self._draw_roi_and_gate(out, gate_cfg, overlay_cfg)

        if not tracked_markers:
            if overlay_cfg.show_hud_telemetry:
                self._draw_telemetry_bar(out, checkpoint, telemetry, 0)
            return out

        # 1. Compute desired card rectangles with EMA smoothing.
        layout_items: list[dict] = []
        for idx, tm in enumerate(tracked_markers):
            det = tm.detection
            mcx = tm.smoothed_cx
            mcy = tm.smoothed_cy

            nearest_face: FaceBox | None = None
            min_dist = float("inf")
            for face in faces:
                dist = (face.cx - mcx) ** 2 + (face.cy - mcy) ** 2
                if dist < min_dist:
                    min_dist = dist
                    nearest_face = face

            if nearest_face is not None:
                raw_box_y = int(nearest_face.eye_y)
                if mcx < nearest_face.cx:
                    raw_box_x = int(nearest_face.x) - box_w - 20
                    side = "left"
                else:
                    raw_box_x = int(nearest_face.x + nearest_face.w) + 20
                    side = "right"
            else:
                side = "left"
                raw_box_x = 20
                raw_box_y = 40 + idx * (box_h + 16)

            raw_box_x = max(10, min(raw_box_x, w - box_w - 10))
            raw_box_y = max(10, min(raw_box_y, h - box_h - 10))

            if tm.smoothed_box_x is not None and tm.smoothed_box_y is not None:
                if tm.smoothed_side != side:
                    box_x = raw_box_x
                else:
                    box_x = int(alpha_smooth * raw_box_x + (1.0 - alpha_smooth) * tm.smoothed_box_x)
                box_y = int(alpha_smooth * raw_box_y + (1.0 - alpha_smooth) * tm.smoothed_box_y)
            else:
                box_x, box_y = raw_box_x, raw_box_y

            if tracker is not None:
                tracker.update_hud_box(det.marker_id, float(box_x), float(box_y), side)

            layout_items.append(
                {
                    "tm": tm,
                    "box_x": box_x,
                    "box_y": box_y,
                    "side": side,
                    "cx": int(round(mcx)),
                    "cy": int(round(mcy)),
                }
            )

        # 2. Avoid card overlap vertically if enabled.
        if overlay_cfg.avoid_overlap and len(layout_items) > 1:
            sorted_items = sorted(layout_items, key=lambda item: item["box_y"])
            for i in range(1, len(sorted_items)):
                prev = sorted_items[i - 1]
                curr = sorted_items[i]
                horiz_overlap = abs(curr["box_x"] - prev["box_x"]) < (box_w + 12)
                if horiz_overlap and curr["box_y"] < prev["box_y"] + box_h + 12:
                    curr["box_y"] = min(h - box_h - 10, prev["box_y"] + box_h + 12)

        # 3. Draw cards using fast ROI-scoped alpha blending.
        corner_cut = max(8, int(round(15 * scale)))
        header_h = max(20, int(round(25 * scale)))

        for item in layout_items:
            tm: TrackedMarker = item["tm"]
            det = tm.detection
            corners = det.corners.astype(np.int32)
            runner = runners_by_marker.get(det.marker_id)

            bib = runner.bib if runner else f"ID:{det.marker_id}"
            name = runner.name if runner else f"UNKNOWN MARKER #{det.marker_id}"
            nation = runner.nationality if runner else "N/A"
            gender = runner.gender if runner else "-"
            category = runner.category if runner else "-"
            run_start = runner.start_time if runner else checkpoint.default_start_time

            locked_epoch = recorded_times.get(bib)
            if locked_epoch is not None:
                color = (0, 255, 0)
            elif tm.confirm_count < gate_cfg.confirm_frames:
                color = (255, 190, 0)
            else:
                color = (0, 200, 255)

            if overlay_cfg.show_marker_poly:
                cv2.polylines(out, [corners.reshape(-1, 1, 2)], True, color, 2, cv2.LINE_AA)

            box_x = item["box_x"]
            box_y = item["box_y"]
            cx = item["cx"]
            cy = item["cy"]

            if overlay_cfg.show_ar_card:
                pts = np.array(
                    [
                        [box_x + corner_cut, box_y],
                        [box_x + box_w, box_y],
                        [box_x + box_w, box_y + box_h - corner_cut],
                        [box_x + box_w - corner_cut, box_y + box_h],
                        [box_x, box_y + box_h],
                        [box_x, box_y + corner_cut],
                    ],
                    np.int32,
                )

                # ROI-scoped alpha blending for the card background.
                x0 = max(0, box_x)
                y0 = max(0, box_y)
                x1 = min(w, box_x + box_w + 1)
                y1 = min(h, box_y + box_h + 1)
                if x1 > x0 and y1 > y0:
                    roi = out[y0:y1, x0:x1]
                    roi_overlay = roi.copy()
                    pts_local = pts - np.array([[x0, y0]], dtype=np.int32)
                    cv2.fillPoly(roi_overlay, [pts_local], (20, 20, 24))
                    cv2.addWeighted(roi_overlay, hud_opacity, roi, 1.0 - hud_opacity, 0.0, roi)

                cv2.polylines(out, [pts], True, color, 1, cv2.LINE_AA)
                acc_len = max(10, int(round(15 * scale)))
                cv2.line(out, (box_x, box_y + corner_cut), (box_x, box_y + corner_cut + acc_len), color, 3, cv2.LINE_AA)
                cv2.line(out, (box_x + corner_cut, box_y), (box_x + corner_cut + acc_len, box_y), color, 3, cv2.LINE_AA)
                cv2.line(out, (box_x + box_w, box_y + box_h - corner_cut), (box_x + box_w, box_y + box_h - corner_cut - acc_len), color, 3, cv2.LINE_AA)
                cv2.line(out, (box_x + box_w - corner_cut, box_y + box_h), (box_x + box_w - corner_cut - acc_len, box_y + box_h), color, 3, cv2.LINE_AA)

                cv2.fillPoly(
                    out,
                    [
                        np.array(
                            [
                                [box_x + corner_cut, box_y],
                                [box_x + box_w, box_y],
                                [box_x + box_w, box_y + header_h],
                                [box_x, box_y + header_h],
                                [box_x, box_y + corner_cut],
                            ],
                            np.int32,
                        )
                    ],
                    color,
                )

                if overlay_cfg.show_connector:
                    line_start_x = box_x + box_w // 2
                    line_start_y = box_y + box_h
                    mid_y = min(h - 4, line_start_y + int(round(18 * scale)))
                    cv2.circle(out, (cx, cy), 6, color, 1, cv2.LINE_AA)
                    cv2.circle(out, (cx, cy), 2, color, -1, cv2.LINE_AA)
                    cv2.line(out, (line_start_x, line_start_y), (line_start_x, mid_y), color, 1, cv2.LINE_AA)
                    cv2.line(out, (line_start_x, mid_y), (cx, cy), color, 1, cv2.LINE_AA)

                if locked_epoch is None:
                    time_str = "--:--:--"
                    pace_str = "--:-- /km"
                else:
                    elapsed = compute_elapsed_seconds(run_start, locked_epoch)
                    time_str = format_elapsed(elapsed)
                    pace_str = format_pace(elapsed, checkpoint.distance_km)

                title_txt = _fit_text(
                    name.upper(),
                    cv2.FONT_HERSHEY_DUPLEX,
                    0.52 * scale,
                    1,
                    box_w - 22,
                )
                cv2.putText(
                    out,
                    title_txt,
                    (box_x + 12, box_y + int(round(18 * scale))),
                    cv2.FONT_HERSHEY_DUPLEX,
                    0.52 * scale,
                    (0, 0, 0),
                    1,
                    cv2.LINE_AA,
                )

                icon_x = box_x + int(round(20 * scale))
                text_x = box_x + int(round(35 * scale))
                y_pos = box_y + int(round(45 * scale))
                step_y = int(round(25 * scale))

                _draw_card_icon(out, icon_x, y_pos - 4, 12, 8, color)
                cv2.putText(
                    out,
                    _fit_text(f"{bib}  |  {nation}", cv2.FONT_HERSHEY_SIMPLEX, 0.45 * scale, 1, box_w - 44),
                    (text_x, y_pos),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45 * scale,
                    (255, 255, 255),
                    1,
                    cv2.LINE_AA,
                )

                y_pos += step_y
                _draw_person_icon(out, icon_x, y_pos - 4, 12, color)
                cv2.putText(
                    out,
                    _fit_text(f"{category}  |  {gender}", cv2.FONT_HERSHEY_SIMPLEX, 0.45 * scale, 1, box_w - 44),
                    (text_x, y_pos),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45 * scale,
                    (255, 255, 255),
                    1,
                    cv2.LINE_AA,
                )

                y_pos += step_y
                _draw_clock_icon(out, icon_x, y_pos - 4, 6, color)
                cv2.putText(
                    out,
                    f"START: {run_start}",
                    (text_x, y_pos),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45 * scale,
                    (200, 200, 200),
                    1,
                    cv2.LINE_AA,
                )

                y_pos += step_y
                _draw_lightning_icon(out, icon_x, y_pos - 4, 10, color)
                cv2.putText(
                    out,
                    _fit_text(f"TIME: {time_str}  {pace_str}", cv2.FONT_HERSHEY_SIMPLEX, 0.43 * scale, 1, box_w - 44),
                    (text_x, y_pos),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.43 * scale,
                    (220, 240, 220) if locked_epoch is not None else (200, 200, 200),
                    1,
                    cv2.LINE_AA,
                )

        if overlay_cfg.show_hud_telemetry:
            self._draw_telemetry_bar(out, checkpoint, telemetry, len(tracked_markers))

        return out

    @staticmethod
    def _draw_telemetry_bar(
        frame: np.ndarray,
        checkpoint: Checkpoint,
        telemetry: FrameTelemetry | None,
        marker_count: int,
    ) -> None:
        h, _ = frame.shape[:2]
        if checkpoint.name:
            cv2.putText(
                frame,
                checkpoint.name,
                (12, h - 40),
                cv2.FONT_HERSHEY_DUPLEX,
                0.58,
                (255, 200, 0),
                1,
                cv2.LINE_AA,
            )
        fps = telemetry.fps if telemetry else 0.0
        cv2.putText(
            frame,
            f"FPS: {fps:.1f}  det: {marker_count}",
            (12, h - 16),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 255, 0),
            2,
            cv2.LINE_AA,
        )
