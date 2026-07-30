"""PDOK Luchtfoto WMTS route (`nl_pdok/ortho25/pdok_wmts_rd`) probe.

Same shape as measure_austria.py, the other WMTS harness: module-level AOI
constants, small pure helpers, build_record(...), run(store) -> ProbeRecord.
This harness never reads registry.yaml; the route's registry values are
restated as constants.

The thing this harness exists to prove is that the route really rides the
NATIVE EPSG:28992 tile matrix and not the Web Mercator one sitting beside it
in the same capabilities document. It therefore reads the matrix definition
out of the live capabilities rather than trusting the constant below, and
fails if the two disagree.

    python -m data.aerial.probe.measure_nl_pdok
"""
from __future__ import annotations

import hashlib
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
from data.aerial.drivers.raster.wmts_tile import (
    TileMatrix, WmtsTileRaster, matrix_from_scale_denominator, tile_range_for_matrix,
)
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

SOURCE_ID = "nl_pdok"
PRODUCT_ID = "ortho25"
ROUTE_ID = "pdok_wmts_rd"
LICENCE_REF = "nl_beeldmateriaal_ccby40@2026-07-30"

# registry.yaml nl_pdok.ortho25.access_routes.pdok_wmts_rd
CAPS_URL = ("https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0"
            "?service=WMTS&request=GetCapabilities")
LAYER = "2024_ortho25"     # dated vintage, NOT the moving "Actueel_ortho25" alias
TMS_ID = "EPSG:28992"      # the native RD matrix set, not EPSG:3857
LEVEL = 13                 # registry: access_routes.pdok_wmts_rd.raster.level
HOST_PIN = "service.pdok.nl"
TEMPLATE = ("https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/" + LAYER +
            "/{TileMatrixSet}/{TileMatrix}/{TileCol}/{TileRow}.jpeg")

NATIVE_GSD_M = 0.25        # registry: products.ortho25.native_gsd_m
DELIVERED_GSD_M = 0.42     # registry: access_routes.pdok_wmts_rd.delivered_gsd_m

# Read from the live capabilities on 2026-07-30 and restated here so the
# harness has something to CHECK the live document against, not something to
# substitute for it. Every EPSG:28992 level shares this TopLeftCorner; level
# 13's scaleDenominator is 1500.0, i.e. 1500.0 * 0.00028 = 0.42 m/px.
RD_ORIGIN_X = -285401.92
RD_ORIGIN_Y = 903401.92
RD_SCALE_DENOMINATOR_L13 = 1500.0
RD_MATRIX = matrix_from_scale_denominator(TMS_ID, RD_ORIGIN_X, RD_ORIGIN_Y,
                                          RD_SCALE_DENOMINATOR_L13)

# Blank-tile thresholds. A blank tile measures std 0.0 / mean 255.0 on every
# band; the lowest per-band std measured across the four AOIs on 2026-07-30
# was 9.10 (forest_veluwe, blue). 5.0 sits below that and infinitely above a
# blank tile, so it separates the two without rejecting low-contrast canopy.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0

# Four AOIs in four provinces, given in EPSG:28992 metres directly - RD is
# the CRS this whole route works in, so transforming from WGS84 here would
# add a conversion the route itself never performs. Design §7.2 caps any
# administrative region at 20% of the block target, so a route proven only in
# Noord-Holland would not evidence the capacity this source is added for.
AOIS = {
    "urban_amsterdam": (122096.8, 486744.9),    # Noord-Holland
    "port_rotterdam": (92800.0, 437500.0),      # Zuid-Holland
    "north_groningen": (233500.0, 582000.0),    # Groningen
    "forest_veluwe": (186000.0, 458000.0),      # Gelderland
}

