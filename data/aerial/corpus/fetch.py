"""Crop ingest: native read -> 1.0 m target grid -> lossless PNG (design D1, D8).

Three rules shape this module.

  * NEVER UPSAMPLE. `to_target_grid` refuses a read coarser than the target,
    and that refusal is recorded as a rejection rather than swallowed.
  * THE VALID MASK TRAVELS WITH THE PIXELS. The footprint band (if any) folds
    into it before resampling, and a crop whose valid fraction falls below
    `MIN_VALID_FRACTION` is REJECTED, never padded.
  * A CROP WITH NO RE-FETCH RECORD IS A BUG. The record is validated before
    anything is written, and a missing field raises rather than degrading the
    crop. A crop assembled from several tiles records EVERY one of them: one
    tile id out of four cannot rebuild it (parent §6).

A crop cell is 1024 m and some products publish smaller tiles (swisstopo: 1 km
items), so a crop may be MOSAICKED from up to `MAX_TILES_PER_CROP` adjacent
tiles of one product, in that product's one native CRS. Each tile is read only
for the ground it owns and the reads are merged by `to_target_grid`; the valid
mask still governs, so a mosaic the tiles do not really cover is rejected and
never padded.

Resumability is per crop and lock-free: each crop writes a `<crop_id>.json`
sidecar beside its PNG on success, or a `<crop_id>.reject.json` on rejection.
Either file's presence means "this crop is done", so a thread pool needs no
shared ledger and an interrupted run resumes exactly where it stopped.
"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image

from data.aerial.corpus.candidate import CropCandidate, _validate_refetch_record
from data.aerial.corpus.lattice import MAX_TILES_PER_CROP
from data.aerial.corpus.plan_pool import PoolEntry
from data.aerial.corpus.tile_cache import (
    DEFAULT_CACHE_BYTES, WHOLE_FILE_RASTER_DRIVERS, CacheStats, NativeReadCache,
    TileWindowError, bbox_overlap, crop_group_key, entry_tile_keys,
    tile_cache_key_for, window_native_read,
)
from data.aerial.drivers.raster.footprint import FootprintBandError, split_footprint
from data.aerial.drivers.transport.resolver import (
    install_bounded_resolver, is_resolve_timeout,
)
from data.aerial.grid.resample import (
    MIN_VALID_FRACTION, ResampleError, grid_for_bbox, to_target_grid,
)
from data.aerial.identity import canonical_crop_hash, geo_identity
from data.aerial.types import NativeRead, NativeRequest, Provenance

TARGET_GSD_M = 1.0
CROP_PX = 1024
SUPPORTED_BIT_DEPTH = 8

FETCH_REJECT_REASONS = (
    "read_failed",                  # the driver raised; the crop is skipped, not lost
    "unsupported_bit_depth",        # rescaling would be §5 harmonisation
    "band_identity_unresolved",     # split_footprint refused to guess
    "coarser_than_target",          # would require upsampling (parent §4)
    "tile_window_error",            # the crop is not inside the tile it was paired with
    "valid_fraction_below_minimum",  # design §5 invariant 3
    "missing_rgb_bands",
    "wrong_crop_size",
    "too_many_source_tiles",        # over MAX_TILES_PER_CROP; never truncated
    # The three below are facts about an ENDPOINT, not about a crop, so unlike
    # every reason above they are NOT persisted as a `.reject.json`: a resumed
    # run must retry them. See `abandoned` inside `fetch_pool`.
    "fetch_timeout",                # the group blew its wall-clock budget
    "host_circuit_open",            # its host had already been taken out
    "resolve_timeout",              # the host's name stopped resolving
)


class MissingRgbBandsError(ValueError):
    pass


def crop_png_path(entry: PoolEntry) -> str:
    """Relative path of the crop's PNG. Sharded by block and 20 km split
    block so no directory holds more than a few thousand files."""
    return f"crops/{entry.block}/{entry.split_block_id}/{entry.crop_id}.png"


def valid_mask_path(record_or_entry) -> str:
    """Relative path of the crop's valid mask, if it has one.

    The mask is written ONLY when the crop is not fully valid, which is the
    minority case - but it must be written, because QC's missing-pixel and
    source-border checks need the mask and an RGB PNG cannot carry it. A
    reader that finds no mask file treats the crop as fully valid, which is
    exactly what its absence means.
    """
    base = (record_or_entry.png_path if hasattr(record_or_entry, "png_path")
            else crop_png_path(record_or_entry))
    return base[:-len(".png")] + ".valid.png"


def rgb_from(pixels: np.ndarray, band_order: Sequence[str]) -> np.ndarray:
    order = tuple(band_order)
    try:
        idx = [order.index(b) for b in ("R", "G", "B")]
    except ValueError as exc:
        raise MissingRgbBandsError(
            f"band order {order} does not contain R, G and B; the corpus ships "
            f"8-bit RGB (design D7)") from exc
    return np.ascontiguousarray(pixels[:, :, idx])


@dataclass(frozen=True)
class IngestRecord:
    """Everything fetch knows. QC and dedup fill the rest."""
    crop_id: str
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    block: str
    provider: str
    survey_id: str
    admin_region: str
    crs: str
    bbox: tuple[float, float, float, float]
    centroid_lonlat: tuple[float, float]
    spatial_cell_id: str
    split_block_id: str
    geo_identity: str
    canonical_crop_hash: str
    native_gsd_m: float
    delivered_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    valid_fraction: float
    png_path: str
    provenance: Provenance
    licence_ref: str
    route_rendered: bool
    geometry: str
    # EVERY contributing tile's record, primary first. `provenance` is the
    # primary one alone because `CropCandidate` and the shipped table carry a
    # single re-fetch record per crop (a frozen contract), but a crop
    # mosaicked from four tiles cannot be rebuilt from one of them, so the
    # full set is written to the crop's own sidecar. Defaulted for records
    # written before crops could span tiles.
    provenances: tuple[Provenance, ...] = ()

    def to_candidate(self, *, qc_status: str, qc_reasons: tuple[str, ...],
                     quality_score: float, dedup_group: str,
                     dedup_survivor: bool) -> CropCandidate:
        return CropCandidate(
            crop_id=self.crop_id, source_id=self.source_id, product_id=self.product_id,
            route_id=self.route_id, tile_id=self.tile_id, block=self.block,
            provider=self.provider, survey_id=self.survey_id,
            admin_region=self.admin_region, crs=self.crs, bbox=self.bbox,
            centroid_lonlat=self.centroid_lonlat,
            spatial_cell_id=self.spatial_cell_id, split_block_id=self.split_block_id,
            geo_identity=self.geo_identity,
            canonical_crop_hash=self.canonical_crop_hash,
            native_gsd_m=self.native_gsd_m, delivered_gsd_m=self.delivered_gsd_m,
            acquired_start=self.acquired_start, acquired_end=self.acquired_end,
            acquired_precision=self.acquired_precision,
            valid_fraction=self.valid_fraction, qc_status=qc_status,
            qc_reasons=qc_reasons, quality_score=quality_score,
            dedup_group=dedup_group, dedup_survivor=dedup_survivor,
            png_path=self.png_path, provenance=self.provenance,
            licence_ref=self.licence_ref, route_rendered=self.route_rendered)


@dataclass(frozen=True)
class FetchOutcome:
    crop_id: str
    status: str          # "written" | "skipped" | "rejected"
    reason: str = ""
    detail: str = ""
    record: IngestRecord | None = None


def _atomic_write(path: Path, write_fn) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.",
                                    suffix=".tmp")
    os.close(fd)
    try:
        write_fn(Path(tmp_name))
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def _provenance_to_json(p: Provenance) -> dict:
    d = dataclasses.asdict(p)
    d["native_window"] = list(p.native_window)
    d["transform"] = list(p.transform)
    return d


def _provenance_from_json(d: dict) -> Provenance:
    return Provenance(**{**d, "native_window": tuple(d["native_window"]),
                         "transform": tuple(d["transform"])})


def _record_to_json(rec: IngestRecord) -> dict:
    d = {f.name: getattr(rec, f.name) for f in dataclasses.fields(rec)}
    d["bbox"] = list(rec.bbox)
    d["centroid_lonlat"] = list(rec.centroid_lonlat)
    d["acquired_start"] = rec.acquired_start.isoformat() if rec.acquired_start else None
    d["acquired_end"] = rec.acquired_end.isoformat() if rec.acquired_end else None
    d["provenance"] = _provenance_to_json(rec.provenance)
    d["provenances"] = [_provenance_to_json(p) for p in rec.provenances]
    return d


def _record_from_json(d: dict) -> IngestRecord:
    provenance = _provenance_from_json(d["provenance"])
    # A record written before crops could span tiles has one provenance and no
    # list; it describes one tile and that is the truth about it.
    provenances = tuple(_provenance_from_json(p) for p in d.get("provenances") or
                        [d["provenance"]])
    return IngestRecord(
        **{**d,
           "bbox": tuple(d["bbox"]),
           "centroid_lonlat": tuple(d["centroid_lonlat"]),
           "acquired_start": date.fromisoformat(d["acquired_start"])
           if d["acquired_start"] else None,
           "acquired_end": date.fromisoformat(d["acquired_end"])
           if d["acquired_end"] else None,
           "provenance": provenance, "provenances": provenances})


def write_ingest_record(rec: IngestRecord, path: Path) -> Path:
    payload = json.dumps(_record_to_json(rec), indent=2, sort_keys=True) + "\n"
    _atomic_write(Path(path), lambda p: p.write_text(payload))
    return Path(path)


def read_ingest_record(path: Path) -> IngestRecord:
    return _record_from_json(json.loads(Path(path).read_text()))


def load_records(out_root: Path) -> tuple[IngestRecord, ...]:
    """Every successfully ingested crop under `out_root`, in sorted path order
    so a rebuild of the table is deterministic.

    Scoped to the `crops/` subtree on purpose: the run also writes
    `ingest_report.json` at the root, and a bare `rglob("*.json")` would try to
    parse it as a crop record.
    """
    root = Path(out_root) / "crops"
    if not root.exists():
        return ()
    paths = sorted(p for p in root.rglob("*.json") if not p.name.endswith(".reject.json"))
    return tuple(read_ingest_record(p) for p in paths)


def load_rgb(out_root: Path, record: IngestRecord) -> np.ndarray:
    with Image.open(Path(out_root) / record.png_path) as im:
        return np.asarray(im.convert("RGB"))


def load_valid_mask(out_root: Path, record: IngestRecord) -> np.ndarray:
    """The crop's valid mask. Absent file means fully valid - see
    `valid_mask_path`."""
    path = Path(out_root) / valid_mask_path(record)
    if not path.exists():
        return np.ones((CROP_PX, CROP_PX), bool)
    with Image.open(path) as im:
        return np.asarray(im.convert("L")) > 0


def _sidecar_paths(out_root: Path, entry: PoolEntry) -> tuple[Path, Path, Path]:
    png = Path(out_root) / crop_png_path(entry)
    return png, png.with_suffix(".json"), png.with_name(f"{entry.crop_id}.reject.json")


def _reject(entry: PoolEntry, reject_path: Path, reason: str,
            detail: str = "") -> FetchOutcome:
    """Design §5 invariant 5: every rejection is recorded WITH ITS REASON, on
    disk, so the QC report can be rebuilt without re-running the fetch."""
    payload = json.dumps({"crop_id": entry.crop_id, "reason": reason,
                          "detail": detail, "source_id": entry.source_id,
                          "product_id": entry.product_id, "tile_id": entry.tile_id,
                          # every tile that was to have supplied the crop, so a
                          # rejection over a mosaic names all of the suspects
                          "tile_ids": [t.tile_id for t in entry.tiles],
                          "block": entry.block}, indent=2, sort_keys=True) + "\n"
    _atomic_write(reject_path, lambda p: p.write_text(payload))
    return FetchOutcome(entry.crop_id, "rejected", reason, detail)


def _read_crop(entry: PoolEntry, raster, transport,
               tile_cache) -> list[NativeRead]:
    """The crop's native pixels, one read per contributing source tile.

    A range-read driver is asked for the window each tile owes the crop. A
    whole-file driver downloads the entire sheet whatever window it is given,
    so it is asked ONCE for the whole tile and the crop's share is cut out of
    that read - the difference between ~19 GB and ~1 TB for the si_neighbours
    block.

    Each read is clipped to the ground ITS OWN TILE declares, never to the
    whole crop. Two things depend on that. A tile that only overlaps part of
    the crop must not answer for the rest (drivers pad boundless reads, and
    padding is not ground). And `to_target_grid` sums coverage across reads,
    which is only sound when the reads partition the crop rather than
    double-claiming it.
    """
    whole_file = getattr(raster, "name", "") in WHOLE_FILE_RASTER_DRIVERS
    reads: list[NativeRead] = []
    for tile in entry.tiles:
        window = bbox_overlap(entry.bbox, tile.bbox)
        if window is None:
            raise TileWindowError(
                f"tile {tile.tile_id!r} covers {tile.bbox} which shares no ground "
                f"with crop {entry.crop_id!r} at {entry.bbox}; it can supply the "
                f"crop nothing and must not have been paired with it")
        if not whole_file:
            reads.append(raster.read_native(
                NativeRequest(tile=tile, bbox_native=window,
                              delivered_gsd_m=entry.delivered_gsd_m, level=None),
                transport=transport))
            continue

        def load(t=tile):
            return raster.read_native(
                NativeRequest(tile=t, bbox_native=t.bbox,
                              delivered_gsd_m=entry.delivered_gsd_m, level=None),
                transport=transport)

        key = tile_cache_key_for(entry, tile)
        whole = (tile_cache.get_or_load(key, load)
                 if tile_cache is not None else load())
        reads.append(window_native_read(whole, window))
    return reads


def fetch_crop(entry: PoolEntry, *, raster, transport, out_root: Path,
               tile_cache: NativeReadCache | None = None) -> FetchOutcome:
    png_path, sidecar_path, reject_path = _sidecar_paths(out_root, entry)

    if sidecar_path.exists():
        return FetchOutcome(entry.crop_id, "skipped", "already_ingested",
                            record=read_ingest_record(sidecar_path))
    if reject_path.exists():
        prior = json.loads(reject_path.read_text())
        return FetchOutcome(entry.crop_id, "skipped", prior["reason"],
                            prior.get("detail", ""))

    if len(entry.tiles) > MAX_TILES_PER_CROP:
        return _reject(entry, reject_path, "too_many_source_tiles",
                       f"crop needs {len(entry.tiles)} source tiles, over the cap of "
                       f"{MAX_TILES_PER_CROP}; assembling it from the first "
                       f"{MAX_TILES_PER_CROP} would ship a crop with a hole in it")

    try:
        reads = _read_crop(entry, raster, transport, tile_cache)
    except TileWindowError as exc:
        return _reject(entry, reject_path, "tile_window_error", str(exc))
    except Exception as exc:            # noqa: BLE001 - one bad tile must not
        # abort a 85,000-crop run; the reason is persisted and the crop can be
        # retried by deleting its reject sidecar.
        if is_resolve_timeout(exc):
            # A host whose name stopped resolving, NOT a crop that cannot be
            # read - and NOT persisted: `read_failed` writes a sidecar, so
            # treating it as one would permanently retire every crop behind a
            # host that stopped answering for a while, one deadline at a time.
            # `fetch_pool` also counts it against the host, so the run sheds
            # the host instead of grinding its whole backlog.
            #
            # Classified from the exception CHAIN, not from the type caught:
            # `requests` never lets a `gaierror` out, so an
            # `except ResolveTimeout` clause here would be dead code on every
            # production path. See `is_resolve_timeout` for the measured
            # wrapping.
            return FetchOutcome(entry.crop_id, "rejected", "resolve_timeout",
                                repr(exc))
        return _reject(entry, reject_path, "read_failed", repr(exc))

    natives: list[NativeRead] = []
    for tile, read in zip(entry.tiles, reads):
        if read.radiometry.bit_depth != SUPPORTED_BIT_DEPTH:
            return _reject(entry, reject_path, "unsupported_bit_depth",
                           f"bit_depth={read.radiometry.bit_depth}; rescaling would "
                           f"be dataset-level radiometric harmonisation (parent §5)")
        try:
            pixels, footprint_valid = split_footprint(read.pixels,
                                                      entry.declared_bands)
        except FootprintBandError as exc:
            return _reject(entry, reject_path, "band_identity_unresolved", str(exc))
        # Per tile, not per crop: a re-fetch record naming one tile of four
        # cannot rebuild the crop, which parent §6 requires it to.
        prov = dataclasses.replace(
            read.provenance, source_id=entry.source_id, product_id=entry.product_id,
            route_id=entry.route_id, tile_id=tile.tile_id,
            licence_ref=entry.licence_ref, route_rendered=entry.route_rendered,
            delivered_gsd_m=entry.delivered_gsd_m)
        _validate_refetch_record(prov)
        natives.append(NativeRead(
            pixels=pixels, valid=read.valid & footprint_valid,
            radiometry=dataclasses.replace(read.radiometry,
                                           band_order=tuple(entry.declared_bands)),
            provenance=prov))

    radiometry = natives[0].radiometry
    provenances = tuple(n.provenance for n in natives)
    provenance = provenances[0]

    target = grid_for_bbox(entry.crs, entry.bbox, TARGET_GSD_M)
    if (target.width, target.height) != (CROP_PX, CROP_PX):
        return _reject(entry, reject_path, "wrong_crop_size",
                       f"grid is {target.width}x{target.height}, expected "
                       f"{CROP_PX}x{CROP_PX}")
    try:
        result = to_target_grid(natives, target)
    except ResampleError as exc:
        return _reject(entry, reject_path, "coarser_than_target", str(exc))

    valid_fraction = float(result.valid.mean())
    if valid_fraction < MIN_VALID_FRACTION:
        return _reject(entry, reject_path, "valid_fraction_below_minimum",
                       f"valid_fraction={valid_fraction:.4f} < {MIN_VALID_FRACTION}; "
                       f"a crop below the minimum is rejected, never padded")

    try:
        rgb = rgb_from(result.pixels, radiometry.band_order)
    except MissingRgbBandsError as exc:
        return _reject(entry, reject_path, "missing_rgb_bands", str(exc))

    _atomic_write(png_path, lambda p: Image.fromarray(rgb, mode="RGB").save(
        p, format="PNG", compress_level=9))
    if not result.valid.all():
        mask_png = Path(out_root) / valid_mask_path(entry)
        mask_img = Image.fromarray((result.valid * 255).astype(np.uint8), mode="L")
        _atomic_write(mask_png,
                      lambda p: mask_img.save(p, format="PNG", compress_level=9))

    record = IngestRecord(
        crop_id=entry.crop_id, source_id=entry.source_id, product_id=entry.product_id,
        route_id=entry.route_id, tile_id=entry.tile_id, block=entry.block,
        provider=entry.provider, survey_id=entry.survey_id,
        admin_region=entry.admin_region, crs=entry.crs, bbox=entry.bbox,
        centroid_lonlat=entry.centroid_lonlat, spatial_cell_id=entry.spatial_cell_id,
        split_block_id=entry.split_block_id,
        geo_identity=geo_identity(entry.crs, entry.bbox, entry.acquired_start,
                                  entry.acquired_end),
        canonical_crop_hash=canonical_crop_hash(result),
        native_gsd_m=entry.native_gsd_m, delivered_gsd_m=entry.delivered_gsd_m,
        acquired_start=entry.acquired_start, acquired_end=entry.acquired_end,
        acquired_precision=entry.acquired_precision, valid_fraction=valid_fraction,
        png_path=crop_png_path(entry), provenance=provenance,
        licence_ref=entry.licence_ref, route_rendered=entry.route_rendered,
        geometry=entry.geometry, provenances=provenances)
    write_ingest_record(record, sidecar_path)
    return FetchOutcome(entry.crop_id, "written", record=record)


# ── pool driver ───────────────────────────────────────────────────────────────
# 8 is the measured concurrency knee for OGC routes (Phase 0 throughput
# spike) - and it is a property of ONE ENDPOINT, not of the run. Applying it
# globally left seven sources idle while one was served. It is now the
# PER-HOST limit; `max_in_flight` bounds the total.
DEFAULT_WORKERS = 8

# The most work items in flight ACROSS ALL HOSTS. `DEFAULT_WORKERS` is
# politeness to one endpoint; this is a budget for the site proxy every one of
# them is reached through, and the two are different limits with different
# evidence behind them. Egress from this cluster's compute nodes goes through
# one institutional proxy, so "eight independent agencies" share a single pipe
# whether or not their semaphores know it.
#
# Measured over the real national pool - 48 work items across all eight hosts,
# `workers=8` throughout, only the global width varying
# (`scripts/measure_fetch_concurrency.py`):
#
#     max_in_flight   crops/h   median read   p90 read   timeouts
#                 8     712.4        12.41 s    17.58 s          0
#                16     791.0        13.07 s    18.31 s          0
#                32     575.2        16.93 s    27.70 s          3
#                64    1053.4        22.69 s    34.98 s          0
#
# Sixteen is the last width at which the proxy is FREE: read times are within
# 5% of the uncontended serial baseline (12.64 s median, `--max-in-flight 1`).
# Past it every endpoint's reads take longer - si_dof 10.1 -> 25.8 s, it_fvg
# 50.4 -> 79.8 s, www.ign.es 0.8 -> 9.1 s at 64 - and the first `fetch_timeout`
# appears at 32. The extra throughput at 64 is bought by making every read
# wait, which is why it is a knob (`--max-in-flight`) and not the default.
DEFAULT_MAX_IN_FLIGHT = 16


def _in_flight_for(max_in_flight: int | None, *, workers: int,
                   hosts: int) -> int:
    """How many work items may run at once, over the whole pool.

    An explicit request is the caller's and is returned unchanged. Left to
    default, it is the pool's natural width (`workers` per host, every host at
    once) capped at the measured proxy knee - but NEVER below one host's own
    `workers`, because the global cap must not silently undo a deliberate
    per-host choice. Every run narrower than the knee is therefore untouched:
    this caps only the national shape, which is the one that met it.
    """
    if max_in_flight is not None:
        return max_in_flight
    workers = max(1, workers)
    return max(workers, min(workers * max(1, hosts), DEFAULT_MAX_IN_FLIGHT))

# How long a work item may go WITHOUT FINISHING A READ before it is treated as
# wedged. NOT the time the whole item may take - see `_group_deadline_s`.
#
# It is a hang detector, not a latency target, and it is sized against measured
# healthy reads rather than guessed. Serially over the real national pool, with
# no contention anywhere (`scripts/measure_fetch_concurrency.py --workers 1
# --max-in-flight 1`), the slowest healthy read on any of the eight routes is
# it_fvg's WMS GetMap at 53.9 s; the next slowest are nl_pdok at 25.7 s, nz_linz
# at 24.6 s and si_dof's 113 MB whole sheet at 11.6 s. 900 s is ~17x the worst
# of those, which is the headroom a hang detector wants: a read may be an order
# of magnitude slower than its healthy self and still be believed.
#
# The fault it exists for consumed 3m50s of CPU in 10h31m of wall clock.
DEFAULT_GROUP_TIMEOUT_S = 900.0

# Consecutive timed-out groups after which a host is dropped from the schedule
# for the rest of the run. Small on purpose: the whole point is that one dead
# endpoint cannot spend the run's thread budget, and every trip costs
# `host_failure_limit x group_timeout_s` of one thread before it fires.
DEFAULT_HOST_FAILURE_LIMIT = 3

# How often a group waiting for a host slot re-checks whether that host has
# been taken out from under it. Not a deadline - see the wait loop in
# `fetch_pool` - just the granularity at which a waiter notices the breaker.
# A successful acquire is not delayed by it: `Semaphore.acquire` returns the
# moment a permit is released, poll interval or no poll interval.
_SLOT_POLL_S = 1.0


def _group_deadline_s(group: Sequence[PoolEntry], group_timeout_s: float) -> float:
    """The most wall clock a work item can earn, derived from the item itself.

    The progress budget alone would let a group that keeps ticking run
    forever, and a pool of those would never return - the exact fault the
    guard exists to prevent, reintroduced through its own cure. So there is
    also a total cap, and it is COMPUTED rather than guessed: a group can
    report progress once per read it is entitled to make (one per contributing
    tile) plus once per crop it finishes, so `group_timeout_s` times that
    count is the most honest progress it could ever account for. A crop over
    nine tiles earns nine times what a crop over one earns, which is the whole
    point - a single flat number meant something different for each of them,
    and charged the nine-tile crop to the breaker first for doing nine times
    the work.
    """
    ticks = sum(len(entry.tiles) + 1 for entry in group)
    return float(group_timeout_s) * max(1, ticks)


class _GroupProgress:
    """When this work item last finished something.

    A read that RETURNS is progress whether it succeeded or failed: both mean
    the host answered, which is the only question the deadline asks. A read
    that never returns is the fault, and it ticks nothing.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at = time.monotonic()
        self._ticks = 0

    def tick(self) -> None:
        with self._lock:
            self._at = time.monotonic()
            self._ticks += 1

    def idle_s(self) -> float:
        with self._lock:
            return time.monotonic() - self._at

    @property
    def ticks(self) -> int:
        with self._lock:
            return self._ticks


