"""Spain PNOA MA WMS route (`es_pnoa/pnoa_ma/ign_wms`) probe.

Same shape as measure_si_dof.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. This harness never
reads registry.yaml; the route's registry values are restated as constants.

Two things this harness does that measure_si_dof.py does not.

1. It asserts NON-BLANK PIXELS explicitly. WMS 1.3.0 mandates the
   authority's axis order in BBOX, and this endpoint answers a
   northing-first request to a projected CRS with HTTP 200 and a pure white
   raster of identical byte count (measured 2026-07-30: per-band std 0.0,
   mean 255.0). A 200 proves nothing here. check_pixel_semantics already
   fails a PERFECTLY constant band, but 1e-6 is far too weak a threshold to
   rest a gating decision on, so blank_response_guard applies real
   thresholds and its verdict is folded into the gating pixel_semantics
   result rather than reported alongside it.
2. It reads each window's own acquisition month and source resolution from a
   SECOND layer, OI.MosaicElement, via GetFeatureInfo. That is where PNOA
   publishes per-mosaic dates; the imagery layer carries none.

    python -m data.aerial.probe.measure_es_pnoa
"""
from __future__ import annotations

import hashlib
import html
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import WMS_NS, OgcCapsDiscovery
from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

SOURCE_ID = "es_pnoa"
PRODUCT_ID = "pnoa_ma"
ROUTE_ID = "ign_wms"
LICENCE_REF = "es_ign_ccby40@2026-07-30"

# registry.yaml es_pnoa.pnoa_ma.access_routes.ign_wms
ENDPOINT = "https://www.ign.es/wms-inspire/pnoa-ma"
LAYER = "OI.OrthoimageCoverage"      # measured from the live capabilities document
MOSAIC_LAYER = "OI.MosaicElement"    # registry: acquisition.seam_source
WMS_VERSION = "1.3.0"
IMAGE_FORMAT = "image/tiff"          # the only listed format observed to carry a CRS
HOST_PIN = "www.ign.es"

NATIVE_GSD_MIN_M = 0.15              # registry: products.pnoa_ma.native_gsd_m.min
NATIVE_GSD_MAX_M = 0.5               # registry: products.pnoa_ma.native_gsd_m.max
DELIVERED_GSD_M = 0.5                # registry: access_routes.ign_wms.delivered_gsd_m

# One 256 m x 256 m window per AOI (512x512 px at 0.5 m) - enough to
# characterise the route, nothing bulk (Phase 0 ships no crops).
WINDOW_HALF_M = 128.0
WINDOW_PX = int(round((2 * WINDOW_HALF_M) / DELIVERED_GSD_M))

# Blank-response thresholds. A blank axis-order response measures exactly
# std 0.0 / mean 255.0 on every band; the lowest per-band std measured across
# every real AOI probed on 2026-07-30 was 36.08 (Sevilla, blue). 5.0 sits an
# order of magnitude below any real observation and infinitely above a blank
# one, so it separates the two without rejecting genuinely low-contrast
# terrain such as snow, water or bare sand.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0

# Four AOIs in four different autonomous communities and three different UTM
# zones. Both spreads are deliberate: design §7.2 caps any administrative
# region at 20% of the block target, so a route proven only in Madrid would
# not evidence the capacity this source is being added for; and Spain spans
# EPSG:25828-25831, so a harness that only ever asked for one zone would not
# prove the route works in the others. Values are (lat, lon, epsg).
AOIS = {
    "urban_madrid": (40.4168, -3.7038, 25830),        # Comunidad de Madrid
    "urban_sevilla": (37.3891, -5.9845, 25830),       # Andalucía
    "urban_barcelona": (41.3874, 2.1686, 25831),      # Cataluña
    "rural_lugo": (43.0097, -7.5567, 25829),          # Galicia
}