NATIVE_MATRIX_NOTE = (
    "This route rides the service's NATIVE EPSG:28992 (Amersfoort / RD New) "
    "tile matrix set, not the EPSG:3857 set published beside it. Measured "
    "2026-07-30, the capabilities declare seven tile matrix sets - EPSG:28992, "
    "EPSG:3857, EPSG:4258, EPSG:4326, EPSG:25831, EPSG:25832 and "
    "OGC:1.0:GoogleMapsCompatible - and every layer links all seven, so the "
    "Web-Mercator-only trap that disqualifies France's data.geopf.fr ortho "
    "layers and Luxembourg's wmts1.geoportail.lu does NOT apply here. The RD "
    "set has 20 levels, all sharing TopLeftCorner (-285401.92, 903401.92) with "
    "256 px tiles. WmtsTileRaster was Web-Mercator-only until Wave A Task 11 "
    "made the tile grid a TileMatrix parameter; the Mercator path is that same "
    "code with origin (-ORIGIN, +ORIGIN), and a driver test asserts the two "
    "agree, so basemap.at's geometry did not change. This check re-reads the "
    "matrix from the LIVE capabilities and fails if it differs from the "
    "constants this harness computes tile indices with.")

NO_UPSAMPLE_LEVEL_NOTE = (
    "The RD matrix is a power-of-two ladder from 3440.64 m at level 00, so it "
    "has no level at this product's 0.25 m native resolution: level 13 is "
    "0.42 m (scaleDenominator 1500.0) and level 14 is 0.21 m "
    "(scaleDenominator 750.0). Level 14 would serve interpolated pixels - "
    "0.21 m of grid from a 0.25 m source - which parent §4 forbids and which "
    "is the same 'resampled beyond native zoom' trap recorded for Flanders' "
    "WMTS bottom level. This route therefore pins level 13 and declares "
    "delivered_gsd_m 0.42: a genuine downsample of a 0.25 m source, coarser "
    "than native by design rather than finer by fabrication.")

VINTAGE_PINNING_NOTE = (
    "The route pins the dated layer '2024_ortho25', not 'Actueel_ortho25'. "
    "Actueel is a moving alias: its pixels change when a new national "
    "coverage lands, so a probe record taken against it could never be "
    "reproduced, the reproducibility check would report a spurious drift, and "
    "the product would have no knowable acquisition year at all. Measured "
    "2026-07-30, the service publishes 2016_ortho25 through 2026_orthoHR as "
    "separate dated layers, so pinning costs nothing and buys both "
    "reproducibility and a real acquisition year. Precision is YEAR - the "
    "layer name is the only date this route carries - so per design §7.4 "
    "every crop from this source is labelled season 'unknown' rather than "
    "assigned a season from a year.")


def _matrix_from_live_capabilities(xml_bytes: bytes) -> TileMatrix:
    """Read the EPSG:28992 level-13 TileMatrix straight out of the live
    capabilities document. Raises rather than falling back to the constants:
    a silent fallback would defeat the point of checking."""
    ns = {"w": "http://www.opengis.net/wmts/1.0", "ows": "http://www.opengis.net/ows/1.1"}
    root = ET.fromstring(xml_bytes)
    for tms in root.iter("{http://www.opengis.net/wmts/1.0}TileMatrixSet"):
        ident = tms.find("ows:Identifier", ns)
        supported = tms.find("ows:SupportedCRS", ns)
        if ident is None or ident.text != TMS_ID or supported is None:
            continue
        for mat in tms.findall("w:TileMatrix", ns):
            mid = mat.find("ows:Identifier", ns)
            # Level identifiers are zero-padded in some capabilities documents
            # ("07") and bare in others ("7"); PDOK uses two digits throughout,
            # so both spellings are accepted rather than assumed.
            if mid is None or mid.text not in (str(LEVEL), f"{LEVEL:02d}"):
                continue
            top = mat.find("w:TopLeftCorner", ns).text.split()
            return matrix_from_scale_denominator(
                supported.text.strip(), float(top[0]), float(top[1]),
                float(mat.find("w:ScaleDenominator", ns).text),
                int(mat.find("w:TileWidth", ns).text))
    raise ValueError(f"capabilities declare no TileMatrix {LEVEL} in set {TMS_ID!r}")


def _tile_indices(aoi: str) -> tuple[int, int]:
    x, y = AOIS[aoi]
    x0, y0, _, _ = tile_range_for_matrix((x, y, x, y), RD_MATRIX)
    return x0, y0


