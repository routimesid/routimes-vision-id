"""Application service layer exports."""

from .audio_service import AudioService
from .capture_service import CaptureService, VideoRecorder
from .gdrive_auth import (
    DRIVE_FILE_SCOPE,
    GDriveAuthError,
    GDriveAuthManager,
    OAuthClientConfig,
    OAuthTokenData,
    default_token_path,
    load_client_secret,
    parse_drive_folder_id,
    protect_token_bytes,
    unprotect_token_bytes,
)
from .gdrive_upload_service import (
    GDriveApiError,
    GDriveRestClient,
    UploadProgressSnapshot,
    execute_upload_job,
    export_gdrive_links_manifest,
    prepare_upload_job,
)
from .photo_export_service import (
    build_xmp_sidecar_xml,
    export_session_photos,
    sanitize_segment,
)
from .photo_io import (
    ExifInfo,
    apply_exif_orientation_bgr,
    clear_thumbnail_cache,
    encode_web_ready_jpeg,
    generate_thumbnail,
    load_image_bgr_safe,
    read_exif_info,
    write_jpeg_safe,
)
from .photo_scan_service import resolve_worker_count, scan_single_photo
from .timing_service import (
    TimingService,
    compute_elapsed_seconds,
    format_elapsed,
    format_pace,
)

__all__ = [
    "AudioService",
    "CaptureService",
    "DRIVE_FILE_SCOPE",
    "ExifInfo",
    "GDriveApiError",
    "GDriveAuthError",
    "GDriveAuthManager",
    "GDriveRestClient",
    "OAuthClientConfig",
    "OAuthTokenData",
    "TimingService",
    "UploadProgressSnapshot",
    "VideoRecorder",
    "apply_exif_orientation_bgr",
    "build_xmp_sidecar_xml",
    "clear_thumbnail_cache",
    "compute_elapsed_seconds",
    "default_token_path",
    "encode_web_ready_jpeg",
    "execute_upload_job",
    "export_gdrive_links_manifest",
    "export_session_photos",
    "format_elapsed",
    "format_pace",
    "generate_thumbnail",
    "load_client_secret",
    "load_image_bgr_safe",
    "parse_drive_folder_id",
    "prepare_upload_job",
    "protect_token_bytes",
    "read_exif_info",
    "resolve_worker_count",
    "sanitize_segment",
    "scan_single_photo",
    "unprotect_token_bytes",
    "write_jpeg_safe",
]
