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
import socket
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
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


def _at_bev_discovery():
    """AT BEV's tile-index discovery, built from the REGISTRY's own grid.

    `tile_index` computes a filename from a grid, so discovery here is
    arithmetic and touches no network. The grid, template and endpoint live in
    `registry.yaml` and are read from it rather than restated, because a second
    copy of a grid is a grid that will disagree with the first - and a wrong
    grid on this route does not fail loudly, it addresses the wrong ground.
    """
    from data.aerial.drivers.discovery.tile_index import TileIndexDiscovery
    from data.aerial.sources.loader import load_registry, iter_routes

    registry = load_registry(REGISTRY_PATH)
    for source, product, route in iter_routes(registry):
        if (source.id, product.id) == ("at_bev", "dop_rgb"):
            d = route.discovery
            return TileIndexDiscovery(
                endpoint=d.endpoint, source_id=source.id, product_id=product.id,
                grid=dict(d.grid or {}), template=d.template or "",
                template_vars=dict(d.template_vars or {}),
                native_gsd_m=float(product.native_gsd_m.min))
    raise LookupError("at_bev/dop_rgb is not in the registry")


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
            source_id="at_bev", product_id="dop_rgb",
            # Austria is the one source that is alpine AND urban, which is
            # exactly the pair M1 is shortest on: mountain at ~2% against a 4%
            # target and built at ~25% against 36%. Six AOIs so the SS7.2
            # survey cap (product x region x year) cannot bind - BEV publishes
            # one nationwide DOP campaign, so a single AOI would cap this
            # product at 15% of its block pool however many tiles discovery
            # found.
            #
            # Three alpine, three urban, and named for the Land they sit in so
            # a reader can check them against a map rather than against a
            # comment.
            aois={"tirol": _box(11.3933, 47.2654, 0.010),      # Innsbruck, Alps
                  "salzburg": _box(13.0550, 47.8095, 0.010),   # Alps
                  "kaernten": _box(14.3050, 46.6247, 0.010),   # Klagenfurt, Alps
                  "wien": _box(16.3738, 48.2082, 0.010),       # dense urban
                  "graz": _box(15.4395, 47.0707, 0.010),       # urban
                  "linz": _box(14.2858, 48.3069, 0.010)},      # urban
            # The grid, template and endpoint are the registry's - this route
            # is `tile_index`, whose discovery is arithmetic over a filename
            # grid and makes no network call at all. Restating them here would
            # be a second copy of a thing that must not drift.
            discovery=_at_bev_discovery,
            raster=lambda: CogRaster(band_order=("R", "G", "B")),
            tiles_per_aoi=6,
            notes="BEV DOP RGB, 0.2 m, 50 km tiles on an EPSG:3035 grid; "
                  "alpine and urban AOIs for the mountain and built shortfall."),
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
    """LINZ's discovery driver, reading the ROOT CATALOGUE rather than walking
    items.

    `s3://nz-imagery` publishes no STAC API. Walking is what the probe does -
    it pins two named surveys and reads a handful of real item documents,
    which is the right check for a probe - but a drawn cell cannot be resolved
    that way: an item link carries no bbox, so deciding whether ONE 20 km
    bucket is covered cost 2,105 item GETs (~10.7 min) against ONE of 823
    collections, and LINZ resolved nothing nationally.

    `catalog_index=True` answers the same question from `catalog.json` plus
    one GET per collection surviving the href gate - measured live 2026-08-03,
    **26 requests index 24,990 items across 15 surveys and 10 regions**, for
    the whole run - and takes per-tile geometry from the Topo50 id itself. See
    `drivers.discovery.stac_static`'s module header.
    """
    from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery

    return StacStaticDiscovery(
        endpoint=module.ENDPOINT, source_id=module.SOURCE_ID,
        product_id=module.PRODUCT_ID, asset_key=module.ASSET_KEY,
        catalog_index=True, collection_leaf="rgb",
        collection_gsd_min_m=module.COLLECTION_GSD_MIN_M,
        collection_gsd_max_m=module.COLLECTION_GSD_MAX_M,
        collection_categories=module.COLLECTION_CATEGORIES,
        min_tile_scale=module.MIN_TILE_SCALE,
        # No nz-imagery item or asset declares proj:epsg, although every
        # collection href encodes it (.../rgb/2193/collection.json). On the
        # catalogue path this is also the gate that keeps the one EPSG:3793
        # Chatham Islands survey out of an EPSG:2193 lattice.
        tile_epsg=int(module.TILE_CRS.split(":")[1]))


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


# --- national discovery (--national) ----------------------------------------
#
# `build_plans()` above places its AOIs by hand, which is why the harness
# ceilings at ~672 crops. `--national` replaces the boxes - and only the boxes -
# with each product's real footprint, drawn against a censused quota by
# `corpus.discover_pool`. It defaults OFF, so every existing invocation and
# every existing test keeps the AOI path unchanged; the two paths meet at
# `run_ingest`, which already takes either `tiles_by_product=` (AOI) or
# `pool=` (national) and consults only one of them.
#
# WHERE A FOOTPRINT COMES FROM, AND WHY IT IS TWO LAYERS
# ------------------------------------------------------
# From the admin boundary layers `scripts/fetch_admin_boundaries.py` builds -
# the same polygons the census in the design's §2 was measured over - unioned
# per country. BOTH layers are read, always. `admin_ne10m.geojson` carries ZERO
# German features (measured: SI 193, IT 110, ES 52, US 51, CH 26, NZ 23, NL 15,
# AT 9, DE 0); Germany is in `admin_de_kreise.geojson`, 434 Kreise whose only
# property is `unit`. A footprint assembled from Natural Earth alone hands
# `de_niedersachsen/dop20` - one of the eight release-ready products - zero
# candidate cells and reports no error, which is the same silent starvation
# two earlier tasks closed elsewhere. So a declared country with no polygons is
# REFUSED here rather than yielding an empty geometry.
#
# WHAT THIS DOES NOT KNOW (design D3, and it is not pretended otherwise)
# ---------------------------------------------------------------------
# D3 says footprints come from each route's own index. These come from admin
# boundaries, which is coarser in one direction and cheaper by orders of
# magnitude: it is a local read, so the whole census-and-draw for a 50,000-crop
# pilot took 146 s measured here, of which most is decoding the 3.9 GB strata
# pair once. The cost is that a country outline is not an imagery footprint -
# LINZ does not cover all of New Zealand, PNOA's vintages are uneven - so a
# drawn cell may land on ground its product does not publish. That surfaces at
# fetch as an ordinary read failure, never as bad data, and Task 8 measures the
# rate. Where the shipped layers CAN express the real coverage, they do: see
# NATIONAL_COVERAGE, which cuts Niedersachsen out of Germany by its AGS key and
# FVG out of Italy by its four provinces.
BOUNDARIES_ROOT = REPO_ROOT / "data/aerial/corpus/boundaries"

#: National discovery has no per-tile date - the sheet index it would come from
#: is exactly what this path does not consult - so every synthetic tile carries
#: the coarsest precision the vocabulary offers and no date at all. That makes
#: `survey_id_for` group a product's whole region into one "undated" survey,
#: which binds the §7.2 survey cap EARLIER than the truth would, never later.
NATIONAL_ACQUIRED_PRECISION = "range"


class NationalPlanError(RuntimeError):
    """A national plan that cannot be built from what is on disk.

    Raised rather than skipped: every one of these means a product would be
    discovered over the wrong ground, or over none, and a product silently
    absent from the pool is the failure this whole path exists to prevent.
    """


# --- products flown per UTM zone --------------------------------------------
#
# One national footprint needs one CRS, and some programmes have none: NAIP is
# flown state by state in that state's UTM zone and its STAC items are indexed
# there, EPSG:26910 through 26919 across the conterminous states. A crop cell
# laid on a single national lattice can never be paired with such an item -
# `discover_pool.match_cells_to_tiles` sets aside every tile whose `tile_crs`
# is not the lattice's, because `fetch` windows a crop out of its tile by raw
# bbox arithmetic in one CRS (design D1, nothing reprojects) - so before this
# existed every NAIP cell in the country was dropped `tile_crs_mismatch`, and
# NAIP is 35% of the corpus by design share.
#
# The answer is one plan per zone: its own lattice, its own slice of the
# footprint, its own catalogue query. What must NOT change with it is the
# product's identity - `product_id`, `country` and the item-id decode are what
# key the §7.2 survey cap (product x region x year), so a state flown in two
# zones still counts as one survey. The split touches `crs` and `footprint`
# and nothing else.

#: EPSG of NAD83 / UTM zone 1N. Zone z is `NAD83_UTM_EPSG_BASE + z`, which is
#: the ONE place a zone number becomes a CRS - a hand-kept table of the ten
#: CONUS codes is a table that can drift from the band arithmetic beside it.
NAD83_UTM_EPSG_BASE = 26900

#: Width of a UTM zone, in degrees of longitude. Sixty of them tile the world.
UTM_ZONE_WIDTH_DEG = 6.0


def utm_zone_for_lon(lon: float) -> int:
    """The UTM zone a longitude belongs to. THE mapping from ground to zone.

    Bands are HALF-OPEN in the east - `[-96, -90)` is zone 15 - so every
    longitude has exactly one zone and no longitude has two. That is what
    makes the per-zone footprints below a partition rather than an overlap: a
    cell whose centre falls on a boundary meridian belongs to the zone that
    meridian OPENS, and to no other.

    Longitude 180 folds into zone 60 rather than opening a 61st.
    """
    if not -180.0 <= float(lon) <= 180.0:
        raise NationalPlanError(
            f"longitude {lon!r} is not in [-180, 180], so it names no UTM "
            f"zone; a footprint written past the antimeridian has to be split "
            f"at it first (`strata.census` refuses one for the same reason)")
    band = int(math.floor((float(lon) + 180.0) / UTM_ZONE_WIDTH_DEG))
    return min(60, band + 1)


def utm_zone_band(zone: int) -> tuple[float, float]:
    """`(west, east)` of a zone, the same six-degree arithmetic inverted.

    Paired with `utm_zone_for_lon` in one place so the band a footprint is cut
    on cannot disagree with the zone a drawn cell is checked against.
    """
    if not 1 <= int(zone) <= 60:
        raise NationalPlanError(f"there is no UTM zone {zone!r}; zones are 1-60")
    west = -180.0 + UTM_ZONE_WIDTH_DEG * (int(zone) - 1)
    return (west, west + UTM_ZONE_WIDTH_DEG)