AXIS_ORDER_TRAP_NOTE = (
    "WMS 1.3.0 mandates the authority's axis order in BBOX. Measured directly "
    "against this endpoint on 2026-07-30: an EPSG:25830 GetMap over Madrid "
    "with the BBOX sent northing-first returned HTTP 200, image/tiff, with "
    "EXACTLY the same Content-Length as the correct request (787,724 bytes) "
    "and a pure white raster - per-band std [0.0, 0.0, 0.0], per-band mean "
    "[255.0, 255.0, 255.0]. There is no error code, no exception document and "
    "no size difference to notice. WmsGetMapRaster.build_getmap_url flips the "
    "BBOX only for GEOGRAPHIC CRSs, which is correct for the ETRS89/UTM "
    "codes this route uses, but a route that ever pinned a northing-first "
    "projected code (e.g. EPSG:3045) would silently ingest white. This probe "
    "therefore asserts non-blank pixels per band, not merely HTTP 200, and "
    "folds that verdict into the gating pixel_semantics check.")

MIXED_RESOLUTION_NOTE = (
    "PNOA Maxima Actualidad is a mosaic of flights at DIFFERENT ground "
    "resolutions - 0.15, 0.25 and 0.50 m depending on the zone and vintage. "
    "Measured per-AOI via GetFeatureInfo on OI.MosaicElement on 2026-07-30: "
    "Madrid 2023-07 at 0.25 m (true-ortho NO), Sevilla 2025-06 at 0.15 m "
    "(true-ortho SI), Barcelona 2024-07 at 0.25 m (NO), Lugo 2023-08 at "
    "0.15 m (NO). The registry therefore declares native_gsd_m as the range "
    "[0.15, 0.5] and pins delivered_gsd_m to 0.5 - the COARSEST native value "
    "anywhere in coverage - so no request can ever upsample. The no_upsample "
    "check below asserts that per AOI against the resolution the service "
    "itself reports, not against the registry.")

SATELLITE_FALLBACK_NOTE = (
    "The imagery layer's own abstract states that below roughly 1:70,000 it "
    "serves Sentinel-2 at 10 m rather than PNOA aerial imagery, and that the "
    "Melilla ortho-image is Pleiades Neo (c) Airbus DS. Probing at 0.5 m/px "
    "over 256 m windows keeps every request four orders of magnitude inside "
    "the aerial regime, and the per-AOI OI.MosaicElement response records the "
    "resolution the service says it served - which is the check that would "
    "catch a satellite substitution, since a 10 m mosaic element would report "
    "10 and fail no_upsample. This is a statement about what was measured, "
    "not a claim that every point in Spain is aerial.")


