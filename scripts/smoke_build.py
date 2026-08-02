#!/usr/bin/env python
"""End-to-end smoke build of the aerial corpus against LIVE endpoints.

    python scripts/smoke_build.py --limit 200 --out data/aerial/corpus_smoke

Runs the whole pipeline once, at a size a person can wait for, over all eight
`gate.release_ready` products:

    discovery -> plan_pool -> fetch -> QC -> dedup -> candidates.parquet
              -> WorldCover cover labels -> RemoteCLIP scene labels
              -> season -> allocate -> splits -> CCR -> package

Nothing here is a substitute for any pipeline stage: every stage is the real
module, called the way the 50k run will call it. What this script owns is the
three things the pipeline deliberately does NOT own - which ground to ask for
(AOIs), how to drive each discovery driver, and how to build each route's
raster driver - plus the measurement harness that answers the questions the
run exists to answer.

SPLITTING THE RUN ACROSS TWO MACHINES
-------------------------------------
The pipeline above is one process by default, but it does not have to be. This
cluster's compute nodes reach IPv4-only hosts only through an institutional
proxy and its login nodes have direct egress but no GPU, and half the sources
are IPv4-only, NAIP among them. So the network stage and the CPU/GPU stages can
be run separately, at one barrier - after the fetch:

    login node    python scripts/smoke_build.py --out X --stop-after fetch
    compute node  python scripts/smoke_build.py --out X --resume-fetched

The first writes the crops, `pool.json`, and its reports; the second skips
discovery entirely and works the PERSISTED pool. It must: discovery is itself a
network call, and the two machines' discovery can legitimately disagree, so a
rebuilt pool could ask for crops the fetch never fetched. The resume also
refuses to start over an incomplete fetch, because a crop the resuming machine
cannot reach fails as `read_failed` and is persisted as a `.reject.json`, which
retires it for good - see `--allow-incomplete`.

WHY THE RASTER DRIVERS ARE BUILT HERE (finding, not a shortcut)
--------------------------------------------------------------
`corpus.fetch.registry_driver_factory` is `run_ingest`'s default, and it
builds every raster driver from `route.raster` alone. `sources.schema.Raster`
carries only `driver`, `level` and `overview_fidelity`, so five of the eight
release-ready routes come back unusable from it:

    si_dof/jv_download_dof   GeoTiffFileRaster with no http_method / post_body_keys
    es_pnoa/ign_wms          WmsGetMapRaster  with layer=""
    it_fvg/irdat_wms         WmsGetMapRaster  with layer=""
    nl_pdok/pdok_wmts_rd     WmtsTileRaster   with template="", matrix=None
    (and every discovery driver needs parameters the registry has no field for)

Those parameters exist, are measured, and are already written down - in each
route's `data/aerial/probe/measure_*.py`. So this script builds each raster
driver by calling that harness's OWN factory (`measure_*.raster_driver()` /
`_reader()`), which itself goes through `drivers.registry.raster_for_route`
and cross-checks the registry. That keeps the smoke build and the probes from
drifting, and it keeps the finding visible: the registry cannot yet describe
a route well enough to open it, and the 50k run needs that gap closed.

MEASUREMENT
-----------
Every read is metered (`_Meter`): count, wall seconds, decoded native bytes,
and on-wire bytes wherever the bytes pass through Python. COG reads go
through GDAL's own HTTP stack via /vsicurl and are invisible to a Python
transport, so `--calibrate` additionally performs ONE serial, representative
crop read per product bracketed by process-level network counters, which is
where the per-crop wire figure for the COG routes comes from.
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import math
import os
import signal
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pyproj import Transformer                                    # noqa: E402

from data.aerial.corpus.lattice import (                          # noqa: E402
    CROP_SIZE_M, cell_bbox, cell_for_point,
)
from data.aerial.corpus.stall import Progress, is_stalled         # noqa: E402
from data.aerial.types import SourceTile                          # noqa: E402

DEFAULT_OUT = REPO_ROOT / "data/aerial/corpus_smoke"
REGISTRY_PATH = REPO_ROOT / "data/aerial/sources/registry.yaml"
PROBES_PATH = REPO_ROOT / "data/aerial/sources/probes"
LICENCES_PATH = REPO_ROOT / "data/aerial/sources/licences"
DEFAULT_SEED = 20260730


# --- metering ---------------------------------------------------------------
class _Meter:
    """Per-(source, product) read counters, safe across the fetch pool's
    threads. `wire_bytes` is only ever incremented with bytes this process
    actually counted; a route whose bytes move inside GDAL contributes 0 and
    is reported as unmeasured rather than as free."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.stats: dict[str, dict] = {}

    def record(self, key: str, *, seconds: float, decoded_bytes: int,
               wire_bytes: int | None, ok: bool) -> None:
        with self._lock:
            s = self.stats.setdefault(key, {
                "reads": 0, "read_failures": 0, "seconds": 0.0,
                "decoded_bytes": 0, "wire_bytes": 0, "wire_bytes_measured": False})
            s["reads"] += 1
            if not ok:
                s["read_failures"] += 1
            s["seconds"] += seconds
            s["decoded_bytes"] += decoded_bytes
            if wire_bytes is not None:
                s["wire_bytes"] += wire_bytes
                s["wire_bytes_measured"] = True

    def add_transport_bytes(self, key: str, n: int) -> None:
        with self._lock:
            s = self.stats.setdefault(key, {
                "reads": 0, "read_failures": 0, "seconds": 0.0,
                "decoded_bytes": 0, "wire_bytes": 0, "wire_bytes_measured": False})
            s["wire_bytes"] += n
            s["wire_bytes_measured"] = True


class _MeteredTransport:
    """`HttpsTransport` that counts the bytes it returns.

    Only helps for routes whose bytes travel through Python: WMS GetMap and
    WMTS tiles. A COG read calls `open_path` and then hands the URL to GDAL,
    so nothing passes through `get` at all - which is exactly why
    `--calibrate` exists.
    """

    name = "https"

    def __init__(self, inner, meter: _Meter, key: str) -> None:
        self._inner = inner
        self._meter = meter
        self._key = key
        self.host_pin = inner.host_pin

    def get(self, href, *, byte_range=None, timeout=60.0):
        blob = self._inner.get(href, byte_range=byte_range, timeout=timeout)
        self._meter.add_transport_bytes(self._key, len(blob))
        return blob

    def open_path(self, href):
        return self._inner.open_path(href)

    def gdal_env(self):
        return self._inner.gdal_env()