def _tile_bbox_rd(col: int, row: int) -> tuple[float, float, float, float]:
    """The exact footprint of one tile, used as the requested window so the
    probe fetches a whole tile rather than an arbitrary crop of one."""
    span = RD_MATRIX.tile_size * RD_MATRIX.resolution
    xmin = RD_MATRIX.origin_x + col * span
    ymax = RD_MATRIX.origin_y - row * span
    return (xmin, ymax - span, xmin + span, ymax)


def _expected_read_bbox(bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """The footprint the driver will ACTUALLY return for `bbox`, computed the
    same way the driver computes its tile range.

    This is check_georeferencing's ground truth, exactly as
    measure_austria.py's helper of the same name is. It matters here because
    a requested bbox whose edges land exactly on grid lines - which is what
    _tile_bbox_rd produces by construction - resolves OUTWARD to an extra row
    and column, a documented property of tile_range_for_matrix that errs
    toward over-fetch. Comparing the read against the requested bbox instead
    would report a one-tile displacement that is not an error.
    """
    x0, y0, x1, y1 = tile_range_for_matrix(bbox, RD_MATRIX)
    span = RD_MATRIX.tile_size * RD_MATRIX.resolution
    xmin = RD_MATRIX.origin_x + x0 * span
    ymax = RD_MATRIX.origin_y - y0 * span
    return (xmin, ymax - (y1 - y0 + 1) * span, xmin + (x1 - x0 + 1) * span, ymax)


def _window_ground_km2() -> float:
    """One 256 px tile at 0.42 m. EPSG:28992 is a stereographic projection
    whose scale factor stays within ~0.01% of unity over the Netherlands, so
    CRS-unit metres are ground metres to well within probe tolerance."""
    span = RD_MATRIX.tile_size * RD_MATRIX.resolution
    return (span / 1000.0) ** 2


def blank_response_guard(read: NativeRead) -> tuple[bool, dict]:
    """True when the tile carries real imagery. A WMTS outside coverage, or a
    cache miss, can answer 200 with a solid-colour tile."""
    px = read.pixels
    stds = [float(px[:, :, i].std()) for i in range(px.shape[2])]
    means = [float(px[:, :, i].mean()) for i in range(px.shape[2])]
    ok = all(s >= MIN_BAND_STD for s in stds) and all(m <= MAX_BAND_MEAN for m in means)
    return ok, {"band_std": stds, "band_mean": means,
                "min_band_std_threshold": MIN_BAND_STD,
                "max_band_mean_threshold": MAX_BAND_MEAN}


def _reader() -> WmtsTileRaster:
    return WmtsTileRaster(template=TEMPLATE, level=LEVEL, tms=TMS_ID, matrix=RD_MATRIX,
                          licence_ref=LICENCE_REF,
                          band_order=("R", "G", "B"))  # registry: products.ortho25.bands


def _fetch_read(transport, aoi: str) -> tuple[NativeRead, tuple[float, float, float, float]]:
    col, row = _tile_indices(aoi)
    bbox = _tile_bbox_rd(col, row)
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                      tile_id=f"{TMS_ID}/{LEVEL}/{col}/{row}", bbox=bbox,
                      tile_crs=TMS_ID, native_gsd_m=NATIVE_GSD_M,
                      acquired_start=None, acquired_end=None, acquired_precision="year",
                      href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    return _reader().read_native(req, transport=transport), bbox


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    try:
        payload = transport.get(CAPS_URL)
    except RequestException as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=f"HTTPS GET to {CAPS_URL} failed: "
                                   f"{type(exc).__name__}: {exc}"), b"")
    try:
        from data.aerial.drivers.discovery.ogc_caps import parse_wmts_capabilities
        parse_wmts_capabilities(payload.decode("utf-8", errors="replace"))
    except (ValueError, ET.ParseError) as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=(f"HTTP succeeded ({len(payload)} bytes) but the payload "
                                    f"is not a WMTS capabilities document: {exc}")), payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=f"HTTPS GET to {CAPS_URL} succeeded, {len(payload)} bytes, "
                               "parsed as WMTS Capabilities",
                        metrics={"endpoint": CAPS_URL, "bytes": len(payload)}), payload)