def utm_zone_epsg(zone: int, base: int) -> str:
    """The CRS of one zone, derived from the zone number rather than listed."""
    return f"EPSG:{int(base) + int(zone)}"


def zone_footprints(footprint, base: int) -> dict[int, object]:
    """`zone -> that zone's slice of the footprint`, for the zones it reaches.

    The clips tile the footprint: their union is the whole of it and any two
    share only a meridian, which has no area, so no ground is discovered twice
    and none is missed. A zone the footprint does not reach gets no entry at
    all rather than an empty geometry - `candidate_cells` refuses an empty
    footprint outright, and an empty plan would be a product reported as
    drawing nothing over ground it does not have.

    Slivers of zero area are dropped for the same reason: intersecting a
    polygon with a band it merely touches yields a line, and a line is not
    ground.
    """
    import shapely
    from shapely.geometry import box
    from shapely.ops import unary_union

    west, south, east, north = footprint.bounds
    out: dict[int, object] = {}
    for zone in range(utm_zone_for_lon(west), utm_zone_for_lon(east) + 1):
        band_w, band_e = utm_zone_band(zone)
        clip = shapely.make_valid(footprint.intersection(
            box(band_w, south - 1.0, band_e, north + 1.0)))
        parts = [g for g in getattr(clip, "geoms", [clip])
                 if g.geom_type in ("Polygon", "MultiPolygon") and g.area > 0.0]
        if parts:
            out[zone] = shapely.make_valid(unary_union(parts))
    return out


@dataclass(frozen=True)
class NationalCoverage:
    """One product's ground, named in the vocabulary the boundary layers use.

    WHERE THE CROPS ARE CUT: exactly one of two ways, never both.

      * `crs` - the product's own projected CRS, for a programme that has one.
        The CRS its crops are cut in, because nothing reprojects (design D1).
      * `utm_zone_epsg_base` - for a programme flown per UTM zone, whose items
        have no single CRS to name. The footprint is split into one plan per
        zone and each takes `base + zone`. See the section above.

    Requiring exactly one of them is not tidiness: a coverage carrying both
    would hold a CRS nothing reads, and a reader would have no way to know
    which one the draw actually used.

    The three filters are NAMES, never boxes. That is the whole point: a name
    can be checked against the layer and a typo raises, whereas a box is
    unfalsifiable and is what `build_plans` already does. `include_units` and
    `unit_prefixes` are alternative ways to say "keep these" (empty means keep
    everything the countries have); `exclude_units` then removes.
    """
    crs: str = ""
    include_units: frozenset[str] = frozenset()
    exclude_units: frozenset[str] = frozenset()
    unit_prefixes: tuple[str, ...] = ()
    note: str = ""
    utm_zone_epsg_base: int | None = None

    def __post_init__(self) -> None:
        if bool(self.crs) == bool(self.utm_zone_epsg_base):
            raise NationalPlanError(
                f"a NationalCoverage says where a product's crops are cut in "
                f"exactly one of two ways - a single `crs`, or a "
                f"`utm_zone_epsg_base` for a programme flown per UTM zone - "
                f"and this one names "
                f"{'both' if self.crs else 'neither'} "
                f"(crs={self.crs!r}, utm_zone_epsg_base="
                f"{self.utm_zone_epsg_base!r}). Neither is a product with no "
                f"ground; both is a CRS nothing reads.")


def plan_grounds(coverage: NationalCoverage,
                 footprint) -> list[tuple[str, object]]:
    """`[(crs, ground)]` for one product: one pair, or one per UTM zone.

    The single place the two shapes of `NationalCoverage` become plans, so a
    caller never has to ask which kind it is holding.
    """
    if coverage.utm_zone_epsg_base is None:
        return [(coverage.crs, footprint)]
    clips = zone_footprints(footprint, coverage.utm_zone_epsg_base)
    if not clips:
        raise NationalPlanError(
            "the footprint reaches no UTM zone with any area in it, so a "
            "product flown per zone would be planned over nothing")
    return [(utm_zone_epsg(zone, coverage.utm_zone_epsg_base), clips[zone])
            for zone in sorted(clips)]


#: Per product: the CRS its crops are cut in, and which admin units its imagery
#: actually covers. Keyed exactly as `SourcePlan.key`, and
#: `test_every_declared_coverage_names_a_release_ready_product` pins the two
#: lists equal so a product cannot be added to one and forgotten in the other.
NATIONAL_COVERAGE: dict[str, NationalCoverage] = {
    "si_dof/dof050": NationalCoverage(
        crs="EPSG:3794",
        note="DOF050 is one nationwide survey per year; the footprint is "
             "Slovenia, which Natural Earth gives as 12 NUTS-3 regions."),
    "ch_swisstopo/swissimage_dop10": NationalCoverage(
        crs="EPSG:2056",
        note="SWISSIMAGE covers the whole confederation on a rolling cycle."),
    "at_bev/dop_rgb": NationalCoverage(
        crs="EPSG:3035",
        note="BEV publishes one nationwide DOP campaign, so the footprint is "
             "Austria. EPSG:3035 because that is the grid the filenames are "
             "computed on - `tile_index` addresses tiles by arithmetic over "
             "it, so cutting crops in any other CRS would mean the tile a "
             "crop names and the ground it covers were derived differently."),
    "it_fvg/trueorto_1720": NationalCoverage(
        crs="EPSG:32633",
        include_units=frozenset({"Udine", "Gorizia", "Trieste", "Pordenone"}),
        note="Regione Autonoma Friuli Venezia Giulia only - its four "
             "provinces, which are exactly four Natural Earth IT units. "
             "Without this the product would be discovered over all of Italy, "
             "40x its own ground, and ~97% of its draws would be unfetchable."),
    "de_niedersachsen/dop20": NationalCoverage(
        crs="EPSG:25832", unit_prefixes=("03",),
        note="Niedersachsen only. The Kreise layer's `unit` carries the "
             "official AGS key, whose first two digits are the Bundesland: "
             "'03' is Niedersachsen, 55 features / 45 distinct names, which "
             "matches the 55 the registry recorded when the layer was built. "
             "This is the one product whose ground NEITHER layer names "
             "directly, and the key is what makes it exact rather than a box."),
    "es_pnoa/pnoa_ma": NationalCoverage(
        crs="EPSG:25830",
        exclude_units=frozenset({"Las Palmas", "Santa Cruz de Tenerife"}),
        note="PNOA spans EPSG:25828-25831 and one national footprint must "
             "pick one; 25830 is the zone peninsular Spain mostly sits in and "
             "the one the probe measured a live GetMap in. The two Canary "
             "provinces are dropped because they are ~1,800 km outside that "
             "zone - PNOA does publish them, and re-adding them means a "
             "second plan in EPSG:32628, not a wider zone."),
    "nl_pdok/ortho25": NationalCoverage(
        crs="EPSG:28992",
        exclude_units=frozenset({"Bonaire", "St. Eustatius", "Saba"}),
        note="Ortho25 covers the European Netherlands; RD New is the "
             "service's own matrix set. The three Caribbean municipalities "
             "are dropped - Natural Earth carries them as NL units, and with "
             "them the footprint's bounding box runs from -68.4 to 7.2 "
             "degrees of longitude, so measured here, 200 draws in EPSG:28992 "
             "found only 67 cells: two thirds of the budget spent on the "
             "Atlantic. RD New is a stereographic projection centred on "
             "Amersfoort and means nothing over the Caribbean in any case."),
    "us_naip/naip_pc": NationalCoverage(
        utm_zone_epsg_base=NAD83_UTM_EPSG_BASE,
        exclude_units=frozenset({"Alaska", "Hawaii"}),
        note="NAIP is flown per state in that state's UTM zone and its items "
             "are indexed there, so a single national footprint has no native "
             "CRS and one was the whole reason this product resolved zero "
             "cells: the lattice was laid in EPSG:5070 and no NAIP item is "
             "ever in it. The footprint is split into one plan per zone "
             "instead, EPSG:26910-26919 across the conterminous states, each "
             "cutting its crops in the frame its own items arrive in. Alaska "
             "and Hawaii are still dropped: they are zones 1-8, three "
             "thousand km of empty draw away from the rest, and the pilot's "
             "US share is CONUS."),
    "nz_linz/nz_imagery": NationalCoverage(
        crs="EPSG:2193",
        exclude_units=frozenset({"Chatham Islands Territory",
                                 "Kermadec Islands"}),
        note="The two units east of the antimeridian are dropped: their "
             "longitudes are negative, and a footprint holding both sides "
             "reprojects to a band across the whole world rather than to New "
             "Zealand - `strata.census` says so explicitly for footprints "
             "past 180, and this is the same defect on the near side of it."),
}


def admin_units(root: Path | None = None) -> dict[str, dict[str, object]]:
    """`iso_a2 -> {admin unit name: geometry}`, from BOTH boundary layers.

    Natural Earth answers for its eight countries; every feature in the Kreise
    layer is German by construction, which is what puts `DE` in the result at
    all. Several Natural Earth features can share one `unit` (Slovenia is 193
    features over 12 statistical regions), so the geometries per name are
    unioned rather than the last one winning.
    """
    import shapely
    from shapely.geometry import shape
    from shapely.ops import unary_union

    from data.aerial.corpus.boundaries import (
        DE_KREISE_LAYER_FILENAME, MissingBoundaryLayerError, NE_LAYER_FILENAME,
    )

    root = BOUNDARIES_ROOT if root is None else Path(root)
    ne_path, de_path = root / NE_LAYER_FILENAME, root / DE_KREISE_LAYER_FILENAME
    missing = [str(p) for p in (ne_path, de_path) if not p.exists()]
    if missing:
        raise MissingBoundaryLayerError(
            f"admin boundary layer(s) not built: {missing}. Run `python "
            f"scripts/fetch_admin_boundaries.py`. --national builds every "
            f"footprint from these two, and Germany exists in the second one "
            f"only.")

    parts: dict[str, dict[str, list]] = {}
    for feature in json.loads(ne_path.read_text(encoding="utf-8"))["features"]:
        props = feature.get("properties") or {}
        iso, unit = props.get("iso_a2"), props.get("unit")
        if iso and unit:
            parts.setdefault(iso, {}).setdefault(unit, []).append(
                shape(feature["geometry"]))
    for feature in json.loads(de_path.read_text(encoding="utf-8"))["features"]:
        unit = (feature.get("properties") or {}).get("unit")
        if unit:
            parts.setdefault("DE", {}).setdefault(unit, []).append(
                shape(feature["geometry"]))

    return {iso: {unit: shapely.make_valid(unary_union(geoms))
                  for unit, geoms in sorted(units.items())}
            for iso, units in sorted(parts.items())}


