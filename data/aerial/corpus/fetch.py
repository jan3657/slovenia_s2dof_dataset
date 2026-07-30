"""Crop ingest: native read -> 1.0 m target grid -> lossless PNG (design D1, D8).

Three rules shape this module.

  * NEVER UPSAMPLE. `to_target_grid` refuses a read coarser than the target,
    and that refusal is recorded as a rejection rather than swallowed.
  * THE VALID MASK TRAVELS WITH THE PIXELS. The footprint band (if any) folds
    into it before resampling, and a crop whose valid fraction falls below
    `MIN_VALID_FRACTION` is REJECTED, never padded.
  * A CROP WITH NO RE-FETCH RECORD IS A BUG. The record is validated before
    anything is written, and a missing field raises rather than degrading the
    crop.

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
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image

from data.aerial.corpus.candidate import CropCandidate, _validate_refetch_record
from data.aerial.corpus.plan_pool import PoolEntry
from data.aerial.corpus.tile_cache import (
    DEFAULT_CACHE_BYTES, WHOLE_FILE_RASTER_DRIVERS, CacheStats, NativeReadCache,
    TileWindowError, tile_cache_key, window_native_read,
)
from data.aerial.drivers.raster.footprint import FootprintBandError, split_footprint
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


def _record_to_json(rec: IngestRecord) -> dict:
    d = {f.name: getattr(rec, f.name) for f in dataclasses.fields(rec)}
    d["bbox"] = list(rec.bbox)
    d["centroid_lonlat"] = list(rec.centroid_lonlat)
    d["acquired_start"] = rec.acquired_start.isoformat() if rec.acquired_start else None
    d["acquired_end"] = rec.acquired_end.isoformat() if rec.acquired_end else None
    prov = dataclasses.asdict(rec.provenance)
    prov["native_window"] = list(rec.provenance.native_window)
    prov["transform"] = list(rec.provenance.transform)
    d["provenance"] = prov
    return d


def _record_from_json(d: dict) -> IngestRecord:
    prov = dict(d["provenance"])
    prov["native_window"] = tuple(prov["native_window"])
    prov["transform"] = tuple(prov["transform"])
    return IngestRecord(
        **{**d,
           "bbox": tuple(d["bbox"]),
           "centroid_lonlat": tuple(d["centroid_lonlat"]),
           "acquired_start": date.fromisoformat(d["acquired_start"])
           if d["acquired_start"] else None,
           "acquired_end": date.fromisoformat(d["acquired_end"])
           if d["acquired_end"] else None,
           "provenance": Provenance(**prov)})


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
                          "block": entry.block}, indent=2, sort_keys=True) + "\n"
    _atomic_write(reject_path, lambda p: p.write_text(payload))
    return FetchOutcome(entry.crop_id, "rejected", reason, detail)


def _read_crop(entry: PoolEntry, raster, transport, tile_cache) -> NativeRead:
    """The crop's native pixels, however the route delivers them.

    A range-read driver is asked for the crop window directly. A whole-file
    driver downloads the entire sheet whatever window it is given, so it is
    asked ONCE for the whole tile and the crop is cut out of that read - the
    difference between ~19 GB and ~1 TB for the si_neighbours block.
    """
    if getattr(raster, "name", "") not in WHOLE_FILE_RASTER_DRIVERS:
        return raster.read_native(
            NativeRequest(tile=entry.tile, bbox_native=entry.bbox,
                          delivered_gsd_m=entry.delivered_gsd_m, level=None),
            transport=transport)

    def load():
        return raster.read_native(
            NativeRequest(tile=entry.tile, bbox_native=entry.tile.bbox,
                          delivered_gsd_m=entry.delivered_gsd_m, level=None),
            transport=transport)

    whole = (tile_cache.get_or_load(tile_cache_key(entry), load)
             if tile_cache is not None else load())
    return window_native_read(whole, entry.bbox)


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

    try:
        read = _read_crop(entry, raster, transport, tile_cache)
    except TileWindowError as exc:
        return _reject(entry, reject_path, "tile_window_error", str(exc))
    except Exception as exc:            # noqa: BLE001 - one bad tile must not
        # abort a 85,000-crop run; the reason is persisted and the crop can be
        # retried by deleting its reject sidecar.
        return _reject(entry, reject_path, "read_failed", repr(exc))

    if read.radiometry.bit_depth != SUPPORTED_BIT_DEPTH:
        return _reject(entry, reject_path, "unsupported_bit_depth",
                       f"bit_depth={read.radiometry.bit_depth}; rescaling would be "
                       f"dataset-level radiometric harmonisation (parent §5)")

    try:
        pixels, footprint_valid = split_footprint(read.pixels, entry.declared_bands)
    except FootprintBandError as exc:
        return _reject(entry, reject_path, "band_identity_unresolved", str(exc))

    provenance = dataclasses.replace(
        read.provenance, source_id=entry.source_id, product_id=entry.product_id,
        route_id=entry.route_id, tile_id=entry.tile_id,
        licence_ref=entry.licence_ref, route_rendered=entry.route_rendered,
        delivered_gsd_m=entry.delivered_gsd_m)
    _validate_refetch_record(provenance)

    radiometry = dataclasses.replace(read.radiometry,
                                     band_order=tuple(entry.declared_bands))
    native = NativeRead(pixels=pixels, valid=read.valid & footprint_valid,
                        radiometry=radiometry, provenance=provenance)

    target = grid_for_bbox(entry.crs, entry.bbox, TARGET_GSD_M)
    if (target.width, target.height) != (CROP_PX, CROP_PX):
        return _reject(entry, reject_path, "wrong_crop_size",
                       f"grid is {target.width}x{target.height}, expected "
                       f"{CROP_PX}x{CROP_PX}")
    try:
        result = to_target_grid([native], target)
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
        geometry=entry.geometry)
    write_ingest_record(record, sidecar_path)
    return FetchOutcome(entry.crop_id, "written", record=record)


# ── pool driver ───────────────────────────────────────────────────────────────
# 8 is the measured concurrency knee for OGC routes (Phase 0 throughput
# probes); more connections queue at the server rather than moving more bytes.
DEFAULT_WORKERS = 8


@dataclass(frozen=True)
class FetchReport:
    outcomes: tuple[FetchOutcome, ...]
    records: tuple[IngestRecord, ...]
    written: int
    skipped: int
    rejected: int
    rejections: dict          # reason -> count, for the QC report (§5 invariant 5)
    cache_stats: CacheStats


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
               tile_cache: NativeReadCache | None = None,
               max_cache_bytes: int = DEFAULT_CACHE_BYTES,
               discard_after_group: bool = True) -> FetchReport:
    """Ingest every entry, resumably and in parallel, ONE SOURCE TILE AT A TIME.

    Work is grouped by tile and dispatched per group, not per crop. Every crop
    from a tile is cut from a single read, which is what makes one-fetch-per-
    tile a guarantee rather than a cache-timing gamble: `crop_cells_within`
    only emits cells fully inside a tile, so a crop belongs to exactly one
    tile and no group can steal another's work.

    `discard_after_group` drops a tile as soon as its group is finished, so
    peak memory is bounded by `workers x tile size` (~0.85 GiB at 8 workers on
    SI DOF) rather than by the cache bound. Pass False to keep a cache warm
    across calls - a resumed run, or two products over one sheet.

    Resumability is carried entirely by the per-crop sidecars, so this needs
    no shared mutable state beyond the cache and an interrupted run is
    restarted by calling it again with the same entries.
    """
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    if tile_cache is None:
        tile_cache = NativeReadCache(max_bytes=max_cache_bytes)

    groups: dict[str, list[PoolEntry]] = {}
    for entry in entries:
        groups.setdefault(tile_cache_key(entry), []).append(entry)
    ordered = [(key, sorted(groups[key], key=lambda e: e.crop_id))
               for key in sorted(groups)]

    def one_group(item) -> list[FetchOutcome]:
        key, group = item
        # One driver pair per tile, not per crop: a rasterio handle and an
        # HTTP session are not safe to share across threads, but a group runs
        # entirely in one thread.
        raster, transport = driver_for(group[0])
        try:
            return [fetch_crop(entry, raster=raster, transport=transport,
                               out_root=out_root, tile_cache=tile_cache)
                    for entry in group]
        finally:
            if discard_after_group:
                tile_cache.discard(key)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        outcomes = [o for chunk in pool.map(one_group, ordered) for o in chunk]

    outcomes.sort(key=lambda o: o.crop_id)
    rejections = Counter(o.reason for o in outcomes if o.status == "rejected")
    return FetchReport(
        outcomes=tuple(outcomes),
        records=tuple(o.record for o in outcomes if o.record is not None),
        written=sum(1 for o in outcomes if o.status == "written"),
        skipped=sum(1 for o in outcomes if o.status == "skipped"),
        rejected=sum(1 for o in outcomes if o.status == "rejected"),
        rejections=dict(rejections),
        cache_stats=tile_cache.stats)
