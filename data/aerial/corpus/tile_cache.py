"""Whole-file source-tile reuse (Wave A driver `GeoTiffFileRaster`, concern 3).

`GeoTiffFileRaster` downloads the ENTIRE source sheet on every `read_native`,
whatever window it is asked for. SI DOF sheets are 113 MB and cover 6.75 km2 -
about six 1.024 km crops. Fetching per crop would move ~1 TB to obtain ~19 GB
of real data for the si_neighbours block.

Two mechanisms fix that, and they are deliberately separate:

  * `fetch.fetch_pool` GROUPS work by the crop's whole TILE SET, so one sheet
    is read once and all the crops over that set are cut from that read.
  * `NativeReadCache` covers what grouping cannot: a resumed run, a second
    product or route over the same sheet, and direct `fetch_crop` callers.

Grouping used to be per tile, on the reasoning that `crop_cells_within` only
emits cells fully inside a tile, so a crop belonged to exactly one tile. That
stopped being true when crops began to be assembled from several tiles: one
sheet can now be needed by several groups, and dropping it when the first of
them finished would re-fetch it for the next. `fetch_pool` therefore counts
the groups outstanding for each tile (`entry_tile_keys`) and releases a sheet
only when the last of them is done - the guarantee is preserved by
bookkeeping, not by an assumption about geometry that no longer holds.

The cache is bounded in BYTES, not entries: one decoded DOF sheet is ~108 MB
(27.0 Mpx uint8 RGB + a bool valid mask) while a WMS tile is a few hundred KB,
so an entry count would bound nothing. It measures DECODED bytes, because
decoded arrays are what occupy RAM.

Nothing here is known to any driver. Dispatch is on `raster.name`, which the
`RasterDriver` protocol already requires, so range-read drivers keep fetching
only their window.
"""
from __future__ import annotations

import dataclasses
import threading
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from data.aerial.types import NativeRead

# 2 GiB. One decoded SI DOF sheet is ~108 MB; DEFAULT_WORKERS = 8 means at
# most ~0.85 GiB is being cut from at once, so this leaves room for roughly
# ten further resident sheets without a worker's next tile evicting a sheet
# another worker is still using - and stays well inside an 8 GB node.
DEFAULT_CACHE_BYTES = 2 * 1024 ** 3

# Drivers that download the whole file however small a window is requested.
# The complement (cog, wms_getmap, wmts_tile) issues range or bbox requests
# and must NOT be routed through a whole-sheet read.
WHOLE_FILE_RASTER_DRIVERS = frozenset({"geotiff", "jpeg2000", "ecw", "mrf"})


class TileWindowError(ValueError):
    pass


@dataclass(frozen=True)
class CacheStats:
    hits: int
    misses: int
    evictions: int
    oversized: int
    bytes_held: int


def tile_cache_key_for(entry, tile) -> str:
    """Identity of one source tile as delivered by one route.

    Route id is part of the key because two routes can serve the same tile at
    different resolutions or with different rendering; source and product ids
    are included because tile id spaces are only unique within a product.
    """
    return f"{entry.source_id}/{entry.product_id}/{entry.route_id}/{tile.tile_id}"


def tile_cache_key(entry) -> str:
    """The key of the entry's PRIMARY tile."""
    return tile_cache_key_for(entry, entry.tile)


def entry_tile_keys(entry) -> tuple[str, ...]:
    """The cache key of every tile the crop is assembled from, deduplicated
    and ordered so two crops over the same tiles group together."""
    return tuple(sorted({tile_cache_key_for(entry, t) for t in entry.tiles}))


def crop_group_key(entry) -> str:
    """The work-item key a crop belongs to: its whole TILE SET, not one tile.

    A crop cut from one tile keys exactly as it always did. A crop mosaicked
    from four keys on all four, so every crop needing the same set is cut in
    one work item from one set of reads. Tiles shared BETWEEN sets are still
    fetched once - `fetch.fetch_pool` counts how many work items need each
    tile and releases it only when the last of them is done.
    """
    return "|".join(entry_tile_keys(entry))


def bbox_overlap(a: tuple[float, float, float, float],
                 b: tuple[float, float, float, float]):
    """The ground `a` and `b` share, or None if they share none. Touching
    along an edge is None: a zero-width window has no pixels."""
    xmin, ymin = max(a[0], b[0]), max(a[1], b[1])
    xmax, ymax = min(a[2], b[2]), min(a[3], b[3])
    if xmax - xmin <= 0.0 or ymax - ymin <= 0.0:
        return None
    return (xmin, ymin, xmax, ymax)