class _MeteredRaster:
    """Times every `read_native` and records what it produced.

    `name` is forwarded because `corpus.fetch._read_crop` keys the
    one-fetch-per-tile whole-file path on `raster.name`; a wrapper that hid it
    would silently turn SI DOF's 113 MB sheet into one download PER CROP.
    """

    def __init__(self, inner, meter: _Meter, key: str) -> None:
        self._inner = inner
        self._meter = meter
        self._key = key
        self.name = getattr(inner, "name", "")

    def read_native(self, req, *, transport):
        t0 = time.monotonic()
        try:
            read = self._inner.read_native(req, transport=transport)
        except BaseException:
            self._meter.record(self._key, seconds=time.monotonic() - t0,
                               decoded_bytes=0, wire_bytes=None, ok=False)
            raise
        last = getattr(self._inner, "last_fetch", None)
        wire = last.get("bytes") if isinstance(last, dict) else None
        self._meter.record(self._key, seconds=time.monotonic() - t0,
                           decoded_bytes=int(read.pixels.nbytes),
                           wire_bytes=wire, ok=True)
        return read


# --- the eight products -----------------------------------------------------
def _box(lon: float, lat: float, half_deg: float) -> tuple[float, float, float, float]:
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


@dataclass(frozen=True)
class SourcePlan:
    """Everything the pipeline cannot get from the registry.

    `aois` are named WGS84 boxes. For a route with real discovery they are
    search extents; for a rendered route (WMS/WMTS), which has no item index
    to search, they seed SYNTHETIC source tiles - see `synth_epsg`.
    """
    source_id: str
    product_id: str
    aois: dict[str, tuple[float, float, float, float]]
    raster: Callable[[], object]
    discovery: Callable[[], object] | None = None
    vintage: tuple[int, int] | None = None
    tiles_per_aoi: int = 8
    # Rendered routes: a WMS/WMTS layer has no tile index, so the "source
    # tile" is a window the harness chooses. Snapped to the crop lattice in
    # the route's own CRS and sized `synth_cells` x `synth_cells` crop cells,
    # so no synthetic tile can ever be smaller than a crop.
    synth_epsg: int | None = None
    synth_cells: int = 2
    synth_gsd_m: float = 0.0
    synth_acquired_precision: str = "range"
    synth_href: str = ""
    notes: str = ""

    @property
    def key(self) -> str:
        return f"{self.source_id}/{self.product_id}"


def _synth_tiles(plan: SourcePlan) -> list[SourceTile]:
    """One lattice-aligned source tile per AOI, in the route's native CRS."""
    crs = f"EPSG:{plan.synth_epsg}"
    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    span = plan.synth_cells * CROP_SIZE_M
    out: list[SourceTile] = []
    for name, (w, s, e, n) in plan.aois.items():
        x, y = tr.transform((w + e) / 2.0, (s + n) / 2.0)
        cell = cell_for_point(crs, x, y, CROP_SIZE_M)
        xmin, ymin, _, _ = cell_bbox(cell)
        out.append(SourceTile(
            source_id=plan.source_id, product_id=plan.product_id,
            tile_id=f"synth_{name}", bbox=(xmin, ymin, xmin + span, ymin + span),
            tile_crs=crs, native_gsd_m=plan.synth_gsd_m,
            acquired_start=None, acquired_end=None,
            acquired_precision=plan.synth_acquired_precision, href=plan.synth_href))
    return out


def build_plans() -> list[SourcePlan]:
    """The eight release-ready products, each driven exactly as its probe
    harness drives it. Endpoints, collections, asset keys, layer names and
    tile matrices are IMPORTED from the probe modules, never restated here, so
    a probe correction reaches the smoke build automatically."""
    from data.aerial.drivers.discovery.stac import StacDiscovery
    from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
    from data.aerial.probe import (
        measure_es_pnoa as m_es, measure_it_fvg as m_it, measure_naip_pc as m_naip,
        measure_niedersachsen as m_de, measure_nl_pdok as m_nl,
        measure_nz_linz as m_nz, measure_si_dof_native as m_si,
        measure_swisstopo as m_ch,
    )

    return [
        # --- si_neighbours ---------------------------------------------------
        SourcePlan(
            source_id=m_si.SOURCE_ID, product_id=m_si.PRODUCT_ID,
            # Six Slovenian statistical regions. The §7.2 survey cap is
            # (product x region x year), and DOF050 is one nationwide survey
            # per year, so a single region would cap this product at 15% of
            # the block pool however many sheets were discovered.
            aois={"osrednjeslovenska": _box(14.5058, 46.0569, 0.010),
                  "podravska": _box(15.6459, 46.5547, 0.010),
                  "savinjska": _box(15.2675, 46.2311, 0.010),
                  "gorenjska": _box(14.3554, 46.2389, 0.010),
                  "obalno_kraska": _box(13.7290, 45.5469, 0.010),
                  "pomurska": _box(16.1661, 46.6625, 0.010)},
            discovery=m_si._driver, raster=m_si.raster_driver, tiles_per_aoi=4,
            notes="WFS sheet index; whole-file 113 MB GeoTIFF per sheet over a POST body."),
        SourcePlan(
            source_id=m_ch.SOURCE_ID, product_id=m_ch.PRODUCT_ID,
            aois={n: _box(lon, lat, 0.010) for n, (lat, lon) in m_ch.AOIS.items()},
            discovery=lambda: StacItemsDiscovery(
                endpoint=m_ch.ENDPOINT, collection=m_ch.COLLECTION,
                source_id=m_ch.SOURCE_ID, product_id=m_ch.PRODUCT_ID,
                asset_gsd_m=m_ch.ASSET_GSD_M),
            raster=m_ch.raster_driver, tiles_per_aoi=12,
            notes="1 km items against a 1024 m crop cell - see the report."),
        SourcePlan(
            source_id=m_it.SOURCE_ID, product_id=m_it.PRODUCT_ID,
            aois={n: _box(lon, lat, 0.006) for n, (lat, lon) in m_it.AOIS.items()},
            raster=lambda: _wms_reader(m_it), synth_epsg=32633,
            synth_gsd_m=m_it.NATIVE_GSD_M, synth_acquired_precision="range",
            synth_href=m_it.ENDPOINT,
            notes="Rendered WMS; no item index, so tiles are lattice-aligned windows."),

        # --- eu_rest ---------------------------------------------------------
        SourcePlan(
            source_id=m_de.SOURCE_ID, product_id=m_de.PRODUCT_ID,
            aois={n: _box(lon, lat, 0.020) for n, (lat, lon) in m_de.AOIS.items()},
            discovery=lambda: StacItemsDiscovery(
                endpoint=m_de.ENDPOINT, collection=m_de.COLLECTION,
                source_id=m_de.SOURCE_ID, product_id=m_de.PRODUCT_ID,
                asset_key=m_de.ASSET_KEY, gsd_property=m_de.GSD_PROPERTY,
                gsd_property_scale=m_de.GSD_PROPERTY_SCALE,
                # DOP20 items publish no proj:epsg; the registry's own notes
                # record the native CRS. Without this the product pools zero.
                tile_epsg=25832),
            raster=m_de.raster_driver, tiles_per_aoi=10,
            notes="STAC items carry no proj:epsg; native EPSG:25832 declared by the caller."),
        SourcePlan(
            source_id=m_es.SOURCE_ID, product_id=m_es.PRODUCT_ID,
            aois={n: _box(lon, lat, 0.006) for n, (lat, lon, _e) in m_es.AOIS.items()},
            raster=lambda: _wms_reader(m_es), synth_epsg=None,
            synth_gsd_m=m_es.NATIVE_GSD_MAX_M, synth_acquired_precision="month",
            synth_href=m_es.ENDPOINT,
            notes="Rendered WMS; each AOI carries its own UTM zone (25829-25831)."),
        SourcePlan(
            source_id=m_nl.SOURCE_ID, product_id=m_nl.PRODUCT_ID,
            aois={n: _rd_box(x, y) for n, (x, y) in m_nl.AOIS.items()},
            raster=m_nl._reader, synth_epsg=28992,
            synth_gsd_m=m_nl.NATIVE_GSD_M, synth_acquired_precision="year",
            synth_href=m_nl.TEMPLATE,
            notes="Rendered WMTS on the native RD matrix; 256 px tiles, level 13."),

        # --- naip ------------------------------------------------------------
        SourcePlan(
            source_id=m_naip.SOURCE_ID, product_id=m_naip.PRODUCT_ID,
            # Eight states: `admin_region` for NAIP decodes from the item id,
            # and the §7.2 survey cap is (product x state x year).
            aois={"ca_fresno": _box(-119.7871, 36.7378, 0.030),
                  "ia_des_moines": _box(-93.6250, 41.5868, 0.030),
                  "me_portland": _box(-70.2568, 43.6591, 0.030),
                  "tx_austin": _box(-97.7431, 30.2672, 0.030),
                  "wa_spokane": _box(-117.4260, 47.6588, 0.030),
                  "fl_orlando": _box(-81.3792, 28.5383, 0.030),
                  "co_boulder": _box(-105.2705, 40.0150, 0.030),
                  "ny_ithaca": _box(-76.5019, 42.4440, 0.030)},
            discovery=lambda: StacDiscovery(
                endpoint=m_naip.ENDPOINT, collections=[m_naip.COLLECTION],
                source_id=m_naip.SOURCE_ID, product_id=m_naip.PRODUCT_ID,
                asset_key=m_naip.ASSET_KEY),
            vintage=(2021, 2024), raster=m_naip.raster_driver, tiles_per_aoi=8,
            notes="STAC /search on the Planetary Computer; anonymous blob COGs."),

        # --- southern --------------------------------------------------------
        SourcePlan(
            source_id=m_nz.SOURCE_ID, product_id=m_nz.PRODUCT_ID,
            # The probe's own AOIs, widened to cover the first TWO ROWS of
            # each survey's item grid rather than one footprint. A static
            # catalog costs one HTTP request per item and `search` cannot
            # prune before fetching, so every item the box misses is a second
            # of wall clock: measured 2026-07-30, a box covering only the
            # first row answered 4 of 6 requested tiles in 30 fetches and then
            # walked the rest of the 2,105-item collection for the other two.
            # Items are laid out row-major west to east, then south.
            aois={"fiordland_cb08": (167.884, -44.692, 168.010, -44.624),
                  "canterbury_bs24": (172.622, -42.082, 172.740, -42.015)},
            discovery=lambda: _nz_driver(m_nz), raster=m_nz.raster_driver,
            tiles_per_aoi=6,
            notes=("Static STAC catalog: one HTTP request per item and no "
                   "spatial index, so discovery is the dominant cost on this "
                   "route, not the pixels.")),
    ]


