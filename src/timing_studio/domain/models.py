"""Pure domain dataclasses shared across persistence, vision, services, and UI."""

from __future__ import annotations

from dataclasses import dataclass, field
import numpy as np


@dataclass(slots=True)
class PathsConfig:
    """External asset and output directory paths stored in SQLite app_settings."""

    dict_path: str = ""
    face_model_path: str = ""
    captures_dir: str = ""
    recordings_dir: str = ""
    photo_cache_dir: str = ""
    photo_exports_dir: str = ""


@dataclass(slots=True)
class CameraConfig:
    """Video capture and frame transform settings."""

    device_index: int = 0
    backend: str = "auto"  # "auto", "dshow", "msmf"
    width: int = 1280
    height: int = 720
    target_fps: int = 30
    flip_h: bool = False
    flip_v: bool = False
    rotate_deg: int = 0  # 0, 90, 180, 270
    exposure_auto: bool = True
    exposure_val: float = -5.0
    brightness: float = 0.0


@dataclass(slots=True)
class CVProfile:
    """Computer vision and face-detection tuning profile stored in SQLite cv_profiles."""

    id: int | None = None
    name: str = "Balanced (Default)"
    is_builtin: bool = False
    use_adaptive: bool = True
    use_otsu: bool = True
    at_block_size: int = 51
    at_c: float = 11.0
    min_perim: int = 40
    poly_eps: float = 0.04
    nested_only: bool = False
    subpix_refine: bool = True
    border_black_ratio: float = 0.60
    cell_sample_margin: float = 0.30
    max_hamming: int = 2
    face_enabled: bool = True
    face_confidence: float = 0.50
    face_scale: float = 0.50
    face_interval: int = 2
    face_only_with_markers: bool = True


@dataclass(slots=True)
class GateConfig:
    """Timing gate trigger, debouncing, and lap behavior settings."""

    armed: bool = False
    visible: bool = True
    orientation: str = "horizontal"  # "horizontal" | "vertical"
    position_ratio: float = 0.75
    trigger_anchor: str = "bottom"  # "bottom" | "center" | "top"
    direction: str = "any"  # "any" | "forward" | "reverse"
    confirm_frames: int = 2
    multi_lap: bool = False
    cooldown_sec: float = 15.0


@dataclass(slots=True)
class OverlayConfig:
    """Viewport display mode, AR overlay layers, HUD styling, and ROI settings."""

    view_mode: str = "ar"  # "ar" | "raw" | "adaptive" | "otsu" | "quads" | "split"
    show_gate: bool = True
    show_marker_poly: bool = True
    show_ar_card: bool = True
    show_connector: bool = True
    show_face_box: bool = False
    show_hud_telemetry: bool = True
    smoothing_alpha: float = 0.20
    hud_opacity: float = 0.65
    hud_scale: float = 1.0
    avoid_overlap: bool = True
    roi_enabled: bool = False
    roi_rect: tuple[float, float, float, float] = (0.05, 0.05, 0.95, 0.95)


@dataclass(slots=True)
class CaptureConfig:
    """Snapshot and video recording preferences."""

    auto_capture_on_cross: bool = True
    save_raw_and_ar: bool = True
    jpeg_quality: int = 90
    record_with_overlay: bool = True


@dataclass(slots=True)
class AudioConfig:
    """Audio feedback cue configuration."""

    beep_enabled: bool = True
    registered_freq_hz: int = 1000
    unknown_freq_hz: int = 600
    beep_duration_ms: int = 120


@dataclass(slots=True)
class Checkpoint:
    """Race timing checkpoint metadata stored in SQLite checkpoints."""

    id: int | None = None
    name: str = "CP 1 - Main Gate"
    distance_km: float = 0.0
    default_start_time: str = "06:00:00"
    notes: str = ""
    is_active: bool = True
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class RuntimePipelineConfig:
    """Immutable snapshot passed across thread boundaries to PipelineWorker."""

    cv: CVProfile
    gate: GateConfig
    overlay: OverlayConfig
    camera: CameraConfig
    capture: CaptureConfig
    audio: AudioConfig
    checkpoint: Checkpoint


@dataclass(slots=True)
class Runner:
    """Registered participant mapped to a canonical 6x6 marker ID."""

    id: int | None = None
    marker_id: int = 0
    bib: str = ""
    name: str = ""
    nationality: str = "INA"
    gender: str = "-"
    category: str = "-"
    team: str = ""
    start_time: str = "06:00:00"
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class RaceLog:
    """Recorded checkpoint timing crossing stored in SQLite race_logs."""

    id: int | None = None
    checkpoint_id: int = 0
    checkpoint_name: str = ""
    runner_id: int | None = None
    marker_id: int = 0
    bib: str = ""
    runner_name: str = "UNKNOWN RUNNER"
    category: str = "-"
    crossed_at_epoch: float = 0.0
    crossed_at_iso: str = ""
    elapsed_sec: float | None = None
    pace_sec_per_km: float | None = None
    hamming_dist: int = 0
    lap_number: int = 1
    source_type: str = "camera"
    snapshot_path: str = ""
    notes: str = ""


