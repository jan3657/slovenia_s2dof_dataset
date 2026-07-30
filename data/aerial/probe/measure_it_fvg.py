"""FVG true-ortho WMS route (`it_fvg/trueorto_1720/irdat_wms`) probe.

Same shape as measure_si_dof.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. This harness never
reads registry.yaml; the route's registry values are restated as constants.

The route's whole risk is CRS axis order, and this endpoint expresses it in
the nastiest available form. The layer advertises EPSG:3045 - ETRS89/UTM 33N
in the authority's NORTHING-FIRST order - as its only projected CRS. Sending
that code easting-first, which is what WmsGetMapRaster does for any
non-geographic CRS, returns HTTP 200 with a pure white raster carrying FOUR
bands instead of three: the alpha channel is 255 everywhere, so
split_footprint folds it into valid = all True and hands back three white
bands with a fully-valid mask. Every shape check passes. Only pixel
statistics catch it, which is why blank_response_guard's verdict is folded
into the GATING pixel_semantics result here rather than reported beside it.

    python -m data.aerial.probe.measure_it_fvg
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery, parse_wms_capabilities
from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

SOURCE_ID = "it_fvg"
PRODUCT_ID = "trueorto_1720"
ROUTE_ID = "irdat_wms"
LICENCE_REF = "it_iodl20@2026-07-30"

# registry.yaml it_fvg.trueorto_1720.access_routes.irdat_wms
ENDPOINT = "https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows"
LAYER = "trueorto_FVG_1720"      # measured from the live capabilities document
WMS_VERSION = "1.3.0"
IMAGE_FORMAT = "image/geotiff"   # carries real server-embedded georeferencing
HOST_PIN = "irdat-ortofoto.regione.fvg.it"

# EPSG:32633 (WGS84 / UTM 33N), NOT the EPSG:3045 the layer advertises: 3045
# is the same projection in the authority's northing-first axis order, and
# WmsGetMapRaster sends easting-first for every non-geographic CRS. See
# AXIS_ORDER_TRAP_NOTE.
REQUEST_CRS = "EPSG:32633"
DECLARED_LAYER_CRS = ("EPSG:3045", "CRS:84")   # what the layer actually advertises

NATIVE_GSD_M = 0.2       # registry: products.trueorto_1720.native_gsd_m
DELIVERED_GSD_M = 0.2    # registry: access_routes.irdat_wms.delivered_gsd_m

# One 128 m x 128 m window per AOI (640x640 px at 0.2 m, ~1.23 MB measured) -
# enough to characterise the route, nothing bulk (Phase 0 ships no crops).
WINDOW_HALF_M = 64.0
WINDOW_PX = int(round((2 * WINDOW_HALF_M) / DELIVERED_GSD_M))

# Blank-response thresholds. The axis-order response measures exactly
# std 0.0 / mean 255.0 on every band; the lowest per-band std measured across
# the four AOIs on 2026-07-30 was 45.13 (Pordenone, blue). 5.0 sits an order
# of magnitude below any real observation and infinitely above a blank one.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0

# One AOI in each of FVG's four provinces, all inside the layer's own
# advertised extent (lon 12.292988-13.927388, lat 45.554110-46.668384, read
# live). Design §7.2's administrative-region cap is evaluated per province
# for Italy, so a route proven only around Trieste would not evidence the
# capacity this source is added for. Coordinates are approximate town centres.
AOIS = {
    "urban_trieste": (45.6495, 13.7768),        # provincia di Trieste
    "urban_udine": (46.0637, 13.2350),          # provincia di Udine
    "plain_pordenone": (45.9626, 12.6558),      # provincia di Pordenone
    "alpine_tarvisio": (46.5050, 13.5800),      # provincia di Udine, Alpi Giulie
}

AXIS_ORDER_TRAP_NOTE = (
    "This layer advertises exactly two CRSs: EPSG:3045 and CRS:84. EPSG:3045 "
    "is ETRS89 / UTM zone 33N in the AUTHORITY's axis order, which for that "
    "code is NORTHING first - the layer's own capabilities entry gives it "
    "away, <BoundingBox CRS=\"EPSG:3045\" minx=\"5047935.0\" miny=\"292830.0\">, "
    "a northing in minx. WmsGetMapRaster.build_getmap_url flips the BBOX only "
    "when the CRS is GEOGRAPHIC, so it would send EPSG:3045 easting-first. "
    "Measured directly on 2026-07-30, that request returns HTTP 200, "
    "image/geotiff, 26,216,072 bytes, FOUR bands, per-band std "
    "[0.0, 0.0, 0.0, 0.0] and per-band mean [255.0, 255.0, 255.0, 255.0] - a "
    "pure white image with an alpha channel that is 255 everywhere. Because "
    "the alpha is fully opaque, split_footprint folds it into valid = all "
    "True and returns three white bands with a perfect mask: the band count, "
    "the dtype, the nodata and the georeferencing all check out. Only pixel "
    "statistics catch it. This route therefore pins EPSG:32633 - the "
    "easting-first WGS84/UTM 33N code the server honours and echoes in the "
    "response, measured over the same Trieste window to return the same scene "
    "as a correctly northing-ordered EPSG:3045 request (std "
    "[62.21, 51.41, 49.33] vs [61.58, 50.79, 48.68]; the residual difference "
    "is the ETRS89/WGS84 datum offset, not different imagery) - and this "
    "probe asserts non-blank pixels per band, folding that verdict into the "
    "GATING pixel_semantics check.")

NARROW_CRS_DECLARATION_NOTE = (
    "The layer's declared CRS list is NARROWER than what the server actually "
    "serves. Measured 2026-07-30, layer trueorto_FVG_1720 advertises only "
    "EPSG:3045 and CRS:84, while the capabilities document as a whole "
    "mentions EPSG:25833, EPSG:3004, EPSG:3045, EPSG:32633, EPSG:4326, "
    "EPSG:6708 and EPSG:900913, and a live GetMap in EPSG:32633 succeeds and "
    "is echoed back as EPSG:32633 in the response GeoTIFF. The discovery "
    "check therefore asserts the LAYER exists and records the declared list "
    "as a finding; asserting that the requested CRS appears in the layer's "
    "declaration would fail against a server that demonstrably works. What "
    "gates instead is the response: georeferencing fails unless the server "
    "stamps EPSG:32633 into the GeoTIFF it returns.")

ACQUISITION_RANGE_NOTE = (
    "The only date signal this route carries is the layer identifier: "
    "'trueorto_FVG_1720' encodes the 2017-2020 survey window, and the layer "
    "title is 'TrueOrtofoto FVG 2020'. There is no per-block date index to "
    "join against - measured 2026-07-30, the same GeoServer workspace's WFS "
    "GetCapabilities returns HTTP 200 with 511 bytes and ZERO feature types, "
    "and the IRDAT per-dataset metadata records carry no acquisition field. "
    "acquisition is therefore recorded as level: product, precision: range, "
    "which is what makes data/aerial/acquisition.py label every crop from "
    "this source season 'unknown' (design §7.4) rather than assigning a "
    "season to a four-year window. That is a real, quantified shortfall for "
    "this source, not a defect in the recording.")


def _aoi_bbox_native(aoi: str, half_m: float = WINDOW_HALF_M):
    """WGS84 lat/lon -> EPSG:32633, via rasterio.warp - the same CRS-transform
    utility measure_si_dof.py uses at the harness level (grid/resample.py
    remains the only module that resamples pixels; this transforms a point)."""
    from rasterio.warp import transform
    lat, lon = AOIS[aoi]
    xs, ys = transform("EPSG:4326", REQUEST_CRS, [lon], [lat])
    cx, cy = xs[0], ys[0]
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """UTM 33N's scale factor stays within ~0.04% of unity across FVG's
    east-west extent, so CRS-unit metres are ground metres to well within
    probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def blank_response_guard(read: NativeRead) -> tuple[bool, dict]:
    """True when the response carries real imagery rather than the blank
    white raster an axis-order mistake produces. See AXIS_ORDER_TRAP_NOTE:
    on this endpoint the blank response has a different band count from the
    good one and still passes every shape check, so this is the only thing
    between it and route_probed."""
    px = read.pixels
    stds = [float(px[:, :, i].std()) for i in range(px.shape[2])]
    means = [float(px[:, :, i].mean()) for i in range(px.shape[2])]
    ok = all(s >= MIN_BAND_STD for s in stds) and all(m <= MAX_BAND_MEAN for m in means)
    return ok, {"band_std": stds, "band_mean": means,
                "min_band_std_threshold": MIN_BAND_STD,
                "max_band_mean_threshold": MAX_BAND_MEAN}


