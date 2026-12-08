"""Virtual QAbstractListModel for Photo Tagging with async thumbnail loader and LRU cache."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QImage, QPixmap

from timing_studio.domain.models import PhotoRecord

ROLE_PHOTO = Qt.ItemDataRole.UserRole + 1
ROLE_THUMB = Qt.ItemDataRole.UserRole + 2
ROLE_PHOTO_ID = Qt.ItemDataRole.UserRole + 3


class _ThumbSignals(QObject):
    loaded = Signal(int, int, QImage)  # generation, photo_id, image


class _ThumbLoadTask(QRunnable):
    def __init__(
        self,
        generation: int,
        photo_id: int,
        thumb_path: str,
        fallback_path: str,
        max_edge: int,
        signals: _ThumbSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.generation = generation
        self.photo_id = photo_id
        self.thumb_path = thumb_path
        self.fallback_path = fallback_path
        self.max_edge = max_edge
        self.signals = signals

    def run(self) -> None:
        img = QImage()
        if self.thumb_path and Path(self.thumb_path).is_file():
            img = QImage(self.thumb_path)
        elif self.fallback_path and Path(self.fallback_path).is_file():
            # Lightweight fallback for pending photos before thumbnail cache exists
            loaded = QImage(self.fallback_path)
            if not loaded.isNull():
                img = loaded.scaled(
                    self.max_edge,
                    self.max_edge,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
        if not img.isNull():
            self.signals.loaded.emit(self.generation, self.photo_id, img)


class PhotoGridModel(QAbstractListModel):
    """Lightweight Qt list model supporting 10,000+ photos via virtualized painting & LRU cache."""

    def __init__(
        self,
        cache_dir: str = "",
        max_cached_pixmaps: int = 420,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._cache_dir = Path(cache_dir) if cache_dir else Path()
        self._max_cache = max(64, int(max_cached_pixmaps))
        self._records: list[PhotoRecord] = []
        self._row_by_id: dict[int, int] = {}
        self._pixmap_cache: OrderedDict[int, QPixmap] = OrderedDict()
        self._in_flight: set[int] = set()
        self._generation: int = 1
        self._thumb_edge: int = 260

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._signals = _ThumbSignals(self)
        self._signals.loaded.connect(self._on_thumb_loaded)

    def set_cache_dir(self, cache_dir: str) -> None:
        new_path = Path(cache_dir) if cache_dir else Path()
        if new_path != self._cache_dir:
            self._cache_dir = new_path
            self.clear_pixmap_cache()

    def clear_pixmap_cache(self) -> None:
        self._generation += 1
        self._pixmap_cache.clear()
        self._in_flight.clear()
        if self._records:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._records) - 1, 0),
                [ROLE_THUMB],
            )

    def set_photos(self, records: list[PhotoRecord]) -> None:
        self.beginResetModel()
        self._records = list(records)
        self._row_by_id = {
            r.id: idx for idx, r in enumerate(self._records) if r.id is not None
        }
        self._in_flight.clear()
        # Evict cached thumbnails no longer in current session view if cache is large
        if len(self._pixmap_cache) > self._max_cache:
            self._pixmap_cache.clear()
        self.endResetModel()

    def update_record(self, updated: PhotoRecord, invalidate_thumb: bool = False) -> None:
        if updated.id is None:
            return
        row = self._row_by_id.get(updated.id)
        if row is None:
            return
        self._records[row] = updated
        if invalidate_thumb:
            self._pixmap_cache.pop(updated.id, None)
            self._in_flight.discard(updated.id)
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx, [ROLE_PHOTO, ROLE_THUMB])

    def photo_at(self, row: int) -> PhotoRecord | None:
        if 0 <= row < len(self._records):
            return self._records[row]
        return None

    def row_for_photo_id(self, photo_id: int) -> int:
        return self._row_by_id.get(int(photo_id), -1)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._records)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._records):
            return None
        rec = self._records[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return rec.file_name
        if role == ROLE_PHOTO:
            return rec
        if role == ROLE_PHOTO_ID:
            return rec.id
        if role == ROLE_THUMB:
            return self._get_or_request_pixmap(rec)
        return None

    def _get_or_request_pixmap(self, rec: PhotoRecord) -> QPixmap | None:
        if rec.id is None:
            return None
        pid = rec.id
        cached = self._pixmap_cache.get(pid)
        if cached is not None:
            self._pixmap_cache.move_to_end(pid)
            return cached
        if pid not in self._in_flight and rec.scan_status != "missing":
            thumb_full = (
                str(self._cache_dir / rec.thumb_rel_path)
                if rec.thumb_rel_path and str(self._cache_dir)
                else ""
            )
            self._in_flight.add(pid)
            task = _ThumbLoadTask(
                generation=self._generation,
                photo_id=pid,
                thumb_path=thumb_full,
                fallback_path=rec.file_path,
                max_edge=self._thumb_edge,
                signals=self._signals,
            )
            self._pool.start(task)
        return None

    def _on_thumb_loaded(self, generation: int, photo_id: int, img: QImage) -> None:
        self._in_flight.discard(photo_id)
        if generation != self._generation or img.isNull():
            return
        pm = QPixmap.fromImage(img)
        self._pixmap_cache[photo_id] = pm
        self._pixmap_cache.move_to_end(photo_id)
        while len(self._pixmap_cache) > self._max_cache:
            self._pixmap_cache.popitem(last=False)
        row = self._row_by_id.get(photo_id)
        if row is not None:
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [ROLE_THUMB])

    def shutdown(self) -> None:
        self._generation += 1
        self._pool.clear()
        self._pool.waitForDone(2000)
