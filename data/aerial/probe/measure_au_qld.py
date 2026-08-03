"""Queensland SISP route (`au_qld/qld_sisp/qld_export_image`) probe.

Same shape as measure_niedersachsen.py and measure_swisstopo.py: module-level
AOI constants, small pure helpers, `build_record(...)`, `run(store)`. The
route's registry values are restated here as constants so this harness can
never promote a route by reflecting a value that might differ - `verification`
above all is hardcoded and never read from registry.yaml.

    python -m data.aerial.probe.measure_au_qld

THE CHECK THAT MATTERS MOST ON THIS ROUTE
------------------------------------------
`licence_filter` is not a formality. This service composes ONE mosaic out of
State-of-Queensland aerial photography and a Planet Labs satellite scene that
is all rights reserved, and a pixel response does not say which it handed you.
The check does three things against the LIVE service, not against a fixture:

  1. queries the whole catalogue, filtered, and asserts that EVERY returned
     row is acq_platform 1 at lowps <= 1.0;
  2. queries it unfiltered and asserts that the Planet row IS there - i.e.
     that the filter is excluding something real rather than passing because
     the mosaic happens to be clean today;
  3. exports the same window over Planet-only ground twice, filtered and not,
     and asserts the filtered one is blank and the unfiltered one is not.

(2) is the part that is easy to leave out and is the part that would matter. A
filter tested only against filtered output passes just as happily when the
predicate has become a no-op.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import certifi
import numpy as np
from requests.exceptions import RequestException

from data.aerial.drivers import http_session
from data.aerial.drivers.arcgis_mosaic import (
    OPEN_AERIAL_WHERE, RestrictedRightsScene, assert_open_aerial,
)
from data.aerial.drivers.discovery.arcgis_image_catalog import (
    ArcgisImageCatalogDiscovery,
)
from data.aerial.drivers.raster.arcgis_export_image import (
    ArcgisBlankExportError, ArcgisExportImageRaster,
)
from data.aerial.drivers.registry import raster_for_route
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness,
    check_native_read, check_pixel_semantics, check_radiometry,
    check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import (
    ProbeRecord, ProbeStore, compute_route_probed, probe_path,
)
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.types import NativeRequest

SOURCE_ID = "au_qld"
PRODUCT_ID = "qld_sisp"
ROUTE_ID = "qld_export_image"
LICENCE_REF = "au_qld_ccby40@2026-08-03"

ENDPOINT = ("https://spatial-img.information.qld.gov.au/arcgis/rest/services/"
            "Basemaps/LatestStateProgram_AllUsers/ImageServer")
HOST_PIN = "spatial-img.information.qld.gov.au"
CKAN_URL = ("https://www.data.qld.gov.au/api/3/action/package_show"
            "?id=queensland-imagery-latest-state-program-public-basemap-service")
RASTER_DRIVER = "arcgis_export_image"       # registry: ...qld_export_image.raster.driver
BANDS = ("R", "G", "B")                     # registry: products.qld_sisp.bands
NATIVE_GSD_MIN_M = 0.05
NATIVE_GSD_MAX_M = 0.4
DELIVERED_GSD_M = 0.4
MAX_REQUEST_PX = 4100

#: GDA2020 / MGA. Zone z is `MGA_EPSG_BASE + z`, the same arithmetic
#: `smoke_build.utm_zone_epsg` applies to NAD83 for NAIP.
MGA_EPSG_BASE = 7800
#: The MGA zones Queensland's ground reaches. Pinned rather than derived, so
#: this list and `NATIONAL_COVERAGE`'s split cannot disagree silently.
QLD_ZONES = (54, 55, 56)

#: Four Queensland sites the SISP programme has flown, spread across two MGA
#: zones and two admin realities - south-east Queensland, which holds most of
#: the state's built ground, and the tropical north, which is where a
#: single-zone pin would have been worst.
AOIS = {
    "brisbane_cbd": (-27.4700, 153.0260),
    "gold_coast": (-28.0167, 153.4000),
    "townsville": (-19.2590, 146.8169),
    "cairns": (-16.9186, 145.7781),
}

#: Ground the SISP programme has NOT flown, where the only covering scene is
#: the Planet mosaic. The licence check's whole point.
PLANET_ONLY_AOIS = {
    "winton": (-22.6000, 142.9000),
    "boulia": (-23.5000, 140.5000),
}

WINDOW_HALF_M = 256.0

MIXED_RIGHTS_NOTE = (
    "This mosaic carries TWO rights regimes. The service's own copyrightText, "
    "read live: \"Includes material (c) State of Queensland (Department of "
    "Natural Resources and Mines, Manufacturing and Regional and Rural "
    "Development); (c) Planet Labs Netherlands B.V. reproduced under licence "
    "from Planet and Geoplex, all rights reserved, 2026.\" The CKAN record "
    "licenses the SERVICE as CC-BY-4.0, isopen true (ev_au_qld_ccby_01). Both "
    "are true at once and a pixel response distinguishes neither, so every "
    "request this route issues carries the mosaic rule "
    f"`{OPEN_AERIAL_WHERE}` and every returned catalogue row is re-checked "
    "against the same two numbers. See data/aerial/drivers/arcgis_mosaic.py.")

WMS_REFUSED_NOTE = (
    "This service ALSO publishes an OGC WMS 1.3.0 endpoint at "
    "/arcgis/services/Basemaps/LatestStateProgram_AllUsers/ImageServer/"
    "WMSServer, which answers GetCapabilities 200 anonymously. It is "
    "deliberately not registered: a WMS GetMap has no way to carry a mosaic "
    "rule, so it would compose the whole mosaic INCLUDING the "
    "all-rights-reserved Planet scene. exportImage is the only anonymous route "
    "on this service that can express the filter, which is why it is the only "
    "one this project may use. That is a route property and is recorded here "
    "rather than left as a preference.")

GSD_FLAG_NOTE = (
    "The service-level pixelSizeX is 0.00503165 m, which is below any "
    "plausible product GSD and is what an automated survey flagged this record "
    "on. It is explained, not ignored: it is the cell size of the ONE drone "
    "capture in the mosaic (acq_platform 3), which the open-aerial filter "
    "excludes. The product's real range is `lowps` across the scenes the "
    "filter admits - measured 0.05 m to 0.4 m over the whole catalogue - and "
    "that is what native_gsd_m declares.")

DELIVERED_GSD_NOTE = (
    "delivered_gsd_m is pinned to 0.4 m, the COARSEST admitted native, for the "
    "same reason es_pnoa pins 0.5: a crop must not advertise a sharpness some "
    "of its ground does not have. A 1024 m crop is then 2560 px, inside the "
    "asymmetric per-axis ceiling the service publishes (maxImageWidth 7680, "
    "maxImageHeight 4100); the route declares the smaller of the two so "
    "nothing above it can ever be sent unsplit.")


# --- helpers -----------------------------------------------------------------
def discovery_driver() -> ArcgisImageCatalogDiscovery:
    return ArcgisImageCatalogDiscovery(
        endpoint=ENDPOINT, source_id=SOURCE_ID, product_id=PRODUCT_ID,
        utm_zone_epsg_base=MGA_EPSG_BASE, zones=QLD_ZONES, href=ENDPOINT)


def raster_driver() -> ArcgisExportImageRaster:
    """Built through the sanctioned factory, which threads `product.bands` in
    and cross-checks the loaded declaration against the constants above."""
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    source = next(s for s in registry.sources if s.id == SOURCE_ID)
    product = next(p for p in source.products if p.id == PRODUCT_ID)
    route = next(r for r in product.access_routes if r.id == ROUTE_ID)
    if tuple(product.bands) != BANDS:
        raise ValueError(f"registry bands {product.bands} != probe {BANDS}")
    if route.raster.driver != RASTER_DRIVER:
        raise ValueError(f"registry raster {route.raster.driver} != {RASTER_DRIVER}")
    if route.raster.max_request_px != MAX_REQUEST_PX:
        raise ValueError(
            f"registry max_request_px {route.raster.max_request_px} != {MAX_REQUEST_PX}")
    return raster_for_route(product, route)


def _box(lat: float, lon: float, half_deg: float = 0.004):
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _centre_window(tile) -> tuple[float, float, float, float]:
    xmin, ymin, xmax, ymax = tile.bbox
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - WINDOW_HALF_M, cy - WINDOW_HALF_M,
            cx + WINDOW_HALF_M, cy + WINDOW_HALF_M)


def _query(params: dict) -> dict:
    resp = http_session.session().get(f"{ENDPOINT}/query", params=params,
                                      timeout=180, verify=certifi.where())
    resp.raise_for_status()
    return resp.json()


def _export(bbox, epsg: int, size: int, where: str | None) -> np.ndarray:
    """A raw exportImage, used ONLY by the licence check, which has to be able
    to issue the unfiltered request the driver structurally cannot."""
    import io

    import rasterio

    params = {"bbox": ",".join(f"{v:.6f}" for v in bbox), "bboxSR": epsg,
              "imageSR": epsg, "size": f"{size},{size}", "format": "tiff",
              "f": "image"}
    if where is not None:
        params["mosaicRule"] = json.dumps(
            {"mosaicMethod": "esriMosaicNorthwest", "where": where})
    resp = http_session.session().get(f"{ENDPOINT}/exportImage", params=params,
                                      timeout=300, verify=certifi.where())
    resp.raise_for_status()
    with rasterio.open(io.BytesIO(resp.content)) as src:
        return src.read()


# --- the checks --------------------------------------------------------------
def _reachability_check() -> CheckResult:
    try:
        resp = http_session.session().get(f"{ENDPOINT}?f=json", timeout=120,
                                          verify=certifi.where())
        resp.raise_for_status()
        svc = resp.json()
        ckan_resp = http_session.session().get(CKAN_URL, timeout=120,
                                               verify=certifi.where())
        ckan_resp.raise_for_status()
        ckan = ckan_resp.json()
    except (RequestException, ValueError) as exc:
        return CheckResult("reachability", "fail",
                           f"anonymous GET failed: {type(exc).__name__}: {exc}")
    licence_id = ckan.get("result", {}).get("license_id")
    if licence_id != "CC-BY-4.0":
        return CheckResult(
            "reachability", "fail",
            f"data.qld.gov.au now reports license_id={licence_id!r}; the "
            f"promotion of this source rests on that field being CC-BY-4.0")
    return CheckResult(
        "reachability", "pass",
        f"anonymous, no credential. capabilities={svc.get('capabilities')!r}, "
        f"bandCount={svc.get('bandCount')}, pixelType={svc.get('pixelType')}, "
        f"maxImageWidth={svc.get('maxImageWidth')}, "
        f"maxImageHeight={svc.get('maxImageHeight')}. CKAN license_id="
        f"{licence_id!r}, isopen={ckan['result'].get('isopen')}. "
        + WMS_REFUSED_NOTE,
        {"copyright_text": svc.get("copyrightText"),
         "capabilities": svc.get("capabilities"),
         "max_image_width": svc.get("maxImageWidth"),
         "max_image_height": svc.get("maxImageHeight"),
         "service_pixel_size_x": svc.get("pixelSizeX"),
         "ckan_license_id": licence_id,
         "ckan_license_url": ckan["result"].get("license_url"),
         "ckan_isopen": ckan["result"].get("isopen")})


def _licence_filter_check() -> CheckResult:
    """The check this route exists to pass. See the module docstring."""
    metrics: dict = {"where": OPEN_AERIAL_WHERE}
    try:
        filtered = _query({"where": OPEN_AERIAL_WHERE,
                           "outFields": "objectid,name,acq_platform,lowps,year",
                           "returnGeometry": "false", "f": "json"})
        unfiltered = _query({"where": "1=1",
                             "outFields": "objectid,name,acq_platform,lowps,year",
                             "returnGeometry": "false", "f": "json"})
    except (RequestException, ValueError) as exc:
        return CheckResult("licence_filter", "fail",
                           f"catalogue query failed: {type(exc).__name__}: {exc}")

    admitted = [f["attributes"] for f in filtered.get("features", [])]
    everything = [f["attributes"] for f in unfiltered.get("features", [])]
    metrics["scenes_total"] = len(everything)
    metrics["scenes_admitted"] = len(admitted)

    excluded = [a for a in everything
                if int(a.get("acq_platform", -1)) != 1
                or float(a.get("lowps", 1e9)) > 1.0]
    metrics["scenes_excluded"] = len(excluded)
    metrics["excluded_names"] = sorted(str(a.get("name")) for a in excluded)
    metrics["platforms_admitted"] = sorted(
        {int(a.get("acq_platform", -1)) for a in admitted})
    metrics["lowps_admitted"] = [
        min((float(a["lowps"]) for a in admitted), default=None),
        max((float(a["lowps"]) for a in admitted), default=None)]

    # (1) everything the filter returned is admissible
    for attrs in admitted:
        try:
            assert_open_aerial(attrs)
        except RestrictedRightsScene as exc:
            return CheckResult("licence_filter", "fail",
                               f"the filtered catalogue returned a row the "
                               f"guard refuses: {exc}", metrics)
    # (2) ...and it is excluding something REAL, not passing vacuously
    planet = [a for a in everything if "planet" in str(a.get("name", "")).lower()
              or int(a.get("acq_platform", -1)) == 2]
    if not planet:
        return CheckResult(
            "licence_filter", "fail",
            "the UNFILTERED catalogue contains no satellite/Planet scene at "
            "all, so this check cannot show that the filter excludes anything. "
            "Either the mosaic changed or the query is not asking what it "
            "thinks it is; a filter proved only against filtered output passes "
            "just as happily when the predicate has become a no-op.", metrics)
    if any(a in admitted for a in planet):
        return CheckResult("licence_filter", "fail",
                           "a Planet/satellite scene survived the filter", metrics)
    metrics["planet_names"] = sorted(str(a.get("name")) for a in planet)

    # (3) ...and it changes the PIXELS over Planet-only ground
    from pyproj import Transformer

    tr = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    pixel_proof: dict = {}
    for name, (lat, lon) in sorted(PLANET_ONLY_AOIS.items()):
        x, y = tr.transform(lon, lat)
        bbox = (x - 128, y - 128, x + 128, y + 128)
        try:
            with_filter = _export(bbox, 3857, 256, OPEN_AERIAL_WHERE)
            without = _export(bbox, 3857, 256, None)
        except (RequestException, ValueError, OSError) as exc:
            return CheckResult("licence_filter", "fail",
                               f"{name}: export comparison failed: "
                               f"{type(exc).__name__}: {exc}", metrics)
        pixel_proof[name] = {
            "filtered_mean": float(with_filter.mean()),
            "filtered_std": float(with_filter.std()),
            "unfiltered_mean": float(without.mean()),
            "unfiltered_std": float(without.std())}
        if float(without.std()) < 1.0:
            return CheckResult(
                "licence_filter", "fail",
                f"{name} was chosen as Planet-only ground but the UNFILTERED "
                f"export is blank there too, so the comparison proves nothing",
                {**metrics, "pixel_proof": pixel_proof})
        if float(with_filter.std()) > 1e-6:
            return CheckResult(
                "licence_filter", "fail",
                f"{name}: the FILTERED export is not blank over ground only "
                f"the all-rights-reserved Planet mosaic covers - the mosaic "
                f"rule is not excluding it",
                {**metrics, "pixel_proof": pixel_proof})
    metrics["pixel_proof"] = pixel_proof

    return CheckResult(
        "licence_filter", "pass",
        f"{len(admitted)} of {len(everything)} scenes admitted by "
        f"`{OPEN_AERIAL_WHERE}`; excluded {metrics['excluded_names']}. Every "
        f"admitted row is acq_platform 1 at lowps in "
        f"{metrics['lowps_admitted']}. Over Planet-only ground the filtered "
        f"export is blank and the unfiltered one is not: {pixel_proof}. "
        + MIXED_RIGHTS_NOTE, metrics)


def _discovery_check(driver) -> tuple[CheckResult, dict]:
    found: dict = {}
    try:
        for aoi, (lat, lon) in sorted(AOIS.items()):
            found[aoi] = driver.search(_box(lat, lon), limit=25)
    except (RequestException, ValueError, RestrictedRightsScene) as exc:
        return CheckResult("discovery", "fail",
                           f"catalogue query failed: {type(exc).__name__}: {exc}"), {}
    empty = sorted(a for a, t in found.items() if not t)
    counts = {a: len(t) for a, t in found.items()}
    if empty:
        return CheckResult("discovery", "fail",
                           f"no scene returned for AOI(s) {empty}",
                           {"per_aoi_counts": counts}), found
    sample = found[sorted(found)[0]][0]
    return CheckResult(
        "discovery", "pass",
        f"ImageServer Catalog /query answered for every AOI. Sample tile "
        f"{sample.tile_id} in {sample.tile_crs} at {sample.native_gsd_m} m, "
        f"captured {sample.acquired_start}..{sample.acquired_end} "
        f"({sample.acquired_precision}). " + GSD_FLAG_NOTE,
        {"per_aoi_counts": counts,
         "sample_tile_id": sample.tile_id,
         "sample_crs": sample.tile_crs,
         "sample_gsd_m": sample.native_gsd_m,
         "crs_seen": sorted({t.tile_crs for ts in found.values() for t in ts}),
         "http_requests": driver.http_requests}), found


def _native_checks_for_tile(transport, aoi, tile, raster):
    checks: list[CheckResult] = []
    bbox = _centre_window(tile)
    req = NativeRequest(tile=tile, bbox_native=bbox,
                        delivered_gsd_m=DELIVERED_GSD_M, level=None)
    try:
        read = raster.read_native(req, transport=transport)
    except (RequestException, OSError, ValueError, ArcgisBlankExportError) as exc:
        detail = f"{aoi}: exportImage read failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry",
                     "georeferencing"):
            checks.append(CheckResult(name, "fail", detail, {"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=len(BANDS), expect_dtype="uint8",
                           expect_nodata=None)
    checks.append(CheckResult(nr.name, nr.status, f"{aoi}: {nr.detail}",
                              {**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=BANDS)
    checks.append(CheckResult(ps.name, ps.status,
                              f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              {**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(rad.name, rad.status,
                              f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              {**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    checks.append(CheckResult(g.name, g.status, f"{aoi}: {g.detail}",
                              {**g.metrics, "aoi": aoi,
                               "response_crs": read.provenance.crs}))
    stats = {"aoi": aoi, "shape": list(read.pixels.shape),
             "crs": read.provenance.crs, "tile_id": tile.tile_id,
             "measured_gsd_m": read.provenance.transform[0],
             "valid_fraction": float(read.valid.mean()),
             "window": list(bbox)}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-08-03") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult("mixed_rights_note", "skip", MIXED_RIGHTS_NOTE,
                    {"where": OPEN_AERIAL_WHERE}),
        CheckResult("wms_refused_note", "skip", WMS_REFUSED_NOTE, {}),
        CheckResult("gsd_flag_note", "skip", GSD_FLAG_NOTE,
                    {"native_gsd_m": [NATIVE_GSD_MIN_M, NATIVE_GSD_MAX_M]}),
        CheckResult("delivered_gsd_note", "skip", DELIVERED_GSD_NOTE,
                    {"delivered_gsd_m": DELIVERED_GSD_M,
                     "max_request_px": MAX_REQUEST_PX}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID,
        route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)
    raster = raster_driver()
    driver = discovery_driver()
    measurements["declared_band_order"] = list(raster.band_order)

    checks.append(_reachability_check())
    checks.append(_licence_filter_check())

    disc, found = _discovery_check(driver)
    checks.append(disc)

    tiles = {aoi: ts[0] for aoi, ts in (found or {}).items() if ts}
    per_aoi: dict = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi],
                                                    raster)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    if not tiles:
        for name in ("native_read", "pixel_semantics", "radiometry",
                     "georeferencing"):
            checks.append(CheckResult(name, "fail",
                                      "discovery produced no tile to read"))
    measurements["native_by_aoi"] = per_aoi

    current_hash = None
    if tiles:
        aoi = sorted(tiles)[0]
        tile = tiles[aoi]
        bbox = _centre_window(tile)
        try:
            t0 = time.monotonic()
            epsg = int(tile.tile_crs.split(":")[1])
            arr = _export(bbox, epsg, 512, OPEN_AERIAL_WHERE)
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(arr.tobytes()).hexdigest()
            km2 = ((bbox[2] - bbox[0]) * (bbox[3] - bbox[1])) / 1e6
            tp = check_throughput(bytes_moved=int(arr.nbytes), seconds=elapsed,
                                  km2=km2)
            checks.append(CheckResult(
                tp.name, tp.status,
                f"one filtered 512x512 exportImage over {aoi}: {arr.nbytes} "
                f"decoded bytes in {elapsed:.3f} s over {km2:.6f} km^2 of "
                f"ground - one probe window, not a bulk ingest rate.",
                {**tp.metrics, "aoi": aoi}))
        except (RequestException, ValueError, OSError) as exc:
            checks.append(CheckResult("throughput", "fail",
                                      f"live export failed: {exc}"))
    else:
        checks.append(CheckResult("throughput", "fail", "no tile to export"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:                                              # noqa: BLE001
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"),
                    None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash,
                                            previous_run_id))
    else:
        checks.append(CheckResult("reproducibility", "fail",
                                  "no successful export produced a hash"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]],
                                        external_date_table=False)
        checks.append(CheckResult(
            mc.name, mc.status,
            ((mc.detail + " ") if mc.detail else "")
            + "Per-scene capture window comes from the catalogue's own "
              "capturestart/captureend, epoch milliseconds read as UTC. This "
              "is the southern block's only day-precision product.",
            mc.metrics))
    else:
        checks.append(CheckResult("metadata_completeness", "fail",
                                  "no tile discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements)
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id,
                      record.route_id, record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")
    for c in record.checks:
        if c.status != "skip":
            print(f"  {c.status:5s} {c.name}: {c.detail[:200]}")


if __name__ == "__main__":
    main()
