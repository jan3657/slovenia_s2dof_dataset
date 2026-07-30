"""Slovenia GURS DOF050 WMS (`si_dof/dof050/gurs_wms`) route measurement.

`gurs_wms` is the only `verification: verified_2026-07-29` route in the
registry (registry.yaml, si_dof.dof050.access_routes). Direct measurement
confirmed its GetCapabilities endpoint live before this harness was written:

    https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows
        ?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0
    -> HTTP 200, 11017 bytes, WMS 1.3.0, layer "DOF5"

This harness fetches that route for real and writes a probe record. If the
route's gating checks (reachability, discovery, native_read, pixel_semantics,
georeferencing) all pass, `compute_route_probed` becomes True for the first
time anywhere in this registry, and `si_dof/dof050` becomes release_ready.

Mirrors measure_austria.py's shape (module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord) but differs in one
structural way that a live probe of THIS format forced: the registry
declares this product's compression as JPEG (bands: [R, G, B]), but a live
GetMap request in image/tiff or image/geotiff format - the only formats
this WMS server embeds real georeferencing into - returns a 4th band that
is a data-footprint channel taking values in {0, 255}, not real sensor data
(measured directly below; see GEOTIFF_BAND_COUNT_NOTE). WmsGetMapRaster
formerly sliced a fixed band-name tuple ("R", "G", "B", "N") by band count
and so mislabelled that band "N" (near-infrared); it now takes the declared
band order and folds one extra band into the valid mask instead. To avoid manufacturing a false NIR
claim while still genuinely exercising the georeferencing gating check
against real server-embedded geometry (not the driver's request-derived
fallback, which JPEG responses carry no CRS to override), this harness
fetches TWICE per AOI: once in image/jpeg (registry's declared codec) for
native_read/pixel_semantics/radiometry, and once in image/geotiff (informed
consent to the extra band, documented, never fed into the 3-band pixel
checks) for georeferencing and the CRS/GSD measurements. Both fetches stay
within Phase 0's single-window-per-purpose limit; neither is an ingest.

    python -m data.aerial.probe.measure_si_dof
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from rasterio.warp import transform
from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery, parse_wms_capabilities
from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult,
    check_georeferencing,
    check_metadata_completeness,
    check_native_read,
    check_pixel_semantics,
    check_radiometry,
    check_reproducibility,
    check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

# Real WGS84 town-centre coordinates, chosen (same sourcing convention as
# measure_austria.py's AOIS - approximate town-centre lat/lon from general
# geographic knowledge, not fetched from an API) to exercise three distinct
# terrain classes and to sit inside DOF5's own advertised geographic extent
# (measured from the live capabilities document: lon 13.346-16.654,
# lat 45.408-46.904):
#   - urban_ljubljana: Ljubljana city centre (Presernov trg area) - dense
#     built-up fabric, the corpus's primary urban-domain anchor.
#   - rural_prekmurje: near Murska Sobota, the Prekmurje plain - flat,
#     large-parcel arable farmland, Slovenia's principal lowland
#     agricultural region and structurally the opposite of Ljubljana.
#   - alpine_kranjska_gora: Kranjska Gora, Julian Alps - steep relief,
#     forest/rock/scree texture, near the Italian and Austrian borders.
AOIS = {
    "urban_ljubljana": (46.0569, 14.5058),
    "rural_prekmurje": (46.6511, 16.1677),
    "alpine_kranjska_gora": (46.4834, 13.7857),
}

SOURCE_ID = "si_dof"
PRODUCT_ID = "dof050"
ROUTE_ID = "gurs_wms"
LICENCE_REF = "si_gurs_ccby40@2026-07-29"

# registry.yaml si_dof.dof050.access_routes.gurs_wms.discovery.endpoint /
# transport (auth: none, no host_pin declared).
ENDPOINT = "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows"
LAYER = "DOF5"          # measured from the live capabilities document
WMS_VERSION = "1.3.0"
NATIVE_GSD_M = 0.5      # registry: products.dof050.native_gsd_m
DELIVERED_GSD_M = 0.5   # registry: access_routes.gurs_wms.delivered_gsd_m
# The WMS route's own transit encoding. NOT the product's source codec:
# the native sheet is uncompressed (registry dof050.compression is
# {codec: none, lossy: false}, measured 2026-07-30, ev_si_jv_native_01).
JPEG_FORMAT = "image/jpeg"
GEOTIFF_FORMAT = "image/geotiff"  # only format observed to carry real georeferencing

# One 128 m x 128 m window per AOI/format (256x256 px at 0.5 m) - enough to
# characterise the route, nothing bulk (Phase 0 ships no crops).
WINDOW_HALF_M = 64.0
WINDOW_PX = int(round((2 * WINDOW_HALF_M) / DELIVERED_GSD_M))

METADATA_EXTERNAL_TABLE_NOTE = (
    "The DOF5 WMS itself carries no time dimension and no per-tile acquisition "
    "date (confirmed directly: GetCapabilities declares no temporal dimension "
    "for layer DOF5). Per-tile dates for this product are supplied entirely "
    "offline, external to this route, by the TTN5 sheet-name -> D96/TM grid "
    "formula in data/slovenia/metadata_dof.py, verified end-to-end against "
    "the GURS national date table (718/730 corpus tiles decode to existing "
    "dated sheets; the remainder correctly fall back to the CAS-cycle year). "
    "This check therefore passes on external_date_table=True, not on "
    "anything this WMS response itself declares.")

GEOTIFF_BAND_COUNT_NOTE = (
    "Measured directly, this WMS server's image/tiff and image/geotiff GetMap "
    "responses carry a 4th band even with TRANSPARENT=FALSE requested: band 4 "
    "is a data-footprint channel, fully opaque (value 255, zero variance) in "
    "every AOI probed here, but taking values in {0, 255} generally - a "
    "coverage mask, not real sensor data. Crops intersecting its zero region "
    "must be REJECTED, not read as black ground. WmsGetMapRaster formerly "
    "sliced a fixed band-name tuple ('R', 'G', 'B', 'N') by the response's "
    "band count and so labelled that band 'N' "
    "(near-infrared) purely because there were 4 bands - that would be a "
    "fabricated NIR claim, not a measurement: the registry declares "
    "bands: [R, G, B] for this product, and DOF050 is documented elsewhere "
    "in this repo (data/slovenia/metadata_dof.py) as RGB-only, with a "
    "separate 3-band false-colour product (DOF050IR, IR/R/G) existing but "
    "out of scope and not what this route serves. This harness therefore "
    "uses image/jpeg (the registry's declared codec) for the 3-band "
    "native_read/pixel_semantics/radiometry gating and measurement, and "
    "image/geotiff only where genuine server-embedded georeferencing is "
    "required (the georeferencing gating check and the crs_honoured / "
    "delivered_vs_native_gsd measurements below); per-AOI band-4 statistics "
    "from those geotiff fetches are recorded in this check's metrics. The "
    "driver now takes the product's DECLARED band order and folds one extra "
    "band into the valid mask rather than naming it by position, so the "
    "mislabelling described above can no longer occur on the ingest path.")

WATERMARK_NOT_APPLICABLE_NOTE = (
    "Watermark detection was deliberately NOT run for this route, for two "
    "independent reasons. First, the shipped detector is under repair and "
    "independently reviewed as unable to discriminate a watermark from "
    "ordinary terrain texture (see measure_austria.py's "
    "WATERMARK_PROVISIONAL_NOTE) - any verdict it produced would be void "
    "regardless of source. Second, and specific to this route: SI DOF is "
    "served as a WMS GetMap rendered on request straight from the national "
    "ortho mosaic (registry: geometry: ortho), not a pre-rendered slippy-tile "
    "pyramid with distinct cached zoom levels - basemap.at's z17-vs-z19 case, "
    "where the design doc records a watermark baked into some cached levels "
    "and not others, has no analogue here: there is no 'which rendered "
    "level' axis for a single WMS route to vary over. This is a statement "
    "that the question this detector targets does not arise the same way "
    "for this route, not a claim that the imagery is verified watermark-free "
    "in either direction.")


def _aoi_point_3794(lat: float, lon: float) -> tuple[float, float]:
    """WGS84 lat/lon -> EPSG:3794 (Slovenia D96/TM), via rasterio.warp -
    the same CRS-transform utility measure_austria.py uses at the harness
    level (grid/resample.py remains the only module that resamples pixels;
    this transforms a point, not an image)."""
    xs, ys = transform("EPSG:4326", "EPSG:3794", [lon], [lat])
    return xs[0], ys[0]


def _aoi_bbox_3794(aoi: str, half_m: float = WINDOW_HALF_M) -> tuple[float, float, float, float]:
    lat, lon = AOIS[aoi]
    cx, cy = _aoi_point_3794(lat, lon)
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """Ground area of the (2*half_m)-metre-square probe window, in km^2.

    EPSG:3794 (Slovenia D96/TM) is a real projected CRS with negligible scale
    distortion nationally (Transverse Mercator, well under 0.1% across
    Slovenia's east-west extent) - unlike measure_austria.py's Web Mercator
    case, no cos(lat) correction is needed to treat CRS-unit metres as ground
    metres here.
    """
    return ((2 * half_m) / 1000.0) ** 2


def _fetch_read(transport, aoi: str, bbox_3794: tuple[float, float, float, float],
                image_format: str) -> NativeRead:
    """Fetch one native WMS GetMap window covering `bbox_3794` for `aoi` in
    `image_format` (Phase 0: probes fetch single windows only)."""
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                      tile_id=f"{aoi}_{image_format.rsplit('/', 1)[-1]}",
                      bbox=bbox_3794, tile_crs="EPSG:3794", native_gsd_m=NATIVE_GSD_M,
                      acquired_start=None, acquired_end=None, acquired_precision="day",
                      href=ENDPOINT)
    req = NativeRequest(tile=tile, bbox_native=bbox_3794, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    # The geotiff path exists to CHARACTERISE the extra band, so it declares it
    # explicitly as "A" (footprint/alpha) and keeps it in the array to be
    # measured. Ingest is the opposite case: it uses the registry's declared
    # [R, G, B], and the driver then folds the footprint band into `valid` and
    # drops it. Naming the band "A" here is what stops the driver's
    # extra-band branch from silently discarding the thing under measurement.
    band_order = ("R", "G", "B", "A") if image_format == GEOTIFF_FORMAT else ("R", "G", "B")
    reader = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION, image_format=image_format,
                             band_order=band_order)
    return reader.read_native(req, transport=transport)


def measure_cache_behaviour(transport, url: str, n: int = 3) -> dict:
    """Refetch the same URL n times; report byte stability and timings (same
    contract as measure_austria.py's helper, reimplemented locally - each
    probe harness in this package is self-contained)."""
    blobs, elapsed = [], []
    for _ in range(n):
        t0 = time.monotonic()
        blob = transport.get(url)
        elapsed.append(time.monotonic() - t0)
        blobs.append(blob)
    hashes = [hashlib.sha256(b).hexdigest() for b in blobs]
    identical_bytes = all(b == blobs[0] for b in blobs)
    return {"identical_bytes": identical_bytes,
            "distinct_hashes": len(set(hashes)),
            "elapsed_s": elapsed,
            "hashes": hashes,
            "bytes_per_fetch": [len(b) for b in blobs]}


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    """The real GetCapabilities fetch. A WMS server can answer HTTP 200 with
    an XML ServiceException instead of a capabilities document - that must
    be treated as a failure, not as reachability, so the payload is parsed
    (via the real parser, not a bespoke check) before declaring success."""
    caps_url = f"{ENDPOINT}?SERVICE=WMS&REQUEST=GetCapabilities&VERSION={WMS_VERSION}"
    try:
        payload = transport.get(caps_url)
    except RequestException as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=f"HTTPS GET to {caps_url} failed: {type(exc).__name__}: {exc}"),
                b"")
    try:
        parse_wms_capabilities(payload.decode("utf-8", errors="replace"))
    except ValueError as exc:
        return (CheckResult(
            name="reachability", status="fail",
            detail=(f"HTTP succeeded ({len(payload)} bytes from {caps_url}) but the payload is "
                    f"not a valid WMS capabilities document (likely an OWS ServiceException "
                    f"delivered with HTTP 200): {exc}")),
                payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=(f"HTTPS GET to {caps_url} succeeded, {len(payload)} bytes, "
                                "parsed as WMS_Capabilities"),
                        metrics={"endpoint": caps_url, "bytes": len(payload)}),
            payload)


def _discovery_check() -> tuple[CheckResult, dict]:
    """Discovery through the real OgcCapsDiscovery driver - records the
    layer names actually found and the CRS list DOF5 itself advertises
    (which, measured, is narrower than the parent service's CRS list -
    see the crs_honoured note in run())."""
    disc = OgcCapsDiscovery(kind="ogc_wms_caps", endpoint=ENDPOINT, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=HttpsTransport())
    layers = disc.layers()
    if LAYER in layers:
        crs_declared = layers[LAYER].get("crs", [])
        return (CheckResult(
            name="discovery", status="pass",
            detail=(f"WMS capabilities parsed from {ENDPOINT}; layer {LAYER!r} declared "
                    f"with CRS {crs_declared}"),
            metrics={"endpoint": ENDPOINT, "layers": list(layers),
                     "crs_declared_for_layer": crs_declared}),
                layers)
    return (CheckResult(name="discovery", status="fail",
                        detail=f"layer {LAYER!r} not found among declared layers {list(layers)}",
                        metrics={"layers": list(layers)}),
            layers)


def _native_checks_for_aoi(transport, aoi: str) -> tuple[list[CheckResult], dict]:
    """One real WmsGetMapRaster.read_native call in image/jpeg (the
    registry's declared codec, 3 bands) per AOI - native_read,
    pixel_semantics and radiometry, all genuinely evaluated against it."""
    checks: list[CheckResult] = []
    bbox = _aoi_bbox_3794(aoi)
    try:
        read = _fetch_read(transport, aoi, bbox, JPEG_FORMAT)
    except RequestException as exc:
        detail = f"{aoi}: live JPEG fetch failed: {type(exc).__name__}: {exc}"
        checks.append(CheckResult(name="native_read", status="fail", detail=detail,
                                  metrics={"aoi": aoi}))
        checks.append(CheckResult(name="pixel_semantics", status="fail", detail=detail,
                                  metrics={"aoi": aoi}))
        checks.append(CheckResult(name="radiometry", status="fail", detail=detail,
                                  metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=(f"{aoi}: {ps.detail}" if ps.detail else
                                      f"{aoi}: band_std {ps.metrics.get('band_std')}"),
                              metrics={**ps.metrics, "aoi": aoi}))

    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=(f"{aoi}: {rad.detail}" if rad.detail else
                                      f"{aoi}: mean {rad.metrics.get('mean')}"),
                              metrics={**rad.metrics, "aoi": aoi}))

    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "dtype": str(read.pixels.dtype),
             "nodata": read.radiometry.nodata,
             "band_order": list(read.radiometry.band_order)}
    return checks, stats


def _georef_check_for_aoi(transport, aoi: str) -> tuple[CheckResult, dict]:
    """georeferencing (gating): a real WmsGetMapRaster.read_native call in
    image/geotiff, the only format observed to carry real server-embedded
    CRS/transform, checked with check_georeferencing against the exact bbox
    this harness requested. Also records whether the response CRS matches
    the requested CRS, and the measured pixel size (for
    delivered_vs_native_gsd), and this AOI's band-4 (alpha) statistics (for
    geotiff_band_count_note)."""
    bbox = _aoi_bbox_3794(aoi)
    try:
        read = _fetch_read(transport, aoi, bbox, GEOTIFF_FORMAT)
    except RequestException as exc:
        return (CheckResult(name="georeferencing", status="fail",
                            detail=f"{aoi}: live GeoTIFF fetch failed: {type(exc).__name__}: {exc}",
                            metrics={"aoi": aoi}),
                {})

    g = check_georeferencing(read, bbox, tol_m=1.0)
    response_crs = read.provenance.crs
    crs_honoured = response_crs == "EPSG:3794"
    n_bands = read.pixels.shape[2]
    band4 = (float(read.pixels[:, :, 3].mean()), float(read.pixels[:, :, 3].std())) \
        if n_bands >= 4 else (None, None)
    status = "pass" if g.status == "pass" and crs_honoured else "fail"
    detail = (f"{aoi}: {g.detail or 'response corners matched the requested bbox within tolerance'}; "
              f"response CRS {response_crs} "
              f"({'matches' if crs_honoured else 'DOES NOT MATCH'} requested EPSG:3794)")
    metrics = {**g.metrics, "aoi": aoi, "response_crs": response_crs,
               "requested_crs": "EPSG:3794", "crs_honoured": crs_honoured,
               "transform": list(read.provenance.transform),
               "measured_gsd_m": read.provenance.transform[0],
               "shape": list(read.pixels.shape), "nodata": read.radiometry.nodata,
               "band4_mean": band4[0], "band4_std": band4[1]}
    return CheckResult(name="georeferencing", status=status, detail=detail, metrics=metrics), metrics


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-29") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="geotiff_band_count_note", status="skip",
                    detail=GEOTIFF_BAND_COUNT_NOTE,
                    metrics=dict(measurements.get("geotiff_band_note_metrics", {}))),
        CheckResult(name="watermark_not_applicable", status="skip",
                    detail=WATERMARK_NOT_APPLICABLE_NOTE, metrics={}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    """Measure the gurs_wms route against the live network and record the
    result via `store`. Registry `verification` for this route is
    `verified_2026-07-29` (registry.yaml); that is hardcoded here
    deliberately, exactly as measure_austria.py hardcodes its route's own
    registry value - this harness never reads registry.yaml, so it can never
    accidentally promote (or demote) a route by reflecting a value that
    might one day differ."""
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}

    transport = HttpsTransport()  # registry declares no host_pin for this route

    # 1. reachability - the real GetCapabilities fetch.
    reach, caps_payload = _reachability_check(transport)
    checks.append(reach)
    measurements["capabilities_bytes"] = len(caps_payload)

    # 2. discovery - through the real OgcCapsDiscovery driver.
    try:
        disc, layers = _discovery_check()
    except (RequestException, ValueError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)
    measurements["layers"] = dict(layers)

    # 3. native_read / pixel_semantics / radiometry, one JPEG fetch per AOI.
    native_stats_by_aoi: dict[str, dict] = {}
    for aoi in AOIS:
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            native_stats_by_aoi[aoi] = stats
    measurements["native_read_by_aoi"] = native_stats_by_aoi

    # 4. georeferencing (gating) + crs_honoured + delivered_vs_native_gsd +
    #    geotiff band-4 stats, one GeoTIFF fetch per AOI.
    georef_by_aoi: dict[str, dict] = {}
    for aoi in AOIS:
        g_check, info = _georef_check_for_aoi(transport, aoi)
        checks.append(g_check)
        if info:
            georef_by_aoi[aoi] = info
    measurements["georef_by_aoi"] = georef_by_aoi

    crs_by_aoi = {aoi: info.get("response_crs") for aoi, info in georef_by_aoi.items()}
    all_crs_match = bool(crs_by_aoi) and all(v == "EPSG:3794" for v in crs_by_aoi.values())
    layer_crs_declared = disc.metrics.get("crs_declared_for_layer", []) if disc.metrics else []
    checks.append(CheckResult(
        name="crs_honoured", status="pass" if all_crs_match else "fail",
        detail=(f"requested CRS=EPSG:3794 for every AOI; server-embedded response CRS observed: "
                f"{crs_by_aoi}. Capabilities separately advertise layer {LAYER!r}'s own CRS list as "
                f"{layer_crs_declared} - note this does NOT include EPSG:4326, even though the "
                "parent WMS service-level CRS list does."),
        metrics={"by_aoi": crs_by_aoi, "layer_declared_crs": layer_crs_declared}))

    gsd_by_aoi = [{"aoi": aoi, "measured_gsd_m": info["measured_gsd_m"]}
                  for aoi, info in georef_by_aoi.items()]
    gsd_matches_native = bool(gsd_by_aoi) and all(
        abs(g["measured_gsd_m"] - NATIVE_GSD_M) < 1e-6 for g in gsd_by_aoi)
    checks.append(CheckResult(
        name="delivered_vs_native_gsd",
        status="pass" if gsd_matches_native else ("fail" if gsd_by_aoi else "skip"),
        detail=(f"measured pixel size from server-embedded GeoTIFF transform, per AOI: "
                f"{[g['measured_gsd_m'] for g in gsd_by_aoi]} m, vs registry "
                f"native_gsd_m={NATIVE_GSD_M} m and route delivered_gsd_m={DELIVERED_GSD_M} m - "
                + ("server delivers at native resolution; no oversampling observed."
                   if gsd_matches_native else
                   "no successful GeoTIFF fetch to measure." if not gsd_by_aoi else
                   "MISMATCH observed between measured and declared GSD.")),
        metrics={"by_aoi": gsd_by_aoi, "native_gsd_m": NATIVE_GSD_M,
                 "delivered_gsd_m": DELIVERED_GSD_M}))

    geotiff_band_note_metrics = {
        aoi: {"n_bands": info["shape"][2], "band4_mean": info["band4_mean"],
              "band4_std": info["band4_std"]}
        for aoi, info in georef_by_aoi.items() if info["shape"][2] >= 4}
    measurements["geotiff_band_note_metrics"] = geotiff_band_note_metrics

    # 5. cache / reproducibility / throughput - reference AOI (urban), JPEG,
    #    n=3 refetches of the SAME window (Phase 0: single window, refetched,
    #    not several distinct windows).
    ref_bbox = _aoi_bbox_3794("urban_ljubljana")
    ref_url = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION,
                              image_format=JPEG_FORMAT).build_getmap_url(
        ENDPOINT, LAYER, ref_bbox, WINDOW_PX, WINDOW_PX, "EPSG:3794", WMS_VERSION, JPEG_FORMAT)
    current_hash = None
    try:
        cache = measure_cache_behaviour(transport, ref_url, n=3)
        measurements["cache"] = cache
        window_km2 = _window_ground_km2()
        throughput = check_throughput(bytes_moved=sum(cache["bytes_per_fetch"]),
                                      seconds=sum(cache["elapsed_s"]), km2=window_km2)
        warm = ", ".join(f"{e:.3f}" for e in cache["elapsed_s"][1:])
        checks.append(CheckResult(
            name=throughput.name, status=throughput.status,
            detail=(f"Single URL (urban_ljubljana, image/jpeg) refetched "
                    f"{len(cache['elapsed_s'])}x: {cache['elapsed_s'][0]:.3f} s cold, then "
                    f"{warm} s warm (cache-warm, not distinct fetches). km2_per_hour uses ONE "
                    f"window's ground area ({window_km2:.6f} km^2) - it is NOT a multi-window "
                    "ingest rate, which a single-window cache probe cannot measure."),
            metrics=throughput.metrics))
        current_hash = cache["hashes"][0]
    except RequestException as exc:
        measurements["cache_error"] = f"{type(exc).__name__}: {exc}"
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail=f"live fetch failed: {exc}"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev_repro = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev_repro is not None:
            previous_hash = prev_repro.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    # 6. metadata_completeness - the WMS itself carries no date; an external
    #    TTN5-derived date table supplies it (see METADATA_EXTERNAL_TABLE_NOTE).
    meta_tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID, tile_id="probe_metadata",
                           bbox=ref_bbox, tile_crs="EPSG:3794", native_gsd_m=NATIVE_GSD_M,
                           acquired_start=None, acquired_end=None, acquired_precision="day",
                           href=ENDPOINT)
    mc = check_metadata_completeness(meta_tile, external_date_table=True)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=(mc.detail + " " if mc.detail else "") + METADATA_EXTERNAL_TABLE_NOTE,
        metrics=mc.metrics))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-29")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed} (registry says verification: verified_2026-07-29)")


if __name__ == "__main__":
    main()
