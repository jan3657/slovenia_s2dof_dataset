"""IDEuy Uruguay route (`uy_ideuy/ideuy_cn_032/ideuy_https_cog`) probe.

Same shape as measure_niedersachsen.py and measure_swisstopo.py. The route's
registry values are restated here as constants so this harness can never
promote a route by reflecting a value that might differ - `verification` above
all is hardcoded and never read from registry.yaml.

    python -m data.aerial.probe.measure_uy_ideuy

TWO CHECKS BEYOND THE USUAL, BOTH BECAUSE OF THINGS THAT HAVE BITTEN BEFORE
---------------------------------------------------------------------------
`band_identity` reads the file's `colorinterp` and asserts band 4 is NOT an
alpha/coverage channel. Slovenia's DOF has exactly that trap - a fourth band
taking only {0, 255} that a fixed ("R","G","B","N") tuple would have labelled
NIR - and it is the reason `split_footprint` exists. Uruguay's band 4 reports
`undefined` and carries continuous values, so it is NIR and `bands` declares
four names. Asserting it is cheap; assuming it is how the DOF bug happened.

`bit_depth_choice` records, and pins, why the route reads `RGBI_8bits` rather
than `RGBI_16bit`. Both files are the same raster twice apart from dtype, and
`corpus.fetch` refuses a read whose bit_depth is not 8 (`unsupported_bit_depth`,
because rescaling per crop inside a driver would be dataset-level radiometric
harmonisation, parent section 5). So the 16-bit variant is rejected LOUDLY,
which is correct - and which is exactly what would make registering it
dishonest, since every crop would then be dropped. The check measures both
files rather than asserting the claim from memory.
"""
from __future__ import annotations

import hashlib
import math
import time
from pathlib import Path

import numpy as np
import rasterio
from requests.exceptions import RequestException

from data.aerial.drivers.discovery.static_manifest import (
    StaticManifestDiscovery, StaticManifestError,
)
from data.aerial.drivers.raster.cog import CogRaster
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

SOURCE_ID = "uy_ideuy"
PRODUCT_ID = "ideuy_cn_032"
ROUTE_ID = "ideuy_https_cog"
LICENCE_REF = "uy_ideuy_lda@2026-08-03"

ENDPOINT = ("https://catalogodatos.gub.uy/dataset/"
            "cd4b81ab-3943-4bc5-8075-bb1fab4bef9c/resource/"
            "5b497981-9166-42b1-9947-58e51220f62a/download/"
            "grilla_ortoimagen_nacional.geojson")
HOST_PIN = "visualizador.ide.uy"
RASTER_DRIVER = "cog"                       # registry: ...ideuy_https_cog.raster.driver
BANDS = ("R", "G", "B", "N")                # registry: products.ideuy_cn_032.bands

#: The manifest property naming the asset this route reads, and the one it
#: deliberately does not. See the module docstring and `bit_depth_choice`.
ASSET_PROPERTY = "RGBI_8bits"
REJECTED_ASSET_PROPERTY = "RGBI_16bit"
NAME_PROPERTY = "Nombre"

TILE_EPSG = 5383                            # SIRGAS-ROU98 / UTM zone 22S
NATIVE_GSD_M = 0.32
DELIVERED_GSD_M = 0.32

#: The manifest carries no dates. The campaign range comes from the catalogue
#: record and is declared, not fabricated per sheet.
CAMPAIGN_YEARS = (2017, 2018)

#: Three Uruguayan sites, spread across the country and across morphologies
#: neither New Zealand nor Queensland has: the Montevideo littoral on the Rio
#: de la Plata, the Pampa interior, and the Atlantic coast.
AOIS = {
    "montevideo": (-34.9011, -56.1645),
    "tacuarembo": (-31.7333, -55.9833),
    "punta_del_este": (-34.9600, -54.9500),
}

WINDOW_HALF_M = 256.0

