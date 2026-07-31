"""SI DOF native download route (`si_dof/dof050/jv_download_dof`) probe.

Each fetch on this route is a whole 2250 x 3000 m sheet - 113 MB and ~11 s,
measured. The harness therefore fetches ONE sheet per AOI and reuses that
single fetch for throughput and reproducibility via GeoTiffFileRaster's
`last_fetch`, rather than paying for the same bytes twice.

The reader is built through `data.aerial.drivers.registry.raster_for_route`,
the sanctioned factory, which threads the PRODUCT's declared bands into the
driver. That is load-bearing here rather than decorative: band 4 of these
sheets is a data-footprint mask, and `split_footprint` folds exactly one band
beyond the declared list into `valid`. A driver built with a default
("R","G","B","N") tuple would label the mask as near-infrared, in a project
that has a real NIR branch, and a crop over the mask's zero region would be
ingested as black ground instead of rejected. The POST addressing is passed
to the factory as explicit kwargs, because `schema.Raster` is `extra="forbid"`
and driver constructor kwargs deliberately live in the harness, not in the
registry.

    python -m data.aerial.probe.measure_si_dof_native
"""
from __future__ import annotations

import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers import http_session
from data.aerial.drivers.discovery.wfs_feature import WfsFeatureDiscovery
from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster
from data.aerial.drivers.registry import raster_for_route
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.types import NativeRequest

SOURCE_ID = "si_dof"
PRODUCT_ID = "dof050"
ROUTE_ID = "jv_download_dof"
LICENCE_REF = "si_gurs_ccby40@2026-07-29"

# registry.yaml si_dof.dof050.access_routes.jv_download_dof
WFS_ENDPOINT = "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"
WFS_TYPE_NAMES = "SI.GURS.DTS:PS_LIST5"
WFS_EXTRA_PARAMS = {"REFERER_APP_CODE": "JV"}
DOWNLOAD_HREF = "https://ipi.eprostor.gov.si/jv-api/v1/download-dof"
SHEET_CRS = "EPSG:3794"
TILE_ID_PROPERTY = "NOMENKLA"
YEAR_PROPERTY = "LETO_SNEMANJA"
NATIVE_GSD_M = 0.5
DELIVERED_GSD_M = 0.5
HOST_PIN = "ipi.eprostor.gov.si"
RASTER_DRIVER = "geotiff"       # registry: ...jv_download_dof.raster.driver
BANDS = ("R", "G", "B")         # registry: products.dof050.bands
POST_BODY_KEYS = {"bbox": "bbox", "nomenkla": "tile_id"}

# Two WGS84 AOIs, each inside the sheet index's own extent. Two, not three,
# because each costs a 113 MB whole-sheet download.
#   urban_ljubljana: Ljubljana city centre - the corpus's primary urban anchor.
#   karst_postojna:  the Karst plateau near Postojna - doline, dry valleys and
#                    scrub, structurally unlike the Ljubljana basin.
AOIS = {
    "urban_ljubljana": (46.0569, 14.5058),
    "karst_postojna": (45.7768, 14.2065),
}

# 256 m x 256 m window read out of each downloaded sheet (512x512 px at 0.5 m).
WINDOW_HALF_M = 128.0

FOOTPRINT_BAND_NOTE = (
    "Band 4 of this GeoTIFF is a DATA-FOOTPRINT MASK, not NIR and not a "
    "constant opaque alpha. Measured on sheet D0642 (2026-07-30): "
    "colorinterp is (red, green, blue, alpha), numpy.unique(band 4) is "
    "exactly [0, 255], and 7.703703703703704e-06 of the sheet's pixels are "
    "zero - a real hole outside the flown area, in this very sheet. "
    "GeoTiffFileRaster reads it as the trailing footprint channel: it drives "
    "NativeRead.valid and is dropped from `pixels`, so the read is 3-band "
    "R,G,B exactly as the registry declares. The mask then travels through "
    "grid/resample.py with the pixels, and a crop below MIN_VALID_FRACTION "
    "is REJECTED rather than padded with black. Treating band 4 as a colour "
    "band, or ignoring it, would silently ship black ground as imagery.")