def country_footprint(countries: Sequence[str], units_by_country: dict,
                      coverage: NationalCoverage):
    """The ground one product covers, as a WGS84 geometry.

    Refuses, rather than returning an empty geometry, when a declared country
    has no polygons at all, when a named unit is not in the layer, or when the
    filters leave nothing. Every one of those is a product that would draw zero
    candidate cells with nothing recorded anywhere - the Germany bug exactly.
    """
    import shapely
    from shapely.ops import unary_union

    units: dict[str, object] = {}
    for iso in countries:
        found = units_by_country.get(iso) or {}
        if not found:
            raise NationalPlanError(
                f"the admin boundary layers hold no unit for country {iso!r}, "
                f"so its footprint would be empty and every draw over it would "
                f"return zero cells with no error. Both layers must be read: "
                f"`admin_ne10m.geojson` carries no German features and Germany "
                f"comes from `admin_de_kreise.geojson`. Countries present: "
                f"{sorted(units_by_country)}")
        units.update(found)

    named = coverage.include_units | coverage.exclude_units
    unknown = sorted(named - set(units))
    if unknown:
        raise NationalPlanError(
            f"admin unit(s) {unknown} are named in a NationalCoverage for "
            f"{list(countries)} but are not in the boundary layers; a name that "
            f"matches nothing would silently shrink the footprint instead of "
            f"selecting ground. Units available: {len(units)}")
    for prefix in coverage.unit_prefixes:
        if not any(name.startswith(prefix) for name in units):
            raise NationalPlanError(
                f"no admin unit in {list(countries)} starts with {prefix!r}; "
                f"the prefix selects nothing and the footprint would be empty")

    keep = set(units)
    if coverage.include_units or coverage.unit_prefixes:
        keep = {name for name in units
                if name in coverage.include_units
                or any(name.startswith(p) for p in coverage.unit_prefixes)}
    keep -= coverage.exclude_units
    if not keep:
        raise NationalPlanError(
            f"the coverage filters for {list(countries)} kept no admin unit at "
            f"all, so the footprint is empty")

    footprint = shapely.make_valid(unary_union([units[n] for n in sorted(keep)]))
    if footprint.is_empty:
        raise NationalPlanError(
            f"the footprint assembled for {list(countries)} from "
            f"{len(keep)} admin unit(s) is empty")
    return footprint


def national_plans(plans: Sequence[SourcePlan], registry, probe_store, *,
                   units_by_country: dict | None = None,
                   boundaries=None, uses: Sequence[str] | None = None) -> list:
    """One `DiscoveryPlan` per release-ready product, over its real footprint.

    The per-route detail is taken from the SAME `SourcePlan`s the AOI path
    uses, so the probe modules stay the one place a route's endpoint, layer or
    template is written down. Only the ground changes.

    `boundaries` is attached to EVERY plan and is the two-layer resolver: it is
    what turns a drawn cell's centroid into a sub-national `admin_region`, and
    for a German cell only the Kreise layer can answer.
    """
    from data.aerial.corpus.boundaries import load_wave_a_boundaries
    from data.aerial.corpus.discover_pool import DiscoveryPlan
    from data.aerial.gate import DEFAULT_USES, selectable_routes, usable_products

    uses = DEFAULT_USES if uses is None else uses
    units_by_country = admin_units() if units_by_country is None else units_by_country
    boundaries = load_wave_a_boundaries() if boundaries is None else boundaries

    by_key = {p.key: p for p in plans}
    out = []
    for src, prod in usable_products(registry, probe_store, uses):
        key = f"{src.id}/{prod.id}"
        routes = selectable_routes(registry, src, prod, probe_store, uses)
        if not routes:
            continue
        route = routes[0]
        coverage = NATIONAL_COVERAGE.get(key)
        if coverage is None:
            raise NationalPlanError(
                f"release-ready product {key!r} has no NATIONAL_COVERAGE entry, "
                f"so --national has no ground to draw it over. Add the CRS its "
                f"crops are cut in and the admin units its imagery covers; "
                f"defaulting to the whole country would be a guess about "
                f"coverage, and defaulting to nothing would starve it silently.")
        harness = by_key.get(key)
        footprint = country_footprint(src.countries, units_by_country, coverage)
        # One ground for a product with a single CRS, one per UTM zone for a
        # product flown per zone. Everything else on the plan is the PRODUCT's
        # and is identical across the zones - `product_id` above all, which
        # keys the §7.2 survey cap, the crop id and every downstream join.
        for crs, ground in plan_grounds(coverage, footprint):
            out.append(DiscoveryPlan(
                source_id=src.id, product_id=prod.id, route_id=route.id,
                block=src.block, country=src.countries[0], crs=crs,
                footprint=ground,
                licence_ref=prod.licence, geometry=prod.geometry,
                declared_bands=tuple(prod.bands),
                # The COARSEST declared GSD, for the same reason `build_pool`
                # takes the coarsest contributing tile's: a crop must not
                # advertise a sharpness some of its ground does not have.
                native_gsd_m=prod.native_gsd_m.max,
                delivered_gsd_m=route.delivered_gsd_m,
                route_rendered=route.rendered,
                # A rendered route's href is its endpoint and is the same for
                # every crop, so the synthetic tile is genuinely fetchable. An
                # item-index route's href is per item and does NOT exist at
                # this stage - see `national_discovery_report`'s `fetchable`
                # field, which says so per product rather than letting the
                # fetch discover it.
                href=(harness.synth_href if harness is not None else "")
                     or route.discovery.endpoint,
                acquired_start=None, acquired_end=None,
                acquired_precision=NATIONAL_ACQUIRED_PRECISION,
                boundaries=boundaries))

    missing = sorted(set(by_key) - {p.key for p in out})
    if missing:
        raise NationalPlanError(
            f"the harness plans product(s) {missing} that no national plan "
            f"covers; a product in one list and not the other is a product "
            f"discovered over the wrong ground, or not at all")
    return out


def national_targets(total_crops: int, overbuild: float | None = None) -> dict:
    """Quota unit -> crops for the whole corpus, over-built exactly as the
    block targets are. Six units (spec D1), largest remainder, so they sum to
    the pool size rather than to one crop less."""
    from data.aerial.corpus.allocate import largest_remainder
    from data.aerial.corpus.plan_pool import POOL_OVERBUILD, QUOTA_FAMILY_SHARES

    overbuild = POOL_OVERBUILD if overbuild is None else overbuild
    return largest_remainder(round(total_crops * overbuild),
                             dict(QUOTA_FAMILY_SHARES))


# --- the WorldCover refinement pass -----------------------------------------
#: Design D2 step 3, verbatim: the two GHSL rasters decide built, rural_village
#: and water; the other three units exist only in ground they return None for,
#: and WorldCover splits THOSE cells - and only the ones actually drawn.
REFINE_GROUPS: dict[str, tuple[str, ...]] = {
    "agriculture": ("cropland", "grassland"),
    "forest": ("tree_cover", "shrubland"),
    "mountain": ("bare_sparse_vegetation", "snow_and_ice"),
}

#: How much of a crop must be one of the nine classes above before any of the
#: three units describes it. A cell that is 70% built-up and 30% cropland is
#: not agriculture; without this floor the argmax below would call it that,
#: because the classes this rule cannot use are simply absent from the vote.
REFINE_MIN_FRACTION = 0.5


def refine_unit(proportions) -> str | None:
    """One quota unit from a crop's WorldCover class proportions, or None.

    None is an answer, not a failure - `discover_pool` leaves such a cell
    unused rather than defaulting it into a bucket, and a default is
    indistinguishable from a measurement once it is in the pool. A tie between
    two groups is None for the same reason.
    """
    totals = {unit: sum(float(proportions.get(name, 0.0)) for name in classes)
              for unit, classes in REFINE_GROUPS.items()}
    if sum(totals.values()) < REFINE_MIN_FRACTION:
        return None
    best = max(totals.values())
    winners = [unit for unit, value in totals.items() if value == best]
    return winners[0] if best > 0 and len(winners) == 1 else None