class _ProgressRaster:
    """The group's raster driver, wrapped so the supervisor can tell a group
    that is READING from one that has gone quiet.

    `name` is forwarded, and that is load-bearing rather than tidy:
    `_read_crop` keys the one-fetch-per-tile whole-file path on `raster.name`,
    so a wrapper that hid it would turn si_dof's 113 MB sheet into one download
    PER CROP - ~19 GB into ~1 TB for the si_neighbours block.
    """

    def __init__(self, inner, progress: _GroupProgress) -> None:
        self._inner = inner
        self._progress = progress
        self.name = getattr(inner, "name", "")

    def read_native(self, req, *, transport):
        try:
            return self._inner.read_native(req, transport=transport)
        finally:
            self._progress.tick()


def host_of(entry) -> str:
    """The URL authority a fetch will actually contact.

    Two products served by one agency share a limit, which is the point: the
    politeness budget belongs to the endpoint, not to our source ids.

    `.hostname`, not `.netloc`: netloc keeps userinfo, port and case, so
    `https://ipi.eprostor.gov.si/x` and `https://IPI.eprostor.gov.si:443/x`
    would land on two DIFFERENT semaphores and `2 x workers` would reach one
    real server - which breaks the one invariant this task exists to hold.
    `.hostname` lower-cases the host and strips both.

    `entry.href` is accessed directly, not through `getattr(..., "")`:
    `PoolEntry.href` is a required field, so a default here would silently
    degrade every host to `source_id` if the field were ever renamed, turning
    a broken invariant into a quiet one instead of a loud one.
    """
    from urllib.parse import urlsplit

    return urlsplit(entry.href).hostname or entry.source_id


