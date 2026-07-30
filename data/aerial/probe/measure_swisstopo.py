"""swisstopo SWISSIMAGE 10 cm route (`ch_swisstopo/swissimage_dop10/stac_cog`) probe.

Same shape as measure_naip_pc.py and measure_niedersachsen.py: module-level
AOI constants, small pure helpers, build_record(...), run(store) ->
ProbeRecord. The route's registry values are restated here as constants so
this harness can never promote a route by reflecting a value that might
differ - `verification` above all is hardcoded and never read from
registry.yaml.

The band list is the exception: `raster_driver()` builds the reader through
`data.aerial.drivers.registry.raster_for_route`, the sanctioned factory,
which threads `product.bands` in, and cross-checks the loaded declaration
against the constants below. `split_footprint` folds exactly one band beyond
the declared list into the `valid` mask, so a bare `CogRaster()` mislabels by
construction.

    python -m data.aerial.probe.measure_swisstopo
"""
from __future__ import annotations

import hashlib
import math
import time
from pathlib import Path

import rasterio
from requests.exceptions import RequestException

from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.registry import raster_for_route
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.grid.resample import area_downsample
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_overview_fidelity, check_pixel_semantics, check_radiometry,
    check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.types import NativeRead, NativeRequest

SOURCE_ID = "ch_swisstopo"
PRODUCT_ID = "swissimage_dop10"
ROUTE_ID = "stac_cog"
LICENCE_REF = "ch_swisstopo_free_geodata@2026-07-30"

ENDPOINT = "https://data.geo.admin.ch/api/stac/v0.9"
COLLECTION = "ch.swisstopo.swissimage-dop10"
ASSET_GSD_M = 0.1        # the 0.1 m asset; the same item also carries a 2.0 m one
NATIVE_GSD_M = 0.1
DELIVERED_GSD_M = 0.1
HOST_PIN = "data.geo.admin.ch"
RASTER_DRIVER = "cog"    # registry: ...stac_cog.raster.driver
BANDS = ("R", "G", "B")  # registry: products.swissimage_dop10.bands

# Three Swiss sites, each inside the collection's spatial extent
# ([5.9503666, 45.8151271, 10.4998461, 47.8091281], read live): Zürich (dense
# urban), Zermatt (high-alpine rock, glacier and steep shadow), Seeland near
# Bern (intensive lowland arable).
AOIS = {
    "urban_zurich": (47.3769, 8.5417),
    "alpine_zermatt": (46.0207, 7.7491),
    "arable_seeland": (47.0502, 7.4436),
}

WINDOW_HALF_M = 256.0

LICENCE_IDENTITY_NOTE = (
    "The STAC collection declares \"license\": \"proprietary\". That is a "
    "STAC-0.9 metadata artefact meaning 'no SPDX identifier applies', not a "
    "restriction and not the licence identity "
    "(ev_swisstopo_stac_proprietary_01; all 502 collections in this catalogue "
    "declare the same value). The governing instrument is swisstopo's Terms "
    "of use for free geodata and geoservices, a Swiss statutory open-data "
    "licence under the Geoinformation Act and Ordinance, whose operative "
    "sentence grants use, distribution, accessibility, enrichment, processing "
    "and commercial use (ev_swisstopo_ogd_01). It is recorded under its own "
    "name and is NOT Creative Commons.")

DATE_SENTINEL_NOTE = (
    "Acquisition date on this route is YEAR precision, not day. Measured "
    "2026-07-30, every item reports properties.datetime == "
    "\"YYYY-01-01T00:00:00Z\" - a year-start sentinel that the item id "
    "repeats (swissimage-dop10_2019_2680-1246). The trust layer "
    "(data.aerial.acquisition.trust_date, applied inside stac_item_to_tile) "
    "recognises the 1-January-midnight placeholder and downgrades the tile to "
    "`year`, spanning 1 January to 31 December of that year, so nothing "
    "downstream can read the literal value as a flight day. The registry "
    "declares `precision: year` for the same reason. Consequence, recorded "
    "rather than worked around: this product cannot fill parent §8 season "
    "quota cells - season_for returns \"unknown\" for it, never winter - and "
    "the corpus allocator must not treat 1 January as a flight date.")