def worldcover_refiner(report: dict, *, version: str | None = None,
                       timeout_s: float | None = None,
                       stall_limit: int | None = None,
                       workers: int | None = None,
                       read_window=None, tile_opener=None):
    """A `cover_refiner` for `discover_pool`: one bounded WorldCover window per
    undecided cell, turned into one of the three refinable units.

    Bounded twice over, and both bounds are `label_cover`'s rather than new
    ones: each read carries its wall-clock deadline, and a run of consecutive
    failures stops the pass altogether. A dead bucket must cost a shorter pool
    and a line in the report, never a wedged run - which is what it cost this
    project for 5 h 24 m on 2026-08-01.

    `discover_pool` takes this as an injected callable, so no test reaches the
    network through it; `read_window` is injectable for the same reason one
    level down, so the shedding above can be driven by a test without a bucket.

    PARALLEL, on threads (Task 13). This pass is the only reason `--national`
    can fill agriculture, forest and mountain at all - the two GHSL rasters
    return None over every acre of them - so its cost IS the cost of 44% of
    the corpus. Measured on this host, 2026-08-02: a warm window is ~0.15 s,
    essentially all of it waiting on one ~60 kB range request through the
    site proxy. Serial, that is one cell every 0.15 s and nothing else
    happening; the wait releases the GIL, so threads recover almost all of it.
    `ordered_map_threads` is used rather than a private pool so that worker
    policy stays in `corpus.parallel` - and it preserves INPUT order, which
    matters because `discover_pool` matches labels to cells by position.

    The parallelism is deliberately SLOW-STARTED. Until the endpoint has
    answered a full chunk, no more reads are in flight than `stall_limit` -
    the number of consecutive failures that would shed the pass anyway. A
    dead bucket therefore still costs exactly `stall_limit` reads and not
    `workers` of them, each of which would be a 120 s deadline paid to learn
    what the first three already said. After one clean chunk it opens up to
    `workers` and stays there.

    READS THE LOCAL MIRROR FIRST (Task 14). `tile_opener` defaults to a
    `LocalFirstTileOpener` over `scripts/fetch_worldcover_tiles.py`'s output,
    so a tile the mirror holds costs a file read and no socket at all. That is
    the difference between this pass finishing and the wedge measured on
    2026-08-02: one /vsis3 open per DISTINCT 3 degree tile, several hundred of
    them through one site proxy, 38 s of CPU with 73 threads and zero open
    sockets. What the mirror did is reported under `tiles` - including, BY
    NAME, every tile it did not have and therefore had to read remotely, so
    that a mirror built over the wrong footprints can be told apart from a slow
    endpoint without reading anything but the report.
    """
    import rasterio
    from data.aerial.corpus.label_cover import (
        COVER_READ_TIMEOUT_S, COVER_STALL_LIMIT, DEFAULT_WORLDCOVER_VERSION,
        WORLDCOVER_BUCKET, CoverReadTimeout, LocalFirstTileOpener,
        WorldCoverTileAbsent, absent_tiles_from_lock, cover_label,
        read_cover_window, worldcover_gdal_env, worldcover_tiles_dir,
    )
    from data.aerial.corpus.parallel import default_workers, ordered_map_threads

    read_window = read_cover_window if read_window is None else read_window
    version = DEFAULT_WORLDCOVER_VERSION if version is None else version
    timeout_s = COVER_READ_TIMEOUT_S if timeout_s is None else timeout_s
    stall_limit = COVER_STALL_LIMIT if stall_limit is None else stall_limit
    workers = max(1, cover_refine_workers() if workers is None else workers)
    stats = {"reads": 0, "labelled": 0, "undecided": 0, "spanning": 0,
             "absent": 0, "failed": 0, "timeouts": 0, "abandoned": 0,
             "version": version, "workers": workers}
    report["cover_refine"] = stats
    state = {"stalls": 0, "stopped": False}

    if tile_opener is None:
        root = worldcover_tiles_dir()
        tile_opener = LocalFirstTileOpener(
            root,
            remote_opener=lambda key: rasterio.open(
                f"/vsis3/{WORLDCOVER_BUCKET}/{key}"),
            absent=absent_tiles_from_lock(root))
    opener = tile_opener

    def read_one(ref):
        """One cell, on a worker thread, returning an OUTCOME rather than
        raising. Classification happens here because it is per-cell; the
        stall bookkeeping does not, because `state["stalls"]` counts
        CONSECUTIVE failures in input order and threads finish in whatever
        order the network hands them back."""
        try:
            codes, transform, keys = read_window(
                ref.bbox, ref.crs, version=version,
                open_dataset=opener, timeout_s=timeout_s)
        except CoverReadTimeout:
            return ("timeout", None)
        except WorldCoverTileAbsent:
            # A tile the bucket does not publish - WorldCover ships land only,
            # so a tile list derived from geometry necessarily names some that
            # are all ocean. Decided from the lockfile before any byte moves,
            # so like `spanning` below it is no evidence at all about the
            # endpoint and must not spend the stall budget: three cells over
            # open water in a row would otherwise shed an entire national pass.
            return ("absent", None)
        except NotImplementedError:
            # A crop straddling two WorldCover tiles. Decided from the crop's
            # own envelope against a 3 degree grid, before any byte moves, so
            # it says nothing whatever about the endpoint - see `spanning`
            # below.
            return ("spanning", None)
        except Exception:                                         # noqa: BLE001
            return ("failed", None)
        try:
            label = cover_label(f"{ref.crs}:{ref.col}:{ref.row}", codes,
                                transform, crop_crs=ref.crs,
                                crop_bbox=ref.bbox, version=version,
                                keys=keys)
        except Exception:                                         # noqa: BLE001
            return ("failed", None)
        return ("ok", refine_unit(label.as_dict()) if label.usable else None)

    def refine(refs):
        refs = list(refs)
        labels: list[str | None] = []
        # Slow start; see the docstring. `width` is how many cells go out at
        # once, and it stays at the stall limit until a chunk comes back
        # without shedding the pass.
        width = min(workers, stall_limit)
        with rasterio.Env(**worldcover_gdal_env()):
            index = 0
            while index < len(refs):
                if state["stopped"]:
                    break
                chunk = refs[index:index + width]
                index += len(chunk)
                stats["reads"] += len(chunk)
                outcomes = ordered_map_threads(read_one, chunk,
                                               workers=min(workers, len(chunk)))
                for kind, unit in outcomes:
                    if kind == "ok":
                        state["stalls"] = 0
                        stats["labelled" if unit else "undecided"] += 1
                        labels.append(unit)
                        continue
                    if kind in ("spanning", "absent"):
                        # NOT a stall, and the streak is not reset either: a
                        # cell that never reached the network is no evidence
                        # in either direction about whether the bucket is up.
                        stats[kind] += 1
                    else:
                        stats["timeouts"] += kind == "timeout"
                        _stalled(stats, state, stall_limit)
                    labels.append(None)
                if not state["stopped"]:
                    # The endpoint answered a whole chunk without shedding the
                    # pass, so the slow start has done its job: read at full
                    # width from here on. This never widens back down - a
                    # single failure is not evidence the bucket has died, and
                    # `stall_limit` consecutive ones stop the pass outright.
                    width = workers
        stats["abandoned"] += len(refs) - len(labels)
        labels.extend([None] * (len(refs) - len(labels)))
        # Where the windows actually came from. Cumulative over every call, so
        # a pool refined in several passes reports one set of totals.
        if hasattr(opener, "report"):
            stats["tiles"] = opener.report()
        return labels

    return refine


#: Threads the WorldCover refinement pass reads with, overridable for an
#: operator who finds the proxy or the bucket unhappy at the default.
#:
#: Capped well below `default_workers()` on purpose. The limit here is not
#: cores - the threads are asleep in libcurl - it is how many concurrent range
#: requests one public anonymous bucket and one site proxy will answer without
#: either starting to shed. 16 is what was measured good on this host
#: (2026-08-02); a bigger number buys nothing once the proxy is the queue.
COVER_REFINE_WORKERS = 16


def cover_refine_workers() -> int:
    """`COVER_REFINE_WORKERS`, bounded by the host's own CPU budget.

    `AERIAL_COVER_WORKERS` overrides it. An invalid or non-positive value is
    ignored in favour of the default, the same posture `default_workers()`
    takes with `AERIAL_WORKERS`: a typo must not stop a national run.
    """
    from data.aerial.corpus.parallel import default_workers

    raw = os.environ.get("AERIAL_COVER_WORKERS")
    if raw:
        try:
            override = int(raw)
            if override > 0:
                return override
        except ValueError:
            pass
    # Never fewer than the shared budget allows, but also never fewer than 1 on
    # a two-core box, where `default_workers()` itself bottoms out.
    return max(1, min(COVER_REFINE_WORKERS, default_workers()))


def _stalled(stats: dict, state: dict, stall_limit: int) -> None:
    stats["failed"] += 1
    state["stalls"] += 1
    if state["stalls"] >= stall_limit:
        state["stopped"] = True


# --- resolving a drawn cell against its route's own index -------------------
#
# `discover_pool` draws ground; this turns ground into something fetchable. It
# is here rather than in `corpus.discover_pool` for the same reason
# `worldcover_refiner` is: it is the one part that reaches the network, and the
# sampler stays a pure function with the reaching-out injected. The pure halves
# it leans on - `resolution_buckets` and `match_cells_to_tiles` - live in the
# corpus module where they can be tested without a wiring layer.
#
# The driver is each product's OWN discovery driver, taken from the same
# `SourcePlan` the AOI path uses, so the probe modules stay the one place a
# route's endpoint, collection and asset key are written down. There is no
# second STAC client here.

#: Items one query may return before its answer is treated as truncated.
#: Generous on purpose: a bucket is 20 km of ground and the densest release-
#: ready index (swisstopo, 1 km items) puts ~400 items in one, so hitting this
#: means the bucket is unexpectedly dense and "no covering item" cannot be told
#: from "did not look far enough" - which is reported, not guessed at.
RESOLUTION_QUERY_LIMIT = 1000

#: Per-route overrides, because a service may refuse the default outright.
#: Measured 2026-08-02: `SI.GURS.DTS:PS_LIST5` answers `count=300` and returns
#: HTTP 400 for `count=400`, so the default made EVERY Slovenian cell an
#: `index_error` - found by the drop counter, which is what it is for. A 20 km
#: bucket holds 72 of its 2,250 x 3,000 m sheets, so 250 is four times what the
#: bucket can contain and still inside what the server will answer.
RESOLUTION_QUERY_LIMITS: dict[str, int] = {
    "si_dof/dof050": 250,
}

#: Routes whose index cannot serve a drawn cell, and are therefore never
#: queried. Keyed as `SourcePlan.key`; the value is
#: `(reason, measurement)` - the reason from `RESOLUTION_DROP_REASONS` that the
#: cells are dropped under, and the measurement that justifies not asking.
#:
#: A route named here LOSES its cells: they are dropped and counted, not pooled
#: with nothing to fetch. That is the honest outcome of both alternatives being
#: worse - keeping them is the 0-of-36 Task 8 measured, and querying anyway is
#: the request count in the note, spent to be told the same thing.
#:
#: The entry that remains was measured live on 2026-08-02 and has a named fix
#: that is a plan change, not a resolution change. Task 11's report carries it.
#:
#: `us_naip/naip_pc` was here and is not any more. Its note said the index was
#: fine and the plan was one plan short - one `DiscoveryPlan` per UTM zone -
#: and Task 12 built exactly that, so the declaration would now be turning
#: away cells the catalogue can answer for. What proves it is gone is the drop
#: counter, not this comment: NAIP's `dropped_by_reason` no longer carries
#: `tile_crs_mismatch` at all.
#: `nz_linz/nz_imagery` was here and is not any more. Its note said the fix
#: was "an index LINZ publishes, or one built once and cached" - and the index
#: turned out to be published already, in the root `catalog.json` nobody was
#: reading: 823 collections as `rel: child` links whose href carries region,
#: survey years, GSD and CRS, each collection carrying the authoritative bbox
#: and temporal interval, and each item id carrying its own EPSG:2193 geometry
#: on the Topo50 grid. Discovery is now 26 GETs for a whole national run
#: instead of 2,105 per bucket. What proves it is gone is the drop counter,
#: not this comment: LINZ's `dropped_by_reason` no longer carries
#: `index_unavailable` at all.
#:
#: The dict is deliberately left empty rather than deleted. It is the one
#: place a route may be switched off, and it is guarded by a test that every
#: key names a real product and carries a measurement, so an empty table is a
#: statement that every release-ready route can now answer for its own ground.
UNRESOLVABLE_INDEX_ROUTES: dict[str, tuple[str, str]] = {}