def _cache_bytes_for(max_cache_bytes: int, max_in_flight: int, workers: int) -> int:
    """Scale the tile cache's byte budget to how wide the pool actually runs.

    `DEFAULT_CACHE_BYTES` was sized for `workers` whole-tile reads (each
    ~100 MB-scale) in flight against ONE host. `workers` is now a per-host
    limit rather than a global one, so a multi-host run can have up to
    `max_in_flight` groups live at once (see `_in_flight_for`). Taking the
    figure the pool ACTUALLY ran at, not the one it might have, is what keeps
    this in step: the national default is now 16 rather than 64, and a cache
    widened for 64 groups that only ever runs 16 is 6 GB nobody asked for.
    Left unscaled the other way, a cache sized for the old single-host width
    would start
    evicting tiles a still-running group needs as soon as the pool is wider
    than one host's worth of workers, and every eviction is a re-read: an
    extra request to the very host this task exists to protect.

    An explicit, non-default `max_cache_bytes` is a deliberate caller choice
    and is returned unchanged - this only widens the one nobody set.
    """
    if max_cache_bytes != DEFAULT_CACHE_BYTES:
        return max_cache_bytes
    return max_cache_bytes * max(1, max_in_flight) // max(1, workers)


class _HostBreaker:
    """Which hosts are still worth scheduling, and why they stopped being.

    Two independent rules open a host, and they answer different questions.

      * `limit` CONSECUTIVE timeouts - a judgement. Consecutive is counted per
        host and reset by any group that completes, so a merely slow host that
        still delivers is never tripped, only one that has stopped answering.
      * ALL `permits` of its semaphore held by threads that are PARKED, and
        still all parked `stall_grace_s` later - arithmetic plus a clock, not
        judgement. An abandoned group cannot be cancelled, so while its thread
        is parked its permit is unavailable; once every permit is in that
        state the host's live concurrency is zero. The grace is there because
        a parked thread may still leave, and a host whose width comes back is
        not a host to stop scheduling. `stall_grace_s` is `group_timeout_s`,
        the run's own definition of "quiet long enough to be wedged" - no
        second number is invented for it.

    The second rule is what lets a waiting group wait honestly: it never has
    to guess whether a slot is coming back, because the breaker knows.

    RIGHT NOW, not cumulatively, and that distinction is the whole difference
    between a run that finishes and one that sheds 74,269 crops. Measured on
    this cluster at eight work items in flight - one per host, the narrowest
    the pool ever runs - 2 of 48 groups produced not one completed read in 24
    minutes while every other group on the same eight hosts finished normally.
    A wedge here is a PER-OPEN event at a low but non-zero rate on hosts that
    are otherwise answering, not a dead endpoint. Counted cumulatively, any
    non-zero rate retires a host's whole width after `workers` wedges however
    healthy it is, and a national run hands each host thousands of work items;
    the 50k fetch shed 74,269 crops with every host reporting exactly
    `workers` timeouts, which is that arithmetic and not a coincidence.

    So a parked thread's permit is given back BY THAT THREAD when it finally
    leaves. The politeness bound does not move a millimetre: at most `workers`
    live requests to a host at any instant, because the permit is released by
    the departing thread rather than handed out beside it. A thread that never
    leaves never gives it back, which is exactly the dead-host case the second
    rule is for.

    Once open a host stays open for the rest of the run. Measured, a host that
    is genuinely gone does not recover on its own - dumps 200 s apart show
    every stuck thread in the byte-identical frame, and one run stayed that way
    for 10h31m - so re-probing would just spend another `group_timeout_s` of a
    thread each time.
    """

    def __init__(self, limit: int, permits: int,
                 stall_grace_s: float) -> None:
        self._limit = max(1, int(limit))
        self._permits = max(1, int(permits))
        self._stall_grace_s = max(0.0, float(stall_grace_s))
        self._all_parked_since: dict[str, float] = {}
        self._lock = threading.Lock()
        self._consecutive: Counter = Counter()
        self._timeouts: Counter = Counter()
        # Permits currently held by a parked thread. It goes DOWN again when
        # such a thread finally leaves - see `record_returned_permit`.
        self._parked: Counter = Counter()
        # The high-water mark of the above, kept for the report: a host that
        # spent the run one permit from the floor is badly degraded and this
        # is the only number that would say so.
        self._parked_peak: Counter = Counter()
        # host -> which rule dropped it, in trip order. The reason is kept, not
        # just the name: the two rules describe different situations and an
        # operator's response to them differs. "consecutive_timeouts" is an
        # endpoint that stopped answering. "permits_exhausted" is a host that
        # may still work perfectly but has no width left right now, because
        # every one of its slots is held by a thread that has not come back.
        self._open: dict[str, str] = {}

    def is_open(self, host: str) -> bool:
        # Re-evaluated on every ask, not only on an event: the second rule has
        # a clock in it, and the thing that would otherwise notice its expiry
        # is a group that can no longer start.
        with self._lock:
            self._maybe_open(host)
            return host in self._open

    def record_timeout(self, host: str) -> None:
        """A work item this host swallowed whole."""
        with self._lock:
            self._timeouts[host] += 1
            self._consecutive[host] += 1
            self._maybe_open(host)

    def record_retired_permit(self, host: str) -> None:
        """A slot on this host that is unavailable for as long as the thread
        holding it stays parked."""
        with self._lock:
            self._parked[host] += 1
            self._parked_peak[host] = max(self._parked_peak[host],
                                          self._parked[host])
            self._maybe_open(host)

    def record_returned_permit(self, host: str) -> None:
        """A parked thread finally left and gave its slot back.

        This is what keeps a non-zero wedge RATE from retiring a healthy
        host's whole width one open at a time. It does not reopen a host the
        breaker has already dropped: `_open` is still for the rest of the run,
        because a host that got there did so on three consecutive timeouts or
        on every slot being parked at once, and neither recovers on its own.
        """
        with self._lock:
            if self._parked[host] > 0:
                self._parked[host] -= 1
            if self._parked[host] < self._permits:
                self._all_parked_since.pop(host, None)

    def _maybe_open(self, host: str) -> None:
        if host in self._open:
            return
        if self._consecutive[host] >= self._limit:
            self._open[host] = "consecutive_timeouts"
            return
        if self._parked[host] >= self._permits:
            since = self._all_parked_since.get(host)
            if since is None:
                # First moment at which this host has no live width. Not a
                # trip yet: a parked thread may still leave, and dropping a
                # host whose width is about to come back is how a non-zero
                # wedge rate turned into 74,269 shed crops.
                self._all_parked_since[host] = time.monotonic()
            elif time.monotonic() - since >= self._stall_grace_s:
                self._open[host] = "permits_exhausted"
        else:
            self._all_parked_since.pop(host, None)

    def record_success(self, host: str) -> None:
        with self._lock:
            self._consecutive[host] = 0

    @property
    def timeouts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._timeouts)

    @property
    def permits_retired(self) -> dict[str, int]:
        """The most width each host lost AT ONCE to parked threads. Reported
        even for hosts that never tripped: a host that spent the run one permit
        from the floor is badly degraded, and nothing else in the run would say
        so. It is a peak rather than a running total because a permit given
        back is width the host got back, and reporting it as lost would
        describe a fault that had already healed."""
        with self._lock:
            return {h: n for h, n in self._parked_peak.items() if n}

    @property
    def tripped(self) -> dict[str, str]:
        with self._lock:
            return dict(self._open)


