"""NZ LINZ nz-imagery route (`nz_linz/nz_imagery/s3_static_cog`) probe.

Structure mirrors measure_naip_pc.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. Every registry value
this harness depends on is restated here as a constant so the probe can never
promote a route by reflecting a value that might differ; `verification` above
all is hardcoded and never read from registry.yaml.

The one exception is the product's band list, which is threaded in through
`data.aerial.drivers.registry.raster_for_route`, the sanctioned factory, and
then cross-checked against the constants below. That matters more here than
almost anywhere: these COGs carry four bands whose fourth is ALPHA, and
`split_footprint` folds exactly one band beyond the declared list into
`valid`. A driver built with the wrong declaration would either ship the
alpha channel as a colour band or eat a real colour band as a mask.

    python -m data.aerial.probe.measure_nz_linz
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException
from rasterio.warp import transform as warp_transform

from data.aerial.acquisition import season_for
from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery, licensor_names
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.registry import raster_for_route
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.types import NativeRequest

SOURCE_ID = "nz_linz"
PRODUCT_ID = "nz_imagery"
ROUTE_ID = "s3_static_cog"
LICENCE_REF = "nz_linz_ccby40@2026-07-30"

# registry.yaml nz_linz.nz_imagery.access_routes.s3_static_cog
ENDPOINT = "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json"
ASSET_KEY = "visual"
HOST_PIN = "nz-imagery.s3-ap-southeast-2.amazonaws.com"
RASTER_DRIVER = "cog"          # registry: ...s3_static_cog.raster.driver
BANDS = ("R", "G", "B")        # registry: products.nz_imagery.bands
NATIVE_GSD_M = 0.25
DELIVERED_GSD_M = 0.25
COLLECTION_GSD_MAX_M = 0.25
# The BAND, not a ceiling. registry: products.nz_imagery.native_gsd_m is
# {min: 0.25, max: 0.25}, and national discovery selects collections against
# exactly that - a `<= 0.25 m` gate would admit the 0.04-0.2 m Urban Aerial
# Photos programme, whose crops would then carry a `native_gsd_m` the shipped
# manifest contradicts. `test_linz_collections_are_selected_by_the_registrys_
# own_native_gsd_range` pins the pair equal.
COLLECTION_GSD_MIN_M = 0.25
MAX_COLLECTIONS = 40
TILE_CRS = "EPSG:2193"

# `linz:geospatial_category` values this product reads. The catalogue also
# holds 375 scanned-aerial-photos (historic Crown Aerial Film Library film,
# 1940s-1980s), 24 ancillary-aerial-photos (event-response flights over
# earthquakes and cyclones) and 2 satellite-imagery mosaics - measured over
# the 685 RGB collections at 1.0 m or finer, 2026-08-03. The field is what
# separates them; regexing "SN\d+" out of titles is not.
COLLECTION_CATEGORIES = ("rural-aerial-photos", "urban-aerial-photos")

# The finest Topo50 grid whose tiles a 1024 m crop cell can be assembled from
# within `lattice.MAX_TILES_PER_CROP` (9). 1:2000 tiles are 960 x 1440 m, so a
# cell needs at most 3 x 2 = 6; 1:1000 needs up to 12 and 1:500 up to 24.
MIN_TILE_SCALE = 2000

# The two 0.25 m rural surveys this probe pins, named exactly enough that the
# walk reads two collection documents rather than 156.
#
# `href_prefixes` is a SUBSTRING match against each child link's href, and
# `max_collections` bounds how many MATCHING collections are taken, not how
# many links are looked at - so a loose prefix no longer merely reorders the
# walk, it pays for every child it matches. Measured 2026-07-30: "/southland/"
# alone matches 34 children and "/canterbury/" matches 122, each collection
# document costs ~2 s to fetch, and `search` re-walks, so the loose pair would
# have cost ~620 collection fetches (~20 min) to answer a two-AOI question.
# Naming the survey (and the "/rgb/" leaf, which also excludes the sibling
# "/rgbnir/" collection - a genuinely 4-colour-band product this RGB product
# is not) brings that to 2 fetches per walk with no loss of what is measured:
# the two AOIs still land in two different surveys with two different
# licensors, which is the compliance point of this source.
HREF_PREFIXES = ("/southland/southland_2023_0.25m/rgb/",
                 "/canterbury/canterbury_2025_0.25m/rgb/")

# Two AOIs, each inside a REAL item bbox read live on 2026-07-30, so discovery
# cannot come up empty on a coastline overhang:
#   fiordland_cb08  inside item CB08_5000_0107 of southland_2023_0.25m
#                   (bbox 167.8843001 -44.6584171 167.917278 -44.6247872)
#   canterbury_bs24 inside item BS24_5000_0703 of canterbury_2025_0.25m
#                   (bbox 172.622984 -42.0483223 172.6521615 -42.0158076)
# Both are the FIRST item link in their collection, which is why discovery
# costs one item fetch instead of walking 2,139 of them; see DISCOVERY_COST_NOTE.
# They also exercise two DIFFERENT licensors, which is the point of the
# attribution obligation on this source.
AOIS = {
    "fiordland_cb08": (167.895, -44.650, 167.910, -44.635),
    # Moved south-east of the plan's box after measurement: BS24_5000_0703 is a
    # survey-EDGE tile, only 22.4% covered, and its centre is outside the flown
    # area entirely. See ALPHA_BAND_NOTE.
    "canterbury_bs24": (172.638, -42.047, 172.648, -42.040),
}

# 512 m x 512 m native window per AOI at 0.25 m (2048 x 2048 px).
WINDOW_HALF_M = 256.0

LICENSOR_NOTE = (
    "Attribution on this source must name the PER-SURVEY LICENSOR from that "
    "survey's own collection.json providers[] entry with the \"licensor\" "
    "role - not LINZ alone. Toitu Te Whenua does not own the copyright in all "
    "of this imagery; on the two surveys probed here it holds only the "
    "\"host\" and \"processor\" roles. Measured 2026-07-30 over all 823 "
    "collections: of the 436 declaring a gsd in [0.25, 1.0] m there are 37 "
    "distinct licensors and none declares zero. LINZ is itself the licensor "
    "for 279 of those 436, which is exactly why a blanket \"LINZ\" string is "
    "unsafe - it is correct for some surveys and wrong for the other 157, and "
    "only the survey's own collection.json says which (ev_nz_licensor_01). "
    "This probe reads the licensor for every collection it selects and "
    "records it below; a collection declaring none is a compliance finding, "
    "not something to fill in with the host's name.")

RANGE_PRECISION_NOTE = (
    "Per-tile acquisition date on this route is precision: range, not day. "
    "Measured on two independent collections 2026-07-30, item "
    "properties.datetime is null and start_datetime/end_datetime repeat the "
    "COLLECTION's whole flying-season interval, identical for every item "
    "(southland_2023_0.25m: 2023-01-06 to 2024-04-13; canterbury_2025_0.25m: "
    "2025-02-04 to 2025-04-08). Design §9: season quotas may not be computed "
    "from precision: range alone, so this product cannot fill parent §8 "
    "season quota cells by itself. Recorded as a measured limitation.")

SEASON_UNKNOWN_NOTE = (
    "Season on this route is \"unknown\", and that is the measurement, not a "
    "gap to fill. data.aerial.acquisition.season_for returns unknown for both "
    "probed collections and for opposite reasons: southland_2023_0.25m spans "
    "463 days, far longer than a season; canterbury_2025_0.25m spans only 63 "
    "days but crosses an austral season boundary (early February is summer, "
    "early April is autumn at these latitudes). Neither may be rounded to a "
    "season. Latitude is taken from each AOI so the southern hemisphere is "
    "inverted rather than labelled with northern months.")

ALPHA_BAND_NOTE = (
    "These COGs are 4-band and the fourth band is ALPHA - colorinterp reads "
    "(red, green, blue, alpha). It marks survey-edge nodata; it is not a "
    "colour band and it is not NIR (the sibling \"/rgbnir/\" collection, "
    "which this route deliberately does not select, is where real NIR lives). "
    "The raster driver is built through raster_for_route, so it carries the "
    "product's declared bands (R, G, B) and "
    "drivers/raster/footprint.split_footprint reads exactly one band beyond "
    "them as the footprint channel: alpha drives NativeRead.valid and is "
    "dropped from `pixels`, leaving a 3-band R,G,B read exactly as the "
    "registry declares. The mask then travels with the pixels through "
    "grid/resample.py, where a crop below MIN_VALID_FRACTION is REJECTED "
    "rather than padded with black. This is not theoretical on this source: "
    "measured 2026-07-30, BS24_5000_0703 is a survey-edge tile only 22.4% "
    "covered, and a 512 m window at its geometric centre came back with "
    "valid.mean() == 0.0 - a window that, read without the alpha band, would "
    "have been ingested as 4 hectares of black ground.")

DISCOVERY_COST_NOTE = (
    "Discovery cost on a STATIC catalog is a real constraint, not an "
    "implementation detail: the bucket holds 1,409,008 objects, the root "
    "catalog has 823 child links, each collection document costs ~2 s and "
    "each carries ~2,100 item links which are themselves separate documents. "
    "Two bounds keep this probe to a handful of requests. (1) href_prefixes "
    "names the two surveys rather than their regions - the region-wide pair "
    "matches 156 children and `search` re-walks, so it would cost ~620 "
    "collection fetches. (2) limit=1 stops the item walk at the first "
    "intersecting item; a limit of 3 over a 1.2 km AOI that only ever "
    "intersects one 2,400 x 3,600 m sheet would fetch all ~2,100 item "
    "documents looking for two more that do not exist. The walk's own stats "
    "(children_total / examined / matched / cap_reached / unexamined) are "
    "recorded on the discovery check so a truncated walk is never mistaken "
    "for complete coverage.")


def raster_driver(registry_path: Path = DEFAULT_REGISTRY_PATH) -> CogRaster:
    """Build this route's raster driver through the sanctioned factory.

    See the module docstring for why constructing `CogRaster()` directly is
    not safe on a product whose files carry an alpha band. The loaded
    declaration is cross-checked against this module's constants so a registry
    edit that diverges from what this harness measured fails loudly instead of
    being reflected into a probe record. `verification` is deliberately NOT
    read here - it stays hardcoded in `run`.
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


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """EPSG:2193 (NZGD2000 / NZTM) is a Transverse Mercator projection whose
    scale distortion across New Zealand is far below probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def _native_bounds(transport, href: str):
    import rasterio
    with rasterio.Env(**transport.gdal_env()):
        with rasterio.open(transport.open_path(href)) as src:
            b = src.bounds
            return (b.left, b.bottom, b.right, b.top), str(src.crs), src.overviews(1)


def _aoi_window(bounds, aoi_wgs84, crs: str, half_m: float = WINDOW_HALF_M,
                step: float = NATIVE_GSD_M):
    """A `half_m`-radius square around the AOI centre, in the file's own CRS.

    Three things this does that a plain tile-centre window does not. The AOI
    decides where the pixels are read, so choosing an AOI actually chooses
    ground rather than only choosing a tile. The window is CLAMPED inside the
    file's bounds, so it can never straddle the sheet edge and make
    check_georeferencing measure boundless fill instead of pixels. And it is
    SNAPPED onto the file's own pixel grid, so `from_bounds` yields a whole
    number of pixels and the returned transform lands exactly on the requested
    corners rather than up to half a pixel away.
    """
    lon = (aoi_wgs84[0] + aoi_wgs84[2]) / 2.0
    lat = (aoi_wgs84[1] + aoi_wgs84[3]) / 2.0
    xs, ys = warp_transform("EPSG:4326", crs, [lon], [lat])
    cx, cy = xs[0], ys[0]
    xmin, ymin, xmax, ymax = bounds
    cx = min(max(cx, xmin + half_m), xmax - half_m)
    cy = min(max(cy, ymin + half_m), ymax - half_m)
    cx = xmin + round((cx - xmin) / step) * step
    cy = ymax - round((ymax - cy) / step) * step
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _driver() -> StacStaticDiscovery:
    return StacStaticDiscovery(endpoint=ENDPOINT, source_id=SOURCE_ID,
                               product_id=PRODUCT_ID, asset_key=ASSET_KEY,
                               href_prefixes=HREF_PREFIXES,
                               collection_gsd_max_m=COLLECTION_GSD_MAX_M,
                               max_collections=MAX_COLLECTIONS)


def _discovery_check() -> tuple[CheckResult, dict, dict]:
    disc = _driver()
    found: dict[str, list] = {}
    licensors: dict[str, list] = {}
    walk: dict[str, dict] = {}
    for aoi in AOIS:
        for url, coll in disc.selected_collections(AOIS[aoi]):
            licensors[url] = list(licensor_names(coll))
        walk[aoi] = dict(disc.last_walk_stats)
        # limit=1: see DISCOVERY_COST_NOTE. One intersecting item is all this
        # probe reads, and asking for more costs a full item-link walk.
        found[aoi] = disc.search(AOIS[aoi], limit=1)
    metrics = {"endpoint": ENDPOINT, "href_prefixes": list(HREF_PREFIXES),
               "collection_gsd_max_m": COLLECTION_GSD_MAX_M,
               "max_collections": MAX_COLLECTIONS,
               "per_aoi_counts": {a: len(t) for a, t in found.items()},
               "walk_stats_by_aoi": walk,
               "licensors_by_collection": licensors}
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=(f"static catalog walk from {ENDPOINT} returned no item "
                                    f"for AOI(s) {empty}. " + DISCOVERY_COST_NOTE),
                            metrics=metrics),
                found, licensors)
    sample = next(iter(found.values()))[0]
    metrics.update({"sample_tile_id": sample.tile_id, "sample_href": sample.href})
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"static catalog walk from {ENDPOINT} bounded to prefixes {HREF_PREFIXES} "
                f"and gsd <= {COLLECTION_GSD_MAX_M} m returned an item for every AOI; "
                f"sample {sample.tile_id} href {sample.href}. " + DISCOVERY_COST_NOTE),
        metrics=metrics), found, licensors)


def _licensor_check(licensors: dict) -> CheckResult:
    """Not a gating check, but the one compliance obligation this source
    carries. A selected collection with no licensor fails it."""
    if not licensors:
        return CheckResult(name="licensor_resolved", status="fail",
                           detail="no collection was selected, so no licensor was read")
    missing = [url for url, names in licensors.items() if not names]
    distinct = sorted({n for names in licensors.values() for n in names})
    if missing:
        return CheckResult(name="licensor_resolved", status="fail",
                           detail=(f"{len(missing)} selected collection(s) declare no "
                                   f"providers[roles=licensor]: {missing}. " + LICENSOR_NOTE),
                           metrics={"missing": missing, "distinct_licensors": distinct})
    return CheckResult(name="licensor_resolved", status="pass",
                       detail=(f"every selected collection names a licensor; distinct "
                               f"licensors seen: {distinct}. " + LICENSOR_NOTE),
                       metrics={"by_collection": licensors, "distinct_licensors": distinct})


def _season_check(tiles: dict) -> CheckResult:
    """What season each probed crop may honestly claim. Never gating, never
    guessed: a flying-season range is reported as "unknown"."""
    seasons = {}
    spans = {}
    for aoi, tile in tiles.items():
        lat = (AOIS[aoi][1] + AOIS[aoi][3]) / 2.0 if aoi in AOIS else 0.0
        seasons[aoi] = season_for(tile.acquired_start, tile.acquired_end,
                                  tile.acquired_precision, latitude=lat)
        spans[aoi] = {"start": str(tile.acquired_start), "end": str(tile.acquired_end),
                      "precision": tile.acquired_precision, "latitude": lat}
    return CheckResult(name="season_unknown_note", status="skip",
                       detail=SEASON_UNKNOWN_NOTE,
                       metrics={"season_by_aoi": seasons, "span_by_aoi": spans})


def _reachability_check(transport, href: str) -> CheckResult:
    """Anonymous, unsigned ranged GET. A requester-pays bucket answers an
    unsigned GET with 403, so a 206 here is itself the evidence that this
    bucket is not requester-pays."""
    try:
        blob = transport.get(href, byte_range=(0, 1023))
    except RequestException as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"unsigned ranged GET to {href} failed: "
                                  f"{type(exc).__name__}: {exc}")
    magic = blob[:4].hex()
    if magic not in ("49492a00", "4d4d002a"):
        return CheckResult(name="reachability", status="fail",
                           detail=f"first four bytes {magic} are not a TIFF magic number",
                           metrics={"bytes": len(blob), "magic": magic})
    return CheckResult(name="reachability", status="pass",
                       detail=(f"UNSIGNED ranged GET to {href} returned {len(blob)} bytes "
                               f"beginning {magic}. A requester-pays bucket refuses an "
                               f"unsigned request with 403, so this also demonstrates the "
                               f"bucket is not requester-pays."),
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
    bbox = _aoi_window(bounds, AOIS.get(aoi, tile.bbox), crs)
    try:
        read = raster.read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
    except (RequestException, OSError, ValueError) as exc:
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
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}. "
                                     + ALPHA_BAND_NOTE,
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
             "band_order": list(read.radiometry.band_order),
             "measured_gsd_m": read.provenance.transform[0],
             "native_bounds": list(bounds), "window": list(bbox),
             "valid_fraction": float(read.valid.mean()),
             "tile_id": tile.tile_id, "href": tile.href}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="licensor_note", status="skip", detail=LICENSOR_NOTE,
                    metrics=dict(measurements.get("licensors_by_collection", {}))),
        CheckResult(name="acquisition_precision_note", status="skip",
                    detail=RANGE_PRECISION_NOTE, metrics={}),
        CheckResult(name="alpha_band_note", status="skip", detail=ALPHA_BAND_NOTE,
                    metrics=dict(measurements.get("valid_fraction_by_aoi", {}))),
        CheckResult(name="discovery_cost_note", status="skip", detail=DISCOVERY_COST_NOTE,
                    metrics=dict(measurements.get("walk_stats_by_aoi", {}))),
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
        disc, found, licensors = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live catalog walk failed: {type(exc).__name__}: {exc}")
        found, licensors = {}, {}
    checks.append(disc)
    checks.append(_licensor_check(licensors))
    measurements["licensors_by_collection"] = licensors
    measurements["walk_stats_by_aoi"] = disc.metrics.get("walk_stats_by_aoi", {})

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    checks.append(_season_check(tiles))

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
    if not tiles:
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail",
                                      detail="discovery produced no tile to read"))
    measurements["native_by_aoi"] = per_aoi
    measurements["valid_fraction_by_aoi"] = {a: s["valid_fraction"]
                                             for a, s in per_aoi.items()}

    # overview_fidelity is NOT measured on this route: LINZ builds overviews
    # with lossy WEBP (ev_linz_webp_01), the registry already records
    # overview_fidelity: lossy, and Wave A never reads an overview here.
    checks.append(CheckResult(
        name="overview_fidelity", status="skip",
        detail=("Not measured, and deliberately so. LINZ COGs use lossless WEBP for the "
                "full-resolution image and LOSSY WEBP for the overviews "
                "(ev_linz_webp_01), so the bandwidth optimisation of design §8.2 does not "
                "apply to this route; the registry records overview_fidelity: lossy and "
                "every read on this route is full-resolution."),
        metrics={"declared_overview_fidelity": "lossy", "evidence": "ev_linz_webp_01"}))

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
                detail=(f"single 1 MiB unsigned ranged GET of {href}: {len(blob)} bytes in "
                        f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground area "
                        f"({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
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
            detail=((mc.detail + " ") if mc.detail else "") + RANGE_PRECISION_NOTE,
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