def _discovery_check(transport) -> tuple[CheckResult, dict]:
    disc = OgcCapsDiscovery(kind="ogc_wmts_caps", endpoint=CAPS_URL, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=transport)
    layers = disc.layers()
    if LAYER not in layers:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"layer {LAYER!r} not found among {sorted(layers)}",
                            metrics={"layers": sorted(layers)}), layers)
    linked = layers[LAYER].get("tile_matrix_sets", [])
    if TMS_ID not in linked:
        return (CheckResult(
            name="discovery", status="fail",
            detail=(f"layer {LAYER!r} does not link the native {TMS_ID} tile matrix set; "
                    f"it links {linked}. A Web-Mercator-only route is a fidelity loss and "
                    "must not be substituted silently."),
            metrics={"tile_matrix_sets": linked}), layers)
    try:
        levels = disc.tile_matrix_levels(TMS_ID)
    except KeyError:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"capabilities declare no tile matrix set {TMS_ID!r}"),
                layers)
    if str(LEVEL) not in levels and f"{LEVEL:02d}" not in levels:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"tile matrix set {TMS_ID!r} has no level {LEVEL}; "
                                   f"levels are {levels}",
                            metrics={"levels": levels}), layers)
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"WMTS capabilities parsed from {CAPS_URL}; layer {LAYER!r} links the "
                f"native {TMS_ID} matrix set ({len(levels)} levels) and template "
                f"{layers[LAYER].get('template')!r}. " + NATIVE_MATRIX_NOTE),
        metrics={"layers": sorted(layers), "tile_matrix_sets": linked, "levels": levels,
                 "template": layers[LAYER].get("template")}), layers)


