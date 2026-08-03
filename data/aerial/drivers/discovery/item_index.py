"""A product's item index, fetched once and then read from disk (Task 16).

WHY
---
`smoke_build.driver_tile_resolver` turns drawn ground into fetchable assets by
asking each product's catalogue one question per 20 km bucket. Task 11 made
that count scale with GROUND rather than with cells, which is what made
national resolution possible at all - but the constant is a network round trip,
measured 2026-08-02 at **~1.1 s per query** through this site's proxy, and
NAIP's national footprint is ~20,000 buckets over four draw rounds. That is
hours, and it is why no `--limit 50000` run has ever finished.

This is the third time this project has met the same disease and it gets the
same cure:

  * GHSL - two rasters downloaded once, read locally. Stratification became an
    array lookup (`scripts/fetch_strata_layers.py`).
  * WorldCover - 175 tiles mirrored once, 11.6 GB in 511 s. Refinement went
    from a wedging per-cell network read to 1.8 ms
    (`scripts/fetch_worldcover_tiles.py`).
  * LINZ - one 247 KB `catalog.json` GET replaced a 2,105-item walk, because
    the structure was already in the identifiers
    (`drivers/discovery/stac_static.py`).

Here: page the product's catalogue to exhaustion ONCE, keep the mapped
`SourceTile`s on disk, and answer every bucket from memory.

WHAT IS STORED, AND WHY IT IS THE MAPPED TILE
---------------------------------------------
The cache holds `SourceTile`s produced by the product's OWN discovery driver,
through the SAME mapping its live `search` uses - `stac_item_to_tile` and its
gsd/epsg promotions. Storing raw item documents would mean a second mapping
path, and two paths that could disagree would ship a corpus that depends on
which one drew it. `test_a_harvested_tile_is_the_same_object_the_live_search_
returns` is the guard.

Two bboxes are kept per item, not one:

  * `SourceTile.bbox`, in the item's own `tile_crs`, which is what
    `discover_pool.match_cells_to_tiles` does its coverage arithmetic in;
  * `bbox4326`, the item's spec-mandated WGS84 bbox, which is what a STAC
    service intersects a bbox query against.

Answering in WGS84 is what makes a cached answer the same answer: reprojecting
the query into ten UTM zones instead would return the envelope of each, i.e.
slightly MORE tiles than the service would, and would turn a `no_covering_item`
into a `tile_crs_mismatch` on every zone boundary.

STALENESS IS A DECISION
-----------------------
A cached index is a snapshot of a LIVE catalogue. Surveys are republished,
hrefs are withdrawn, new flights land. So the snapshot records how long it may
be trusted (`max_age_days`, in the LOCK rather than in this code, so retuning
the default cannot silently revalidate an old snapshot) and, past that, it
REFUSES TO OPEN.

The refusal is deliberate and it fails closed in both directions:

  * it does not answer from the old snapshot, which would resolve cells to
    assets that may already 404;
  * it does not quietly fall back to querying live, which is correct and takes
    hours - the exact run this exists to make finish.

The cells are dropped under `index_stale`, counted and named in the report,
with the refresh command in the note. `--allow-stale-index` is the explicit
way to say "use it anyway", and the report says so when it is used.

Absence and staleness are deliberately NOT the same: a product with no cached
index queries live, exactly as before this module existed, so a fresh checkout
still works. A product whose cache has EXPIRED is a different statement - a
thing that was set up and has rotted - and it is loud.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Sequence

import numpy as np

from data.aerial.types import SourceTile

#: Where the fetcher writes and the resolver reads. Gitignored like the strata
#: rasters and the WorldCover mirror; the lockfile beside it is what git holds.
ITEM_INDEX_DIR = Path("data/aerial/corpus/item_index")
LOCKFILE_NAME = "SOURCES.lock.json"

#: How long a snapshot of a live catalogue may be trusted, unless the fetcher
#: was told otherwise. Thirty days is a judgement, not a measurement: NAIP
#: publishes a state's flight in a batch months after it is flown, and
#: Niedersachsen's DOP20 lands continuously. It is recorded in the LOCK, so
#: this constant only ever decides the default for a NEW fetch.
DEFAULT_MAX_AGE_DAYS = 30

#: Index bin, in whole degrees of WGS84. A 20 km bucket touches one or two
#: bins; a bin over dense ground holds a few hundred items, which is a cheap
#: linear scan. Whole degrees so a bin key is exact integer arithmetic.
BIN_DEG = 1.0


class ItemIndexError(RuntimeError):
    """Base for every refusal to answer from a cached index."""


class ItemIndexMissing(ItemIndexError):
    """No index has been fetched for this product."""


class ItemIndexStale(ItemIndexError):
    """The snapshot is older than the lock says it may be trusted for."""


class ItemIndexCorrupt(ItemIndexError):
    """The file on disk does not match the lock that describes it."""


class ItemIndexVintageMismatch(ItemIndexError):
    """A question wider than the snapshot was built to answer."""


class ItemIndexHarvestOverrun(ItemIndexError):
    """A catalogue's paging did not terminate inside its page budget."""


