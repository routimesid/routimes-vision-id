"""Non-destructive export service for tagged photos (Copy/Hardlink/Move, CSV, JSON, XMP)."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Callable, Sequence
from xml.sax.saxutils import escape as xml_escape
import cv2
import numpy as np

from timing_studio.domain.models import (
    PhotoExportOptions,
    PhotoExportResult,
    PhotoRecord,
    PhotoSession,
    PhotoTag,
)
from .photo_io import load_image_bgr_safe, write_jpeg_safe


def sanitize_segment(value: str, fallback: str = "item") -> str:
    """Sanitize a folder/filename segment for cross-platform Windows compatibility."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:80] if cleaned else fallback


def _unique_dest_path(target: Path) -> Path:
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    counter = 2
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def build_xmp_sidecar_xml(photo: PhotoRecord) -> str:
    """Generate Adobe Lightroom / Photo Mechanic compatible XMP sidecar XML with dc:subject."""
    subjects: list[str] = []
    seen: set[str] = set()
    for t in photo.tags:
        candidates = []
        if t.bib:
            candidates.append(f"BIB:{t.bib}")
            candidates.append(t.bib)
        if t.runner_name:
            candidates.append(t.runner_name)
        if t.category and t.category != "-":
            candidates.append(t.category)
        if not t.bib and t.marker_id is not None:
            candidates.append(f"MARKER:{t.marker_id}")
        for kw in candidates:
            key = kw.lower()
            if key not in seen:
                seen.add(key)
                subjects.append(kw)

    li_lines = "\n".join(
        f"          <rdf:li>{xml_escape(kw)}</rdf:li>" for kw in subjects
    )
    bag_block = (
        f"        <rdf:Bag>\n{li_lines}\n        </rdf:Bag>"
        if li_lines
        else "        <rdf:Bag/>"
    )
    desc_title = ", ".join(t.bib for t in photo.tags if t.bib) or photo.file_name
    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '    <rdf:Description rdf:about=""\n'
        '      xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
        '      xmlns:lr="http://ns.adobe.com/lightroom/1.0/">\n'
        "      <dc:title>\n"
        "        <rdf:Alt>\n"
        f'          <rdf:li xml:lang="x-default">{xml_escape(desc_title)}</rdf:li>\n'
        "        </rdf:Alt>\n"
        "      </dc:title>\n"
        "      <dc:subject>\n"
        f"{bag_block}\n"
        "      </dc:subject>\n"
        "    </rdf:Description>\n"
        "  </rdf:RDF>\n"
        "</x:xmpmeta>\n"
        '<?xpacket end="w"?>\n'
    )


def _render_annotated_image(src_path: Path, tags: list[PhotoTag]) -> np.ndarray:
    img, _ = load_image_bgr_safe(src_path, apply_exif=True)
    h, w = img.shape[:2]
    thickness = max(2, int(round(max(h, w) / 550.0)))
    font_scale = max(0.55, max(h, w) / 1800.0)

    for tag in tags:
        label = tag.bib if tag.bib else (f"#{tag.marker_id}" if tag.marker_id is not None else "TAG")
        if tag.runner_name:
            label = f"{label} - {tag.runner_name}"
        color = (34, 197, 94) if tag.bib else (0, 191, 255)  # BGR green / amber-cyan
        if tag.corners_norm and len(tag.corners_norm) == 4:
            pts = np.array(
                [[int(round(x * w)), int(round(y * h))] for x, y in tag.corners_norm],
                dtype=np.int32,
            ).reshape((-1, 1, 2))
            cv2.polylines(img, [pts], True, color, thickness, cv2.LINE_AA)
            tx = int(pts[:, 0, 0].min())
            ty = max(28, int(pts[:, 0, 1].min()) - 10)
            (tw, th), _ = cv2.getTextSize(
                label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness
            )
            cv2.rectangle(
                img,
                (max(0, tx - 4), max(0, ty - th - 6)),
                (min(w - 1, tx + tw + 6), min(h - 1, ty + 4)),
                (18, 22, 30),
                -1,
            )
            cv2.putText(
                img,
                label,
                (max(2, tx), max(th + 2, ty)),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                color,
                max(1, thickness - 1),
                cv2.LINE_AA,
            )

    # Bottom banner for manual tags that lack polygon coordinates
    manual_labels = [
        f"{t.bib} {t.runner_name}".strip()
        for t in tags
        if not t.corners_norm and (t.bib or t.runner_name)
    ]
    if manual_labels:
        banner = "Tags: " + " | ".join(manual_labels)
        (tw, th), _ = cv2.getTextSize(banner, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 2)
        cv2.rectangle(img, (12, h - th - 26), (min(w - 12, 28 + tw), h - 10), (18, 22, 30), -1)
        cv2.putText(
            img,
            banner,
            (20, h - 18),
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            (241, 245, 249),
            max(1, thickness - 1),
            cv2.LINE_AA,
        )
    return img