@dataclass(slots=True)
class CaptureRecord:
    """Metadata for saved crossing or manual snapshots."""

    id: int | None = None
    race_log_id: int | None = None
    checkpoint_id: int | None = None
    file_path: str = ""
    raw_file_path: str = ""
    detected_markers_json: str = "[]"
    captured_at: str = ""


@dataclass(slots=True)
class MarkerDetection:
    """Single decoded 6x6 marker detection from one frame."""

    marker_id: int
    rotation: int
    corners: np.ndarray  # shape (4, 2) float32
    code: int
    hamming_dist: int
    border_ratio: float
    source_pass: str  # "adaptive" | "otsu"
    is_nested: bool
    warped: np.ndarray  # shape (160, 160) uint8
    bit_grid: np.ndarray  # shape (6, 6) uint8


@dataclass(slots=True)
class FaceBox:
    """Face bounding box and eye-level anchor detected by MediaPipe."""

    x: float
    y: float
    w: float
    h: float
    cx: float
    cy: float
    eye_y: float
    score: float = 0.0


@dataclass(slots=True)
class TrackedMarker:
    """Temporally smoothed and debounced marker track."""

    detection: MarkerDetection
    smoothed_cx: float
    smoothed_cy: float
    confirm_count: int
    prev_anchor_pos: float | None
    curr_anchor_pos: float
    crossed_direction: str | None = None  # "forward" | "reverse" | None
    smoothed_box_x: float | None = None
    smoothed_box_y: float | None = None
    smoothed_side: str = "left"


@dataclass(slots=True)
class DebugArtifacts:
    """Intermediate vision frames and quad candidates for debug overlays."""

    adaptive_bin: np.ndarray | None = None
    otsu_bin: np.ndarray | None = None
    nested_quads: list[np.ndarray] = field(default_factory=list)
    standalone_quads: list[np.ndarray] = field(default_factory=list)
    rejected_quads: list[np.ndarray] = field(default_factory=list)


@dataclass(slots=True)
class FrameTelemetry:
    """Per-frame timing and detection statistics."""

    grab_ms: float = 0.0
    marker_ms: float = 0.0
    face_ms: float = 0.0
    render_ms: float = 0.0
    total_ms: float = 0.0
    fps: float = 0.0
    marker_count: int = 0
    face_count: int = 0
    frame_width: int = 0
    frame_height: int = 0
    source_label: str = ""


@dataclass(slots=True)
class PhotoTaggingConfig:
    """Performance and thumbnail cache preferences for Photo Tagging."""

    max_workers: int = 0  # 0 = auto (min(cpu-1, 8))
    thumb_size_px: int = 320
    thumb_quality: int = 78


@dataclass(slots=True)
class GDriveConfig:
    """Non-secret Google Drive configuration stored in SQLite app_settings."""

    client_secret_path: str = ""
    default_parent_folder_id: str = ""
    default_parent_folder_name: str = ""
    account_email: str = ""
    max_concurrent_uploads: int = 3
    chunk_size_mb: int = 8


@dataclass(slots=True)
class PhotoSession:
    """Logical album/folder session managed by Photo Tagging Studio."""

    id: int | None = None
    name: str = ""
    source_dir: str = ""
    include_subfolders: bool = True
    checkpoint_id: int | None = None
    cv_profile_id: int | None = None
    scan_max_edge: int = 2048
    deep_fallback: bool = True
    camera_clock_offset_sec: float = 0.0
    notes: str = ""
    last_export_dir: str = ""
    created_at: str = ""
    updated_at: str = ""
    last_scanned_at: str = ""


@dataclass(slots=True)
class PhotoSessionStats:
    """Aggregate counts for a photo session or across all sessions."""

    total_photos: int = 0
    scanned_photos: int = 0
    pending_photos: int = 0
    error_photos: int = 0
    missing_photos: int = 0
    tagged_photos: int = 0
    unknown_marker_photos: int = 0
    untagged_photos: int = 0
    multi_runner_photos: int = 0
    verified_photos: int = 0
    flagged_photos: int = 0
    rejected_photos: int = 0
    total_tags: int = 0


@dataclass(slots=True)
class PhotoTag:
    """Single marker/runner tag attached to a photo (auto or manual)."""

    id: int | None = None
    photo_id: int = 0
    runner_id: int | None = None
    marker_id: int | None = None
    bib: str = ""
    runner_name: str = ""
    category: str = "-"
    tag_source: str = "auto"  # "auto" | "manual"
    hamming_dist: int | None = None
    border_ratio: float | None = None
    source_pass: str = ""
    corners_norm: list[list[float]] = field(default_factory=list)
    is_verified: bool = False
    created_at: str = ""