@dataclass(frozen=True)
class IndexedItem:
    """One catalogue item: the mapped tile, plus the bbox a query is asked in.

    `bbox4326` is the item's own top-level STAC bbox, which the spec mandates
    is WGS84. It is kept verbatim rather than derived from `tile.bbox`, because
    a reprojected box is an envelope of the true one and a query answered
    against an envelope is not the query the service answered.
    """

    tile: SourceTile
    bbox4326: tuple[float, float, float, float]


def index_filename(product_key: str) -> str:
    """One file per product. `source/product` has a slash in it, and a name
    that kept it would write into a directory the lock does not describe."""
    return product_key.replace("/", "__") + ".jsonl.gz"


# --- the record --------------------------------------------------------------
def _iso(d: date | None) -> str | None:
    return None if d is None else d.isoformat()


def _date(s: str | None) -> date | None:
    return None if s is None else date.fromisoformat(s)


def item_to_record(item: IndexedItem) -> dict:
    """One JSON object per item, complete in itself.

    Short keys: at 340,000 items for NAIP alone, field names are a material
    fraction of the file. `src`/`prd` repeat on every line even though they are
    constant for a product's index - a self-describing record cannot be
    misread, and gzip charges almost nothing for a string it has already seen.
    """
    t = item.tile
    return {"src": t.source_id, "prd": t.product_id,
            "i": t.tile_id, "b": list(t.bbox), "c": t.tile_crs,
            "w": list(item.bbox4326), "g": t.native_gsd_m,
            "s": _iso(t.acquired_start), "e": _iso(t.acquired_end),
            "p": t.acquired_precision, "h": t.href}


def record_to_item(record: dict) -> IndexedItem:
    return IndexedItem(
        tile=SourceTile(
            source_id=record["src"], product_id=record["prd"],
            tile_id=record["i"], bbox=tuple(float(v) for v in record["b"]),
            tile_crs=record["c"], native_gsd_m=float(record["g"]),
            acquired_start=_date(record["s"]), acquired_end=_date(record["e"]),
            acquired_precision=record["p"], href=record["h"]),
        bbox4326=tuple(float(v) for v in record["w"]))


@dataclass(frozen=True)
class WrittenIndex:
    """What `write_index` observed while writing, so the lock need not re-read
    the file to describe it."""

    items: int
    bytes: int
    bbox: tuple[float, float, float, float] | None
    tile_crs: dict[str, int]
    source_id: str
    product_id: str