NO_OVERVIEWS_NOTE = (
    "overview_fidelity is not measured on this route because there is "
    "nothing to measure: the delivered file declares no overviews at all "
    "(measured, src.overviews(1) == []). The registry records "
    "overview_fidelity: unknown, and every read on this route is "
    "full-resolution. This is a statement that the bandwidth optimisation of "
    "design §8.2 does not exist here, not a claim about its quality.")

SOURCE_CODEC_NOTE = (
    "The delivered sheet is UNCOMPRESSED: rasterio reports compress=None, "
    "tiled with 512 px blocks, 4500 x 6000 at 0.5 m, nodata 0.0, 113,247,476 "
    "bytes. The registry's product-level compression is therefore "
    "{codec: none, lossy: false}. The previous value, {codec: jpeg, quality: "
    "90, lossy: true}, described what the WMS route re-encodes in transit; "
    "design §5.1 defines this field as the codec AT SOURCE.")

WHOLE_FILE_NOTE = (
    "This route cannot do windowed reads. A Range: bytes=0-2047 request "
    "header was sent on 2026-07-30 and IGNORED - the server returned the "
    "full 113,247,476-byte body with Transfer-Encoding: chunked and no "
    "Content-Length. Cost is therefore ~16.8 MB per km^2 of sheet regardless "
    "of how small the wanted crop is, which the corpus fetch stage must plan "
    "around by cutting every crop it wants out of a sheet it has already "
    "downloaded.")

SHEET_ADDRESSING_NOTE = (
    "The sheet name in the POST body is FORMAT-checked, not matched against "
    "the bbox. Measured 2026-07-30: a malformed value is refused with HTTP "
    "400 {\"message\":\"nepravilen parameter: nomenkla\"} - as are an empty "
    "value and an absent key - but {\"bbox\": <D0642's extent>, \"nomenkla\": "
    "\"ZZZZZ\"} returned HTTP 200 and the byte-identical 113,247,476-byte "
    "D0642 response (same sha256). The pixels are therefore addressed by "
    "BBOX; nomenkla is a required parameter, not the address. This route is "
    "safe against that only because build_post_body takes BOTH values off "
    "the same SourceTile the discovery driver produced, so the sheet name "
    "and the extent cannot drift apart (ev_si_jv_native_01).")