def driver_tile_resolver(plans: Sequence[SourcePlan], report: dict, *,
                         drivers: dict | None = None,
                         bucket_m: float | None = None,
                         query_limit: int = RESOLUTION_QUERY_LIMIT,
                         query_limits: dict | None = None,
                         unresolvable: dict | None = None,
                         index_root=None, now=None,
                         allow_stale_index: bool = False):
    """A `tile_resolver` for `discover_pool`: one index query per region, and
    for an indexed route, that query is a LOCAL READ.

    ONE QUERY PER BUCKET, NOT PER CELL. `resolution_buckets` groups a pass's
    cells into 20 km squares of the product's own CRS and this issues one
    `driver.search` per bucket, then matches the answer to every cell inside it
    locally. 39,209 cells at one query each would be tens of thousands of
    requests against public national catalogues; the count this achieves is in
    `report['tile_resolve']`, per product, so it is measured rather than
    claimed.

    ONE FETCH PER PRODUCT, NOT ONE REQUEST PER BUCKET (Task 16). A bucket query
    is still a network round trip - ~1.1 s through this site's proxy - and
    NAIP's national ground is ~20,000 buckets over four draw rounds, which is
    the hours a `--limit 50000` run has always died in. So a product with a
    cached item index under `index_root` is served by
    `item_index.LocalItemIndex` instead: the same `search` signature, answered
    from disk, `http_requests == 0` however many buckets are asked. The count
    of each is in `report['tile_resolve']` - `queries` is what was asked,
    `http_requests` is what it cost.

    A product with NO cached index queries live, exactly as before, so a
    checkout that has never run `scripts/fetch_item_indexes.py` still works. A
    product whose cache has EXPIRED or does not match its lock is refused, and
    its cells drop under `index_stale` / `index_corrupt` - see the module
    header of `drivers/discovery/item_index.py` for why that fails closed
    rather than falling back to the querying that does not finish.

    `drivers` is injectable so no test builds a live driver, matching
    `worldcover_refiner`'s `read_window`; passing it also switches the cache
    lookup off, so a unit test cannot pick up whatever happens to be on this
    host's disk.
    """
    from data.aerial.corpus.discover_pool import (
        RESOLUTION_BUCKET_M, CellResolution, match_cells_to_tiles,
        resolution_buckets,
    )
    from data.aerial.drivers.discovery import item_index as ii
    from rasterio.warp import transform_bounds

    bucket_m = RESOLUTION_BUCKET_M if bucket_m is None else bucket_m
    declared = (UNRESOLVABLE_INDEX_ROUTES if unresolvable is None
                else dict(unresolvable))
    query_limits = (RESOLUTION_QUERY_LIMITS if query_limits is None
                    else dict(query_limits))
    by_key = {p.key: p for p in plans}

    # The cache is consulted only when the caller has not injected drivers, so
    # a unit test's fake catalogue is never shadowed by a real index on disk.
    cached: dict[str, object] = {}
    refused: dict[str, tuple[str, str]] = {}
    root = ii.ITEM_INDEX_DIR if index_root is None else Path(index_root)
    if drivers is None:
        cached, refused = ii.open_indexes(root=root, now=now,
                                          allow_stale=allow_stale_index)
    unresolvable = {**refused, **declared}
    built: dict[str, object] = dict(cached)
    built.update(drivers or {})
    stats: dict = {"queries": 0, "buckets": 0, "cells": 0, "resolved": 0,
                   "http_requests": 0,
                   "bucket_m": bucket_m, "query_limit": query_limit,
                   "unresolvable": {k: v[0] for k, v in unresolvable.items()},
                   "allow_stale_index": bool(allow_stale_index),
                   "index_root": str(root),
                   "cached_indexes": sorted(cached),
                   "refused_indexes": {k: v[0] for k, v in refused.items()},
                   "per_product": {}}
    report["tile_resolve"] = stats

    def driver_for(key: str):
        if key not in built:
            harness = by_key.get(key)
            if harness is None or harness.discovery is None:
                # Silence here would be a product resolving nothing for a
                # wiring reason and reporting it as absent imagery.
                raise NationalPlanError(
                    f"product {key!r} is on an item-index route but the "
                    f"harness plan supplies no discovery driver for it, so a "
                    f"drawn cell cannot be matched to an asset. Every "
                    f"non-rendered route needs its `SourcePlan.discovery`.")
            built[key] = harness.discovery()
        return built[key]

    def resolve(plan, refs):
        per = stats["per_product"].setdefault(
            plan.key, {"queries": 0, "cells": 0, "resolved": 0, "dropped": {}})
        per["cells"] += len(refs)
        stats["cells"] += len(refs)

        def dropped(reason: str, n: int = 1) -> None:
            per["dropped"][reason] = per["dropped"].get(reason, 0) + n

        refusal = unresolvable.get(plan.key)
        if refusal:
            reason, note = refusal
            per["note"] = note
            per["reason"] = reason
            dropped(reason, len(refs))
            return [CellResolution(reason=reason)] * len(refs)

        driver = driver_for(plan.key)
        harness = by_key.get(plan.key)
        vintage = getattr(harness, "vintage", None)
        index = cached.get(plan.key)
        if index is not None:
            # The one thing a lock can be right about and still wrong for THIS
            # plan: an index fetched for 2021-2024 cannot answer 2015-2024, and
            # the years it never fetched would read as ground nobody flew.
            if not index.lock.covers_vintage(vintage):
                per["note"] = (
                    f"cached index built for vintage {index.lock.vintage}, "
                    f"plan asks for {vintage}; re-run "
                    f"scripts/fetch_item_indexes.py --refresh")
                per["reason"] = "index_vintage_mismatch"
                dropped("index_vintage_mismatch", len(refs))
                return [CellResolution(reason="index_vintage_mismatch")] * len(refs)
            per["index"] = {"source": "cache", "items": index.lock.items,
                            "fetched_at": index.lock.fetched_at,
                            "age_days": round(index.lock.age_days(
                                now or datetime.now(timezone.utc)), 2),
                            "stale": bool(allow_stale_index
                                          and index.lock.is_stale(
                                              now or datetime.now(timezone.utc)))}
        else:
            per["index"] = {"source": "live"}
        limit = query_limits.get(plan.key, query_limit)
        per["limit"] = limit
        out: list = [None] * len(refs)
        for bbox, indices in resolution_buckets(refs, bucket_m=bucket_m):
            stats["buckets"] += 1
            aoi = tuple(transform_bounds(plan.crs, "EPSG:4326", *bbox))
            stats["queries"] += 1
            per["queries"] += 1
            try:
                tiles = driver.search(aoi, vintage=vintage, limit=limit)
            except Exception as exc:                              # noqa: BLE001
                # A few examples, not one per bucket: a dead endpoint would
                # otherwise put a string in the report for every 20 km of the
                # country. The COUNT is in `dropped['index_error']`.
                errors = per.setdefault("errors", [])
                if len(errors) < 5:
                    errors.append(f"{type(exc).__name__}: {exc}")
                for i in indices:
                    out[i] = CellResolution(reason="index_error")
                    dropped("index_error")
                continue
            # An answer at the limit is incomplete, and a cell it did not cover
            # must not be reported as ground the survey never flew.
            truncated = len(tiles) >= limit
            answers = match_cells_to_tiles(plan.crs, [refs[i] for i in indices],
                                           tiles)
            for i, answer in zip(indices, answers):
                if not answer.tiles and truncated and \
                        answer.reason == "no_covering_item":
                    answer = CellResolution(reason="index_truncated")
                out[i] = answer
                if answer.tiles:
                    per["resolved"] += 1
                    stats["resolved"] += 1
                else:
                    dropped(answer.reason)
        # What this product's answers actually cost. Zero for a cached index -
        # the number this task is about - and one per bucket for a live one.
        per["http_requests"] = int(getattr(driver, "http_requests", 0))
        stats["http_requests"] = sum(
            int(getattr(built.get(key), "http_requests", 0) or 0)
            for key in built)
        return out

    return resolve