def _rd_box(x: float, y: float, half_m: float = 600.0):
    """WGS84 box around an EPSG:28992 point. PDOK's AOIs are given in RD
    metres because that is the CRS the whole route works in."""
    tr = Transformer.from_crs("EPSG:28992", "EPSG:4326", always_xy=True)
    w, s = tr.transform(x - half_m, y - half_m)
    e, n = tr.transform(x + half_m, y + half_m)
    return (w, s, e, n)


def _wms_reader(module):
    """A WMS route's raster driver, built through the sanctioned factory with
    the layer/format the module measured. `raster_for_route` threads the
    product's declared bands in; the registry has no field for the rest."""
    from data.aerial.drivers.registry import raster_for_route
    from data.aerial.sources.loader import load_registry

    registry = load_registry(REGISTRY_PATH)
    source = next(s for s in registry.sources if s.id == module.SOURCE_ID)
    product = next(p for p in source.products if p.id == module.PRODUCT_ID)
    route = next(r for r in product.access_routes if r.id == module.ROUTE_ID)
    return raster_for_route(product, route, layer=module.LAYER,
                            version=module.WMS_VERSION,
                            image_format=module.IMAGE_FORMAT)


def _nz_driver(module):
    d = module._driver()
    # No nz-imagery item or asset declares proj:epsg, although every
    # collection href encodes it (.../rgb/2193/collection.json). Without a
    # declared CRS every LINZ tile stays in EPSG:4326 and pools zero crops.
    d.tile_epsg = int(module.TILE_CRS.split(":")[1])
    return d


def _es_tiles(plan: SourcePlan) -> list[SourceTile]:
    """PNOA spans four UTM zones and each AOI names its own, so its synthetic
    tiles cannot share one CRS the way FVG's and PDOK's can."""
    from data.aerial.probe import measure_es_pnoa as m_es

    out: list[SourceTile] = []
    for name, (lat, lon, epsg) in m_es.AOIS.items():
        one = SourcePlan(**{**plan.__dict__, "aois": {name: _box(lon, lat, 0.006)},
                            "synth_epsg": epsg})
        out.extend(_synth_tiles(one))
    return out


# --- stage 1: discovery -----------------------------------------------------
def discover(plans: Sequence[SourcePlan], report: dict) -> dict:
    tiles_by_product: dict[tuple[str, str], list[SourceTile]] = {}
    for plan in plans:
        t0 = time.monotonic()
        entry = {"aois": len(plan.aois), "tiles": 0, "seconds": 0.0,
                 "per_aoi": {}, "error": None, "notes": plan.notes,
                 "synthetic": plan.discovery is None}
        try:
            if plan.discovery is None:
                tiles = (_es_tiles(plan) if plan.source_id == "es_pnoa"
                         else _synth_tiles(plan))
                entry["per_aoi"] = {t.tile_id: 1 for t in tiles}
            else:
                driver = plan.discovery()
                tiles = []
                seen: set[str] = set()
                for name, aoi in plan.aois.items():
                    found = driver.search(aoi, vintage=plan.vintage,
                                          limit=plan.tiles_per_aoi)
                    fresh = [t for t in found if t.tile_id not in seen]
                    seen.update(t.tile_id for t in fresh)
                    entry["per_aoi"][name] = len(fresh)
                    tiles.extend(fresh)
            tiles_by_product[(plan.source_id, plan.product_id)] = tiles
            entry["tiles"] = len(tiles)
            entry["sample"] = [
                {"tile_id": t.tile_id, "crs": t.tile_crs,
                 "width_m": round(t.bbox[2] - t.bbox[0], 1),
                 "height_m": round(t.bbox[3] - t.bbox[1], 1),
                 "native_gsd_m": t.native_gsd_m,
                 "acquired": [str(t.acquired_start), str(t.acquired_end),
                              t.acquired_precision]}
                for t in tiles[:2]]
        except Exception:
            entry["error"] = traceback.format_exc()
            tiles_by_product[(plan.source_id, plan.product_id)] = []
        entry["seconds"] = round(time.monotonic() - t0, 2)
        report[plan.key] = entry
        print(f"  discovery {plan.key:34s} {entry['tiles']:4d} tiles "
              f"{entry['seconds']:7.1f}s{' ERROR' if entry['error'] else ''}", flush=True)
    return tiles_by_product