def _resolve_targets_for_photo(
    photo: PhotoRecord,
    dest_root: Path,
    options: PhotoExportOptions,
) -> list[tuple[Path, dict[str, str]]]:
    """Return list of (target_path, folder_meta) entries for a single photo."""
    registered = [t for t in photo.tags if t.bib.strip()]
    unknown = [t for t in photo.tags if not t.bib.strip() and t.marker_id is not None]
    fname = photo.file_name
    out: list[tuple[Path, dict[str, str]]] = []
    seen_dirs: set[str] = set()

    if options.folder_layout == "flat_prefix":
        if registered:
            prefix = "_".join(sanitize_segment(t.bib, "BIB") for t in registered[:5])
            out.append(
                (
                    dest_root / f"{prefix}_{fname}",
                    {"rel_dir": "", "bib": registered[0].bib, "runner_name": registered[0].runner_name, "category": registered[0].category},
                )
            )
        elif unknown and options.include_unknown:
            prefix = "_".join(f"M{t.marker_id}" for t in unknown[:5])
            out.append(
                (
                    dest_root / "_unknown_marker" / f"{prefix}_{fname}",
                    {"rel_dir": "_unknown_marker", "bib": "", "runner_name": "", "category": ""},
                )
            )
        elif not registered and not unknown and options.include_untagged:
            out.append(
                (
                    dest_root / "_untagged" / fname,
                    {"rel_dir": "_untagged", "bib": "", "runner_name": "", "category": ""},
                )
            )
        return out

    # Folder-per-BIB layouts ("by_bib" or "by_category_bib")
    for tag in registered:
        bib_seg = sanitize_segment(tag.bib, "BIB")
        if tag.runner_name.strip():
            folder_name = f"{bib_seg}_{sanitize_segment(tag.runner_name, '')}".rstrip("_")
        else:
            folder_name = bib_seg
        if options.folder_layout == "by_category_bib":
            cat_seg = sanitize_segment(
                tag.category if tag.category and tag.category != "-" else "Uncategorized",
                "Uncategorized",
            )
            rel_dir = f"{cat_seg}/{folder_name}"
            target_dir = dest_root / cat_seg / folder_name
        else:
            rel_dir = folder_name
            target_dir = dest_root / folder_name

        key = rel_dir.lower()
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        out.append(
            (
                target_dir / fname,
                {
                    "rel_dir": rel_dir,
                    "bib": tag.bib,
                    "runner_name": tag.runner_name,
                    "category": tag.category if tag.category != "-" else "",
                },
            )
        )

    if not registered and unknown and options.include_unknown:
        for tag in unknown:
            rel_dir = f"_unknown_marker/marker_{tag.marker_id}"
            key = rel_dir.lower()
            if key in seen_dirs:
                continue
            seen_dirs.add(key)
            out.append(
                (
                    dest_root / "_unknown_marker" / f"marker_{tag.marker_id}" / fname,
                    {"rel_dir": rel_dir, "bib": "", "runner_name": f"Marker #{tag.marker_id}", "category": ""},
                )
            )
    elif not registered and not unknown and options.include_untagged:
        out.append(
            (
                dest_root / "_untagged" / fname,
                {"rel_dir": "_untagged", "bib": "", "runner_name": "", "category": ""},
            )
        )
    return out