def national_discovery_report(result, plans: Sequence, *, targets,
                              seconds: float) -> dict:
    """What the discovery decided, and what it decided it from.

    The census, the built-fraction threshold and the redistribution are here
    because they are the DECISION: a block short of ground and a block that
    absorbed somebody else's deficit produce the same pool size, and only these
    numbers tell them apart. They do not survive the pool codec - `read_pool`
    returns a plain `PoolResult` - so this report is where they live.
    """
    from data.aerial.corpus.discover_pool import (
        DEFERRED_CAP_REASONS, RESOLUTION_DROP_REASONS,
    )

    return {
        "mode": "national",
        "seconds": round(seconds, 1),
        # The parameter the whole census rests on (design D2): supply was
        # measured at this built fraction and a different one measures a
        # different corpus.
        "built_threshold": result.built_threshold,
        "targets": dict(targets),
        "pool_entries": len(result.entries),
        # One row per PLAN, not per product: a programme flown per UTM zone
        # contributes one row per zone, each with its own `crs` and `bounds`,
        # because that is exactly what was drawn. The per-product counts are
        # `resolution` below, where the zones of one product are summed.
        "products": [{"key": p.key, "block": p.block, "country": p.country,
                      "crs": p.crs, "route_id": p.route_id,
                      "bounds": [round(v, 4) for v in p.footprint.bounds],
                      # A synthetic tile can only be fetched when its href is
                      # the same for every crop, i.e. on a rendered route. An
                      # item-index route's href is per item and is resolved at
                      # fetch time, which this stage does not do - said here
                      # rather than left for the fetch to discover.
                      "fetchable_from_plan_href": bool(p.route_rendered),
                      "coverage_note": NATIONAL_COVERAGE[p.key].note}
                     for p in plans],
        # Requirement 4 of Task 11: fetchability as a MEASURED count rather
        # than the per-route prediction `fetchable_from_plan_href` above, which
        # is now only half the story - an item route resolved against its own
        # index is fetchable from the ITEM's href, not the plan's.
        "pool_fetchable": result.fetchable,
        "resolution": [{"key": r.key, "route_rendered": r.route_rendered,
                        "offered": r.offered, "resolved": r.resolved,
                        "dropped": r.dropped, "admitted": r.admitted,
                        "fetchable": r.fetchable,
                        "kept_unfetchable": r.kept_unfetchable,
                        "dropped_by_reason": dict(r.dropped_by_reason),
                        "reason": r.reason}
                       for r in result.resolution],
        "resolution_drop_reasons": {
            reason: RESOLUTION_DROP_REASONS[reason]
            for reason in sorted({k for r in result.resolution
                                  for k in r.dropped_by_reason})
            if reason in RESOLUTION_DROP_REASONS},
        "blocks": [{"block": b.block, "counts": dict(b.counts),
                    "supply": dict(b.supply), "target": dict(b.target),
                    "capped": dict(b.capped), "final": dict(b.final)}
                   for b in result.blocks],
        "redistribution": [{"unit": r.unit, "deficit": r.deficit,
                            "moved": dict(r.moved), "unplaced": r.unplaced}
                           for r in result.redistribution],
        "shortfalls": dict(result.shortfalls),
        "reasons": dict(result.reasons),
        # Two halves of one story: the caps that were ENFORCED and how often
        # each turned a crop away, and the caps this stage could not evaluate
        # at all. A deferred cap is absent from `cap_binds` rather than sitting
        # at 0, because a 0 reads as "enforced, never bound".
        "cap_binds": dict(result.cap_binds),
        "deferred_caps": list(result.deferred_caps),
        "deferred_cap_reasons": {name: DEFERRED_CAP_REASONS[name]
                                 for name in result.deferred_caps
                                 if name in DEFERRED_CAP_REASONS},
        "refusals": [{"source_id": r.source_id, "product_id": r.product_id,
                      "reason": r.reason} for r in result.refusals],
        "per_source_pool": _counter(f"{e.source_id}/{e.product_id}"
                                    for e in result.entries),
    }


def national_discovery(plans: Sequence[SourcePlan], registry, probe_store,
                       args, report: dict, out_root: Path, *, stamp=None,
                       uses: Sequence[str] | None = None):
    """The `--national` discovery stage: census, cap, redistribute, draw.

    Returns a `DiscoveryResult`, which IS a `PoolResult`, so `run_ingest(pool=)`
    takes it unchanged and every stage after fetch is the same code the AOI
    path runs. The pool is written here rather than by `run_ingest`, which
    deliberately never overwrites a pool it was handed.

    `uses` is THIS build's rights, and passing it matters more here than
    anywhere else. Left unset, `national_plans` falls back to `DEFAULT_USES`,
    which asks for `redistribute_pixels_crops` on top of `train_research` - so
    a private build gated its own products under one profile at the top of
    main() and then planned its footprints under a stricter one.

    Measured against the registry that is exactly `at_bev/dop_rgb`: Austria is
    usable for research and not for redistribution, and it is the source added
    to answer the built and mountain shortfall. It does not go missing quietly
    - `national_plans` raises `NationalPlanError` for any harness product no
    national plan covers, so the mismatch stops the run on its first command
    rather than yielding a pool one product short. Which is the guard doing its
    job, and pointing here.
    """
    from data.aerial.corpus.discover_pool import discover_pool
    from data.aerial.corpus.ingest import POOL_FILENAME
    from data.aerial.corpus.plan_pool import write_pool
    from data.aerial.corpus.strata import load_strata

    t0 = time.monotonic()
    dplans = national_plans(plans, registry, probe_store, uses=uses)
    targets = national_targets(args.limit)
    print(f"  national: {len(dplans)} product footprint(s), targets {targets}",
          flush=True)
    strata = load_strata()
    # Its own dict, folded into the discovery report below rather than dropped
    # at the top level: what the refiner did is part of how this pool was
    # discovered, and a reader should not have to know that to find it.
    refine_report: dict = {}
    refiner = worldcover_refiner(refine_report) if args.cover_refine else None
    # Always on, unlike the refiner: a pool drawn without it is a pool whose
    # item-index products cannot be fetched at all, which is the 28.1% Task 8
    # measured. The queries it costs are counted in the report.
    resolve_report: dict = {}
    resolver = driver_tile_resolver(
        plans, resolve_report,
        allow_stale_index=getattr(args, "allow_stale_index", False))
    result = discover_pool(dplans, strata, targets=targets, seed=args.seed,
                           cover_refiner=refiner, tile_resolver=resolver)
    report["discovery"] = national_discovery_report(
        result, dplans, targets=targets, seconds=time.monotonic() - t0)
    # Present and null when the pass was skipped, never absent: an absent key
    # cannot be told from an older report that did not have the field.
    report["discovery"]["cover_refine"] = refine_report.get("cover_refine")
    report["discovery"]["tile_resolve"] = resolve_report.get("tile_resolve")
    # The profile rides with the pool: it records which gate these crops
    # passed, and `check_resumed_pool_profile` refuses to re-enter it under
    # another one.
    write_pool(result, out_root / POOL_FILENAME, stamp=stamp)
    for block in result.blocks:
        print(f"  census {block.block:16s} " + " ".join(
            f"{unit}={block.counts.get(unit, 0)}"
            for unit in sorted(block.counts)), flush=True)
    print(f"  pool {len(result.entries)} entries, "
          f"{result.fetchable} fetchable, "
          f"{len(result.shortfalls)} unit(s) short", flush=True)
    for res in result.resolution:
        if res.dropped or res.kept_unfetchable:
            print(f"  resolve {res.key:32s} {res.resolved}/{res.offered} "
                  f"resolved, dropped {dict(sorted(res.dropped_by_reason.items()))}"
                  + (f", kept unfetchable {res.kept_unfetchable}"
                     if res.kept_unfetchable else ""), flush=True)
    return result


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
#: How many WorldCover windows are read at once. See `cover_labels` - this is
#: the amount of the stall guarantee the stage spends to stop being serial.
COVER_READ_WAVE = 8


def cover_labels(candidates, report: dict, *,
                 timeout_s: float | None = None,
                 stall_limit: int | None = None,
                 workers: int | None = None) -> dict:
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
        LocalFirstTileOpener, absent_tiles_from_lock, label_crops,
        worldcover_gdal_env, worldcover_tiles_dir,
    )
    from data.aerial.corpus.parallel import default_workers

    t0 = time.monotonic()
    # Local mirror first, remote as the fallback - the same opener the national
    # refinement pass uses (Task 14), so the two stages cannot disagree about
    # where a WorldCover window comes from.
    root = worldcover_tiles_dir()
    opener = LocalFirstTileOpener(
        root,
        remote_opener=lambda key: rasterio.open(
            f"/vsis3/{WORLDCOVER_BUCKET}/{key}"),
        absent=absent_tiles_from_lock(root))
    with rasterio.Env(**worldcover_gdal_env()):
        result = label_crops(
            candidates, open_dataset=opener,
            timeout_s=COVER_READ_TIMEOUT_S if timeout_s is None else timeout_s,
            stall_limit=COVER_STALL_LIMIT if stall_limit is None else stall_limit,
            # Parallel reads: 0.041 s per window is 44 min over M1's 64k
            # crops and ~2.3 h at M2's 200k, and the reads are independent.
            # The stall guard still bounds a dead bucket, now to one wave.
            # A WAVE of reads is issued before its stalls are counted, so a
            # bucket that dies mid-wave costs at most this many parked threads
            # instead of one. Capped well below `default_workers()`: the stage
            # is 0.041 s of WAITING per crop, so 8 already removes most of the
            # 2.3 h this costs at 200k, and every extra thread past that buys
            # little while widening exactly the guarantee it is spending.
            workers=COVER_READ_WAVE if workers is None else workers)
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
        # Where the windows came from, and which tiles the mirror did not hold.
        "tiles": opener.report(),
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
        #
        # STILL A LAST RESORT, EVEN WITH chain=False. Measured 2026-08-05 on
        # the wedged login-node run: `kill -USR1` wrote 576 lines of stacks and
        # then killed the process with SIGSEGV mid-dump (systemd recorded
        # status=139), the same instability that makes
        # `dump_traceback_later(repeat=True)` unusable here. Walking 128 Python
        # frames while GDAL's threads are live is not safe in this process.
        # So: expect a dump to END the run. Take one when the run is already
        # wedged and worth nothing alive - which is exactly when it paid off,
        # since those 576 lines identified the `load_registry` bottleneck that
        # no amount of /proc inspection had.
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