# --- stage 2: ingest --------------------------------------------------------
def smoke_driver_factory(plans: Sequence[SourcePlan], registry, meter: _Meter):
    """Per-entry (raster, transport), metered, built the way the probes build
    them. See the module docstring for why this replaces the registry-only
    `corpus.fetch.registry_driver_factory` here."""
    from data.aerial.drivers.registry import get_driver
    from data.aerial.sources.loader import iter_routes

    builders = {(p.source_id, p.product_id): p.raster for p in plans}
    routes = {(s.id, p.id, r.id): r for s, p, r in iter_routes(registry)}

    def factory(entry):
        key = f"{entry.source_id}/{entry.product_id}"
        raster = builders[(entry.source_id, entry.product_id)]()
        route = routes[(entry.source_id, entry.product_id, entry.route_id)]
        transport = get_driver("transport", route.transport.driver,
                               host_pin=route.transport.host_pin)
        return (_MeteredRaster(raster, meter, key),
                _MeteredTransport(transport, meter, key))

    return factory


# --- stage 3: cover labels --------------------------------------------------
def cover_labels(candidates, report: dict, *,
                 timeout_s: float | None = None,
                 stall_limit: int | None = None) -> dict:
    """One ESA WorldCover window per crop, read anonymously over /vsis3.

    Windowed, not whole-tile: a WorldCover 3-degree tile is ~36000 x 36000
    uint8 and there is no reason to hold one in memory for a 1 km crop.

    Both the Env and the loop are `label_cover`'s now. This function used to
    build its own `rasterio.Env` with no GDAL timeouts in it, and read every
    window in a bare serial loop; measured 2026-08-01 that wedged a full-scale
    run in this stage for 5 h 24 m after fetch had come through cleanly. See
    `label_cover.worldcover_gdal_env` and `label_cover.label_crops` for the
    bounds and for what a crop that loses its label costs.

    `timeout_s` and `stall_limit` exist so a test can drive those bounds; a run
    takes the module's defaults. `None` here means "the default", NOT
    "unbounded" - there is deliberately no way to switch the bound off from
    this stage.
    """
    import rasterio
    from data.aerial.corpus.label_cover import (
        COVER_READ_TIMEOUT_S, COVER_STALL_LIMIT, WORLDCOVER_BUCKET,
        label_crops, worldcover_gdal_env,
    )

    t0 = time.monotonic()
    with rasterio.Env(**worldcover_gdal_env()):
        def opener(key: str):
            return rasterio.open(f"/vsis3/{WORLDCOVER_BUCKET}/{key}")

        result = label_crops(
            candidates, open_dataset=opener,
            timeout_s=COVER_READ_TIMEOUT_S if timeout_s is None else timeout_s,
            stall_limit=COVER_STALL_LIMIT if stall_limit is None else stall_limit)
    out = result.labels
    report["cover"] = {
        "labelled": len(out), "failed": len(result.failures),
        "seconds": round(time.monotonic() - t0, 1),
        "unusable": sum(1 for v in out.values() if not v.usable),
        "transition": sum(1 for v in out.values() if v.is_transition),
        # The liveness fields, the way the fetch stage reports its own: how
        # many reads stalled, and how many crops were shed once the endpoint
        # had clearly stopped answering. `failed` alone cannot tell a dead
        # bucket from a few crops on a tile boundary.
        "read_timeouts": result.timeouts,
        "abandoned": result.abandoned,
        "failure_reasons": _counter(v.split(":")[0]
                                    for v in result.failures.values()),
        "failure_sample": dict(list(result.failures.items())[:5]),
    }
    return out


# --- stage 4: scene labels --------------------------------------------------
def scene_labels(candidates, cover, out_root: Path, report: dict,
                 device: str | None = None):
    """RemoteCLIP zero-shot over the ten scene families, LED by WorldCover:
    the measured cover proportions decide which families a crop may belong to
    and the encoder chooses among those. Downloads the ungated checkpoint from
    HuggingFace.

    The report separates the two sources on purpose. `families` is what the
    rule decided; `encoder_families` is what the encoder alone would have said
    over all ten; `encoder_agreement` is how often they coincide. The 2026-07-31
    run, which ran the encoder alone and let WorldCover only veto it, put 59 of
    189 crops in `transport` (5% share) and 0 in `agriculture` (22% share) and
    nothing in the report showed that anything was wrong. A run that now
    reports 100% agreement, or 0%, is reporting a broken pipeline.

    Every model id this stage reports comes off the load receipt, so the
    report can only name a checkpoint that was read, verified and applied.
    A load that cannot prove itself raises `RemoteCLIPLoadError` and takes
    the run down - labelling with a random backbone is worse than not
    labelling, because the labels look exactly like real ones.

    `device` picks where inference runs (design D4): serial CPU inference is
    0.65 s/crop, 45 h at 250 000 crops, against idle A100s. `None` auto-
    selects cuda when available; an explicit value is honoured verbatim and
    never silently downgraded, because GPU float kernels differ from CPU in
    the last few decimals and a run meant to be reproducible on one device
    must not quietly produce the other's numbers.
    """
    from huggingface_hub import hf_hub_download
    from data.aerial.corpus.label_scene import (
        DEFAULT_ARCH, REMOTECLIP_FILES, REMOTECLIP_REPO, family_posterior,
        image_embeddings, load_family_table, load_remoteclip,
        scene_label, select_device, text_embeddings,
    )

    resolved_device = select_device(device)
    table = load_family_table()
    t0 = time.monotonic()
    checkpoint = hf_hub_download(repo_id=REMOTECLIP_REPO,
                                 filename=REMOTECLIP_FILES[DEFAULT_ARCH])
    clip = load_remoteclip(Path(checkpoint), device=resolved_device)
    load_seconds = round(time.monotonic() - t0, 1)
    text = text_embeddings(clip.model, clip.tokenizer, table, device=resolved_device)
    rows = [c for c in candidates if c.crop_id in cover]
    paths = [out_root / c.png_path for c in rows]
    images = (image_embeddings(clip.model, clip.preprocess, paths,
                               device=resolved_device) if paths else [])
    labels = {}
    for c, emb in zip(rows, images):
        labels[c.crop_id] = scene_label(
            c.crop_id, family_posterior(emb, text), cover[c.crop_id], table,
            model_id=clip.model_id)
    agree = sum(1 for v in labels.values() if v.encoder_agrees)
    report["scene"] = {
        "labelled": len(labels), "seconds": round(time.monotonic() - t0, 1),
        "load_seconds": load_seconds,
        "model_id": clip.model_id,
        "arch": clip.arch,
        "device": resolved_device,
        "table_version": table.version,
        "checkpoint_sha256": clip.checkpoint_sha256,
        "tensors_loaded": clip.tensors_loaded,
        "parameters_loaded": clip.parameters_loaded,
        "disputed": sum(1 for v in labels.values() if v.disputed),
        "dispute_reasons": _counter(
            v.dispute_reason.split(":")[0] for v in labels.values() if v.disputed),
        # the rule's answer, the encoder's own answer, and how often they
        # differ - design D5's two sources, still both measured
        "families": _counter(v.primary_family or "family_disputed"
                             for v in labels.values()),
        "encoder_families": _counter(v.encoder_top1_family
                                     for v in labels.values()),
        "encoder_agreement": round(agree / len(labels), 4) if labels else None,
        # how much room the measured cover actually left the encoder
        "admissible_set_size": _counter(len(v.admissible_families)
                                        for v in labels.values()),
    }
    return labels, table