def export_session_photos(
    session: PhotoSession,
    photos: Sequence[PhotoRecord],
    options: PhotoExportOptions,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> PhotoExportResult:
    """Export tagged photos non-destructively into folders with optional CSV/JSON/XMP."""
    dest_root = Path(options.dest_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    result = PhotoExportResult(dest_dir=str(dest_root))

    csv_rows: list[list[object]] = []
    json_photos: list[dict[str, object]] = []
    folder_index: dict[str, dict[str, object]] = {}

    total = len(photos)
    for idx, photo in enumerate(photos, start=1):
        if cancel_event is not None and cancel_event.is_set():
            break
        if options.exclude_rejected and photo.review_status == "rejected":
            continue
        src = Path(photo.file_path)
        if not src.is_file():
            result.errors.append(f"Missing file: {photo.file_name}")
            continue

        targets = _resolve_targets_for_photo(photo, dest_root, options)
        if not targets:
            if progress_cb:
                progress_cb(idx, total, photo.file_name)
            continue

        result.unique_photos += 1
        annotated_img: np.ndarray | None = None
        if options.image_mode == "annotated":
            try:
                annotated_img = _render_annotated_image(src, photo.tags)
            except Exception as exc:
                result.errors.append(f"Annotate failed ({photo.file_name}): {exc}")
                continue

        exported_rel_paths: list[str] = []
        xmp_xml = build_xmp_sidecar_xml(photo) if options.export_xmp_sidecar else ""

        for t_idx, (raw_target, fmeta) in enumerate(targets):
            is_last = t_idx == len(targets) - 1
            raw_target.parent.mkdir(parents=True, exist_ok=True)
            target = (
                raw_target.with_suffix(".jpg")
                if options.image_mode == "annotated"
                else raw_target
            )
            target = _unique_dest_path(target)
            try:
                if annotated_img is not None:
                    write_jpeg_safe(target, annotated_img, quality=options.jpeg_quality)
                elif options.file_mode == "move":
                    if is_last:
                        shutil.move(str(src), str(target))
                    else:
                        shutil.copy2(str(src), str(target))
                elif options.file_mode == "hardlink":
                    try:
                        os.link(str(src), str(target))
                        result.hardlink_count += 1
                    except OSError:
                        shutil.copy2(str(src), str(target))
                        result.copy_fallback_count += 1
                else:
                    shutil.copy2(str(src), str(target))

                result.exported_files += 1
                rel_out = str(target.relative_to(dest_root)).replace("\\", "/")
                exported_rel_paths.append(rel_out)

                rdir = fmeta.get("rel_dir", "")
                if rdir:
                    entry = folder_index.setdefault(
                        rdir,
                        {
                            "rel_dir": rdir,
                            "bib": fmeta.get("bib", ""),
                            "runner_name": fmeta.get("runner_name", ""),
                            "category": fmeta.get("category", ""),
                            "photo_count": 0,
                        },
                    )
                    entry["photo_count"] = int(entry["photo_count"]) + 1

                if options.export_xmp_sidecar:
                    xmp_path = target.with_suffix(".xmp")
                    xmp_path.write_text(xmp_xml, encoding="utf-8")
                    result.xmp_count += 1
            except Exception as exc:
                result.errors.append(f"Export failed ({photo.file_name} -> {target}): {exc}")

        del annotated_img

        json_photos.append(
            {
                "photo_id": photo.id,
                "file_name": photo.file_name,
                "source_path": photo.file_path,
                "captured_at": photo.captured_at_iso,
                "width": photo.width,
                "height": photo.height,
                "review_status": photo.review_status,
                "exported_paths": exported_rel_paths,
                "tags": [
                    {
                        "marker_id": t.marker_id,
                        "bib": t.bib,
                        "runner_name": t.runner_name,
                        "category": t.category,
                        "tag_source": t.tag_source,
                        "hamming_dist": t.hamming_dist,
                        "border_ratio": t.border_ratio,
                        "is_verified": t.is_verified,
                        "corners_norm": t.corners_norm,
                    }
                    for t in photo.tags
                ],
            }
        )

        if photo.tags:
            for t in photo.tags:
                csv_rows.append(
                    [
                        photo.file_name,
                        photo.file_path,
                        photo.captured_at_iso,
                        t.marker_id if t.marker_id is not None else "",
                        t.bib,
                        t.runner_name,
                        t.category,
                        t.tag_source,
                        t.hamming_dist if t.hamming_dist is not None else "",
                        f"{t.border_ratio:.3f}" if t.border_ratio is not None else "",
                        "1" if t.is_verified else "0",
                        photo.review_status,
                        ";".join(exported_rel_paths),
                    ]
                )
        else:
            csv_rows.append(
                [
                    photo.file_name,
                    photo.file_path,
                    photo.captured_at_iso,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "0",
                    photo.review_status,
                    ";".join(exported_rel_paths),
                ]
            )

        if progress_cb:
            progress_cb(idx, total, photo.file_name)

    if options.export_csv:
        csv_path = dest_root / "photo_tags.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "filename",
                    "source_path",
                    "captured_at",
                    "marker_id",
                    "bib",
                    "runner_name",
                    "category",
                    "tag_source",
                    "hamming_dist",
                    "border_ratio",
                    "is_verified",
                    "review_status",
                    "exported_paths",
                ]
            )
            writer.writerows(csv_rows)
        result.csv_path = str(csv_path)

    if options.export_json:
        json_path = dest_root / "photo_tags.json"
        payload = {
            "session": {
                "id": session.id,
                "name": session.name,
                "source_dir": session.source_dir,
            },
            "export_options": {
                "file_mode": options.file_mode,
                "folder_layout": options.folder_layout,
                "image_mode": options.image_mode,
            },
            "summary": {
                "unique_photos": result.unique_photos,
                "exported_files": result.exported_files,
                "hardlink_count": result.hardlink_count,
                "copy_fallback_count": result.copy_fallback_count,
                "xmp_count": result.xmp_count,
            },
            "folders": sorted(folder_index.values(), key=lambda x: str(x["rel_dir"]).lower()),
            "photos": json_photos,
        }
        json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        result.json_path = str(json_path)

    return result