@dataclass(frozen=True)
class FetchReport:
    outcomes: tuple[FetchOutcome, ...]
    records: tuple[IngestRecord, ...]
    written: int
    skipped: int
    rejected: int
    rejections: dict          # reason -> count, for the QC report (§5 invariant 5)
    cache_stats: CacheStats
    # A stall must be visible in the REPORT, not only in a watchdog dump: these
    # are what tell an operator, after the fact, that a run's shortfall was one
    # dead endpoint rather than missing coverage.
    # host -> work items it swallowed whole (budget blown, or names that
    # stopped resolving)
    host_timeouts: dict = dataclasses.field(default_factory=dict)
    # host -> width it lost for good, whether or not it was dropped
    host_permits_retired: dict = dataclasses.field(default_factory=dict)
    # host -> which rule dropped it ("consecutive_timeouts" | "permits_exhausted"),
    # in trip order
    breaker_trips: dict = dataclasses.field(default_factory=dict)


def registry_driver_factory(registry, **driver_kwargs):
    """Build the raster and transport drivers a pool entry's route declares.

    The raster driver is built through `drivers.registry.raster_for_route`,
    never `get_driver` directly: that is the only constructor that threads the
    PRODUCT's declared `bands` in, and `split_footprint` consumes exactly one
    band beyond the declared list. A driver built without the declaration
    silently mislabels - an RGB product whose response carries a footprint
    channel gains a fabricated "N" band, and a genuine RGBN product read
    through the default ("R","G","B") has its real N band eaten as a footprint
    mask.

    Drivers are constructed PER ENTRY (per tile group, once the pool driver
    groups), inside the worker thread: a rasterio dataset handle and an HTTP
    session are not safe to share across threads, and building a pair costs
    nothing next to the read itself.
    """
    from data.aerial.drivers.registry import get_driver, raster_for_route
    from data.aerial.sources.loader import iter_routes

    routes = {(s.id, p.id, r.id): (p, r) for s, p, r in iter_routes(registry)}

    def factory(entry: PoolEntry):
        key = (entry.source_id, entry.product_id, entry.route_id)
        if key not in routes:
            raise KeyError(
                f"route {entry.route_id!r} is not declared for "
                f"{entry.source_id}/{entry.product_id}")
        product, route = routes[key]
        raster = raster_for_route(product, route, **driver_kwargs.get("raster", {}))
        transport = get_driver("transport", route.transport.driver,
                               **driver_kwargs.get("transport", {}))
        return raster, transport

    return factory