def _read_nbytes(read: NativeRead) -> int:
    return int(read.pixels.nbytes + read.valid.nbytes)


def window_native_read(read: NativeRead,
                       bbox: tuple[float, float, float, float]) -> NativeRead:
    """Cut the ground covered by `bbox` out of an already-decoded whole-tile
    read, rewriting the transform and the native pixel window so the re-fetch
    record still describes exactly these pixels."""
    a, b, c, d, e, f = read.provenance.transform
    if b != 0.0 or d != 0.0:
        raise TileWindowError(
            f"transform {read.provenance.transform} is rotated or sheared; "
            f"windowing a rotated read would silently mis-place the crop")
    if a <= 0.0 or e >= 0.0:
        raise TileWindowError(
            f"transform {read.provenance.transform} is not north-up east-right")

    xmin, ymin, xmax, ymax = bbox
    col0 = int(round((xmin - c) / a))
    col1 = int(round((xmax - c) / a))
    row0 = int(round((ymax - f) / e))
    row1 = int(round((ymin - f) / e))

    h, w = read.pixels.shape[:2]
    if col0 < 0 or row0 < 0 or col1 > w or row1 > h or col1 <= col0 or row1 <= row0:
        raise TileWindowError(
            f"bbox {bbox} maps to pixel window ({col0}, {row0}, {col1}, {row1}) "
            f"which is empty or outside the {w}x{h} read")

    prov = dataclasses.replace(
        read.provenance,
        native_window=(col0, row0, col1 - col0, row1 - row0),
        transform=(a, b, c + a * col0, d, e, f + e * row0))
    return NativeRead(
        pixels=np.ascontiguousarray(read.pixels[row0:row1, col0:col1, :]),
        valid=np.ascontiguousarray(read.valid[row0:row1, col0:col1]),
        radiometry=read.radiometry, provenance=prov)


class NativeReadCache:
    """Byte-bounded LRU of whole-tile reads, with single-flight per key.

    Single-flight matters because the objects are 100 MB-scale downloads: two
    workers arriving at one cold key must not both fetch it. The follower
    waits on the leader's event rather than holding the cache lock, so an
    in-flight 113 MB download never blocks hits on other keys.
    """

    def __init__(self, max_bytes: int = DEFAULT_CACHE_BYTES) -> None:
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, NativeRead]" = OrderedDict()
        self._sizes: dict[str, int] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._bytes = 0
        self._hits = self._misses = self._evictions = self._oversized = 0

    @property
    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(hits=self._hits, misses=self._misses,
                              evictions=self._evictions, oversized=self._oversized,
                              bytes_held=self._bytes)

    def discard(self, key: str) -> None:
        with self._lock:
            self._drop(key)

    def _drop(self, key: str) -> None:
        if key in self._entries:
            del self._entries[key]
            self._bytes -= self._sizes.pop(key, 0)

    def _store(self, key: str, value: NativeRead) -> None:
        size = _read_nbytes(value)
        if size > self.max_bytes:
            self._oversized += 1
            return
        self._drop(key)
        while self._bytes + size > self.max_bytes and self._entries:
            oldest, _ = self._entries.popitem(last=False)
            self._bytes -= self._sizes.pop(oldest, 0)
            self._evictions += 1
        self._entries[key] = value
        self._sizes[key] = size
        self._bytes += size

    def get_or_load(self, key: str, loader) -> NativeRead:
        while True:
            with self._lock:
                if key in self._entries:
                    self._entries.move_to_end(key)
                    self._hits += 1
                    return self._entries[key]
                waiter = self._inflight.get(key)
                if waiter is None:
                    event = threading.Event()
                    self._inflight[key] = event
                    break
            # Someone else is already fetching this sheet. Wait outside the
            # lock, then retry: the value may be cached, or the leader may
            # have failed and left the key free for us to take.
            waiter.wait()
            with self._lock:
                if key in self._entries:
                    self._entries.move_to_end(key)
                    self._hits += 1
                    return self._entries[key]
                if key in self._inflight:
                    continue
            # The leader failed; fall through and try to become the leader.

        try:
            value = loader()
        except BaseException:
            with self._lock:
                self._inflight.pop(key, None)
            event.set()
            raise
        with self._lock:
            self._misses += 1
            self._store(key, value)
            self._inflight.pop(key, None)
        event.set()
        return value