BAND_IDENTITY_NOTE = (
    "Band 4 is NIR, not an alpha/coverage channel - measured, because "
    "Slovenia's DOF has exactly that trap and it is why split_footprint "
    "exists. rasterio reports colorinterp red/green/blue/UNDEFINED (not "
    "alpha), no nodata, and the band carries continuous values rather than "
    "{0, 255}. So `bands` declares four names and split_footprint folds "
    "nothing away. NIR is out of V1 scope per parent section 13; read bands "
    "1-3.")

BIT_DEPTH_NOTE = (
    "The manifest offers RGBI_16bit, RGBI_8bits, RGB_JPG and RGB_JGW. The two "
    "RGBI files are the same raster twice - same CRS, size, GSD, band count, "
    "colorinterp, blocking and compression - differing only in dtype. This "
    "route reads the 8-bit one because corpus.fetch refuses any read whose "
    "bit_depth is not 8 and drops the crop under `unsupported_bit_depth`: "
    "rescaling 16-bit to 8-bit per crop inside a driver would be dataset-level "
    "radiometric harmonisation (parent section 5) done silently. The 16-bit "
    "variant is therefore rejected LOUDLY today, which is correct behaviour "
    "and is exactly what would make registering it dishonest - every crop "
    "would be dropped. Recorded so the choice is a decision, not an oversight.")

NO_OVERVIEW_NOTE = (
    "These files declare NO overviews at all (measured: src.overviews(1) == "
    "[]), so there is nothing to measure and nothing to optimise; "
    "overview_fidelity stays `unknown` and every read is at full resolution, "
    "exactly as it is for si_dof's native sheets.")

AGE_NOTE = (
    "The flight is 2017-2018 - nine years old at ingest and the oldest thing "
    "admitted to this corpus. It is not a historical archive, but it is "
    "recorded rather than glossed: the manifest carries no per-sheet dates at "
    "all, so acquisition is `range` from the catalogue record and this product "
    "cannot fill parent section 8 season quota cells.")


# --- helpers -----------------------------------------------------------------
def discovery_driver() -> StaticManifestDiscovery:
    from datetime import date

    return StaticManifestDiscovery(
        endpoint=ENDPOINT, source_id=SOURCE_ID, product_id=PRODUCT_ID,
        asset_property=ASSET_PROPERTY, name_property=NAME_PROPERTY,
        tile_epsg=TILE_EPSG, native_gsd_m=NATIVE_GSD_M,
        acquired_precision="range",
        acquired_start=date(CAMPAIGN_YEARS[0], 1, 1),
        acquired_end=date(CAMPAIGN_YEARS[1], 12, 31))


def raster_driver() -> CogRaster:
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    source = next(s for s in registry.sources if s.id == SOURCE_ID)
    product = next(p for p in source.products if p.id == PRODUCT_ID)
    route = next(r for r in product.access_routes if r.id == ROUTE_ID)
    if tuple(product.bands) != BANDS:
        raise ValueError(f"registry bands {product.bands} != probe {BANDS}")
    if route.raster.driver != RASTER_DRIVER:
        raise ValueError(f"registry raster {route.raster.driver} != {RASTER_DRIVER}")
    return raster_for_route(product, route)


def _box(lat: float, lon: float, half_deg: float = 0.004):
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _open(transport, href: str):
    env_kw = transport.gdal_env() if hasattr(transport, "gdal_env") else {}
    return rasterio.Env(**env_kw), transport.open_path(href)


def _source_grid(transport, href: str):
    env, path = _open(transport, href)
    with env, rasterio.open(path) as src:
        b = src.bounds
        return ((b.left, b.bottom, b.right, b.top), src.transform.c,
                src.transform.f, abs(src.transform.a), src.overviews(1))


def _snap(bbox, origin_x: float, origin_y: float, step: float):
    xmin = origin_x + math.floor((bbox[0] - origin_x) / step) * step
    ymax = origin_y - math.floor((origin_y - bbox[3]) / step) * step
    side = max(1, round(min(bbox[2] - bbox[0], bbox[3] - bbox[1]) / step)) * step
    return (xmin, ymax - side, xmin + side, ymax)


def _centre_window(bounds, half_m: float = WINDOW_HALF_M):
    xmin, ymin, xmax, ymax = bounds
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