def write_index(path: Path, items: Iterable[IndexedItem], *,
                allow_empty: bool = False) -> WrittenIndex:
    """Write `items` as gzipped JSONL, through a `.part` and a rename.

    An interrupted write must not leave a file that LOOKS complete beside a
    lock describing the whole thing - the same reason the WorldCover fetcher
    downloads to a `.part`.

    AN EMPTY HARVEST NEVER REPLACES ANYTHING. A harvest that yields nothing is
    a broken fetch, not a discovery that a country has no imagery, and if it
    were promoted it would first DESTROY the working index it was refreshing
    and then answer every bucket `no_covering_item`. The `.part` is dropped and
    whatever was on disk is left exactly as it was; the caller reports the
    zero. `allow_empty` exists only for a caller that genuinely wants an empty
    file and has to ask for it.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    n = 0
    bounds: list[float] | None = None
    crs_counts: dict[str, int] = {}
    source_id = product_id = ""
    try:
        with gzip.open(part, "wt", encoding="utf-8", compresslevel=6) as out:
            for item in items:
                if n == 0:
                    source_id = item.tile.source_id
                    product_id = item.tile.product_id
                out.write(json.dumps(item_to_record(item),
                                     separators=(",", ":")) + "\n")
                w = item.bbox4326
                if bounds is None:
                    bounds = [w[0], w[1], w[2], w[3]]
                else:
                    bounds = [min(bounds[0], w[0]), min(bounds[1], w[1]),
                              max(bounds[2], w[2]), max(bounds[3], w[3])]
                crs_counts[item.tile.tile_crs] = \
                    crs_counts.get(item.tile.tile_crs, 0) + 1
                n += 1
        if n or allow_empty:
            part.replace(path)
    finally:
        part.unlink(missing_ok=True)
    return WrittenIndex(items=n,
                        bytes=path.stat().st_size if path.exists() else 0,
                        bbox=None if bounds is None else tuple(bounds),
                        tile_crs=crs_counts, source_id=source_id,
                        product_id=product_id)


def read_index(path: Path) -> Iterator[IndexedItem]:
    """Every item in a written index, in the order it was written."""
    with gzip.open(Path(path), "rt", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            yield record_to_item(json.loads(line))


# --- the lock ----------------------------------------------------------------
def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_iso(when: datetime) -> str:
    """`2026-08-03T12:00:00Z`. Second precision, always UTC, always Z - a
    lock read on another host must not depend on that host's timezone."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class IndexLock:
    """The identity of one product's index: its bytes, its extent, its age.

    The same shape `fetch_strata_layers.RasterLock` and
    `fetch_worldcover_tiles.TileLock` already have, with the two fields this
    cache needs and a raster does not: `fetched_at`, because a snapshot of a
    live catalogue expires, and `vintage`, because an index built for one date
    range cannot answer a wider question.
    """

    product_key: str
    endpoint: str
    collection: str
    vintage: tuple[int, int] | None
    items: int
    bytes: int
    sha256: str
    fetched_at: str
    max_age_days: int
    http_requests: int
    seconds: float
    bbox: tuple[float, float, float, float] | None
    tile_crs: dict[str, int]

    @classmethod
    def of(cls, path: Path, *, product_key: str, endpoint: str, collection: str,
           vintage, items: int, fetched_at: datetime, max_age_days: int,
           http_requests: int, seconds: float, bbox, tile_crs) -> "IndexLock":
        path = Path(path)
        return cls(product_key=product_key, endpoint=endpoint,
                   collection=collection,
                   vintage=None if vintage is None else tuple(int(v) for v in vintage),
                   items=int(items), bytes=path.stat().st_size,
                   sha256=_sha256(path), fetched_at=utc_iso(fetched_at),
                   max_age_days=int(max_age_days),
                   http_requests=int(http_requests), seconds=float(seconds),
                   bbox=None if bbox is None else tuple(float(v) for v in bbox),
                   tile_crs=dict(tile_crs))

    def to_json(self) -> dict:
        return {"product_key": self.product_key, "endpoint": self.endpoint,
                "collection": self.collection,
                "vintage": None if self.vintage is None else list(self.vintage),
                "items": self.items, "bytes": self.bytes, "sha256": self.sha256,
                "fetched_at": self.fetched_at, "max_age_days": self.max_age_days,
                "http_requests": self.http_requests, "seconds": self.seconds,
                "bbox": None if self.bbox is None else list(self.bbox),
                "tile_crs": dict(self.tile_crs)}

    @classmethod
    def from_json(cls, payload: dict) -> "IndexLock":
        vintage = payload.get("vintage")
        bbox = payload.get("bbox")
        return cls(product_key=payload["product_key"],
                   endpoint=payload["endpoint"], collection=payload["collection"],
                   vintage=None if vintage is None else tuple(int(v) for v in vintage),
                   items=int(payload["items"]), bytes=int(payload["bytes"]),
                   sha256=payload["sha256"], fetched_at=payload["fetched_at"],
                   max_age_days=int(payload["max_age_days"]),
                   http_requests=int(payload["http_requests"]),
                   seconds=float(payload["seconds"]),
                   bbox=None if bbox is None else tuple(float(v) for v in bbox),
                   tile_crs=dict(payload.get("tile_crs") or {}))

    def fetched_datetime(self) -> datetime:
        return datetime.strptime(self.fetched_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)

    def age_days(self, now: datetime) -> float:
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return (now - self.fetched_datetime()).total_seconds() / 86400.0

    def is_stale(self, now: datetime) -> bool:
        return self.age_days(now) > self.max_age_days

    def covers_vintage(self, vintage) -> bool:
        """True when a question about `vintage` can be answered from here.

        An index built with no vintage holds the whole collection and answers
        anything. One built for 2021-2024 cannot answer 2015-2024: the years it
        never fetched would come back as ground nobody flew.
        """
        if self.vintage is None or vintage is None:
            return self.vintage is None
        return (int(vintage[0]) >= self.vintage[0]
                and int(vintage[1]) <= self.vintage[1])