def raster_driver(registry_path: Path = DEFAULT_REGISTRY_PATH) -> GeoTiffFileRaster:
    """Build this route's raster driver through the sanctioned factory.

    See the module docstring for why constructing `GeoTiffFileRaster()`
    directly is not safe on a product whose fourth band is a footprint mask.
    The loaded declaration is cross-checked against this module's constants so
    a registry edit that diverges from what this harness measured fails loudly
    instead of being reflected into a probe record. `verification` is
    deliberately NOT read here - it stays hardcoded in `run`.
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
    raster = raster_for_route(product, route, http_method="POST",
                              post_body_keys=POST_BODY_KEYS)
    if not isinstance(raster, GeoTiffFileRaster):
        raise TypeError(
            f"expected a GeoTiffFileRaster for {ROUTE_ID}, got {type(raster).__name__}")
    return raster


def _sheet_ground_km2() -> float:
    """One DOF050 sheet is 2250 m x 3000 m. EPSG:3794 (D96/TM) is a
    Transverse Mercator projection whose scale distortion across Slovenia is
    far below probe tolerance, so CRS-unit metres are ground metres."""
    return (2250.0 / 1000.0) * (3000.0 / 1000.0)


def _driver() -> WfsFeatureDiscovery:
    return WfsFeatureDiscovery(endpoint=WFS_ENDPOINT, type_names=WFS_TYPE_NAMES,
                               source_id=SOURCE_ID, product_id=PRODUCT_ID,
                               tile_id_property=TILE_ID_PROPERTY,
                               year_property=YEAR_PROPERTY, native_gsd_m=NATIVE_GSD_M,
                               href=DOWNLOAD_HREF, srs_name=SHEET_CRS,
                               extra_params=WFS_EXTRA_PARAMS)


def _aoi_bbox_wgs84(aoi: str, half_deg: float = 0.002):
    lat, lon = AOIS[aoi]
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _centre_window(bbox, half_m: float = WINDOW_HALF_M):
    """A `half_m`-radius square at the centre of the sheet.

    Sheet corners are whole metres on a 2250 x 3000 m grid and `half_m` is a
    whole multiple of the 0.5 m pixel, so the window lands exactly on the
    file's own pixel grid and `check_georeferencing` measures the response,
    not rounding.
    """
    xmin, ymin, xmax, ymax = bbox
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _reachability_check() -> CheckResult:
    """The real WFS GetFeature request, parsed. A GeoServer can answer HTTP
    200 with an exception report, so the payload is inspected rather than
    the status alone."""
    import certifi
    import requests
    from data.aerial.drivers.discovery.wfs_feature import build_getfeature_url
    url = build_getfeature_url(WFS_ENDPOINT, WFS_TYPE_NAMES,
                               (434750.0, 100000.0, 437000.0, 103000.0), SHEET_CRS, 1,
                               WFS_EXTRA_PARAMS)
    try:
        resp = http_session.session().get(url, timeout=60, verify=certifi.where())
        resp.raise_for_status()
        payload = resp.json()
    except (RequestException, ValueError) as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"WFS GetFeature to {url} failed: "
                                  f"{type(exc).__name__}: {exc}")
    if payload.get("type") != "FeatureCollection":
        return CheckResult(name="reachability", status="fail",
                           detail=(f"HTTP succeeded but the payload is not a GeoJSON "
                                   f"FeatureCollection (got type "
                                   f"{payload.get('type')!r}); likely an OWS exception "
                                   f"report delivered with HTTP 200"))
    return CheckResult(name="reachability", status="pass",
                       detail=(f"WFS GetFeature to {WFS_ENDPOINT} returned a "
                               f"FeatureCollection, numberMatched "
                               f"{payload.get('numberMatched')}, crs {payload.get('crs')}"),
                       metrics={"endpoint": WFS_ENDPOINT,
                                "number_matched": payload.get("numberMatched"),
                                "crs": payload.get("crs")})


def _discovery_check() -> tuple[CheckResult, dict]:
    disc = _driver()
    found = {aoi: disc.search(_aoi_bbox_wgs84(aoi), limit=3) for aoi in AOIS}
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"{WFS_TYPE_NAMES} returned no sheet for AOI(s) {empty}",
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()}}),
                found)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"{WFS_TYPE_NAMES} on {WFS_ENDPOINT} returned a sheet for every AOI; "
                f"sample {sample.tile_id} bbox {sample.bbox} in {sample.tile_crs}, survey "
                f"year {sample.acquired_start} ({sample.acquired_precision}) from "
                f"{YEAR_PROPERTY}"),
        metrics={"endpoint": WFS_ENDPOINT, "type_names": WFS_TYPE_NAMES,
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "sheets": {a: [t.tile_id for t in ts] for a, ts in found.items()},
                 "years": {a: (ts[0].acquired_start.year if ts and ts[0].acquired_start
                               else None) for a, ts in found.items()}}), found)


def _native_checks_for_tile(aoi: str, tile, transport,
                            reader: GeoTiffFileRaster | None = None
                            ) -> tuple[list[CheckResult], dict, dict]:
    checks: list[CheckResult] = []
    bbox = _centre_window(tile.bbox)
    reader = reader if reader is not None else raster_driver()
    try:
        read = reader.read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
    except (RequestException, OSError, ValueError) as exc:
        detail = f"{aoi}: live sheet download/decode failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}, {}

    nr = check_native_read(read, expect_bands=len(BANDS), expect_dtype="uint8",
                           expect_nodata=0.0)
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
    crs_honoured = read.provenance.crs == SHEET_CRS
    checks.append(CheckResult(
        name=g.name, status="pass" if g.status == "pass" and crs_honoured else "fail",
        detail=(f"{aoi}: {g.detail or 'corners matched the requested window'}; response "
                f"CRS {read.provenance.crs} "
                f"({'matches' if crs_honoured else 'DOES NOT MATCH'} {SHEET_CRS})"),
        metrics={**g.metrics, "aoi": aoi, "response_crs": read.provenance.crs,
                 "crs_honoured": crs_honoured}))
    stats = {"aoi": aoi, "sheet": tile.tile_id, "shape": list(read.pixels.shape),
             "crs": read.provenance.crs, "codec": read.radiometry.codec,
             "nodata": read.radiometry.nodata,
             "band_order": list(read.radiometry.band_order),
             "measured_gsd_m": read.provenance.transform[0],
             "valid_fraction": float(read.valid.mean()),
             "source_file_sha256": read.provenance.source_file_sha256}
    return checks, stats, dict(reader.last_fetch)


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="footprint_band_note", status="skip",
                    detail=FOOTPRINT_BAND_NOTE,
                    metrics=dict(measurements.get("valid_fraction_by_aoi", {}))),
        CheckResult(name="no_overviews_note", status="skip", detail=NO_OVERVIEWS_NOTE,
                    metrics={}),
        CheckResult(name="source_codec_note", status="skip", detail=SOURCE_CODEC_NOTE,
                    metrics=dict(measurements.get("codec_by_aoi", {}))),
        CheckResult(name="whole_file_note", status="skip", detail=WHOLE_FILE_NOTE,
                    metrics=dict(measurements.get("fetch_by_aoi", {}))),
        CheckResult(name="sheet_addressing_note", status="skip",
                    detail=SHEET_ADDRESSING_NOTE,
                    metrics=dict(measurements.get("sheets_by_aoi", {}))),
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
    reader = raster_driver()
    measurements["declared_band_order"] = list(reader.band_order)

    checks.append(_reachability_check())

    try:
        disc, found = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live WFS query failed: {type(exc).__name__}: {exc}")
        found = {}
    checks.append(disc)

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    per_aoi: dict[str, dict] = {}
    fetches: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats, fetch = _native_checks_for_tile(aoi, tiles[aoi], transport,
                                                           reader)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
        if fetch:
            fetches[aoi] = fetch
    if not tiles:
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail",
                                      detail="discovery produced no sheet to download"))
    measurements["native_by_aoi"] = per_aoi
    measurements["fetch_by_aoi"] = fetches
    measurements["valid_fraction_by_aoi"] = {a: s["valid_fraction"]
                                             for a, s in per_aoi.items()}
    measurements["codec_by_aoi"] = {a: s["codec"] for a, s in per_aoi.items()}
    measurements["sheets_by_aoi"] = {a: s["sheet"] for a, s in per_aoi.items()}

    checks.append(CheckResult(name="overview_fidelity", status="skip",
                              detail=NO_OVERVIEWS_NOTE,
                              metrics={"declared_overview_fidelity": "unknown"}))

    # Throughput and reproducibility reuse the sheet already downloaded above
    # - a second 113 MB fetch would measure nothing new.
    if fetches:
        aoi = sorted(fetches)[0]
        f = fetches[aoi]
        tp = check_throughput(bytes_moved=f["bytes"], seconds=f["seconds"],
                              km2=_sheet_ground_km2())
        checks.append(CheckResult(
            name=tp.name, status=tp.status,
            detail=(f"one whole sheet ({per_aoi[aoi]['sheet']}) fetched by POST to "
                    f"{f['href']}: {f['bytes']} bytes in {f['seconds']:.3f} s. "
                    f"km2_per_hour uses the sheet's full ground area "
                    f"({_sheet_ground_km2():.4f} km^2), which for THIS route is a real "
                    f"ingest rate, because a crop cannot be fetched without its sheet. "
                    + WHOLE_FILE_NOTE),
            metrics={**tp.metrics, "sheet": per_aoi[aoi]["sheet"]}))
        current_hash = f["sha256"]
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no sheet was downloaded"))
        current_hash = None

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
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=True)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "")
                   + (f"This route's own discovery driver supplies a per-sheet survey year "
                      f"from the WFS property {YEAR_PROPERTY} (year precision). The exact "
                      f"per-sheet DAY still comes from the verified TTN5 sheet-name -> "
                      f"EPSG:3794 decode in data/slovenia/metadata_dof.py, which is the "
                      f"external table this check's external_date_table=True refers to; "
                      f"the two agree on sheet identity and the finer one wins."),
            metrics={**mc.metrics, "wfs_year_property": YEAR_PROPERTY}))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no sheet discovered to inspect"))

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