# --- the checks --------------------------------------------------------------
def _reachability_check(transport, href: str) -> CheckResult:
    try:
        blob = transport.get(href, byte_range=(0, 4095), timeout=180)
    except RequestException as exc:
        return CheckResult("reachability", "fail",
                           f"anonymous ranged GET of {href} failed: "
                           f"{type(exc).__name__}: {exc}")
    if len(blob) != 4096:
        return CheckResult(
            "reachability", "fail",
            f"ranged GET of {href} returned {len(blob)} bytes, not 4096 - the "
            f"host ignored the Range header, so a windowed read would download "
            f"the whole 2.5 GB sheet per crop")
    return CheckResult(
        "reachability", "pass",
        f"anonymous, no credential; a 4 KiB ranged GET of {href} returned "
        f"exactly 4096 bytes, so byte-range windowing works and a crop does "
        f"not cost the whole sheet.",
        {"href": href, "bytes": len(blob)})


def _band_identity_check(transport, href: str) -> CheckResult:
    """Assert band 4 is NIR, not a coverage mask. See BAND_IDENTITY_NOTE."""
    try:
        env, path = _open(transport, href)
        with env, rasterio.open(path) as src:
            interps = [c.name for c in src.colorinterp]
            count, dtypes, nodata = src.count, list(src.dtypes), src.nodata
            profile = {k: v for k, v in src.profile.items()
                       if k in ("compress", "tiled", "blockxsize", "blockysize",
                                "interleave", "dtype", "count")}
            # A coverage mask is two-valued; NIR is not.
            band4 = src.read(4, window=rasterio.windows.Window(
                src.width // 2, src.height // 2, 256, 256))
            distinct = int(len(set(band4.ravel().tolist())))
    except (RequestException, OSError, ValueError) as exc:
        return CheckResult("band_identity", "fail",
                           f"could not open {href}: {type(exc).__name__}: {exc}")

    metrics = {"colorinterp": interps, "count": count, "dtypes": dtypes,
               "nodata": nodata, "profile": profile,
               "band4_distinct_values_in_256x256": distinct,
               "band4_min": int(band4.min()), "band4_max": int(band4.max())}
    if count != len(BANDS):
        return CheckResult("band_identity", "fail",
                           f"declared {len(BANDS)} bands, file has {count}",
                           metrics)
    if "alpha" in interps:
        return CheckResult(
            "band_identity", "fail",
            f"colorinterp is {interps}: one band is an ALPHA channel, so the "
            f"registry's 4-name band list would label a coverage mask as NIR - "
            f"the Slovenian DOF trap exactly", metrics)
    if distinct <= 2:
        return CheckResult(
            "band_identity", "fail",
            f"band 4 takes only {distinct} distinct value(s) over a 256x256 "
            f"window, which is a coverage mask, not NIR", metrics)
    return CheckResult("band_identity", "pass",
                       f"colorinterp {interps}, band 4 takes {distinct} "
                       f"distinct values over 256x256. " + BAND_IDENTITY_NOTE,
                       metrics)


def _bit_depth_choice_check(transport, feature_props: dict) -> CheckResult:
    """Measure BOTH RGBI variants and pin why the 8-bit one is registered."""
    from data.aerial.corpus.fetch import SUPPORTED_BIT_DEPTH

    out: dict = {"supported_bit_depth": SUPPORTED_BIT_DEPTH}
    for prop in (ASSET_PROPERTY, REJECTED_ASSET_PROPERTY):
        href = feature_props.get(prop)
        if not href:
            return CheckResult("bit_depth_choice", "fail",
                               f"the manifest feature has no {prop!r} URL",
                               out)
        try:
            env, path = _open(transport, href)
            with env, rasterio.open(path) as src:
                out[prop] = {
                    "dtype": str(src.dtypes[0]),
                    # The same arithmetic CogRaster uses to fill
                    # Radiometry.bit_depth, so this check measures what the
                    # fetch gate will actually see rather than a parallel idea
                    # of it.
                    "bit_depth": 8 * np.dtype(src.dtypes[0]).itemsize,
                    "count": src.count, "width": src.width, "height": src.height,
                    "res": list(src.res), "crs": str(src.crs),
                    "compress": src.profile.get("compress"),
                    "overviews": src.overviews(1)}
        except (RequestException, OSError, ValueError) as exc:
            return CheckResult("bit_depth_choice", "fail",
                               f"could not open {prop} at {href}: "
                               f"{type(exc).__name__}: {exc}", out)

    eight, sixteen = out[ASSET_PROPERTY], out[REJECTED_ASSET_PROPERTY]
    same = all(eight[k] == sixteen[k] for k in
               ("count", "width", "height", "res", "crs", "compress", "overviews"))
    if not same:
        return CheckResult(
            "bit_depth_choice", "fail",
            f"the two RGBI variants are NOT the same raster twice: {eight} vs "
            f"{sixteen}. The registered 8-bit route can only be justified as "
            f"'the same photography at a depth this pipeline ingests' if that "
            f"is actually true.", out)
    if eight["bit_depth"] != SUPPORTED_BIT_DEPTH:
        return CheckResult(
            "bit_depth_choice", "fail",
            f"the registered asset is {eight['bit_depth']}-bit, which "
            f"corpus.fetch drops under unsupported_bit_depth", out)
    if sixteen["bit_depth"] == SUPPORTED_BIT_DEPTH:
        return CheckResult(
            "bit_depth_choice", "fail",
            f"{REJECTED_ASSET_PROPERTY} is also {SUPPORTED_BIT_DEPTH}-bit, so "
            f"this check is not testing what it claims to", out)
    return CheckResult(
        "bit_depth_choice", "pass",
        f"{ASSET_PROPERTY} is {eight['bit_depth']}-bit and "
        f"{REJECTED_ASSET_PROPERTY} is {sixteen['bit_depth']}-bit; every other "
        f"property is identical. corpus.fetch supports "
        f"{SUPPORTED_BIT_DEPTH}-bit only and rejects the rest LOUDLY under "
        f"`unsupported_bit_depth`, never by truncating. " + BIT_DEPTH_NOTE, out)


def _discovery_check(driver) -> tuple[CheckResult, dict]:
    found: dict = {}
    try:
        for aoi, (lat, lon) in sorted(AOIS.items()):
            found[aoi] = driver.search(_box(lat, lon), limit=10)
    except (RequestException, ValueError, StaticManifestError) as exc:
        return CheckResult("discovery", "fail",
                           f"manifest read failed: {type(exc).__name__}: "
                           f"{exc}"), {}
    empty = sorted(a for a, t in found.items() if not t)
    counts = {a: len(t) for a, t in found.items()}
    if empty:
        return CheckResult("discovery", "fail",
                           f"no sheet returned for AOI(s) {empty}",
                           {"per_aoi_counts": counts}), found
    sample = found[sorted(found)[0]][0]
    return CheckResult(
        "discovery", "pass",
        f"one GET of the national grid answered every AOI: "
        f"{len(driver.features())} features, {driver.http_requests} HTTP "
        f"request(s) for the whole probe. Sample sheet {sample.tile_id} in "
        f"{sample.tile_crs} at {sample.native_gsd_m} m -> {sample.href}. "
        + AGE_NOTE,
        {"per_aoi_counts": counts, "features": len(driver.features()),
         "http_requests": driver.http_requests,
         "sample_tile_id": sample.tile_id, "sample_href": sample.href,
         "asset_property": ASSET_PROPERTY}), found


def _native_checks_for_tile(transport, aoi, tile, raster):
    checks: list[CheckResult] = []
    try:
        bounds, ox, oy, res, overviews = _source_grid(transport, tile.href)
    except (RequestException, OSError, ValueError) as exc:
        detail = f"{aoi}: could not open {tile.href}: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry",
                     "georeferencing"):
            checks.append(CheckResult(name, "fail", detail, {"aoi": aoi}))
        return checks, {}

    bbox = _snap(_centre_window(bounds), ox, oy, res)
    req = NativeRequest(tile=tile, bbox_native=bbox,
                        delivered_gsd_m=DELIVERED_GSD_M, level=None)
    try:
        read = raster.read_native(req, transport=transport)
    except (RequestException, OSError, ValueError) as exc:
        detail = f"{aoi}: windowed read failed: {type(exc).__name__}: {exc}"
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
             "codec": read.radiometry.codec, "overviews": list(overviews),
             "native_bounds": list(bounds), "window": list(bbox),
             "bit_depth": read.radiometry.bit_depth,
             "valid_fraction": float(read.valid.mean()),
             "measured_gsd_m": read.provenance.transform[0],
             "href": tile.href}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-08-03") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult("band_identity_note", "skip", BAND_IDENTITY_NOTE, {}),
        CheckResult("bit_depth_note", "skip", BIT_DEPTH_NOTE,
                    {"asset_property": ASSET_PROPERTY,
                     "rejected_asset_property": REJECTED_ASSET_PROPERTY}),
        CheckResult("no_overview_note", "skip", NO_OVERVIEW_NOTE,
                    {"overviews_by_aoi": {
                        a: s.get("overviews")
                        for a, s in measurements.get("native_by_aoi", {}).items()}}),
        CheckResult("age_note", "skip", AGE_NOTE,
                    {"campaign_years": list(CAMPAIGN_YEARS)}),
        CheckResult("overview_fidelity", "skip",
                    "no overviews exist on this route, so there is nothing to "
                    "compare and nothing to optimise. " + NO_OVERVIEW_NOTE, {}),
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

    disc, found = _discovery_check(driver)
    checks.append(disc)
    tiles = {aoi: ts[0] for aoi, ts in (found or {}).items() if ts}

    if not tiles:
        checks.append(CheckResult("reachability", "fail",
                                  "discovery produced no sheet to fetch"))
        for name in ("native_read", "pixel_semantics", "radiometry",
                     "georeferencing", "band_identity", "bit_depth_choice",
                     "throughput", "reproducibility", "metadata_completeness"):
            checks.append(CheckResult(name, "fail", "no sheet discovered"))
        record = build_record(run_id, checks, measurements)
        store.write(record)
        return record

    first = tiles[sorted(tiles)[0]]
    checks.append(_reachability_check(transport, first.href))
    checks.append(_band_identity_check(transport, first.href))

    props = next((dict(f.get("properties") or {}) for f in driver.features()
                  if (f.get("properties") or {}).get(NAME_PROPERTY)
                  == first.tile_id), {})
    checks.append(_bit_depth_choice_check(transport, props))

    per_aoi: dict = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi],
                                                    raster)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    current_hash = None
    try:
        t0 = time.monotonic()
        blob = transport.get(first.href, byte_range=(0, 1024 * 1024 - 1),
                             timeout=300)
        elapsed = time.monotonic() - t0
        current_hash = hashlib.sha256(blob).hexdigest()
        km2 = ((2 * WINDOW_HALF_M) / 1000.0) ** 2
        tp = check_throughput(bytes_moved=len(blob), seconds=elapsed, km2=km2)
        checks.append(CheckResult(
            tp.name, tp.status,
            f"single 1 MiB ranged GET of {first.href}: {len(blob)} bytes in "
            f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
            f"area ({km2:.6f} km^2), not a bulk ingest rate.",
            {**tp.metrics, "href": first.href}))
    except RequestException as exc:
        checks.append(CheckResult("throughput", "fail",
                                  f"live fetch failed: {exc}"))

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
                                  "no successful fetch produced a hash"))

    # external_date_table=False, deliberately, and it FAILS - the same honest
    # answer nz_linz records for the same reason. There is no per-sheet date
    # table anywhere: the manifest carries no dates and the catalogue record
    # gives one campaign range for all 6,597 sheets. Claiming an external table
    # would turn a known gap into a pass. `metadata_completeness` is not a
    # gating check, so this is recorded rather than hidden.
    mc = check_metadata_completeness(first, external_date_table=False)
    checks.append(CheckResult(
        mc.name, mc.status,
        ((mc.detail + " ") if mc.detail else "") + AGE_NOTE, mc.metrics))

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