def lock_path(root: Path) -> Path:
    return Path(root) / LOCKFILE_NAME


def load_locks(root: Path) -> dict[str, IndexLock]:
    path = lock_path(root)
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {key: IndexLock.from_json(entry)
            for key, entry in (payload.get("indexes") or {}).items()}


def write_locks(root: Path, locks: dict[str, IndexLock]) -> None:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    lock_path(root).write_text(json.dumps(
        {"indexes": {key: lock.to_json() for key, lock in sorted(locks.items())}},
        indent=2, sort_keys=True) + "\n", encoding="utf-8")


def verify_lock(lock: IndexLock, path: Path) -> list[str]:
    """Human-readable problems with `path` against `lock`; empty when clean.

    Size before checksum, so an interrupted transfer - the normal way an index
    of 340,000 items fails - reads as a truncation rather than as a republished
    catalogue.
    """
    path = Path(path)
    if not path.exists():
        return [f"{path} is missing; run scripts/fetch_item_indexes.py to build it"]
    problems = []
    size = path.stat().st_size
    if size != lock.bytes:
        problems.append(f"{path.name} bytes changed: {size} != {lock.bytes}")
    digest = _sha256(path)
    if digest != lock.sha256:
        problems.append(f"{path.name} sha256 changed: {digest} != {lock.sha256}")
    return problems


# --- reading it --------------------------------------------------------------
def _overlaps(a, b) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


class LocalItemIndex:
    """A discovery driver's `search`, answered from a cached index.

    Deliberately the same call signature as `StacDiscovery.search` and
    `StacItemsDiscovery.search`, because `driver_tile_resolver` must not know
    which one it is holding.

    The tiles are kept as parallel arrays and a `SourceTile` is rebuilt only
    for the handful a query returns. At NAIP's 340,000 items the difference
    between that and 340,000 live dataclasses is a few hundred megabytes on a
    process that also holds the strata rasters.
    """

    name = "item_index"
    #: Always zero, and asserted. This is the number the task is about.
    http_requests = 0

    def __init__(self, items: Sequence[IndexedItem] | None = None, *,
                 lock: IndexLock, path: Path | None = None,
                 bin_deg: float = BIN_DEG) -> None:
        if items is None and path is None:
            raise ValueError("LocalItemIndex needs items or a path to read")
        self.lock = lock
        self.path = None if path is None else Path(path)
        self.bin_deg = float(bin_deg)
        self.queries = 0
        self._loaded = False
        self._n = 0
        self._tiles: list[SourceTile] = []
        self._w = np.zeros((0, 4), dtype=np.float64)
        self._bins: dict[tuple[int, int], list[int]] = {}
        if items is not None:
            self._build(items)

    @classmethod
    def load(cls, path: Path, lock: IndexLock, **kw) -> "LocalItemIndex":
        """Open WITHOUT parsing. NAIP's index is 340,000 items and a run that
        never draws a US cell should pay nothing for it - the same lazy rule
        Task 15 gave LINZ's catalogue."""
        return cls(lock=lock, path=path, **kw)

    @property
    def items(self) -> int:
        """How many items this index holds. From the lock until it is read, so
        the count is available without parsing the file."""
        return self._n if self._loaded else self.lock.items

    def _build(self, items: Iterable[IndexedItem]) -> None:
        tiles: list[SourceTile] = []
        boxes: list[tuple[float, float, float, float]] = []
        bins: dict[tuple[int, int], list[int]] = {}
        for idx, item in enumerate(items):
            tiles.append(item.tile)
            boxes.append(item.bbox4326)
            w, s, e, n = item.bbox4326
            for bx in range(int(np.floor(w / self.bin_deg)),
                            int(np.floor(e / self.bin_deg)) + 1):
                for by in range(int(np.floor(s / self.bin_deg)),
                                int(np.floor(n / self.bin_deg)) + 1):
                    bins.setdefault((bx, by), []).append(idx)
        self._tiles = tiles
        self._w = np.asarray(boxes, dtype=np.float64).reshape(len(boxes), 4)
        self._bins = bins
        self._n = len(tiles)
        self._loaded = True

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self._build(read_index(self.path))

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50
               ) -> list[SourceTile]:
        """Every indexed tile whose own WGS84 bbox intersects `aoi_wgs84`.

        Capped at `limit`, because `driver_tile_resolver` reads an answer of
        exactly `limit` items as truncated and drops those cells
        `index_truncated` rather than reporting a survey gap. Ignoring the cap
        would silently change that judgement for every dense bucket.
        """
        if not self.lock.covers_vintage(vintage):
            raise ItemIndexVintageMismatch(
                f"{self.lock.product_key} index was fetched for vintage "
                f"{self.lock.vintage} and was asked for "
                f"{'every year' if vintage is None else tuple(vintage)}; "
                f"answering would report the years it never fetched as ground "
                f"nobody flew. Re-run scripts/fetch_item_indexes.py.")
        self._ensure_loaded()
        self.queries += 1
        aoi = tuple(float(v) for v in aoi_wgs84)
        candidates: set[int] = set()
        for bx in range(int(np.floor(aoi[0] / self.bin_deg)),
                        int(np.floor(aoi[2] / self.bin_deg)) + 1):
            for by in range(int(np.floor(aoi[1] / self.bin_deg)),
                            int(np.floor(aoi[3] / self.bin_deg)) + 1):
                candidates.update(self._bins.get((bx, by), ()))
        out: list[SourceTile] = []
        for idx in sorted(candidates):
            if len(out) >= limit:
                break
            if not _overlaps(self._w[idx], aoi):
                continue
            tile = self._tiles[idx]
            if vintage is not None and not _in_vintage(tile, vintage):
                continue
            out.append(tile)
        return out