def fetch_pool(entries: Sequence[PoolEntry], *, driver_for, out_root: Path,
               workers: int = DEFAULT_WORKERS,
               max_in_flight: int | None = None,
               tile_cache: NativeReadCache | None = None,
               max_cache_bytes: int = DEFAULT_CACHE_BYTES,
               discard_after_group: bool = True,
               group_timeout_s: float = DEFAULT_GROUP_TIMEOUT_S,
               host_failure_limit: int = DEFAULT_HOST_FAILURE_LIMIT) -> FetchReport:
    """Ingest every entry, resumably and in parallel, ONE SOURCE TILE SET AT A TIME.

    Work is grouped by the crop's whole TILE SET and dispatched per group, not
    per crop. Every crop over the same tiles is cut from a single set of reads,
    which is what makes one-fetch-per-tile a guarantee rather than a
    cache-timing gamble.

    Mosaicking breaks the old shortcut that a crop belongs to exactly one tile,
    so one tile is now needed by several groups (in a 3x3 km block of 1 km
    sheets, the centre sheet is needed by all four crops). Grouping alone
    would then re-fetch it once per group. The fix is to count how many groups
    still need each tile and release it only when the last of them is done -
    `discard_after_group` means "as soon as nothing else needs it", which for
    a crop cut from one tile is exactly what it meant before.

    Peak memory is therefore bounded by the tiles the in-flight groups need
    together rather than by `workers x tile size`; the cache's own byte bound
    still backstops it, at the cost of a re-read if a tile is evicted before
    its last group runs (`cache_stats.evictions` reports that). A caller who
    leaves `max_cache_bytes` at its default gets it SCALED to the pool's
    actual width (see `_cache_bytes_for`): `DEFAULT_CACHE_BYTES` was sized
    for `workers` whole-tile reads against one host, and `workers` is now a
    per-host limit, so a multi-host run can have `max_in_flight` (up to
    `workers x len(hosts)`) groups live at once. An unscaled cache under that
    wider pool would evict tiles a still-running group needs, and every
    eviction is a re-read - an extra request to the very host this task
    exists to protect.

    Resumability is carried entirely by the per-crop sidecars, so this needs
    no shared mutable state beyond the cache and an interrupted run is
    restarted by calling it again with the same entries.

    `workers` is now a PER-HOST limit, not a global one: eight independent
    public map servers each get their own `workers`-deep semaphore, so one
    slow or throttled host no longer holds the other seven idle behind a
    single shared cap. `max_in_flight` bounds how many groups run at once
    across ALL hosts combined, and it is a budget for a DIFFERENT thing:
    egress from this cluster's compute nodes goes through one institutional
    proxy, so eight independent agencies share one pipe whether or not their
    semaphores know it. Left to default it is the pool's natural width capped
    at the measured proxy knee - see `_in_flight_for` and
    `DEFAULT_MAX_IN_FLIGHT` for the table that fixes it at 16. Never below one
    host's own `workers`, so with a single host - every existing caller and
    test - "N per host" and "N globally" are still the same number and
    behaviour is unchanged.

    Dispatch order is round-robin BY HOST, not the group order itself: groups
    are sorted by their tile-set key first (so the `outstanding`/`discard`
    accounting still sees neighbouring tiles close together, which is what
    makes a shared tile's last consumer usually run soon after its first),
    but that sort leaves every host's groups contiguous. `Executor.map`
    submits every task up front and a thread that blocks on a semaphore
    keeps its task rather than returning it to the queue, so a host-clustered
    submission order means the pool's first `threads` workers can ALL land on
    the same host - `workers` of them proceed, the rest sit blocked on that
    host's semaphore while other hosts' work waits untouched further down the
    queue. Interleaving round-robin by host, while preserving each host's
    internal order, spreads the first `threads` submissions across hosts so
    the width the semaphores allow is the width that is actually reached.

    LIVENESS. Verification runs stalled at 51, 66, 83 and 108 crops and stayed
    stalled - one of them for 10h31m. What that is, MEASURED (faulthandler
    dumps 200 s apart off a live wedge, every thread in a byte-identical
    frame):

      * It is not the proxy. A 4 MiB range-read ramp through it at concurrency
        1 -> 64 gave zero failures and 7.8 -> 62.7 MB/s, still climbing.
      * It is not concurrency, and it is NOT a regression from the per-host
        cap above. It reproduces identically at `workers=1` - the same total
        width as the old global cap. Do not try to fix it by narrowing the
        pool.
      * It is THREE distinct unbounded network waits, all inside a work item:
        `socket.getaddrinfo` (from `https.get` and from `geotiff_file._fetch`;
        no timeout for it exists at the Python level), `rasterio.open`, and
        `src.read`. The last two run inside `rasterio.Env(**gdal_env())` with
        `GDAL_HTTP_TIMEOUT=300` and `MAX_RETRY=3` verified bound - and still
        do not fire.
      * And that is what killed the POOL rather than just those crops: with
        most workers dead in those calls, the rest blocked on the per-host
        semaphore behind them, and `pool.map` never returned.

    None of those three can be interrupted from Python. So the pool does not
    try to interrupt them; it bounds what it can and finishes anyway, in three
    parts.

    A group gets `group_timeout_s` OF SILENCE, not of wall clock. It runs on
    its own DAEMON thread and the pool worker waits on that thread rather than
    doing the work inline; the group ticks a `_GroupProgress` every time a read
    RETURNS (success or failure - both mean the host answered) and every time a
    crop finishes, and the worker abandons it only when nothing has ticked for
    the budget. When it does, the worker records the group's crops as
    `fetch_timeout` and returns, so `pool.map` keeps draining and the run
    finishes. The deadline is therefore on the RESULT side, which is the only
    side that can hold one - and it covers all three hang paths at once,
    because all three are below `run_group`.

    A silence budget rather than a total one, because a total one meant a
    different thing for every work item and charged the biggest honest item to
    the breaker first. A work item is one crop over one to nine tiles; measured
    serially over the national pool, de_niedersachsen's groups read eight tiles
    apiece and it_fvg's single reads take 53.9 s each. `_group_deadline_s` is
    the backstop that keeps progress from buying unlimited time, and it too is
    derived from the item rather than guessed.

    Be exact about what this is and is not: the read is NOT cancelled, and
    nothing here pretends otherwise. The
    abandoned thread is left holding its host semaphore permit ON PURPOSE - the
    permit is retired along with the thread, so the pool stops SCHEDULING
    behind a wedge even though it cannot unwedge it. Daemon, because a
    non-daemon thread stuck in libcurl would hold the interpreter open at exit
    and turn a partial run into no run at all. THE RUN COMPLETES AND REPORTS
    WITH THREADS STILL PARKED; that is the design, not an accident of it. The
    cost is one supervising thread per in-flight group, which is cheap next to
    a 100 MB download.

    Waiting for a host slot is where the measured wedge caught the REST of the
    pool - two of the ten stuck threads were queued on that line behind
    workers that were never coming back - and it is also where a naive fix
    does real damage. There is deliberately no queueing deadline: it would
    have to be a guess, and the arithmetic makes it a bad one, because
    `max_in_flight` lets `workers x len(hosts)` supervisors chase `workers`
    permits and a group at the skewed tail of a run can legitimately queue for
    several group-durations. A waiter is released by the BREAKER instead of by
    a timer, which is exact rather than a guess: see `_HostBreaker`, whose
    second rule is arithmetic on retired permits.

    A host is dropped from the schedule for the rest of the run - and its
    remaining groups shed as `host_circuit_open` without being attempted -
    after `host_failure_limit` consecutive timeouts, or as soon as every one
    of its permits has been retired. This is the load-bearing part once
    several workers are stuck: without it, a host whose permits have all gone
    would cost every one of its remaining groups a full `group_timeout_s` of a
    thread, which is how a few dozen crops became ten hours.

    One more host fault is counted the same way, because otherwise the
    bounded resolver would trade the hang for a slower version of it: a group
    that only returned because its name lookups gave up (`resolve_timeout`)
    is not a group that worked, and counting it as a success would leave the
    breaker blind to a host that has stopped resolving.

    The number of parked body threads is bounded for the whole run, not just
    at any instant: a body thread starts only after a permit is acquired, and
    only a permit-holding thread can be abandoned, so at most
    `len(hosts) x workers` of them can ever exist - 64 at the defaults,
    whatever the size of the run.

    None of those reasons is written to disk as a `.reject.json`. Every other
    rejection is a fact about the crop and is persisted so the QC report can be
    rebuilt without re-fetching; these are facts about an ENDPOINT, and
    persisting them would permanently retire every crop behind a host that was
    briefly down - tens of thousands of them on a 250k run, unrecoverable by
    any resumed pass. They are reported instead: through `rejections`, and
    through `host_timeouts`, `host_permits_retired` and `breaker_trips`, all
    of which reach `ingest_report.json`. `breaker_trips` names the RULE that
    dropped each host, because "this endpoint stopped answering" and "this
    host has no width left, because we abandoned groups on it" are different
    findings; `host_permits_retired` reports the width lost even by hosts that
    were never dropped, which nothing else in the run would show.

    A run in which nothing times out is unaffected: every group completes
    inside its budget, releases its permit, and produces exactly the outcomes
    it did before.
    """
    from concurrent.futures import ThreadPoolExecutor
    from itertools import zip_longest

    # Process-wide, idempotent, and done here because the fetch pool is what
    # needs it: 11 of the stalled run's threads were parked in
    # `socket.getaddrinfo`, which honours no Python timeout of any kind.
    install_bounded_resolver()

    groups: dict[str, list[PoolEntry]] = {}
    for entry in entries:
        groups.setdefault(crop_group_key(entry), []).append(entry)
    ordered = [(key, sorted(groups[key], key=lambda e: e.crop_id))
               for key in sorted(groups)]

    hosts = {host_of(group[0]) for _, group in ordered}
    max_in_flight = _in_flight_for(max_in_flight, workers=workers,
                                   hosts=len(hosts))
    threads = max(1, min(max_in_flight, len(ordered)))

    if tile_cache is None:
        tile_cache = NativeReadCache(
            max_bytes=_cache_bytes_for(max_cache_bytes, max_in_flight, workers))

    # Work items still to come that need each source tile. Sorting the groups
    # by their key keeps crops over neighbouring tiles adjacent in the queue,
    # so a shared tile's last consumer usually runs soon after its first.
    outstanding: Counter = Counter()
    for _, group in ordered:
        outstanding.update(entry_tile_keys(group[0]))
    counter_lock = threading.Lock()

    # One semaphore per host, built lazily: it is the only thing standing
    # between "eight independent agencies" and "one shared queue that treats
    # them as if they were the same server".
    sems: dict[str, threading.Semaphore] = {}
    sems_lock = threading.Lock()

    def semaphore_for(host: str) -> threading.Semaphore:
        with sems_lock:
            sem = sems.get(host)
            if sem is None:
                sem = sems[host] = threading.Semaphore(max(1, workers))
            return sem

    breaker = _HostBreaker(host_failure_limit, max(1, workers),
                           stall_grace_s=group_timeout_s)

    def release_tiles(group: list[PoolEntry]) -> None:
        """Drop this group's claim on its tiles. Run by the SUPERVISOR, not by
        the group's own thread, so an abandoned group still releases the tiles
        the rest of the run is waiting to see freed."""
        if not discard_after_group:
            return
        with counter_lock:
            for tile_key in entry_tile_keys(group[0]):
                outstanding[tile_key] -= 1
                if outstanding[tile_key] <= 0:
                    tile_cache.discard(tile_key)

    def abandoned(group: list[PoolEntry], reason: str,
                  detail: str) -> list[FetchOutcome]:
        """Outcomes for a group the pool gave up on. NO reject sidecar - see
        the docstring: this is a fact about the host, not about the crops, and
        a resumed run must be free to retry them."""
        return [FetchOutcome(entry.crop_id, "rejected", reason, detail)
                for entry in group]

    def run_group(group: list[PoolEntry],
                  progress: _GroupProgress) -> list[FetchOutcome]:
        # One driver pair per group, not per crop: a rasterio handle and an
        # HTTP session are not safe to share across threads, but a group runs
        # entirely in one thread. This runs INSIDE the host's semaphore, driver
        # construction included - opening the HTTP session is already contact
        # with the host, not just the reads that follow it.
        raster, transport = driver_for(group[0])
        raster = _ProgressRaster(raster, progress)
        outcomes = []
        for entry in group:
            outcomes.append(fetch_crop(entry, raster=raster, transport=transport,
                                       out_root=out_root, tile_cache=tile_cache))
            # A finished CROP is progress too, and it has to be, because a
            # crop assembled entirely from cache hits makes no `read_native`
            # call at all - the whole-file path serves it out of
            # `NativeReadCache` - and a group of those would otherwise look
            # silent while doing exactly what it was asked to do.
            progress.tick()
        return outcomes

    def one_group(item) -> list[FetchOutcome]:
        key, group = item
        host = host_of(group[0])
        if breaker.is_open(host):
            release_tiles(group)
            return abandoned(group, "host_circuit_open",
                             f"host {host!r} was dropped after "
                             f"{host_failure_limit} consecutive timeouts")

        sem = semaphore_for(host)
        # Wait for a slot for as long as the host still HAS slots, and not one
        # second longer. There is deliberately no queueing deadline here.
        #
        # A deadline would have to be a guess, and the arithmetic makes it a
        # bad one: `max_in_flight` defaults to `workers x len(hosts)` while
        # each host's semaphore holds only `workers` permits, so at the skewed
        # tail of a run every supervisor can pile onto one host and the last
        # waiter legitimately queues for several group-durations. Charging
        # that to the breaker would trip it on a host that was merely busy and
        # shed that whole source's remaining backlog untried - the opposite of
        # the rule this guard is built on, that a hang detector must never
        # reject slow-but-healthy work.
        #
        # It stays bounded without a deadline because every permit holder
        # resolves within `group_timeout_s`: it either completes and releases,
        # or is abandoned and RETIRES its permit - and `workers` retirements
        # open the breaker. So a waiter is guaranteed to be either served or
        # released, and the poll is only there to notice the second case.
        while not sem.acquire(timeout=_SLOT_POLL_S):
            if breaker.is_open(host):
                release_tiles(group)
                return abandoned(group, "host_circuit_open",
                                 f"host {host!r} was dropped while this group "
                                 f"waited for a slot")
        if breaker.is_open(host):        # tripped between the wait and the take
            sem.release()
            release_tiles(group)
            return abandoned(group, "host_circuit_open",
                             f"host {host!r} was dropped while this group "
                             f"waited for a slot")

        box: dict = {}
        done = threading.Event()
        progress = _GroupProgress()
        # Who owes the permit. The supervisor holds it while it is still
        # waiting; the moment it gives up, the parked body thread inherits it
        # and hands it back if it ever leaves. Exactly one of the two releases
        # it, which is what keeps the host's live width at `workers` on both
        # paths - a double release would silently widen the host by one for the
        # rest of the run.
        handover = threading.Lock()
        permit = {"owner": "supervisor"}

        def body():
            try:
                box["outcomes"] = run_group(group, progress)
            except BaseException as exc:      # noqa: BLE001 - re-raised below
                box["error"] = exc
            finally:
                done.set()
                with handover:
                    if permit["owner"] == "body":
                        # This group was given up on and its permit retired
                        # with the thread. The thread has now left, so the
                        # host gets that width back. Released HERE rather than
                        # beside the parked thread, so at no instant are there
                        # more than `workers` live bodies on this host.
                        permit["owner"] = "released"
                        sem.release()
                        breaker.record_returned_permit(host)

        # Daemon: if the read is wedged in libcurl this thread never returns,
        # and a non-daemon one would hold the interpreter open at exit.
        threading.Thread(target=body, name=f"fetch-group-{key}",
                         daemon=True).start()

        # THE BUDGET IS FOR SILENCE, NOT FOR WORK. A group that keeps finishing
        # reads is doing what it was asked to do however long it legitimately
        # takes; a group that has finished nothing for `group_timeout_s` is
        # wedged. The old single wall-clock budget could not tell those apart,
        # and it meant something different for each work item, because a work
        # item is one crop over one to nine tiles and the nine-tile crop is
        # nine times the honest work. Measured, that is not a theoretical
        # difference: it_fvg's healthy reads are 53.9 s each and
        # de_niedersachsen's national groups read eight tiles apiece.
        #
        # `_group_deadline_s` is the backstop, derived from the item rather
        # than guessed: progress must not be able to buy unlimited time, or a
        # group that ticks forever would never return and the pool with it.
        cap = _group_deadline_s(group, group_timeout_s)
        started = time.monotonic()
        poll = max(0.01, min(_SLOT_POLL_S, group_timeout_s / 4.0))
        timeout_detail = ""
        while not done.wait(poll):
            if progress.idle_s() >= group_timeout_s:
                timeout_detail = (
                    f"no read finished for {group_timeout_s}s after "
                    f"{progress.ticks} of them had")
                break
            if time.monotonic() - started >= cap:
                timeout_detail = (
                    f"still running at {cap}s, the whole budget its "
                    f"{len(group)} crop(s) over "
                    f"{len(entry_tile_keys(group[0]))} tile(s) earn")
                break
        finished = done.is_set()
        try:
            if not finished:
                # Hand the permit over under the same lock the body uses, and
                # branch on `done` INSIDE it. The body sets `done` and only
                # then takes this lock, so:
                #   - `done` set here means the body is either not yet at the
                #     lock (it will find "released" and do nothing) or already
                #     through it (it found "supervisor" and did nothing). The
                #     supervisor still owns the permit and must release it.
                #   - `done` clear here means the body has not set it, so it
                #     cannot yet have looked; handing it the permit is safe.
                # Getting this backwards - handing the permit over without the
                # re-check - loses it for the rest of the run whenever a group
                # finishes in the gap between the deadline expiring and this
                # line, which narrows the host silently and for good.
                with handover:
                    if done.is_set():
                        permit["owner"] = "released"
                        sem.release()
                        parked = False
                    else:
                        permit["owner"] = "body"
                        parked = True
                breaker.record_timeout(host)
                if parked:
                    # Only a permit that a thread is actually sitting on is
                    # width the host has lost. Recording one that was released
                    # in the same breath would leave `_parked` a count that
                    # nothing can ever decrement, and the second breaker rule
                    # is arithmetic on exactly that number.
                    breaker.record_retired_permit(host)
                return abandoned(group, "fetch_timeout",
                                 f"group abandoned on host {host!r}: "
                                 f"{timeout_detail}; the read cannot be "
                                 f"cancelled, so its host slot is unavailable "
                                 f"until that thread leaves")
            if "error" in box:
                # `driver_for` raising is a configuration fault, not a host
                # fault: it has always aborted the run and still does.
                raise box["error"]
            outcomes = box["outcomes"]
            # A group that came back only because its name lookups gave up is
            # not a group that worked. Counting it as a success would leave the
            # breaker blind to a host that has stopped resolving, and the run
            # would grind through that host's entire backlog one deadline at a
            # time - the failure mode the bounded resolver would otherwise
            # trade the original hang for.
            if any(o.reason == "resolve_timeout" for o in outcomes):
                breaker.record_timeout(host)
            else:
                breaker.record_success(host)
            return outcomes
        finally:
            if finished:
                with handover:
                    if permit["owner"] == "supervisor":
                        permit["owner"] = "released"
                        sem.release()
            release_tiles(group)

    # Round-robin the SUBMISSION order across hosts so the first `threads`
    # tasks the pool pulls span every host instead of exhausting one - see
    # the docstring. Each host's own relative order (its tile-set key sort)
    # is preserved; only the interleaving across hosts changes.
    by_host: dict[str, list] = {}
    for item in ordered:
        by_host.setdefault(host_of(item[1][0]), []).append(item)
    dispatch_order = [item for row in zip_longest(*by_host.values())
                      for item in row if item is not None]

    with ThreadPoolExecutor(max_workers=threads) as pool:
        outcomes = [o for chunk in pool.map(one_group, dispatch_order) for o in chunk]

    outcomes.sort(key=lambda o: o.crop_id)
    rejections = Counter(o.reason for o in outcomes if o.status == "rejected")
    return FetchReport(
        outcomes=tuple(outcomes),
        records=tuple(o.record for o in outcomes if o.record is not None),
        written=sum(1 for o in outcomes if o.status == "written"),
        skipped=sum(1 for o in outcomes if o.status == "skipped"),
        rejected=sum(1 for o in outcomes if o.status == "rejected"),
        rejections=dict(rejections),
        cache_stats=tile_cache.stats,
        host_timeouts=breaker.timeouts,
        host_permits_retired=breaker.permits_retired,
        breaker_trips=breaker.tripped)