@dataclass(slots=True)
class PhotoRecord:
    """Indexed photo metadata + lightweight tag summaries for gallery & inspector."""

    id: int | None = None
    session_id: int = 0
    file_path: str = ""
    rel_path: str = ""
    file_name: str = ""
    file_size: int = 0
    mtime_ns: int = 0
    width: int = 0
    height: int = 0
    exif_orientation: int = 1
    captured_at_iso: str = ""
    captured_at_epoch: float | None = None
    camera_model: str = ""
    thumb_rel_path: str = ""
    scan_status: str = "pending"  # "pending" | "done" | "error" | "missing"
    scan_scale_px: int = 0
    scan_ms: float = 0.0
    scan_error: str = ""
    review_status: str = "unreviewed"  # "unreviewed" | "verified" | "flagged" | "rejected"
    updated_at: str = ""
    tags: list[PhotoTag] = field(default_factory=list)


@dataclass(slots=True)
class PhotoFilter:
    """Query filter options for Photo Tagging virtual gallery."""

    search: str = ""
    status: str = "all"  # all|tagged|unknown|untagged|multi|verified|flagged|rejected|pending|error|missing
    category: str = ""
    sort_by: str = "captured_asc"  # captured_asc|captured_desc|name_asc|name_desc|tags_desc|hamming_desc


@dataclass(slots=True)
class PhotoExportOptions:
    """Configuration for non-destructive local export of tagged photos."""

    dest_dir: str = ""
    file_mode: str = "hardlink"  # "hardlink" | "copy" | "move"
    folder_layout: str = "by_bib"  # "by_bib" | "by_category_bib" | "flat_prefix"
    image_mode: str = "original"  # "original" | "annotated"
    jpeg_quality: int = 92
    include_untagged: bool = False
    include_unknown: bool = True
    exclude_rejected: bool = True
    export_csv: bool = True
    export_json: bool = True
    export_xmp_sidecar: bool = False
    only_photo_ids: list[int] | None = None


@dataclass(slots=True)
class PhotoExportResult:
    """Summary returned after local Photo Tagging export completes."""

    dest_dir: str = ""
    exported_files: int = 0
    unique_photos: int = 0
    hardlink_count: int = 0
    copy_fallback_count: int = 0
    xmp_count: int = 0
    csv_path: str = ""
    json_path: str = ""
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class GDriveUploadOptions:
    """Configuration for uploading an exported Photo Tagging folder to Google Drive."""

    local_root_dir: str = ""
    session_id: int | None = None
    parent_folder_id: str = ""
    remote_root_name: str = ""
    upload_mode: str = "mirror"  # "mirror" | "shortcut_dedup"
    image_quality_mode: str = "original"  # "original" | "web_2048" | "web_2400"
    web_jpeg_quality: int = 85
    share_mode: str = "private"  # "private" | "root_anyone" | "per_bib_anyone"
    max_concurrent_uploads: int = 3
    chunk_size_mb: int = 8
    export_links_csv: bool = True


@dataclass(slots=True)
class GDriveUploadJob:
    """Persistent Google Drive upload job tracked in SQLite."""

    id: int | None = None
    session_id: int | None = None
    local_root_dir: str = ""
    remote_root_folder_id: str = ""
    remote_root_name: str = ""
    remote_root_url: str = ""
    upload_mode: str = "mirror"
    image_quality_mode: str = "original"
    share_mode: str = "private"
    total_files: int = 0
    total_bytes: int = 0
    uploaded_files: int = 0
    uploaded_bytes: int = 0
    failed_files: int = 0
    status: str = "queued"  # queued|running|paused|done|partial_error|cancelled
    created_at: str = ""
    updated_at: str = ""
    completed_at: str = ""


@dataclass(slots=True)
class GDriveFolderRecord:
    """Cached remote Google Drive folder mapped from a local relative directory."""

    job_id: int = 0
    rel_dir: str = ""
    remote_folder_id: str = ""
    remote_web_link: str = ""
    bib: str = ""
    runner_name: str = ""
    category: str = ""
    photo_count: int = 0
    share_enabled: bool = False


@dataclass(slots=True)
class GDriveUploadItem:
    """Per-file resumable upload state stored in SQLite gdrive_upload_items."""

    id: int | None = None
    job_id: int = 0
    source_photo_id: int | None = None
    content_key: str = ""  # used for multi-runner shortcut deduplication
    local_path: str = ""
    rel_path: str = ""
    rel_dir: str = ""
    file_name: str = ""
    file_size: int = 0
    mtime_ns: int = 0
    remote_folder_id: str = ""
    remote_file_id: str = ""
    remote_web_link: str = ""
    is_shortcut: bool = False
    resumable_uri: str = ""
    bytes_uploaded: int = 0
    status: str = "pending"  # pending|uploading|done|skipped|failed
    retry_count: int = 0
    last_error: str = ""
    updated_at: str = ""