def _in_vintage(tile: SourceTile, vintage) -> bool:
    """The same window `StacDiscovery.search` asks a service for: any overlap
    between the item's dates and the requested years. An item with no dates is
    kept, because a service filtering on `datetime` never saw one."""
    lo, hi = int(vintage[0]), int(vintage[1])
    start, end = tile.acquired_start, tile.acquired_end
    if start is None and end is None:
        return True
    first = (start or end).year
    last = (end or start).year
    return not (last < lo or first > hi)


def open_index(product_key: str, *, root: Path = ITEM_INDEX_DIR,
               now: datetime | None = None, allow_stale: bool = False,
               locks: dict[str, IndexLock] | None = None) -> LocalItemIndex:
    """The cached index for `product_key`, or a named refusal.

    Every refusal is its own exception type, because the caller turns each one
    into a different counted drop reason and collapsing them would report a
    rotted cache as a survey gap.
    """
    root = Path(root)
    now = datetime.now(timezone.utc) if now is None else now
    locks = load_locks(root) if locks is None else locks
    lock = locks.get(product_key)
    if lock is None:
        raise ItemIndexMissing(
            f"no cached item index for {product_key!r} under {root}; run "
            f"scripts/fetch_item_indexes.py to build one")
    if lock.is_stale(now) and not allow_stale:
        raise ItemIndexStale(
            f"{product_key} item index is {lock.age_days(now):.0f} days old "
            f"and the lock trusts it for {lock.max_age_days}; a catalogue "
            f"republishes, so its hrefs may already be withdrawn. Re-run "
            f"scripts/fetch_item_indexes.py, or pass --allow-stale-index to "
            f"use it anyway.")
    path = root / index_filename(product_key)
    problems = verify_lock(lock, path)
    if problems:
        raise ItemIndexCorrupt(
            f"{product_key} item index does not match its lock: "
            f"{'; '.join(problems)}. Re-run scripts/fetch_item_indexes.py.")
    return LocalItemIndex.load(path, lock)


def open_indexes(*, root: Path = ITEM_INDEX_DIR, now: datetime | None = None,
                 allow_stale: bool = False, keys: Sequence[str] | None = None,
                 ) -> tuple[dict[str, LocalItemIndex], dict[str, tuple[str, str]]]:
    """`({key: index}, {key: (drop_reason, note)})` for every locked product.

    The second half is requirement 5 one level up: an index that exists and
    cannot be trusted is NOT quietly dropped from the mapping - it is returned
    with the reason its cells will be dropped under and the note that goes in
    the report. A key nobody fetched appears in neither, and that product
    queries live exactly as it did before this module existed.
    """
    root = Path(root)
    now = datetime.now(timezone.utc) if now is None else now
    locks = load_locks(root)
    opened: dict[str, LocalItemIndex] = {}
    refused: dict[str, tuple[str, str]] = {}
    for key in sorted(locks):
        if keys is not None and key not in keys:
            continue
        try:
            opened[key] = open_index(key, root=root, now=now,
                                     allow_stale=allow_stale, locks=locks)
        except ItemIndexStale as exc:
            refused[key] = ("index_stale", str(exc))
        except ItemIndexCorrupt as exc:
            refused[key] = ("index_corrupt", str(exc))
    return opened, refused