def _fetch_read(transport, aoi: str) -> NativeRead:
    bbox = _aoi_bbox_native(aoi)
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID, tile_id=aoi, bbox=bbox,
                      tile_crs=REQUEST_CRS, native_gsd_m=NATIVE_GSD_M,
                      acquired_start=None, acquired_end=None, acquired_precision="range",
                      href=ENDPOINT)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    reader = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION, image_format=IMAGE_FORMAT,
                             band_order=("R", "G", "B"))  # registry: products bands
    return reader.read_native(req, transport=transport)


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    url = f"{ENDPOINT}?service=WMS&request=GetCapabilities&version={WMS_VERSION}"
    try:
        payload = transport.get(url)
    except RequestException as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=f"HTTPS GET to {url} failed: {type(exc).__name__}: {exc}"),
                b"")
    try:
        parse_wms_capabilities(payload.decode("utf-8", errors="replace"))
    except ValueError as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=(f"HTTP succeeded ({len(payload)} bytes) but the payload "
                                    f"is not a WMS capabilities document (GeoServer answers "
                                    f"ServiceExceptions with HTTP 200): {exc}")), payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=f"HTTPS GET to {url} succeeded, {len(payload)} bytes, "
                               "parsed as WMS_Capabilities",
                        metrics={"endpoint": url, "bytes": len(payload)}), payload)


