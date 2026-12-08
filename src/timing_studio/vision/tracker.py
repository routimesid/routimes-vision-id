"""Temporal marker tracker with EMA smoothing, grace TTL, and gate crossing vectors."""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from timing_studio.domain.models import GateConfig, MarkerDetection, TrackedMarker


@dataclass(slots=True)
class _TrackMemory:
    smoothed_cx: float
    smoothed_cy: float
    confirm_count: int
    prev_anchor_pos: float | None
    curr_anchor_pos: float
    missing_frames: int
    box_x: float | None = None
    box_y: float | None = None
    side: str = "left"


def compute_anchor_position(corners: np.ndarray, gate_cfg: GateConfig) -> float:
    """Compute marker coordinate along the configured gate crossing axis."""
    if gate_cfg.orientation == "vertical":
        xs = corners[:, 0]
        if gate_cfg.trigger_anchor == "top":
            return float(xs.min())
        if gate_cfg.trigger_anchor == "center":
            return float(xs.mean())
        return float(xs.max())  # "bottom" maps to leading/trailing max X

    ys = corners[:, 1]
    if gate_cfg.trigger_anchor == "top":
        return float(ys.min())
    if gate_cfg.trigger_anchor == "center":
        return float(ys.mean())
    return float(ys.max())


class MarkerTracker:
    """Maintains temporal confirmation, EMA smoothing, and gate crossing events."""

    def __init__(self, grace_frames: int = 5) -> None:
        self.grace_frames = max(0, int(grace_frames))
        self._memory: dict[int, _TrackMemory] = {}

    def reset(self) -> None:
        """Clear all active marker tracks."""
        self._memory.clear()

    def update(
        self,
        detections: list[MarkerDetection],
        frame_shape: tuple[int, int],
        gate_cfg: GateConfig,
        smoothing_alpha: float = 0.2,
    ) -> list[TrackedMarker]:
        """Update track history and compute gate crossing directions for this frame."""
        h, w = frame_shape[:2]
        gate_pos = (
            gate_cfg.position_ratio * w
            if gate_cfg.orientation == "vertical"
            else gate_cfg.position_ratio * h
        )
        alpha = max(0.02, min(1.0, float(smoothing_alpha)))

        seen_ids: set[int] = set()
        tracked: list[TrackedMarker] = []

        for det in detections:
            mid = det.marker_id
            seen_ids.add(mid)
            raw_cx = float(det.corners[:, 0].mean())
            raw_cy = float(det.corners[:, 1].mean())
            curr_anchor = compute_anchor_position(det.corners, gate_cfg)

            mem = self._memory.get(mid)
            if mem is None:
                mem = _TrackMemory(
                    smoothed_cx=raw_cx,
                    smoothed_cy=raw_cy,
                    confirm_count=1,
                    prev_anchor_pos=None,
                    curr_anchor_pos=curr_anchor,
                    missing_frames=0,
                )
                self._memory[mid] = mem
            else:
                mem.smoothed_cx = alpha * raw_cx + (1.0 - alpha) * mem.smoothed_cx
                mem.smoothed_cy = alpha * raw_cy + (1.0 - alpha) * mem.smoothed_cy
                mem.confirm_count += 1
                mem.prev_anchor_pos = mem.curr_anchor_pos
                mem.curr_anchor_pos = curr_anchor
                mem.missing_frames = 0

            crossed_dir = self._classify_crossing(
                mem.prev_anchor_pos, mem.curr_anchor_pos, gate_pos
            )
            tracked.append(
                TrackedMarker(
                    detection=det,
                    smoothed_cx=mem.smoothed_cx,
                    smoothed_cy=mem.smoothed_cy,
                    confirm_count=mem.confirm_count,
                    prev_anchor_pos=mem.prev_anchor_pos,
                    curr_anchor_pos=mem.curr_anchor_pos,
                    crossed_direction=crossed_dir,
                    smoothed_box_x=mem.box_x,
                    smoothed_box_y=mem.box_y,
                    smoothed_side=mem.side,
                )
            )

        # Age unseen tracks across brief motion blur before dropping.
        stale_ids: list[int] = []
        for mid, mem in self._memory.items():
            if mid not in seen_ids:
                mem.missing_frames += 1
                if mem.missing_frames > self.grace_frames:
                    stale_ids.append(mid)
        for mid in stale_ids:
            del self._memory[mid]

        return tracked

    def update_hud_box(self, marker_id: int, box_x: float, box_y: float, side: str) -> None:
        """Persist smoothed HUD card position back into track memory."""
        mem = self._memory.get(marker_id)
        if mem is not None:
            mem.box_x = box_x
            mem.box_y = box_y
            mem.side = side

    @staticmethod
    def _classify_crossing(
        prev_pos: float | None, curr_pos: float, gate_pos: float
    ) -> str | None:
        if prev_pos is not None:
            if prev_pos < gate_pos <= curr_pos:
                return "forward"
            if prev_pos >= gate_pos > curr_pos:
                return "reverse"
        # Static/first-frame presence beyond the gate line counts as "present_past"
        if curr_pos >= gate_pos:
            return "present_past"
        return None