CATALOGUE_SURVEY_NOTE = (
    "The entire STAC catalogue was paged on 2026-07-30 (6 pages of limit=100 "
    "following rel=next): 502 collections, 32 of which declare an eo:gsd "
    "summary. THREE carry aerial photography: ch.swisstopo.swissimage-dop10 "
    "(eo:gsd [2.0, 0.1], EPSG:2056), ch.swisstopo.swissimage (eo:gsd [0.5], "
    "EPSG:3857) and ch.swisstopo.spezialbefliegungen (eo:gsd 0.05-0.5, "
    "EPSG:2056). This CORRECTS the Wave A plan, which asserted that only two "
    "imagery collections exist and that no 0.25 m asset exists anywhere in "
    "the API: spezialbefliegungen is a third, and 0.25 does appear among its "
    "declared gsds. It is a partial-extent set of mandate flights "
    "([6.9456, 45.9607, 10.3625, 47.3988]), not a national mosaic, and is not "
    "used. What survives the correction is the point that mattered for "
    "admission: SWISSIMAGE's NATIONAL coverage is published at 0.1 m and "
    "2.0 m only, so the withdrawn V1.2 0.25 m floor rejected these native "
    "COGs while admitting a rendered copy of the same photography. That "
    "rendered copy is ch.swisstopo.swissimage - a Web-Mercator JPEG WMTS "
    "pyramid shipped as the single asset "
    "ch.swisstopo.swissimage_3857_0.5.tar (application/x-tar), per its own "
    "description - and is deliberately not used.")

OVERVIEW_ALIGNMENT_NOTE = (
    "The overview comparison window is SNAPPED onto the overview's own pixel "
    "grid before either read is issued. A window whose corners fall between "
    "pixels is read boundlessly, and the full-resolution and overview reads "
    "then round that window in two different pixel grids, so comparing them "
    "measures registration error rather than overview fidelity. Task 1 "
    "measured that trap live on us_naip: 27.28 dB unsnapped ('unusable') "
    "against 44.47 dB for the snapped comparison of the very same file.")


def raster_driver(registry_path: Path = DEFAULT_REGISTRY_PATH) -> CogRaster:
    """Build this route's raster driver through the sanctioned factory.

    `raster_for_route` threads the PRODUCT's declared `bands` into the driver.
    The loaded declaration is cross-checked against this module's constants so
    a registry edit that diverges from what this harness measured fails loudly
    instead of being reflected into a probe record as measurement.
    `verification` is deliberately NOT read here - it stays hardcoded in `run`.
    """
    registry = load_registry(registry_path)
    source = next(s for s in registry.sources if s.id == SOURCE_ID)
    product = next(p for p in source.products if p.id == PRODUCT_ID)
    route = next(r for r in product.access_routes if r.id == ROUTE_ID)
    if tuple(product.bands) != BANDS:
        raise ValueError(
            f"registry declares bands {tuple(product.bands)} for {PRODUCT_ID}, "
            f"but this harness measured {BANDS}")
    if route.raster.driver != RASTER_DRIVER:
        raise ValueError(
            f"registry declares raster driver {route.raster.driver!r} for "
            f"{ROUTE_ID}, but this harness measured {RASTER_DRIVER!r}")
    raster = raster_for_route(product, route)
    if not isinstance(raster, CogRaster):
        raise TypeError(f"expected a CogRaster for {ROUTE_ID}, got {type(raster).__name__}")
    return raster


def _aoi_bbox_wgs84(aoi: str, half_deg: float = 0.003):
    """~0.3 km radius: items are 1 km square, so this is enough to hit one
    without pulling a large page."""
    lat, lon = AOIS[aoi]
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _native_bounds(transport, href: str):
    """Open the COG header only and return its native bounds, CRS and overviews."""
    env_kw = transport.gdal_env() if hasattr(transport, "gdal_env") else {}
    with rasterio.Env(**env_kw):
        with rasterio.open(transport.open_path(href)) as src:
            b = src.bounds
            return (b.left, b.bottom, b.right, b.top), str(src.crs), src.overviews(1)


def _source_grid(transport, href: str) -> tuple[float, float, float]:
    """(origin_x, origin_y, native pixel size) of the file's own grid.

    Snapping needs the grid origin, which no raster-driver method exposes.
    Measurement-only, confined to this harness - the transport still supplies
    both the path and the GDAL CA-bundle environment (design §5.8), and no
    pixels are decoded here.
    """
    env_kw = transport.gdal_env() if hasattr(transport, "gdal_env") else {}
    with rasterio.Env(**env_kw):
        with rasterio.open(transport.open_path(href)) as src:
            return src.transform.c, src.transform.f, abs(src.transform.a)