def _discovery_check(transport) -> tuple[CheckResult, dict]:
    disc = OgcCapsDiscovery(kind="ogc_wms_caps", endpoint=ENDPOINT, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=transport)
    layers = disc.layers()
    if LAYER not in layers:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"layer {LAYER!r} not found among {sorted(layers)}",
                            metrics={"layers": sorted(layers)}), layers)
    declared = layers[LAYER].get("crs", [])
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"WMS capabilities parsed from {ENDPOINT}; layer {LAYER!r} present, title "
                f"{layers[LAYER].get('title')!r}, declaring CRS {declared}. The requested "
                f"{REQUEST_CRS} is deliberately NOT asserted to be in that list. "
                + NARROW_CRS_DECLARATION_NOTE),
        metrics={"endpoint": ENDPOINT, "layers": sorted(layers),
                 "crs_declared_for_layer": declared,
                 "crs_declared_at_write_time": list(DECLARED_LAYER_CRS),
                 "crs_requested": REQUEST_CRS}), layers)


def _native_checks_for_aoi(transport, aoi: str) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    bbox = _aoi_bbox_native(aoi)
    try:
        read = _fetch_read(transport, aoi)
    except (RequestException, ValueError) as exc:
        detail = f"{aoi}: live GetMap failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    # nodata 0.0 is what the server embeds, measured on every AOI.
    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=0.0)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    blank_ok, blank_metrics = blank_response_guard(read)
    # Folded into the GATING check whenever the GUARD objects - not only when
    # check_pixel_semantics happened to pass first. The measured blank
    # response here is PERFECTLY constant, so it trips that check's own 1e-6
    # rule and would otherwise be recorded as "constant band(s)" with no
    # mention of the axis-order trap that caused it; a nearly constant one
    # passes that check outright and only the guard stops it. Any reason the
    # check already gave is preserved rather than overwritten.
    if not blank_ok:
        prior = (f" check_pixel_semantics also objected: {ps.detail}."
                 if ps.status != "pass" and ps.detail else "")
        ps = CheckResult(
            name="pixel_semantics", status="fail",
            detail=(f"response is effectively blank: per-band std "
                    f"{blank_metrics['band_std']} against a {MIN_BAND_STD} floor, "
                    f"per-band mean {blank_metrics['band_mean']} against a "
                    f"{MAX_BAND_MEAN} ceiling.{prior} {AXIS_ORDER_TRAP_NOTE}"),
            metrics={**ps.metrics, **blank_metrics})
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, **blank_metrics, "aoi": aoi,
                                       "blank_guard_ok": blank_ok}))

    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))

    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    crs_honoured = read.provenance.crs == REQUEST_CRS
    checks.append(CheckResult(
        name="georeferencing",
        status="pass" if g.status == "pass" and crs_honoured else "fail",
        detail=(f"{aoi}: {g.detail or 'response corners matched the requested bbox'}; "
                f"response CRS {read.provenance.crs} "
                f"({'matches' if crs_honoured else 'DOES NOT MATCH'} requested "
                f"{REQUEST_CRS})"),
        metrics={**g.metrics, "aoi": aoi, "requested_crs": REQUEST_CRS,
                 "response_crs": read.provenance.crs, "crs_honoured": crs_honoured}))

    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": read.provenance.crs,
             "measured_gsd_m": read.provenance.transform[0],
             "nodata": read.radiometry.nodata,
             "valid_fraction": float(read.valid.mean()),
             "band_std": blank_metrics["band_std"], "band_mean": blank_metrics["band_mean"],
             "window": list(bbox)}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="axis_order_trap_note", status="skip", detail=AXIS_ORDER_TRAP_NOTE,
                    metrics={"requested_crs": REQUEST_CRS,
                             "declared_layer_crs": list(DECLARED_LAYER_CRS),
                             "min_band_std_threshold": MIN_BAND_STD,
                             "max_band_mean_threshold": MAX_BAND_MEAN}),
        CheckResult(name="narrow_crs_declaration_note", status="skip",
                    detail=NARROW_CRS_DECLARATION_NOTE,
                    metrics=dict(measurements.get("crs", {}))),
        CheckResult(name="acquisition_precision_note", status="skip",
                    detail=ACQUISITION_RANGE_NOTE,
                    metrics={"layer": LAYER, "precision": "range",
                             "window": "2017-2020"}),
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

    reach, caps = _reachability_check(transport)
    checks.append(reach)
    measurements["capabilities_bytes"] = len(caps)

    try:
        disc, layers = _discovery_check(transport)
    except (RequestException, ValueError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)
    measurements["crs"] = {"declared_for_layer": disc.metrics.get("crs_declared_for_layer"),
                           "requested": REQUEST_CRS}

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    gsds = {a: s["measured_gsd_m"] for a, s in per_aoi.items()}
    at_native = bool(gsds) and all(abs(v - NATIVE_GSD_M) < 1e-6 for v in gsds.values())
    checks.append(CheckResult(
        name="delivered_vs_native_gsd",
        status="pass" if at_native else ("fail" if gsds else "skip"),
        detail=(f"measured pixel size from the server-embedded GeoTIFF transform per AOI: "
                f"{gsds} m, vs native_gsd_m={NATIVE_GSD_M} and "
                f"delivered_gsd_m={DELIVERED_GSD_M}. "
                + ("server delivers at native resolution; no oversampling observed."
                   if at_native else "no successful read to measure." if not gsds
                   else "MISMATCH between measured and declared GSD.")),
        metrics={"by_aoi": gsds, "native_gsd_m": NATIVE_GSD_M,
                 "delivered_gsd_m": DELIVERED_GSD_M}))

    ref = sorted(per_aoi)[0] if per_aoi else None
    current_hash = None
    if ref is not None:
        url = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION,
                              image_format=IMAGE_FORMAT).build_getmap_url(
            ENDPOINT, LAYER, _aoi_bbox_native(ref), WINDOW_PX, WINDOW_PX, REQUEST_CRS,
            WMS_VERSION, IMAGE_FORMAT)
        try:
            t0 = time.monotonic()
            blob = transport.get(url)
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single {WINDOW_PX}x{WINDOW_PX} GetMap for {ref}: {len(blob)} bytes "
                        f"in {elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics=tp.metrics))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no successful read to time"))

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

    meta_tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                           tile_id="probe_metadata", bbox=_aoi_bbox_native("urban_trieste"),
                           tile_crs=REQUEST_CRS, native_gsd_m=NATIVE_GSD_M,
                           acquired_start=None, acquired_end=None,
                           acquired_precision="range", href=ENDPOINT)
    mc = check_metadata_completeness(meta_tile, external_date_table=False)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=((mc.detail + " ") if mc.detail else "") + ACQUISITION_RANGE_NOTE,
        metrics=mc.metrics))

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