def _native_checks_for_aoi(transport, aoi: str) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    try:
        read, bbox = _fetch_read(transport, aoi)
    except (RequestException, OSError, ValueError) as exc:
        detail = f"{aoi}: live tile fetch failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    blank_ok, blank_metrics = blank_response_guard(read)
    # Folded into the GATING check whenever the GUARD objects - not only when
    # check_pixel_semantics happened to pass first. A perfectly uniform tile
    # trips that check's own 1e-6 rule and would otherwise be recorded as
    # "constant band(s)" with no mention of the blank thresholds, while a
    # NEARLY uniform one passes it outright and only the guard stops it. Any
    # reason the check already gave is preserved rather than overwritten.
    if not blank_ok:
        prior = (f" check_pixel_semantics also objected: {ps.detail}."
                 if ps.status != "pass" and ps.detail else "")
        ps = CheckResult(name="pixel_semantics", status="fail",
                         detail=(f"tile is effectively blank: per-band std "
                                 f"{blank_metrics['band_std']} against a {MIN_BAND_STD} "
                                 f"floor, per-band mean {blank_metrics['band_mean']} "
                                 f"against a {MAX_BAND_MEAN} ceiling.{prior}"),
                         metrics={**ps.metrics, **blank_metrics})
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, **blank_metrics, "aoi": aoi,
                                       "blank_guard_ok": blank_ok}))

    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))

    g = check_georeferencing(read, _expected_read_bbox(bbox), tol_m=DELIVERED_GSD_M)
    crs_ok = read.provenance.crs == TMS_ID
    checks.append(CheckResult(
        name="georeferencing", status="pass" if g.status == "pass" and crs_ok else "fail",
        detail=(f"{aoi}: {g.detail or 'read footprint matched the tile footprint'}; "
                f"provenance CRS {read.provenance.crs} "
                f"({'matches' if crs_ok else 'DOES NOT MATCH'} the native {TMS_ID} matrix)"),
        metrics={**g.metrics, "aoi": aoi, "provenance_crs": read.provenance.crs,
                 "expected_crs": TMS_ID}))

    stats = {"aoi": aoi, "tile": read.provenance.tile_id, "shape": list(read.pixels.shape),
             "crs": read.provenance.crs, "measured_res": read.provenance.transform[0],
             "band_std": blank_metrics["band_std"], "band_mean": blank_metrics["band_mean"]}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="native_matrix_note", status="skip", detail=NATIVE_MATRIX_NOTE,
                    metrics=dict(measurements.get("matrix", {}))),
        CheckResult(name="no_upsample_level_note", status="skip",
                    detail=NO_UPSAMPLE_LEVEL_NOTE,
                    metrics={"level": LEVEL, "delivered_gsd_m": DELIVERED_GSD_M,
                             "native_gsd_m": NATIVE_GSD_M}),
        CheckResult(name="vintage_pinning_note", status="skip", detail=VINTAGE_PINNING_NOTE,
                    metrics={"layer": LAYER}),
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
    except (RequestException, ValueError, ET.ParseError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)

    # The matrix this harness computes indices with must be the one the
    # service publishes today, not the one it published when this was written.
    live = None
    if caps:
        try:
            live = _matrix_from_live_capabilities(caps)
        except (ValueError, ET.ParseError, AttributeError, TypeError) as exc:
            checks.append(CheckResult(name="tile_matrix_agreement", status="fail",
                                      detail=f"could not read {TMS_ID} level {LEVEL} from "
                                             f"the live capabilities: "
                                             f"{type(exc).__name__}: {exc}"))
    if live is not None:
        agrees = (live.crs == RD_MATRIX.crs
                  and abs(live.origin_x - RD_MATRIX.origin_x) < 1e-6
                  and abs(live.origin_y - RD_MATRIX.origin_y) < 1e-6
                  and abs(live.resolution - RD_MATRIX.resolution) < 1e-9
                  and live.tile_size == RD_MATRIX.tile_size)
        measurements["matrix"] = {
            "live": {"crs": live.crs, "origin": [live.origin_x, live.origin_y],
                     "resolution": live.resolution, "tile_size": live.tile_size},
            "harness": {"crs": RD_MATRIX.crs,
                        "origin": [RD_MATRIX.origin_x, RD_MATRIX.origin_y],
                        "resolution": RD_MATRIX.resolution,
                        "tile_size": RD_MATRIX.tile_size}}
        checks.append(CheckResult(
            name="tile_matrix_agreement", status="pass" if agrees else "fail",
            detail=(f"live {TMS_ID} level {LEVEL}: origin ({live.origin_x}, "
                    f"{live.origin_y}), {live.resolution} m/px, {live.tile_size} px tiles"
                    + ("" if agrees else " - DISAGREES with the matrix this harness "
                                         "computed tile indices with; every index and "
                                         "every transform in this record is suspect")),
            metrics=measurements["matrix"]))
    elif not caps:
        # When caps is non-empty but unreadable, _matrix_from_live_capabilities
        # already appended its own fail result above.
        checks.append(CheckResult(name="tile_matrix_agreement", status="fail",
                                  detail="no capabilities payload to read the matrix from"))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    checks.append(CheckResult(
        name="no_upsample",
        status="pass" if DELIVERED_GSD_M >= NATIVE_GSD_M else "fail",
        detail=(f"level {LEVEL} of the {TMS_ID} matrix is {RD_MATRIX.resolution} m/px "
                f"against a {NATIVE_GSD_M} m native product, so the route downsamples. "
                + NO_UPSAMPLE_LEVEL_NOTE),
        metrics={"level": LEVEL, "level_resolution_m": RD_MATRIX.resolution,
                 "delivered_gsd_m": DELIVERED_GSD_M, "native_gsd_m": NATIVE_GSD_M}))

    current_hash = None
    if per_aoi:
        aoi = sorted(per_aoi)[0]
        col, row = _tile_indices(aoi)
        url = _reader()._url(col, row)
        try:
            t0 = time.monotonic()
            blob = transport.get(url)
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 256x256 tile {url}: {len(blob)} bytes in {elapsed:.3f} s. "
                        f"km2_per_hour uses ONE tile's ground area "
                        f"({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "url": url}))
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

    col, row = _tile_indices("urban_amsterdam")
    meta_tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                           tile_id="probe_metadata", bbox=_tile_bbox_rd(col, row),
                           tile_crs=TMS_ID, native_gsd_m=NATIVE_GSD_M,
                           acquired_start=None, acquired_end=None,
                           acquired_precision="year", href=TEMPLATE)
    mc = check_metadata_completeness(meta_tile, external_date_table=True)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=((mc.detail + " ") if mc.detail else "") + VINTAGE_PINNING_NOTE,
        metrics={**mc.metrics, "layer": LAYER}))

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