def build_parser() -> argparse.ArgumentParser:
    """The command line, as data. Separate from `main` so a test can assert a
    default without running a build - `--national` in particular, whose whole
    contract is that it is OFF unless asked for."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limit", type=int, default=200,
                        help="shipped-crop target; the pool is over-built 1.7x "
                             "against it, exactly as the pilot is")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--workers", type=int, default=8,
                        help="8 is the measured concurrency knee for OGC routes")
    parser.add_argument("--max-in-flight", type=int, default=None,
                        help="groups fetched at once across ALL hosts; default "
                             "workers x len(hosts). Exists so this can be measured "
                             "rather than assumed - benchmark it on DISJOINT crop "
                             "slices, since re-fetching the same crops warms the "
                             "sources and fakes the result (2026-08-04: wide beat "
                             "narrow 234s vs 325s, counterbalanced)")
    parser.add_argument("--group-timeout", type=float, default=None,
                        help="wall-clock budget for ONE crop group, seconds. "
                             "Per SOURCE, not global: swisstopo reads ~105 Mpx "
                             "per 1 Mpx crop and cannot use its overviews, so "
                             "the default that suits a 2.9 Mpx NAIP read is a "
                             "hang detector that fires on healthy work")
    parser.add_argument("--host-failure-limit", type=int, default=None,
                        help="consecutive timed-out groups before a host is "
                             "dropped for the run. Three killed both alpine "
                             "lanes on 2026-08-14 and shed 6,077 crops from "
                             "10 timeouts; an expensive source needs more")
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
    parser.add_argument("--fetched-only", action="store_true",
                        help="--resume-fetched only: restrict the pool to crops "
                             "already on disk and attempt no fetch at all. This "
                             "is how a milestone is built over a knowingly "
                             "incomplete fetch: resuming normally would retry "
                             "every unfetched entry, and a retry this node "
                             "cannot route persists a read_failed that retires "
                             "the crop for good. Implies --allow-incomplete, "
                             "because the whole point is that the fetch is "
                             "incomplete and that is fine")
    parser.add_argument("--allow-incomplete", action="store_true",
                        help="resume even though some pool entries were never "
                             "fetched. Every one of them is retried here, and a "
                             "retry this machine cannot route is persisted as a "
                             "read_failed rejection that retires the crop for "
                             "good; without this flag such a resume is refused")
    parser.add_argument("--device", default=None,
                        help="cuda or cpu; default picks cuda when available")
    parser.add_argument("--national", action="store_true",
                        help="draw the pool from each product's real footprint "
                             "(admin boundaries + the two GHSL strata rasters) "
                             "instead of build_plans()'s hand-placed AOI boxes. "
                             "OFF by default: every existing invocation keeps "
                             "the AOI path unchanged")
    parser.add_argument("--no-cover-refine", dest="cover_refine",
                        action="store_false",
                        help="--national only: skip the WorldCover refinement "
                             "pass. The two strata rasters decide built, "
                             "rural_village and water on their own; without "
                             # `%%`, not `%`: argparse runs every help string
                             # through %-formatting, and a bare per-cent sign
                             # crashed `--help` outright.
                             "the refiner the other three units (45%% of the "
                             "corpus) come back short and SAY so. This is the "
                             "census-only run: `--national --no-cover-refine "
                             "--stop-after discovery` measures supply in "
                             "seconds and fetches nothing")
    parser.add_argument("--lane", default=None, metavar="NAME",
                        help="write this run's reports and candidate table "
                             "under lanes/NAME/ instead of the output root, so "
                             "concurrent lanes never share a written filename. "
                             "Defaults to the --only-source value when that "
                             "names exactly one source. pool.json and the crops "
                             "tree stay shared and are safe: the pool is "
                             "read-only during a lane, and crop filenames "
                             "already carry the product")
    parser.add_argument("--private-research", action="store_true",
                        help="build a PRIVATE corpus: gate discovery and fetch "
                             "on ('train_research',) only, and stamp "
                             "distributable=false into the pool, reports and "
                             "manifests. Sources still need real archived, "
                             "hashed evidence that train_research is granted - "
                             "this narrows which rights are demanded, it does "
                             "not grant any. A corpus built this way can never "
                             "be published: every release path refuses on the "
                             "stamp, and the remedy is a rebuild, not a "
                             "licence review")
    parser.add_argument("--only-source", nargs="+", default=None, metavar="SOURCE_ID",
                        help="restrict this run to these source ids, so one "
                             "detached job can own one source. The pool and the "
                             "crops tree stay shared; crop filenames already "
                             "carry the product, so lanes cannot collide. A "
                             "source absent from the pool is an error, not an "
                             "empty run")
    parser.add_argument("--allow-stale-index", action="store_true",
                        help="--national only: answer from a cached item index "
                             "(scripts/fetch_item_indexes.py) even when it is "
                             "older than its lock trusts it for. OFF by "
                             "default, and the refusal is deliberate: a stale "
                             "snapshot resolves cells to hrefs a catalogue may "
                             "already have withdrawn, and failing over to "
                             "per-bucket querying instead is correct and takes "
                             "hours. The report records that this was used")
    parser.set_defaults(cover_refine=True)
    return parser


def check_resumed_pool_profile(pool_stamp, build_profile: str) -> None:
    """Refuse to resume a pool that was discovered under a different profile.

    A pool records which crops passed which gate. Resuming a
    `private_research` pool as a `release` build would launder it: those crops
    were selected through a gate that only ever asked about research use, and
    packaging them for publication would mean nothing in their history ever
    passed a redistribution check.

    The downgrade is refused too. A release pool resumed privately is not
    harmful, but it produces a corpus stamped undistributable from crops that
    were in fact cleared - a false record, and this guard exists to keep the
    record true, so it does not special-case the harmless direction.

    An UNSTAMPED pool predates the stamp and cannot be shown to have passed a
    redistribution gate. Absence of evidence is not permission, so it may be
    resumed for private work and never carried into a release build.
    """
    if pool_stamp is None:
        if build_profile == "release":
            raise SystemExit(
                "this pool is unstamped (no build stamp): it predates build "
                "profiles and cannot be shown to have been discovered under "
                "the release gate. Resume it with --private-research, or "
                "rediscover the pool for a release build.")
        return
    found = pool_stamp.get("build_profile")
    if found != build_profile:
        raise SystemExit(
            f"pool was discovered under the {found!r} profile but this run is "
            f"{build_profile!r}. Refusing: a pool records which crops passed "
            "which gate, and re-entering it under another profile would "
            "misstate that. Rediscover the pool under the profile you want.")


def filter_pool_by_source(entries, only_source):
    """Scope a pool to the sources one lane owns. `None`/empty means all.

    The multi-source push runs one detached job per source, so each lane draws
    the same shared pool and takes only its own entries. Crop filenames are
    already `<product>__<crs>__<tile>`, so lanes writing into one `crops/`
    tree cannot collide - which is why the pool can stay shared and no
    100 GB merge is needed.

    Filtering on `source_id` rather than on host is deliberate: one host can
    serve several sources (OpenAerialMap serves MA, MX and GH from a single
    bucket) and a source can change hosts between runs. The source is the unit
    a lane owns.

    A requested source that the pool does not contain is a hard error, not an
    empty result. An empty lane writes no crops, reports no rejections and
    exits 0 - indistinguishable from a lane that finished its work - so a
    typo'd id would read as success and the lane would never be missed.
    """
    if not only_source:
        return entries
    wanted = list(dict.fromkeys(only_source))
    present = {e.source_id for e in entries}
    unknown = [s for s in wanted if s not in present]
    if unknown:
        raise SystemExit(
            f"--only-source named {unknown}, which the pool does not contain; "
            f"it holds {sorted(present)}. Refusing to run an empty lane: it "
            "would write nothing, reject nothing and exit 0, which looks "
            "exactly like a lane that finished.")
    keep = set(wanted)
    return [e for e in entries if e.source_id in keep]


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.resume_fetched and args.stop_after == "discovery":
        parser.error("--resume-fetched runs no discovery, so --stop-after "
                     "discovery would never be reached")
    if args.resume_fetched and args.national:
        parser.error("--resume-fetched runs no discovery at all, so --national "
                     "would have no effect; the pool the fetch ran on is the "
                     "pool this run works")

    # Settle egress BEFORE anything opens a socket, and from one place, so the
    # `requests` stack and GDAL's libcurl cannot disagree. Measured 2026-08-11:
    # on a compute node 14 of 17 source hosts have no direct route at all, and
    # the 2026-08-10 run took `fetch_on_login_node.sh`'s login-node proxy purge
    # onto vfp004 - every foreign host then timed out, tripped
    # `consecutive_timeouts`, and 16,494 crops were shed as host_circuit_open.
    from data.aerial.drivers.transport import egress
    _egress_mode = egress.apply_process_env()
    print(f"egress: {_egress_mode} (node {socket.gethostname()})", flush=True)

    # The rights this build asserts, chosen once and threaded everywhere, so
    # the gate that selects products and the stamp that forbids publishing can
    # never describe different runs.
    from data.aerial.corpus.package import build_stamp
    from data.aerial.gate import uses_for_profile
    # A lane's name defaults to the single source it owns, so the common case
    # needs no second flag and cannot disagree with itself.
    lane_name = args.lane
    if lane_name is None and args.only_source and len(args.only_source) == 1:
        lane_name = args.only_source[0]

    build_profile = "private_research" if args.private_research else "release"
    build_uses = uses_for_profile(build_profile)
    stamp = build_stamp(build_profile)
    print(f"profile: {build_profile}  uses={list(build_uses)}  "
          f"distributable={stamp['distributable']}", flush=True)

    from data.aerial.corpus.allocate import BLOCK_SHARES, allocate, quota_table
    from data.aerial.corpus.candidate import read_parquet
    from data.aerial.corpus.ccr import build_ccr
    from data.aerial.corpus.ingest import POOL_FILENAME, run_ingest
    from data.aerial.corpus.package import SHARD_SIZE, package
    from data.aerial.corpus.plan_pool import (
        QUOTA_FAMILY_SHARES, pool_targets, read_pool,
    )
    from data.aerial.corpus.season import season_shortfalls, season_table
    from data.aerial.corpus.splits import make_splits
    from data.aerial.gate import usable_products
    from data.aerial.probe.runner import ProbeStore
    from data.aerial.sources.loader import load_registry
    from data.aerial.sources.stores import LicenceStore

    out_root = Path(args.out)
    _install_stall_watchdog(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    report: dict = {"command": f"python scripts/smoke_build.py --limit {args.limit} "
                               f"--out {args.out} --seed {args.seed}"
                               + (" --national" if args.national else ""),
                    "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "limit": args.limit, "seed": args.seed, "workers": args.workers,
                    # Which ground the pool was drawn from. "resumed" is neither:
                    # the pool is a decision an earlier run already took, and
                    # saying "aoi" for it would attribute a national pool to the
                    # hand-placed boxes.
                    "discovery_mode": ("resumed" if args.resume_fetched
                                       else "national" if args.national else "aoi")}
    # Lane-local, so two concurrent lanes never write one filename. Falls
    # back to out_root when no lane is named, keeping the single-run layout.
    from data.aerial.corpus.ingest import lane_state_root
    state_root = lane_state_root(out_root, lane_name)
    state_root.mkdir(parents=True, exist_ok=True)
    if lane_name:
        print(f"lane: {lane_name}  state -> {state_root}", flush=True)
    report_path = state_root / "smoke_report.json"

    def flush():
        report_path.write_text(json.dumps(report, indent=2, sort_keys=True,
                                          default=str) + "\n")

    registry = load_registry(REGISTRY_PATH)
    probe_store = ProbeStore(PROBES_PATH)
    # Gated on THIS build's profile, not on DEFAULT_USES. Under
    # `--private-research` that is ("train_research",) - the rights a corpus
    # which is never distributed actually exercises. DEFAULT_USES remains the
    # default and the release path is unchanged.
    usable = usable_products(registry, probe_store, build_uses)
    report["gate"] = {"uses": list(build_uses),
                      "usable": sorted(f"{s.id}/{p.id}" for s, p in usable)}
    # Kept under its historical key so existing readers of the report do not
    # silently see an empty list; it means "passed THIS build's gate".
    report["gate"]["release_ready"] = report["gate"]["usable"]
    report["build"] = dict(stamp)
    print(f"gate: {len(usable)} products pass the {build_profile} gate", flush=True)

    plans = build_plans()
    planned = {p.key for p in plans}
    report["build"] = dict(stamp)
    # A product that passes the gate but has no AOI plan would be skipped in
    # silence, and a smoke build that skips a product proves nothing about it.
    #
    # `--only-source` narrows what this run claims to cover, so it narrows what
    # the guard demands: naming the sources IS the statement that the others
    # are out of scope, and it is recorded in the report. Without it the guard
    # is unchanged and still covers everything the gate passed. This is what
    # lets a milestone build over an existing pool proceed while a source that
    # has no crops yet - at_bev, admitted by the private gate on 2026-08-11 and
    # not yet fetched - is still waiting for its plan.
    covered = set(report["gate"]["release_ready"])
    if args.only_source:
        in_scope = set(args.only_source)
        covered = {key for key in covered if key.split("/")[0] in in_scope}
    missing = covered - planned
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
        # Before anything reads the entries: a pool discovered under another
        # profile must not be re-entered under this one.
        from data.aerial.corpus.plan_pool import read_pool_stamp
        check_resumed_pool_profile(read_pool_stamp(pool_path), build_profile)
        pool = read_pool(pool_path)
        if args.only_source:
            kept = filter_pool_by_source(pool.entries, args.only_source)
            print(f"lane: {' '.join(args.only_source)} -> {len(kept)} of "
                  f"{len(pool.entries)} pool entries", flush=True)
            # PoolResult.entries is a tuple; keep it one so nothing downstream
            # starts depending on a list it was never given.
            pool = replace(pool, entries=tuple(kept))
            report["lane"] = {"only_source": list(args.only_source),
                              "entries": len(kept)}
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
        if args.fetched_only:
            # Restrict rather than retry: see `filter_pool_to_fetched`. Recorded
            # in full, because "the pool shrank by 16,478" is a fact about this
            # build that its report must carry rather than imply.
            on_disk = filter_pool_to_fetched(out_root, pool.entries)
            print(f"--fetched-only: {len(on_disk)} of {len(pool.entries)} pool "
                  f"entries have pixels on disk; attempting no fetch", flush=True)
            report["fetched_only"] = {
                "pool_entries": len(pool.entries),
                "kept": len(on_disk),
                "dropped": len(pool.entries) - len(on_disk),
                "dropped_by_host": missing}
            pool = replace(pool, entries=tuple(on_disk))
            missing, unfetched = {}, 0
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
        print(f"stage: discovery ({report['discovery_mode']})", flush=True)
        t_disc = time.monotonic()
        if args.national:
            # The national path produces a POOL, not a tile list, and hands it
            # to `run_ingest(pool=)` - the same door `--resume-fetched` uses.
            # `tiles_by_product` stays None, which is what keeps the two paths
            # from ever being half-mixed: run_ingest consults exactly one.
            pool = national_discovery(plans, registry, probe_store, args,
                                      report, out_root, stamp=stamp,
                                      uses=build_uses)
        else:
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
        max_in_flight=args.max_in_flight,
        **({"group_timeout_s": args.group_timeout}
           if args.group_timeout else {}),
        **({"host_failure_limit": args.host_failure_limit}
           if args.host_failure_limit else {}),
        state_root=state_root,
        driver_for=smoke_driver_factory(plans, registry, meter))
    report["timings"]["ingest_s"] = round(time.monotonic() - t_ing, 1)
    report["ingest"] = json.loads((state_root / "ingest_report.json").read_text())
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
        (state_root / "smoke_report.fetch.json").write_text(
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
    # and its network figures would describe the wrong host. Not under
    # --national either, and for the same reason: it picks a real discovered
    # tile per product, and national discovery produces no tile list at all.
    if not args.skip_calibrate and tiles_by_product is not None:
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

    # --- splits, and the source cap, together ---
    #
    # These two constrain each other, so they are solved together rather than
    # in sequence. The 10 km buffer discards ~10% of the selection and the
    # discard is not uniform across sources, so a corpus that satisfied the cap
    # at allocation ships over it - M1 was rebalanced to 50% and shipped at
    # 51.55%. Trimming afterwards fixes the mix and breaks the splits: the
    # assignment still names crops the trim removed, and `build_rows` iterates
    # the assignment, so packaging raises KeyError on the first one.
    #
    # So: split, trim, and if the trim removed anything, split again over what
    # is left. It converges because each pass only ever REMOVES crops, and in
    # practice it settles in one or two - the drift is a few percent, not a
    # rewrite. The bound is there because a loop that cannot say when it has
    # failed is worse than one that stops.
    from data.aerial.corpus.allocate import trim_to_source_cap

    share = float(Fraction(alloc.caps.source_share))
    capped: dict[str, int] = {}
    for attempt in range(1, 4):
        families = {c.crop_id: (scene[c.crop_id].primary_family
                                or scene[c.crop_id].top1_family)
                    for c in selected}
        split_result = make_splits(
            selected, families=families,
            seasons={c.crop_id: seasons[c.crop_id] for c in selected},
            cap=max(1, args.limit // 20), seed=str(args.seed))
        shipped = [c for c in selected if c.crop_id in split_result.assignment]

        kept, dropped = trim_to_source_cap(
            shipped, share=share,
            source_key=lambda c: c.source_id,
            quality_key=lambda c: c.quality_score)
        if not dropped:
            break
        for source, n in dropped.items():
            capped[source] = capped.get(source, 0) + n
        print(f"  source cap: dropped {sum(dropped.values())} crops "
              f"({dropped}) so no source exceeds {share:.0%} of the corpus; "
              f"re-splitting what is left (pass {attempt})", flush=True)
        keep = {c.crop_id for c in kept}
        selected = [c for c in selected if c.crop_id in keep]
    else:
        # Three passes without settling means the trim and the buffer are
        # fighting each other, which is a finding rather than something to
        # grind at. Ship what the last pass agreed on and say so.
        report["source_cap_unsettled"] = True
        print("  source cap: still trimming after 3 passes; shipping the last "
              "agreed set", flush=True)

    shipped = [c for c in selected if c.crop_id in split_result.assignment]
    report["splits"] = {
        "counts": dict(split_result.counts),
        "discarded": len(split_result.discarded),
        "discard_reasons": _counter(r for _, r in split_result.discarded),
        "min_inter_split_distance_m": split_result.min_inter_split_distance_m,
        "balance": {k: {d: round(v, 4) for d, v in dims.items()}
                    for k, dims in split_result.balance.items()},
        "shortfalls": [s.description for s in split_result.shortfalls],
    }
    report["source_cap_trim"] = dict(capped)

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
                  # Named for what it is. `package()` refuses to write a
                  # non-distributable build into a directory called "release",
                  # so this is not merely cosmetic - the two agree or the
                  # build stops.
                  out_dir=out_root / ("release" if stamp["distributable"]
                                      else "private"),
                  crops_root=out_root,
                  scene_model_id=scene[shipped[0].crop_id].model_id,
                  # THIS build's rights, not DEFAULT_USES. Without it a
                  # private build could not package at all: its redistribution
                  # rights are `unknown`, so verify_release_ready refused.
                  uses=build_uses,
                  # Two shards is right for a 200-crop smoke build and wrong
                  # for every real one: at --limit 50000 it is a 47 GB tar, at
                  # 1M a 943 GB one - unresumable to copy and unusable to
                  # stream. Cap at the module's own SHARD_SIZE so a shard stays
                  # a shard; the smoke build is below the cap and unchanged.
                  shard_size=max(1, min(args.limit // 2, SHARD_SIZE)))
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


def filter_pool_to_fetched(out_root: Path, entries) -> list:
    """The pool entries whose crop actually has pixels on disk.

    `--resume-fetched` RETRIES every entry the earlier fetch did not write, and
    that is usually right. It is wrong for a milestone build over a fetch that
    is knowingly incomplete: a retry this node cannot route persists a
    `read_failed` sidecar that retires the crop permanently, which is how 165
    good crops were lost once already, and 16k unroutable entries would spend
    the run's whole thread budget before the first QC check ran.

    So this restricts the pool instead. The fetch stage then has nothing to
    attempt - every remaining entry is `skipped`/`already_ingested` - and the
    downstream stages run over exactly the crops that exist. Nothing is
    retired, and nothing is faked: the pool that comes back IS the corpus on
    disk, and the caller records how much of the original pool it dropped.

    A crop with only a `.reject.json` is not kept. It has no pixels, so it
    cannot be a candidate, and carrying it would only re-report a rejection
    that the fetch already recorded.
    """
    from data.aerial.corpus.fetch import crop_png_path

    kept = [entry for entry in entries
            if (Path(out_root) / crop_png_path(entry)).with_suffix(".json").exists()]
    if not kept:
        raise SystemExit(
            f"--fetched-only found no crops on disk under {out_root}: every one "
            f"of the {len(list(entries))} pool entries is missing its "
            f"`<crop_id>.json` sidecar. That is an empty or wrong --out, not a "
            f"corpus of zero crops.")
    return kept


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