def _counter(values) -> dict:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


# --- stage 6: per-source wire-byte calibration ------------------------------
def calibrate(plans: Sequence[SourcePlan], tiles_by_product, report: dict) -> None:
    """One serial crop read per product, bracketed by process-level network
    counters. This is the only way to attribute on-wire bytes to a COG route:
    those bytes move inside GDAL's curl, not through any Python transport."""
    try:
        import psutil
    except ImportError:
        report["calibration"] = {"error": "psutil not installed; wire bytes for the "
                                          "COG routes are unmeasured"}
        return
    from data.aerial.corpus.lattice import crop_cells_within
    from data.aerial.drivers.registry import get_driver
    from data.aerial.sources.loader import iter_routes, load_registry
    from data.aerial.types import NativeRequest

    registry = load_registry(REGISTRY_PATH)
    routes = {(s.id, p.id, r.id): r for s, p, r in iter_routes(registry)}
    out: dict = {}
    for plan in plans:
        tiles = tiles_by_product.get((plan.source_id, plan.product_id), [])
        cell = None
        tile = None
        for t in tiles:
            cells = crop_cells_within(t.tile_crs, t.bbox)
            if cells:
                tile, cell = t, cells[0]
                break
        if cell is None:
            out[plan.key] = {"skipped": "no tile with a whole crop cell"}
            continue
        route = next(r for (s, p, rid), r in routes.items()
                     if (s, p) == (plan.source_id, plan.product_id)
                     and r.preference == min(
                         rr.preference for (ss, pp, _), rr in routes.items()
                         if (ss, pp) == (plan.source_id, plan.product_id)))
        raster = plan.raster()
        transport = get_driver("transport", route.transport.driver,
                               host_pin=route.transport.host_pin)
        bbox = cell_bbox(cell)
        req = NativeRequest(tile=tile, bbox_native=bbox,
                            delivered_gsd_m=route.delivered_gsd_m, level=None)
        before = psutil.net_io_counters().bytes_recv
        t0 = time.monotonic()
        try:
            read = raster.read_native(req, transport=transport)
            entry = {"ok": True, "pixels": list(read.pixels.shape)}
        except Exception as exc:                                  # noqa: BLE001
            entry = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}"}
        entry["seconds"] = round(time.monotonic() - t0, 2)
        entry["wire_bytes"] = int(psutil.net_io_counters().bytes_recv - before)
        entry["delivered_gsd_m"] = route.delivered_gsd_m
        entry["route_id"] = route.id
        out[plan.key] = entry
        print(f"  calibrate {plan.key:34s} {entry['wire_bytes']/1e6:9.2f} MB "
              f"{entry['seconds']:7.2f}s {'ok' if entry.get('ok') else 'FAILED'}",
              flush=True)
    report["calibration"] = out


# --- dedup measurement ------------------------------------------------------
def dedup_measurements(candidates, out_root: Path, report: dict, *,
                       sample: int = 2000, seed: int = 20260731) -> None:
    """The pHash and embedding-cosine distributions on REAL pixels.

    Both thresholds were set on synthetic rasters. This reports what the
    corpus's own crops actually do: the near-neighbour distance distribution
    for pHash, and the same-vs-different-ground cosine separation for the
    default embedding. Nothing here changes a threshold; it measures one.
    """
    import numpy as np
    import random
    from data.aerial.corpus.dedup import (
        EMBED_COSINE_THRESHOLD, PHASH_MAX_DISTANCE, cosine, default_embedding,
        hamming, phash_for, png_loader,
    )

    # One row per FILE. The first live run reported a minimum pHash distance of
    # 0 over 300 pairs, which read as a duplicate the geographic stage had
    # missed; it was neither. 25 passing rows referred to only 17 files - the
    # ingest emits some crops twice, and names a PNG after its lattice cell
    # only, so two vintages of one cell share a path - and all 8 zero-distance
    # pairs were a file compared with ITSELF. Measuring per row rather than per
    # file makes the distribution's left tail an artefact of the candidate list.
    seen: dict[str, object] = {}
    for c in candidates:
        if c.qc_status == "pass":
            seen.setdefault(c.png_path, c)
    rows = list(seen.values())
    collapsed = sum(1 for c in candidates if c.qc_status == "pass") - len(rows)

    # All pairs is the point of this measurement and also its limit: 250k crops
    # is 31 billion pairs. A seeded sample keeps the distribution meaningful and
    # the run finite. The existing dedup_gaps caveat already warns this sample is
    # small and geographically clustered; recording the seed makes it auditable.
    population = len(rows)
    if population > sample:
        rows = random.Random(seed).sample(rows, sample)

    if len(rows) < 2:
        report["dedup_measurement"] = {"error": f"only {len(rows)} passing crops"}
        return
    loader = png_loader(out_root)
    hashes, embeds = {}, {}
    for c in rows:
        rgb = loader(c)
        # keyed on the PATH, not the crop id: a crop id is unique per lattice
        # cell, not per file, so keying on it silently drops crops
        hashes[c.png_path] = phash_for(rgb)
        embeds[c.png_path] = default_embedding(rgb)

    ids = [c.png_path for c in rows]
    by_id = {c.png_path: c for c in rows}
    ham, cos_same_source, cos_cross_source = [], [], []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            ham.append(hamming(hashes[a], hashes[b]))
            cs = cosine(embeds[a], embeds[b])
            (cos_same_source if by_id[a].source_id == by_id[b].source_id
             else cos_cross_source).append(cs)

    def q(values, name):
        arr = np.asarray(values, float)
        if not arr.size:
            return {"n": 0}
        return {"n": int(arr.size), "min": round(float(arr.min()), 4),
                "p01": round(float(np.percentile(arr, 1)), 4),
                "p05": round(float(np.percentile(arr, 5)), 4),
                "median": round(float(np.median(arr)), 4),
                "p95": round(float(np.percentile(arr, 95)), 4),
                "max": round(float(arr.max()), 4), "what": name}

    report["dedup_measurement"] = {
        "crops_compared": len(rows),
        # rows that named a file another row had already named; not pairs
        "duplicate_rows_collapsed": collapsed,
        "phash_hamming": q(ham, "pairwise pHash Hamming distance, all pairs"),
        "phash_threshold": PHASH_MAX_DISTANCE,
        "phash_pairs_at_or_below_threshold": int(
            sum(1 for d in ham if d <= PHASH_MAX_DISTANCE)),
        "embed_cosine_same_source": q(cos_same_source, "cosine, same source"),
        "embed_cosine_cross_source": q(cos_cross_source, "cosine, different sources"),
        "embed_threshold": EMBED_COSINE_THRESHOLD,
        "embed_pairs_at_or_above_threshold": int(
            sum(1 for v in cos_same_source + cos_cross_source
                if v >= EMBED_COSINE_THRESHOLD)),
        "sample_seed": seed,
        "sampled_from": population,
    }