def _aoi_bbox_native(aoi: str, half_m: float = WINDOW_HALF_M):
    """AOI centre in its own UTM zone, as a square window. Uses rasterio.warp
    to transform a POINT, the same convention as measure_si_dof.py (only
    grid/resample.py resamples pixels)."""
    from rasterio.warp import transform
    lat, lon, epsg = AOIS[aoi]
    xs, ys = transform("EPSG:4326", f"EPSG:{epsg}", [lon], [lat])
    cx, cy = xs[0], ys[0]
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _aoi_crs(aoi: str) -> str:
    return f"EPSG:{AOIS[aoi][2]}"


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """ETRS89/UTM zones are projected CRSs whose scale factor stays within
    ~0.04% of unity across a zone, so CRS-unit metres are ground metres to
    well within probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def parse_mosaic_element(body: str) -> dict:
    """Pull (date, resolution_m, true_ortho) out of a GetFeatureInfo HTML
    response for OI.MosaicElement.

    Measured shape on 2026-07-30, a ~578-byte fragment whose visible text is:
    "Fecha (año-mes) 2023-07 | Resolución (metros) 0.25 | Ortoimagen
    Verdadera NO". Returns {} when the response carries no mosaic element -
    which is a real state (a point outside PNOA coverage), not an error, and
    is reported as such rather than defaulted.
    """
    text = re.sub(r"[\s|]+", "|", html.unescape(re.sub(r"<[^>]+>", "|", body)))
    m = re.search(r"Fecha\|\(año-mes\)\|([0-9]{4}-[0-9]{2})\|"
                  r"Resolución\|\(metros\)\|([0-9.]+)\|"
                  r"Ortoimagen\|Verdadera\|(\w+)", text)
    if not m:
        return {}
    return {"date": m.group(1), "resolution_m": float(m.group(2)),
            "true_ortho": m.group(3).upper() == "SI"}


def effective_layer_crs(caps_xml: str, layer_name: str) -> list[str]:
    """The CRSs a named layer actually offers, INCLUDING inherited ones.

    WMS 1.3.0 §7.2.4.6.7: "Every Layer is available in the CRSs listed by its
    parent", and CRS declarations accumulate down the Layer tree rather than
    being restated. PNOA uses exactly that form - measured 2026-07-30, all 21
    CRS elements sit on the single unnamed root <Layer>, and the three named
    layers (OI.OrthoimageCoverage, OI.MosaicElement, fondo) declare NONE of
    their own.

    data.aerial.drivers.discovery.ogc_caps.parse_wms_capabilities collects
    only a layer's OWN <CRS> children, so it reports an empty list for every
    named PNOA layer. That is not a bug in the parser - a per-layer view is
    what Task 12's FVG check needs, where the narrow declaration IS the
    finding - so inheritance is resolved here, at the one route that needs it,
    instead of changing shared driver behaviour underneath another route.
    Returns [] when the layer is absent, which the caller treats as a failure
    rather than as "no restriction".
    """
    root = ET.fromstring(caps_xml)
    found: list[list[str]] = []

    def walk(el, inherited: list[str]) -> None:
        for lyr in el.findall("wms:Layer", WMS_NS):
            own = list(inherited)
            for c in lyr.findall("wms:CRS", WMS_NS):
                if c.text and c.text not in own:
                    own.append(c.text)
            name = lyr.find("wms:Name", WMS_NS)
            if name is not None and name.text == layer_name:
                found.append(own)
            walk(lyr, own)

    cap = root.find("wms:Capability", WMS_NS)
    if cap is not None:
        walk(cap, [])
    return found[0] if found else []


def _getfeatureinfo_url(bbox, crs: str) -> str:
    params = {
        "SERVICE": "WMS", "REQUEST": "GetFeatureInfo", "VERSION": WMS_VERSION,
        "LAYERS": MOSAIC_LAYER, "QUERY_LAYERS": MOSAIC_LAYER, "STYLES": "",
        "FORMAT": "image/png", "INFO_FORMAT": "text/html",
        "WIDTH": "101", "HEIGHT": "101", "I": "50", "J": "50", "CRS": crs,
        "BBOX": ",".join(f"{v:.6f}" for v in bbox),
    }
    sep = "&" if "?" in ENDPOINT else "?"
    return f"{ENDPOINT}{sep}{urlencode(params)}"


def blank_response_guard(read: NativeRead) -> tuple[bool, dict]:
    """True when the response carries real imagery rather than the blank
    white raster an axis-order mistake produces. See AXIS_ORDER_TRAP_NOTE."""
    px = read.pixels
    stds = [float(px[:, :, i].std()) for i in range(px.shape[2])]
    means = [float(px[:, :, i].mean()) for i in range(px.shape[2])]
    ok = all(s >= MIN_BAND_STD for s in stds) and all(m <= MAX_BAND_MEAN for m in means)
    return ok, {"band_std": stds, "band_mean": means,
                "min_band_std_threshold": MIN_BAND_STD,
                "max_band_mean_threshold": MAX_BAND_MEAN}


def _fetch_read(transport, aoi: str) -> NativeRead:
    bbox = _aoi_bbox_native(aoi)
    crs = _aoi_crs(aoi)
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID, tile_id=aoi,
                      bbox=bbox, tile_crs=crs, native_gsd_m=NATIVE_GSD_MAX_M,
                      acquired_start=None, acquired_end=None, acquired_precision="month",
                      href=ENDPOINT)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    reader = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION, image_format=IMAGE_FORMAT,
                             band_order=("R", "G", "B"))  # registry: products.pnoa_ma.bands
    return reader.read_native(req, transport=transport)


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    """The real GetCapabilities fetch, parsed with the real parser: a WMS can
    answer 200 with a ServiceException document, which is not reachability."""
    from data.aerial.drivers.discovery.ogc_caps import parse_wms_capabilities
    url = f"{ENDPOINT}?SERVICE=WMS&REQUEST=GetCapabilities&VERSION={WMS_VERSION}"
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
                                    f"is not a WMS capabilities document: {exc}")),
                payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=f"HTTPS GET to {url} succeeded, {len(payload)} bytes, "
                               "parsed as WMS_Capabilities",
                        metrics={"endpoint": url, "bytes": len(payload)}),
            payload)


def _discovery_check(transport, caps: bytes) -> tuple[CheckResult, dict]:
    """`caps` is the capabilities payload the reachability check already
    fetched. The layer-presence half goes through the real OgcCapsDiscovery
    driver; the CRS half needs INHERITED declarations, which that driver
    deliberately does not resolve - see effective_layer_crs."""
    disc = OgcCapsDiscovery(kind="ogc_wms_caps", endpoint=ENDPOINT, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=transport)
    layers = disc.layers()
    missing = [n for n in (LAYER, MOSAIC_LAYER) if n not in layers]
    if missing:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"layer(s) {missing} not found among {list(layers)}",
                            metrics={"layers": list(layers)}), layers)
    own = layers[LAYER].get("crs", [])
    crs = effective_layer_crs(caps.decode("utf-8", errors="replace"), LAYER) if caps else own
    requested = sorted({_aoi_crs(a) for a in AOIS})
    unadvertised = [c for c in requested if c not in crs]
    if unadvertised:
        return (CheckResult(name="discovery", status="fail",
                            detail=(f"layer {LAYER!r} does not advertise {unadvertised}; "
                                    f"its effective CRS list (own + inherited) is {crs}"),
                            metrics={"crs_effective_for_layer": crs,
                                     "crs_declared_on_layer_itself": own}), layers)
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"WMS capabilities parsed from {ENDPOINT}; imagery layer {LAYER!r} and "
                f"seam layer {MOSAIC_LAYER!r} both present; the layer's EFFECTIVE CRS "
                f"list {crs} covers every UTM zone this harness requests ({requested}). "
                f"PNOA declares all of these on the unnamed root <Layer> and none on "
                f"the named layer itself (own declaration: {own}), so they reach this "
                f"layer by WMS 1.3.0 inheritance."),
        metrics={"endpoint": ENDPOINT, "layers": list(layers),
                 "crs_effective_for_layer": crs, "crs_declared_on_layer_itself": own,
                 "crs_requested": requested}), layers)


def _mosaic_element_for_aoi(transport, aoi: str) -> dict:
    url = _getfeatureinfo_url(_aoi_bbox_native(aoi), _aoi_crs(aoi))
    body = transport.get(url).decode("utf-8", errors="replace")
    return parse_mosaic_element(body)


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

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    blank_ok, blank_metrics = blank_response_guard(read)
    # The blank guard is folded INTO the gating check, not reported beside it.
    # A separate non-gating result would let a white response reach
    # route_probed = True, which is exactly the failure this exists to stop.
    #
    # This fires whenever the GUARD objects, not only when
    # check_pixel_semantics happened to pass first. The two disagree in both
    # directions and the record must say which one objected:
    #   - a PERFECTLY constant white raster (the measured axis-order response)
    #     trips check_pixel_semantics' own 1e-6 rule, so without this the
    #     record would read "constant band(s)" and never mention the axis-order
    #     trap that actually caused it;
    #   - a NEARLY constant one - measured here at per-band std 0.50, mean
    #     254.5, the signature of JPEG speckle on a white tile - PASSES
    #     check_pixel_semantics outright, and only the guard's real thresholds
    #     stop it. That is the case 1e-6 is too weak for.
    # Any reason check_pixel_semantics already gave is preserved rather than
    # overwritten, so a band-order mismatch cannot be masked by the guard.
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
    crs_honoured = read.provenance.crs == _aoi_crs(aoi)
    status = "pass" if g.status == "pass" and crs_honoured else "fail"
    checks.append(CheckResult(
        name="georeferencing", status=status,
        detail=(f"{aoi}: {g.detail or 'response corners matched the requested bbox'}; "
                f"response CRS {read.provenance.crs} "
                f"({'matches' if crs_honoured else 'DOES NOT MATCH'} requested "
                f"{_aoi_crs(aoi)})"),
        metrics={**g.metrics, "aoi": aoi, "requested_crs": _aoi_crs(aoi),
                 "response_crs": read.provenance.crs, "crs_honoured": crs_honoured}))

    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": read.provenance.crs,
             "measured_gsd_m": read.provenance.transform[0],
             "band_std": blank_metrics["band_std"], "band_mean": blank_metrics["band_mean"],
             "window": list(bbox)}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="axis_order_trap_note", status="skip", detail=AXIS_ORDER_TRAP_NOTE,
                    metrics={"min_band_std_threshold": MIN_BAND_STD,
                             "max_band_mean_threshold": MAX_BAND_MEAN}),
        CheckResult(name="mixed_resolution_note", status="skip", detail=MIXED_RESOLUTION_NOTE,
                    metrics=dict(measurements.get("mosaic_by_aoi", {}))),
        CheckResult(name="satellite_fallback_note", status="skip",
                    detail=SATELLITE_FALLBACK_NOTE, metrics={}),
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
        disc, layers = _discovery_check(transport, caps)
    except (RequestException, ValueError, ET.ParseError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)
    measurements["layers"] = list(layers)

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    mosaic: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        try:
            info = _mosaic_element_for_aoi(transport, aoi)
        except RequestException as exc:
            info = {"error": f"{type(exc).__name__}: {exc}"}
        mosaic[aoi] = info
    measurements["mosaic_by_aoi"] = mosaic

    resolutions = {a: i.get("resolution_m") for a, i in mosaic.items() if i.get("resolution_m")}
    upsampling = {a: r for a, r in resolutions.items() if r > DELIVERED_GSD_M}
    checks.append(CheckResult(
        name="no_upsample",
        status=("fail" if upsampling else ("pass" if resolutions else "skip")),
        detail=(f"delivered_gsd_m={DELIVERED_GSD_M} m against the source resolution the "
                f"service itself reports per mosaic element: {resolutions}. "
                + ("no AOI reported a mosaic element to compare against."
                   if not resolutions else
                   f"UPSAMPLING at {sorted(upsampling)} - the mosaic is coarser than the "
                   "delivered pixel size there." if upsampling else
                   "every probed window is served from a source at least as fine as the "
                   "delivered pixel size. " + MIXED_RESOLUTION_NOTE)),
        metrics={"by_aoi": resolutions, "delivered_gsd_m": DELIVERED_GSD_M,
                 "native_gsd_m": [NATIVE_GSD_MIN_M, NATIVE_GSD_MAX_M]}))

    dates = {a: i.get("date") for a, i in mosaic.items() if i.get("date")}
    checks.append(CheckResult(
        name="acquisition_precision_note",
        status="pass" if len(dates) == len(AOIS) else "fail",
        detail=(f"OI.MosaicElement returned a 'Fecha (año-mes)' for {len(dates)}/{len(AOIS)} "
                f"AOIs: {dates}. Precision is MONTH, not day: the service publishes the "
                "mosaic element's year-month only, so parent §8 season labelling is "
                "supportable but an exact flight day is not, and any crop whose month "
                "straddles a season boundary must be labelled 'unknown' by "
                "data/aerial/acquisition.py rather than assigned."),
        metrics={"by_aoi": dates}))

    ref = sorted(per_aoi)[0] if per_aoi else None
    current_hash = None
    if ref is not None:
        url = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION,
                              image_format=IMAGE_FORMAT).build_getmap_url(
            ENDPOINT, LAYER, _aoi_bbox_native(ref), WINDOW_PX, WINDOW_PX,
            _aoi_crs(ref), WMS_VERSION, IMAGE_FORMAT)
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
                metrics={**tp.metrics, "url_len": len(url)}))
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
                           tile_id="probe_metadata", bbox=_aoi_bbox_native("urban_madrid"),
                           tile_crs=_aoi_crs("urban_madrid"), native_gsd_m=NATIVE_GSD_MAX_M,
                           acquired_start=None, acquired_end=None,
                           acquired_precision="month", href=ENDPOINT)
    mc = check_metadata_completeness(meta_tile, external_date_table=True)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=((mc.detail + " ") if mc.detail else "")
               + "Dates for this route come from a SECOND layer on the same service, "
                 "OI.MosaicElement, queried per window with GetFeatureInfo - recorded in "
                 "the registry as acquisition.seam_source. The imagery layer itself "
                 "declares no time dimension and no per-tile date.",
        metrics={**mc.metrics, "seam_source": MOSAIC_LAYER}))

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