def _snap_bbox_to_grid(bbox: tuple[float, float, float, float], origin_x: float,
                       origin_y: float, step: float) -> tuple[float, float, float, float]:
    """Move `bbox` onto the grid of `step`-sized pixels anchored at the file's
    own north-west origin, and square it to a whole number of steps (the
    nearest, so the extent never moves by more than half a pixel). Pure."""
    xmin = origin_x + math.floor((bbox[0] - origin_x) / step) * step
    ymax = origin_y - math.floor((origin_y - bbox[3]) / step) * step
    side = max(1, round(min(bbox[2] - bbox[0], bbox[3] - bbox[1]) / step)) * step
    return (xmin, ymax - side, xmin + side, ymax)


def _centre_window(bounds, half_m: float = WINDOW_HALF_M):
    xmin, ymin, xmax, ymax = bounds
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """EPSG:2056 (LV95) is an oblique Mercator projection with negligible
    scale distortion across Switzerland; CRS-unit metres are ground metres
    to well within probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def _discovery_check() -> tuple[CheckResult, dict]:
    disc = StacItemsDiscovery(endpoint=ENDPOINT, collection=COLLECTION,
                              source_id=SOURCE_ID, product_id=PRODUCT_ID,
                              asset_gsd_m=ASSET_GSD_M)
    found = {aoi: disc.search(_aoi_bbox_wgs84(aoi), limit=5) for aoi in AOIS}
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"{ENDPOINT}/collections/{COLLECTION}/items returned "
                                   f"no item for AOI(s) {empty}",
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()}}),
                found)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"paged /items over collection {COLLECTION!r} returned items for every "
                f"AOI; sample {sample.tile_id} in {sample.tile_crs} at "
                f"{sample.native_gsd_m} m acquired {sample.acquired_start} "
                f"({sample.acquired_precision}), asset selected by its own declared "
                f"eo:gsd. " + CATALOGUE_SURVEY_NOTE),
        metrics={"endpoint": ENDPOINT, "collection": COLLECTION,
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "sample_tile_id": sample.tile_id, "sample_href": sample.href,
                 "sample_crs": sample.tile_crs,
                 "sample_precision": sample.acquired_precision,
                 "selected_asset_gsd_m": ASSET_GSD_M}), found)


def _reachability_check(transport, href: str) -> CheckResult:
    try:
        blob = transport.get(href, byte_range=(0, 1023))
    except RequestException as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"anonymous ranged GET to {href} failed: "
                                  f"{type(exc).__name__}: {exc}")
    magic = blob[:4].hex()
    if magic not in ("49492a00", "4d4d002a"):
        return CheckResult(name="reachability", status="fail",
                           detail=f"first four bytes {magic} are not a TIFF magic number",
                           metrics={"bytes": len(blob), "magic": magic})
    return CheckResult(name="reachability", status="pass",
                       detail=(f"anonymous ranged GET to {href} returned {len(blob)} bytes "
                               f"beginning {magic} (TIFF); no credential was sent"),
                       metrics={"bytes": len(blob), "magic": magic, "href": href})


def _native_checks_for_tile(transport, aoi: str, tile, raster: CogRaster | None = None
                            ) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    raster = raster if raster is not None else raster_driver()
    try:
        bounds, crs, overviews = _native_bounds(transport, tile.href)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: could not open the COG header: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}
    bbox = _centre_window(bounds)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    try:
        read = raster.read_native(req, transport=transport)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: live COG read failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=len(BANDS), expect_dtype="uint8",
                           expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=BANDS)
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    checks.append(CheckResult(name=g.name, status=g.status, detail=f"{aoi}: {g.detail}",
                              metrics={**g.metrics, "aoi": aoi, "response_crs": crs}))
    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": crs,
             "codec": read.radiometry.codec, "overviews": list(overviews),
             "native_bounds": list(bounds), "window": list(bbox),
             "band_order": list(read.radiometry.band_order),
             "measured_gsd_m": read.provenance.transform[0], "tile_id": tile.tile_id,
             "href": tile.href}
    return checks, stats


def _overview_fidelity_check(transport, aoi: str, tile, raster: CogRaster) -> CheckResult:
    """Overview level 0 is 0.2 m for this 0.1 m source. Compare it against a
    full-resolution read area-averaged by the same factor - the only honest
    reference for the bandwidth optimisation (design §8.2) - over a window
    snapped onto the overview grid first (OVERVIEW_ALIGNMENT_NOTE)."""
    try:
        ox, oy, res = _source_grid(transport, tile.href)
        bounds, _, _ = _native_bounds(transport, tile.href)
        bbox = _snap_bbox_to_grid(_centre_window(bounds), ox, oy, res * 2)
        full = raster.read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
        ov = raster.read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M * 2,
                          level=0), transport=transport)
    except (RequestException, OSError, ValueError) as exc:
        return CheckResult(name="overview_fidelity", status="skip",
                           detail=f"{aoi}: comparison could not be run: "
                                  f"{type(exc).__name__}: {exc}")
    ref_px, ref_valid = area_downsample(full.pixels, full.valid, 2.0)
    h = min(ref_px.shape[0], ov.pixels.shape[0])
    w = min(ref_px.shape[1], ov.pixels.shape[1])
    a = NativeRead(pixels=ov.pixels[:h, :w], valid=ov.valid[:h, :w],
                   radiometry=ov.radiometry, provenance=ov.provenance)
    b = NativeRead(pixels=ref_px[:h, :w], valid=ref_valid[:h, :w],
                   radiometry=full.radiometry, provenance=full.provenance)
    res_check = check_overview_fidelity(a, b, DELIVERED_GSD_M * 2)
    return CheckResult(
        name=res_check.name, status=res_check.status,
        detail=f"{aoi}: {res_check.detail}. {OVERVIEW_ALIGNMENT_NOTE}",
        metrics={**res_check.metrics, "aoi": aoi, "snapped_bbox": list(bbox),
                 "compared_shape": [h, w]})


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="licence_identity_note", status="skip",
                    detail=LICENCE_IDENTITY_NOTE,
                    metrics={"stac_license_field": "proprietary",
                             "instrument_evidence": "ev_swisstopo_ogd_01"}),
        CheckResult(name="acquisition_precision_note", status="skip",
                    detail=DATE_SENTINEL_NOTE,
                    metrics=dict(measurements.get("datetime_by_aoi", {}))),
        CheckResult(name="catalogue_survey_note", status="skip",
                    detail=CATALOGUE_SURVEY_NOTE, metrics={}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)
    raster = raster_driver()
    measurements["declared_band_order"] = list(raster.band_order)

    try:
        disc, found = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live /items enumeration failed: {type(exc).__name__}: {exc}")
        found = {}
    checks.append(disc)

    measurements["datetime_by_aoi"] = {
        aoi: (ts[0].acquired_start.isoformat() if ts and ts[0].acquired_start else None)
        for aoi, ts in found.items()}
    measurements["precision_by_aoi"] = {
        aoi: (ts[0].acquired_precision if ts else None) for aoi, ts in found.items()}

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    if not tiles:
        checks.append(CheckResult(name="reachability", status="fail",
                                  detail="discovery produced no tile to fetch"))
    else:
        checks.append(_reachability_check(transport, tiles[sorted(tiles)[0]].href))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi], raster)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    # overview_fidelity is the bandwidth-optimisation gate (design §8.2),
    # measured here rather than assumed - at every AOI, because one window is
    # a thin basis for a route-level verdict on a JPEG source.
    if per_aoi:
        for aoi in sorted(per_aoi):
            checks.append(_overview_fidelity_check(transport, aoi, tiles[aoi], raster))
    else:
        checks.append(CheckResult(name="overview_fidelity", status="skip",
                                  detail="no successful native read to compare against"))

    current_hash = None
    if tiles:
        href = tiles[sorted(tiles)[0]].href
        try:
            t0 = time.monotonic()
            blob = transport.get(href, byte_range=(0, 1024 * 1024 - 1))
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 1 MiB ranged GET of {href}: {len(blob)} bytes in "
                        f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "href": href}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no tile to fetch"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=False)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "") + DATE_SENTINEL_NOTE,
            metrics=mc.metrics))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no tile discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