# --- main -------------------------------------------------------------------
def _install_stall_watchdog(out_root: Path, stall_seconds: int = 900) -> None:
    """Dump every thread's stack when the run stops producing crops.

    A live run wedged on 2026-07-31 with 0% CPU, zero disk I/O and 83 sleeping
    threads, and ptrace was not permitted, so no stack could be taken from
    outside - the cause had to be inferred. That must not repeat: the process
    now dumps its own stacks, and answers SIGUSR1 on demand.

    This only reports. It does not kill the run, because a slow source and a
    hung one look identical for the first few minutes and killing a healthy
    slow read would be worse than waiting.

    Progress is "crops OR CPU", not "crops" - see corpus/stall.py. Crop count
    alone flagged a stall during the 522 s labelling stage, which writes no
    crops and was working perfectly.
    """
    faulthandler.enable()
    if hasattr(signal, "SIGUSR1"):
        # chain=False is load-bearing: chain=True re-raises to the PREVIOUS
        # handler, which for SIGUSR1 is SIG_DFL, and the default action for
        # SIGUSR1 is to TERMINATE the process. Registered with chain=True on
        # 2026-07-31, every stack dump killed the run it was diagnosing - the
        # log ended cleanly at the dump with no traceback, which read exactly
        # like a silent crash.
        faulthandler.register(signal.SIGUSR1, all_threads=True, chain=False)

    def crops() -> int:
        return sum(1 for p in out_root.rglob("*.png") if not p.name.endswith(".valid.png"))

    def cpu_seconds() -> float:
        t = os.times()
        return t.user + t.system

    def watch() -> None:
        prev, since = Progress(crops=-1, cpu_seconds=0.0), time.monotonic()
        while True:
            time.sleep(60)
            try:
                now = Progress(crops=crops(), cpu_seconds=cpu_seconds())
            except OSError:
                continue
            if not is_stalled(prev, now):
                prev, since = now, time.monotonic()
                continue
            prev = now
            idle = time.monotonic() - since
            if idle >= stall_seconds:
                print(f"\n=== STALL: {now.crops} crops and no CPU for "
                      f"{idle/60:.0f} min; dumping all thread stacks ===", flush=True)
                faulthandler.dump_traceback(all_threads=True)
                since = time.monotonic()   # re-arm rather than spam

    threading.Thread(target=watch, name="stall-watchdog", daemon=True).start()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limit", type=int, default=200,
                        help="shipped-crop target; the pool is over-built 1.7x "
                             "against it, exactly as the pilot is")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--workers", type=int, default=8,
                        help="8 is the measured concurrency knee for OGC routes")
    parser.add_argument("--skip-calibrate", action="store_true")
    parser.add_argument("--stop-after", default="",
                        choices=["", "discovery", "fetch", "ingest", "label",
                                 "allocate"])
    parser.add_argument("--resume-fetched", action="store_true",
                        help="skip discovery and reuse the pool an earlier "
                             "`--stop-after fetch` run persisted under --out. "
                             "Every crop that run FETCHED is skipped from its "
                             "sidecar; any crop it did not fetch is attempted "
                             "here, so run this only against a completed fetch "
                             "unless this machine can reach the endpoints too")
    parser.add_argument("--allow-incomplete", action="store_true",
                        help="resume even though some pool entries were never "
                             "fetched. Every one of them is retried here, and a "
                             "retry this machine cannot route is persisted as a "
                             "read_failed rejection that retires the crop for "
                             "good; without this flag such a resume is refused")
    parser.add_argument("--device", default=None,
                        help="cuda or cpu; default picks cuda when available")
    args = parser.parse_args(argv)
    if args.resume_fetched and args.stop_after == "discovery":
        parser.error("--resume-fetched runs no discovery, so --stop-after "
                     "discovery would never be reached")

    from data.aerial.corpus.allocate import BLOCK_SHARES, allocate, quota_table
    from data.aerial.corpus.candidate import read_parquet
    from data.aerial.corpus.ccr import build_ccr
    from data.aerial.corpus.ingest import POOL_FILENAME, run_ingest
    from data.aerial.corpus.package import package
    from data.aerial.corpus.plan_pool import (
        QUOTA_FAMILY_SHARES, pool_targets, read_pool,
    )
    from data.aerial.corpus.season import season_shortfalls, season_table
    from data.aerial.corpus.splits import make_splits
    from data.aerial.gate import DEFAULT_USES, usable_products
    from data.aerial.probe.runner import ProbeStore
    from data.aerial.sources.loader import load_registry
    from data.aerial.sources.stores import LicenceStore

    out_root = Path(args.out)
    _install_stall_watchdog(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    report: dict = {"command": f"python scripts/smoke_build.py --limit {args.limit} "
                               f"--out {args.out} --seed {args.seed}",
                    "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "limit": args.limit, "seed": args.seed, "workers": args.workers}
    report_path = out_root / "smoke_report.json"

    def flush():
        report_path.write_text(json.dumps(report, indent=2, sort_keys=True,
                                          default=str) + "\n")

    registry = load_registry(REGISTRY_PATH)
    probe_store = ProbeStore(PROBES_PATH)
    usable = usable_products(registry, probe_store, DEFAULT_USES)
    report["gate"] = {"release_ready": sorted(f"{s.id}/{p.id}" for s, p in usable)}
    print(f"gate: {len(usable)} release-ready products", flush=True)

    plans = build_plans()
    planned = {p.key for p in plans}
    missing = set(report["gate"]["release_ready"]) - planned
    if missing:
        raise SystemExit(f"no AOI plan for release-ready product(s) {sorted(missing)}; "
                         f"a smoke build that skips a product proves nothing about it")

    # --- discovery ---
    # Skipped entirely when resuming a fetch that ran elsewhere: discovery is a
    # network call, and repeating it here would produce a SECOND view of the
    # catalogues, from which a rebuilt pool could ask for crops the fetch never
    # fetched. The pool that fetch ran on is the pool this run works.
    tiles_by_product = None
    pool = None
    report["timings"] = {}
    if args.resume_fetched:
        pool_path = out_root / POOL_FILENAME
        if not pool_path.exists():
            raise SystemExit(f"--resume-fetched found no pool at {pool_path}; it "
                             f"resumes a `--stop-after fetch` run over the same "
                             f"--out, which is what writes that file")
        pool = read_pool(pool_path)
        # Refuse an incomplete fetch, rather than warning about one. Measured on
        # this cluster with every proxy variable cleared, against a real NAIP
        # blob URL and classified by `fetch.is_resolve_timeout` itself, a crop
        # this machine cannot route to comes back as
        #     ConnectTimeout -> MaxRetryError -> ConnectTimeoutError -> TimeoutError
        # which is NOT a resolve timeout (the name resolves; the route is what is
        # missing), so `fetch_crop` classifies it `read_failed` and PERSISTS a
        # `.reject.json`. That retires the crop until someone deletes the sidecar
        # by hand, and on any later resume it returns as `skipped`, which the
        # rejection counts do not count at all. NAIP is the largest block in the
        # corpus. So an unattended 250k resume must stop here, not proceed.
        missing = unfetched_by_host(out_root, pool.entries)
        unfetched = sum(missing.values())
        report["resumed_pool"] = {"path": str(pool_path),
                                  "entries": len(pool.entries),
                                  "unfetched": unfetched,
                                  "unfetched_by_host": missing,
                                  "allow_incomplete": args.allow_incomplete}
        if unfetched and not args.allow_incomplete:
            raise SystemExit(
                f"--resume-fetched: {unfetched} of {len(pool.entries)} pool "
                f"entries have no crop on disk, so the fetch under {out_root} is "
                f"incomplete. Resuming retries every one of them HERE, and a "
                f"retry this machine cannot route fails as a TCP connect timeout, "
                f"which fetch classifies as read_failed and persists as a "
                f"`.reject.json` - retiring the crop for good until someone "
                f"deletes the sidecar by hand. Finish the fetch on a machine with "
                f"egress, or pass --allow-incomplete to accept that loss. "
                f"Unfetched by host: {missing}")
        print(f"resuming the persisted pool: {len(pool.entries)} entries from "
              f"{pool_path}"
              + (f" ({unfetched} unfetched, allowed)" if unfetched else ""),
              flush=True)
    else:
        print("stage: discovery", flush=True)
        t_disc = time.monotonic()
        report["discovery"] = {}
        tiles_by_product = discover(plans, report["discovery"])
        report["timings"]["discovery_s"] = round(time.monotonic() - t_disc, 1)
        flush()
        if args.stop_after == "discovery":
            return 0

    # --- ingest ---
    stop_after_fetch = args.stop_after == "fetch"
    print("stage: ingest (pool -> fetch)" if stop_after_fetch
          else "stage: ingest (pool -> fetch -> QC -> dedup)", flush=True)
    meter = _Meter()
    targets = pool_targets(total_crops=args.limit)
    report["pool_targets"] = targets
    t_ing = time.monotonic()
    result = run_ingest(
        registry=registry, probe_store=probe_store,
        tiles_by_product=tiles_by_product, pool=pool,
        stop_after_fetch=stop_after_fetch,
        out_root=out_root, seed=args.seed,
        targets=targets, workers=args.workers,
        driver_for=smoke_driver_factory(plans, registry, meter))
    report["timings"]["ingest_s"] = round(time.monotonic() - t_ing, 1)
    report["ingest"] = json.loads((out_root / "ingest_report.json").read_text())
    report["per_source_reads"] = meter.stats
    report["per_source_pool"] = _counter(
        f"{e.source_id}/{e.product_id}" for e in result.pool.entries)
    report["per_source_written"] = _counter(
        f"{r.source_id}/{r.product_id}" for r in result.fetch.records)
    report["per_source_rejections"] = _reject_breakdown(out_root)
    report["per_source_qc_reasons"] = _qc_breakdown(result.candidates)
    print(f"  pool {len(result.pool.entries)} -> written {result.fetch.written}, "
          f"rejected {result.fetch.rejected}, skipped {result.fetch.skipped}", flush=True)
    flush()
    if stop_after_fetch:
        # The bytes are down and `ingest_report.json` records how that went.
        # Everything from here is CPU and GPU work over crops now on disk;
        # resume it, on this machine or another, with --resume-fetched.
        #
        # A second copy under a name the resuming run does not write, for the
        # same reason `run_ingest` keeps `ingest_report.fetch.json`: the resume
        # rewrites `smoke_report.json` from an empty dict, with no `discovery`
        # key and near-empty `per_source_reads`, and this run's measurements are
        # the only ones that describe the network at all.
        report["stopped_after"] = "fetch"
        flush()
        (out_root / "smoke_report.fetch.json").write_text(
            json.dumps(report, indent=2, sort_keys=True, default=str) + "\n")
        print(f"  stopped after fetch; resume with --resume-fetched --out "
              f"{args.out}", flush=True)
        return 0
    if args.stop_after == "ingest":
        return 0

    candidates = read_parquet(result.parquet_path)
    shipped_pool = [c for c in candidates if c.qc_status == "pass" and c.dedup_survivor]
    report["counts"] = {"candidates": len(candidates),
                        "qc_pass": sum(1 for c in candidates if c.qc_status == "pass"),
                        "dedup_survivors": len(shipped_pool)}

    dedup_measurements(candidates, out_root, report)
    flush()

    # Not when resuming: calibration measures what one crop read costs on the
    # wire, and the machine resuming a fetch is by definition not the machine
    # that did the fetching - it has no discovery output to pick a tile from,
    # and its network figures would describe the wrong host.
    if not args.skip_calibrate and not args.resume_fetched:
        print("stage: per-source wire-byte calibration", flush=True)
        calibrate(plans, tiles_by_product, report)
        flush()

    if not shipped_pool:
        report["stopped"] = ("no crop survived QC and dedup; labelling, allocation, "
                             "splits and packaging were not exercised")
        flush()
        print(report["stopped"], flush=True)
        return 1

    # --- labelling ---
    print("stage: labelling", flush=True)
    t_lab = time.monotonic()
    cover = cover_labels(shipped_pool, report)
    scene, table = scene_labels(shipped_pool, cover, out_root, report,
                                device=args.device)
    report["timings"]["label_s"] = round(time.monotonic() - t_lab, 1)
    flush()
    if args.stop_after == "label":
        return 0

    labelled = [c for c in shipped_pool if c.crop_id in scene]
    seasons = season_table(labelled)
    report["seasons"] = _counter(seasons.values())

    # --- allocation ---
    print("stage: allocation", flush=True)
    t_alloc = time.monotonic()
    # Spec D1: the quota is six units, while `table.shares` is the ten scene
    # families. Feeding the ten-family table here would key five cells on
    # labels the pool is no longer grouped under - `allocate` refuses that
    # outright now, rather than reporting five 100% deficits as scarcity.
    quotas = quota_table(args.limit, QUOTA_FAMILY_SHARES)
    alloc = allocate(labelled, cover=cover, scene=scene, quotas=quotas,
                     family_shares=QUOTA_FAMILY_SHARES, seed=str(args.seed))
    report["timings"]["allocate_s"] = round(time.monotonic() - t_alloc, 1)
    report["allocation"] = {
        "selected": len(alloc.selected),
        "transition_fraction": round(alloc.transition_fraction, 4),
        "transition_swaps": alloc.transition_swaps,
        "excluded_reasons": _counter(v.split(":")[0] for v in alloc.excluded.values()),
        "blocks": [{"block": b.block, "target": b.target, "filled": b.filled,
                    "deficit": b.deficit} for b in alloc.blocks],
        # The point of the run: WHICH cap actually bound, cell by cell, and
        # whether the cell simply ran out of eligible crops instead.
        "binding_caps_total": _sum_rejections(alloc.cells),
        "cells_short": [{"block": c.block, "family": c.family, "target": c.target,
                         "filled": c.filled, "absorbed": c.absorbed,
                         "deficit": c.deficit, "eligible": c.eligible,
                         "eligible_exhausted": c.eligible_exhausted,
                         "rejections": dict(c.rejections)}
                        for c in alloc.shortfall_cells][:60],
    }
    print(f"  selected {len(alloc.selected)} of {args.limit}", flush=True)
    flush()
    if args.stop_after == "allocate":
        return 0

    selected = [c for c in labelled if c.crop_id in set(alloc.selected)]
    if not selected:
        report["stopped"] = "allocator selected nothing; splits and packaging not run"
        flush()
        return 1

    # --- splits ---
    families = {c.crop_id: (scene[c.crop_id].primary_family
                            or scene[c.crop_id].top1_family) for c in selected}
    split_result = make_splits(selected, families=families,
                               seasons={c.crop_id: seasons[c.crop_id] for c in selected},
                               cap=max(1, args.limit // 20), seed=str(args.seed))
    report["splits"] = {
        "counts": dict(split_result.counts),
        "discarded": len(split_result.discarded),
        "discard_reasons": _counter(r for _, r in split_result.discarded),
        "min_inter_split_distance_m": split_result.min_inter_split_distance_m,
        "balance": {k: {d: round(v, 4) for d, v in dims.items()}
                    for k, dims in split_result.balance.items()},
        "shortfalls": [s.description for s in split_result.shortfalls],
    }
    shipped = [c for c in selected if c.crop_id in split_result.assignment]

    # --- packaging ---
    print("stage: packaging", flush=True)
    t_pkg = time.monotonic()
    ccr = {c.crop_id: build_ccr(c, cover[c.crop_id], scene[c.crop_id],
                                seasons[c.crop_id]) for c in shipped}
    pkg = package(shipped, cover=cover, scene=scene, seasons=seasons,
                  splits=split_result.assignment, ccr=ccr, alloc=alloc,
                  split_result=split_result,
                  season_shortfalls=season_shortfalls(labelled, seasons),
                  registry=registry, probe_store=probe_store,
                  licence_store=LicenceStore(LICENCES_PATH),
                  out_dir=out_root / "release", crops_root=out_root,
                  scene_model_id=scene[shipped[0].crop_id].model_id,
                  shard_size=max(1, args.limit // 2))
    report["timings"]["package_s"] = round(time.monotonic() - t_pkg, 1)
    report["package"] = {"rows": pkg.rows, "shards": len(pkg.shards),
                         "files": list(pkg.files),
                         "shard_bytes": sum(s.bytes for s in pkg.shards)}
    report["shipped_by_source"] = _counter(f"{c.source_id}/{c.product_id}"
                                           for c in shipped)
    report["finished_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    report["timings"]["total_s"] = round(sum(
        v for k, v in report["timings"].items() if k.endswith("_s")), 1)
    flush()
    print(f"done: {pkg.rows} crops packaged into {len(pkg.shards)} shard(s); "
          f"report {report_path}", flush=True)
    return 0


def _sum_rejections(cells) -> dict:
    out: dict[str, int] = {}
    for c in cells:
        for name, n in c.rejections:
            out[name] = out.get(name, 0) + n
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def unfetched_by_host(out_root: Path, entries) -> dict:
    """Host -> how many of its pool entries have no crop on disk.

    A crop is DONE when it has either sidecar: `<crop_id>.json`, the record of a
    successful fetch, or `<crop_id>.reject.json`, the record of a rejection the
    fetch persisted. That is the same "this crop is done" test `fetch.fetch_crop`
    itself applies, and anything else was never fetched - including the crops a
    fetch shed as `fetch_timeout` or `host_circuit_open`, which are deliberately
    not persisted precisely so that they CAN be retried.

    Grouped by host rather than totalled because the two situations an operator
    faces are different: one dead endpoint's backlog, or a broad shortfall.
    """
    from data.aerial.corpus.fetch import crop_png_path, host_of

    missing: dict[str, int] = {}
    for entry in entries:
        png = Path(out_root) / crop_png_path(entry)
        if (png.with_suffix(".json").exists()
                or png.with_name(f"{entry.crop_id}.reject.json").exists()):
            continue
        host = host_of(entry)
        missing[host] = missing.get(host, 0) + 1
    return dict(sorted(missing.items(), key=lambda kv: (-kv[1], kv[0])))


def _reject_breakdown(out_root: Path) -> dict:
    """Fetch rejections by (source/product, reason), read back off the
    per-crop `.reject.json` sidecars the fetch stage wrote."""
    out: dict[str, dict[str, int]] = {}
    root = Path(out_root) / "crops"
    if not root.exists():
        return out
    for path in root.rglob("*.reject.json"):
        payload = json.loads(path.read_text())
        key = f"{payload['source_id']}/{payload['product_id']}"
        bucket = out.setdefault(key, {})
        bucket[payload["reason"]] = bucket.get(payload["reason"], 0) + 1
    return out


def _qc_breakdown(candidates) -> dict:
    out: dict[str, dict[str, int]] = {}
    for c in candidates:
        key = f"{c.source_id}/{c.product_id}"
        bucket = out.setdefault(key, {"_crops": 0, "_pass": 0})
        bucket["_crops"] += 1
        if c.qc_status == "pass":
            bucket["_pass"] += 1
        for reason in c.qc_reasons:
            bucket[reason] = bucket.get(reason, 0) + 1
    return out


if __name__ == "__main__":
    raise SystemExit(main())
