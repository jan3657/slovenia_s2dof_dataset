"""Austria basemap.at z19 route measurement (design §5.7).

Licence and watermark status are already verified. What is NOT established is
fidelity: z19 is oversampled from 0.29 m native and carries an extra JPEG
generation, which cuts against the extra averaging. This harness measures what
can be measured here and records, verbatim, what it cannot conclude.

    python -m data.aerial.probe.measure_austria
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from rasterio.warp import transform_bounds

from data.aerial.drivers.raster.wmts_tile import (
    EARTH_CIRCUMFERENCE,
    ORIGIN,
    WmtsTileRaster,
    webmercator_ground_res,
    webmercator_tile_xy,
)
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.grid.resample import grid_for_bbox, to_target_grid
from data.aerial.probe.checks import (
    CheckResult,
    check_native_read,
    check_pixel_semantics,
    check_radiometry,
    check_reproducibility,
    check_throughput,
    psnr,
    ssim,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.probe.watermark import (
    WATERMARK_SCORE_THRESHOLD,
    check_watermark_by_level,
)
from data.aerial.types import NativeRead, NativeRequest, SourceTile

AOIS = {
    "urban_vienna": (48.2082, 16.3738),
    "rural_burgenland": (47.84, 16.53),
    "alpine_innsbruck": (47.26, 11.39),
}

# One accurate metric CRS per AOI, so the "1 m" target grid used for fidelity
# comparison is a real ground metre, not a Web Mercator-projected one (which
# overstates ground distance by ~1/cos(lat) at these latitudes). Vienna and
# Burgenland sit in UTM zone 33N (12-18 E); Innsbruck is in 32N (6-12 E).
# resample.py remains the only module that actually reprojects/resamples;
# this is just choosing the CRS handed to it (parent §7.2).
TARGET_CRS_BY_AOI = {
    "urban_vienna": "EPSG:32633",
    "rural_burgenland": "EPSG:32633",
    "alpine_innsbruck": "EPSG:32632",
}

SOURCE_ID = "at_basemap"
PRODUCT_ID = "bmaporthofoto30cm"
ROUTE_ID = "wmts_z19"
LICENCE_REF = "at_ogd_ccby40@2026-07-29"

TEMPLATE = ("https://maps.wien.gv.at/basemap/bmaporthofoto30cm/{Style}/"
            "{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpeg")
HOST_PIN = "maps.wien.gv.at"

FIDELITY_CAVEAT = (
    "z19 and z17 are both rendered JPEG pyramid levels derived from the same "
    "0.29 m source. Comparing them establishes their relationship to each other, "
    "not to the original imagery, which basemap.at does not publish. No claim "
    "that z19 downsampling improves fidelity is supported by this measurement."
)

# Task 14's shipped detector is under active repair in a sibling, unmerged
# worktree (branch sdd/t14fix). Independent review of this statistic family
# found it does not reliably separate a genuine flight-year watermark lattice
# from ordinary periodic aerial ground (roads, roof edges, field boundaries;
# and, on the revised statistic under repair, solar farms, suburban block
# grids and vineyard rows too) - see .superpowers/sdd/2026-07-29-aerial-
# source-registry/progress.md. That means a `fail` verdict on a rural or
# built-up AOI below may reflect terrain, not a watermark, and a `pass` is
# not on its own a certification of cleanliness. This note travels next to
# the watermark check in every record, and raw per-level, per-AOI scores are
# recorded alongside it, so the verdict can be re-evaluated once the detector
# lands without re-probing.
WATERMARK_PROVISIONAL_NOTE = (
    "PROVISIONAL: detect_watermark's lattice statistic is known, by independent "
    "review, not to reliably separate a genuine flight-year watermark from "
    "ordinary periodic aerial ground content. A corrected statistic and "
    "threshold are being developed in a concurrent, unmerged rework "
    "(branch sdd/t14fix) and were not available for this run. A 'fail' on a "
    "rural or built-up AOI here may reflect terrain rather than a watermark; "
    "a 'pass' alone does not certify z19 clean. Raw per-level, per-AOI scores "
    "(see the sibling watermark_by_level check's 'scores' metric) are recorded "
    "so this verdict can be re-evaluated against a corrected detector or "
    "threshold without re-running the probe."
)


def _tile_bbox_3857(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    """Native EPSG:3857 extent of a single WMTS tile (x, y, z)."""
    span = EARTH_CIRCUMFERENCE / 2 ** z
    xmin = x * span - ORIGIN
    ymax = ORIGIN - y * span
    return xmin, ymax - span, xmin + span, ymax


def _fetch_level_read(transport, aoi: str, z: int,
                      bbox_3857: tuple[float, float, float, float]) -> NativeRead:
    """Fetch exactly one native WMTS window: the single tile covering `bbox_3857`
    at level z (Phase 0: probes fetch single windows only, no crops)."""
    lat, _lon = AOIS[aoi]
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID, tile_id=f"{aoi}_z{z}",
                      bbox=bbox_3857, tile_crs="EPSG:3857", native_gsd_m=0.29,
                      acquired_start=None, acquired_end=None, acquired_precision="range",
                      href="")
    req = NativeRequest(tile=tile, bbox_native=bbox_3857,
                        delivered_gsd_m=webmercator_ground_res(lat, z), level=z)
    reader = WmtsTileRaster(template=TEMPLATE, level=z, licence_ref=LICENCE_REF)
    return reader.read_native(req, transport=transport)


def measure_cache_behaviour(transport, url: str, n: int = 3) -> dict:
    """Refetch the same tile n times; report byte stability and timings.

    `identical_bytes` is a genuine byte-for-byte comparison of the fetched
    payloads (not merely a hash-equality shortcut); `distinct_hashes` is the
    count of distinct sha256 digests over those same payloads, kept for a
    compact on-disk fingerprint.
    """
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


def compare_levels(z_fine: int, z_coarse: int, aoi: str, target_gsd_m: float = 1.0) -> dict:
    """PSNR/SSIM of z_fine->target_gsd_m against z_coarse->target_gsd_m, one AOI.

    Fetches exactly one native tile per level - the single z_fine tile
    covering the AOI, and whatever single z_coarse tile that same footprint
    falls inside (Phase 0: single windows only, no crops). Both are resampled
    onto the same real-metre UTM grid via `data.aerial.grid.resample` - the
    only module allowed to reproject or resample - so the comparison is
    pixel-for-pixel over identical ground. Any failure (network, decode,
    resample) is caught and reported in the returned dict rather than
    raised, so a live-network failure is a recorded outcome, not a crash.
    """
    lat, lon = AOIS[aoi]
    try:
        x, y = webmercator_tile_xy(lat, lon, z_fine)
        bbox_3857 = _tile_bbox_3857(x, y, z_fine)

        transport = HttpsTransport(host_pin=HOST_PIN)
        fine_read = _fetch_level_read(transport, aoi, z_fine, bbox_3857)
        coarse_read = _fetch_level_read(transport, aoi, z_coarse, bbox_3857)

        target_crs = TARGET_CRS_BY_AOI[aoi]
        target_bbox = transform_bounds("EPSG:3857", target_crs, *bbox_3857)
        target = grid_for_bbox(target_crs, target_bbox, target_gsd_m)

        fine_target = to_target_grid([fine_read], target)
        coarse_target = to_target_grid([coarse_read], target)

        max_value = 255.0
        p = psnr(fine_target.pixels, coarse_target.pixels, max_value)
        s = ssim(fine_target.pixels, coarse_target.pixels, max_value)
        return {"z_fine": z_fine, "z_coarse": z_coarse, "aoi": aoi,
                "target_gsd_m": target_gsd_m, "target_crs": target_crs, "ok": True,
                "psnr_db": p, "ssim": s, "shape": list(fine_target.pixels.shape)}
    except Exception as exc:  # live network / decode / resample: record, don't fabricate
        return {"z_fine": z_fine, "z_coarse": z_coarse, "aoi": aoi,
                "target_gsd_m": target_gsd_m, "ok": False,
                "error": f"{type(exc).__name__}: {exc}"}


def _fidelity_check(name: str, by_aoi: dict) -> CheckResult:
    ok = {aoi: r for aoi, r in by_aoi.items() if r.get("ok")}
    if not ok:
        errs = "; ".join(f"{aoi}: {r.get('error', 'unknown')}" for aoi, r in by_aoi.items())
        return CheckResult(name=name, status="fail",
                           detail=f"no successful comparison ({errs})",
                           metrics={"by_aoi": by_aoi})
    mean_psnr = sum(r["psnr_db"] for r in ok.values()) / len(ok)
    mean_ssim = sum(r["ssim"] for r in ok.values()) / len(ok)
    return CheckResult(
        name=name, status="pass",
        detail=(f"mean PSNR {mean_psnr:.2f} dB, mean SSIM {mean_ssim:.4f} over "
                f"{len(ok)}/{len(by_aoi)} AOI(s) - relationship between two rendered "
                "levels only, see fidelity_caveat"),
        metrics={"mean_psnr_db": mean_psnr, "mean_ssim": mean_ssim, "by_aoi": by_aoi})


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "pending") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="fidelity_caveat", status="skip", detail=FIDELITY_CAVEAT,
                    metrics=dict(measurements)),
    ]
    return ProbeRecord(
        run_id=run_id, source_id="at_basemap", product_id="bmaporthofoto30cm",
        route_id="wmts_z19", started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    """Measure the z19 candidate route against the live network and record
    the result via `store`. Registry `verification` for this route is
    `pending` (see registry.yaml); that is hardcoded here deliberately -
    this harness must never promote the route, so it does not even attempt
    to read a value that might one day differ.
    """
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}

    # 1. Ground resolution at z19, every AOI - pure geometry, no network.
    measurements["ground_res_z19_m"] = {
        label: webmercator_ground_res(lat, 19) for label, (lat, lon) in AOIS.items()}

    # 2. Cache behaviour + throughput, from n=3 repeated fetches of ONE z19
    #    tile over Vienna (a single WMTS window, refetched, not a crop).
    lat, lon = AOIS["urban_vienna"]
    x, y = webmercator_tile_xy(lat, lon, 19)
    ref_bbox = _tile_bbox_3857(x, y, 19)
    cache_url = WmtsTileRaster(template=TEMPLATE, level=19)._url(x, y)  # noqa: SLF001
    transport = HttpsTransport(host_pin=HOST_PIN)

    try:
        cache = measure_cache_behaviour(transport, cache_url, n=3)
        measurements["cache"] = cache
        checks.append(CheckResult(
            name="cache_behaviour",
            status="pass" if cache["identical_bytes"] else "fail",
            detail=(f"{cache['distinct_hashes']} distinct byte-payload(s) across "
                    f"{len(cache['elapsed_s'])} fetches of the same URL"),
            metrics=dict(cache)))

        span_m = EARTH_CIRCUMFERENCE / 2 ** 19
        tile_km2 = (span_m ** 2) / 1e6
        checks.append(check_throughput(
            bytes_moved=sum(cache["bytes_per_fetch"]),
            seconds=sum(cache["elapsed_s"]),
            km2=tile_km2 * len(cache["elapsed_s"])))
    except Exception as exc:
        measurements["cache_error"] = f"{type(exc).__name__}: {exc}"
        checks.append(CheckResult(name="cache_behaviour", status="fail",
                                  detail=f"live fetch failed: {exc}"))
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no successful fetch to time"))

    # 3. Native-read / pixel-semantics / radiometry sanity on one real read.
    try:
        ref_read = _fetch_level_read(transport, "urban_vienna", 19, ref_bbox)
        checks.append(check_native_read(ref_read, expect_bands=3, expect_dtype="uint8",
                                        expect_nodata=None))
        checks.append(check_pixel_semantics(ref_read, expect_band_order=("R", "G", "B")))
        checks.append(check_radiometry(ref_read))
    except Exception as exc:
        checks.append(CheckResult(name="native_read", status="fail",
                                  detail=f"live fetch failed: {exc}"))

    # 4. Fidelity: z19 vs z17 (the level a 1 m output would naturally want,
    #    but which is watermarked), and z19 vs z20 (the finest available
    #    level), over every AOI. FIDELITY_CAVEAT applies to both: two
    #    rendered levels compared to each other, not to unrendered imagery.
    level_compare = {label: {"z19_vs_z17": compare_levels(19, 17, label),
                             "z19_vs_z20": compare_levels(20, 19, label)}
                     for label in AOIS}
    measurements["level_compare"] = level_compare
    checks.append(_fidelity_check(
        "fidelity_z19_vs_z17", {a: v["z19_vs_z17"] for a, v in level_compare.items()}))
    checks.append(_fidelity_check(
        "fidelity_z19_vs_z20", {a: v["z19_vs_z20"] for a, v in level_compare.items()}))

    # 5. Watermark: z17 (urban+rural, the two AOIs check_watermark_by_level
    #    requires) and z19 (urban+rural+alpine, the candidate level).
    aoi_to_wm_label = {"urban_vienna": "urban", "rural_burgenland": "rural",
                       "alpine_innsbruck": "alpine"}
    watermark_samples: dict[int, dict[str, NativeRead]] = {}
    watermark_errors: list[str] = []
    for z in (17, 19):
        level_samples: dict[str, NativeRead] = {}
        for aoi, wlabel in aoi_to_wm_label.items():
            if z == 17 and wlabel == "alpine":
                continue  # only urban+rural are required; skip the extra fetch
            wlat, wlon = AOIS[aoi]
            wx, wy = webmercator_tile_xy(wlat, wlon, z)
            wbbox = _tile_bbox_3857(wx, wy, z)
            try:
                level_samples[wlabel] = _fetch_level_read(transport, aoi, z, wbbox)
            except Exception as exc:
                watermark_errors.append(f"z{z}/{wlabel}: {type(exc).__name__}: {exc}")
        if level_samples:
            watermark_samples[z] = level_samples

    if watermark_samples:
        wm_check = check_watermark_by_level(watermark_samples)
    else:
        wm_check = CheckResult(name="watermark_by_level", status="fail",
                               detail="no watermark sample could be fetched", metrics={})
    if watermark_errors:
        wm_check = CheckResult(
            name=wm_check.name, status=wm_check.status,
            detail=wm_check.detail + f" (fetch gaps: {'; '.join(watermark_errors)})",
            metrics=wm_check.metrics)
    checks.append(wm_check)
    checks.append(CheckResult(
        name="watermark_provisional_note", status="skip", detail=WATERMARK_PROVISIONAL_NOTE,
        metrics={"threshold": WATERMARK_SCORE_THRESHOLD,
                 "scores": wm_check.metrics.get("scores", {})}))

    # 6. Reproducibility: compare this run's cache hash against the previous
    #    stored run for this exact route, if one exists (no wall-clock wait).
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
    current_hash = measurements.get("cache", {}).get("hashes", [None])[0]
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    # 7. Promotion decision (brief Step 6) - informational only. This run
    #    NEVER edits registry.yaml or sets route_quality; it only records
    #    whether the stated promotion conditions were met.
    cache_stable = bool(measurements.get("cache", {}).get("identical_bytes"))
    wm_by_level = wm_check.metrics.get("by_level", {})
    wm_clean_z19 = wm_by_level.get(19) is False
    reasons = []
    if not cache_stable:
        reasons.append("cache behaviour was not demonstrably stable this run")
    if not wm_clean_z19:
        reasons.append("watermark_by_level does not report z19 clean")
    reasons.append(
        "the watermark verdict is provisional (see watermark_provisional_note) and "
        "must not, on its own, certify z19 clean - promotion is withheld regardless "
        "of the other conditions until the detector is corrected")
    checks.append(CheckResult(
        name="promotion_decision", status="skip",
        detail=("Route left at verification: pending in registry.yaml (unedited by this "
                "run); route_quality remains unset. Reasons: " + "; ".join(reasons)),
        metrics={"cache_stable": cache_stable, "watermark_clean_z19": wm_clean_z19}))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="pending")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed} (registry says verification: pending)")
    print(FIDELITY_CAVEAT)


if __name__ == "__main__":
    main()
