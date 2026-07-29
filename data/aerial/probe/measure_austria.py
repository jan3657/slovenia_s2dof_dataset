"""Austria basemap.at z19 route measurement (design §5.7).

Licence and watermark status are already verified. What is NOT established is
fidelity: z19 is oversampled from 0.29 m native and carries an extra JPEG
generation, which cuts against the extra averaging. This harness measures what
can be measured here and records, verbatim, what it cannot conclude.

    python -m data.aerial.probe.measure_austria

Fix round 1 (Task 16 review): corrected a projected-vs-ground-area throughput
bug and a fidelity check that never compared against Task 13's PSNR
thresholds (both Critical); reframed the watermark verdict as VOID rather
than a qualified "may reflect terrain" (the shipped detector, commit
ef363ca, is independently known to fail open on legible watermarks and fail
closed on ordinary texture, so this run's scores carry no information in
either direction); added the previously-missing GATING_CHECKS members
(reachability, discovery, georeferencing) so a record from this harness can
in principle satisfy `compute_route_probed` once verified; and added offline
tests for everything added beyond the brief's skeleton.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from rasterio.warp import transform_bounds
from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
from data.aerial.drivers.raster.wmts_tile import (
    EARTH_CIRCUMFERENCE,
    ORIGIN,
    WmtsTileRaster,
    tile_range_for_bbox,
    webmercator_ground_res,
    webmercator_tile_xy,
)
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.grid.resample import grid_for_bbox, to_target_grid
from data.aerial.probe.checks import (
    FIDELITY_LOSSY_PSNR_DB,
    FIDELITY_SAFE_PSNR_DB,
    CheckResult,
    check_georeferencing,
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

# Registry-declared discovery endpoint (registry.yaml at_basemap.access_routes
# discovery.endpoint). Deliberately NOT built from HOST_PIN: the capabilities
# document lives on a different host (mapsneu.wien.gv.at) than the pinned
# tile-serving host, and host pinning is a tile-transport concern, not a
# discovery one.
DISCOVERY_ENDPOINT = "https://mapsneu.wien.gv.at/basemap/1.0.0/WMTSCapabilities.xml"

FIDELITY_CAVEAT = (
    "z19 and z17 are both rendered JPEG pyramid levels derived from the same "
    "0.29 m source. Comparing them establishes their relationship to each other, "
    "not to the original imagery, which basemap.at does not publish. No claim "
    "that z19 downsampling improves fidelity is supported by this measurement."
)

# --- Watermark verdict: VOID, not "provisional" ----------------------------
#
# Task 14's shipped detector (branch HEAD at the time of this run, commit
# ef363ca) is the ORIGINAL implementation that independent review demolished
# with reproducible counter-examples: it scores 0.000000 on a legible 24 px
# flight-year watermark (FAILS OPEN - would admit watermarked imagery, the
# exact parent §9 violation this detector exists to prevent) and 0.19-0.50 on
# an ordinary clean scene at realistic detail (FAILS CLOSED - would reject a
# legitimate source). See .superpowers/sdd/2026-07-29-aerial-source-registry/
# task-14-report.md and progress.md for the reviewer's experiments. The
# rebuilt detector (commit 78f6896, lattice-recurrence statistic, threshold
# 0.35) lives unmerged on branch sdd/t14fix and is ITSELF still under repair
# (independent review found no threshold on that statistic separates
# watermark scores 0.38-0.77 from clean periodic-ground scores 0.55-0.86
# either).
#
# Given that, a verdict from THIS run's detector is not "provisional
# evidence leaning one way" - it is VOID. A `fail` does not mean "probably
# watermarked" and a `pass` does not mean "probably clean"; the statistic
# demonstrably cannot tell the difference. Wording below says VOID
# explicitly and states the verdict must not be cited as registry evidence
# in either direction, rather than the earlier, too-soft "may reflect
# terrain, not a watermark" phrasing (which still let a reader conclude "z19
# probably is watermarked, pending confirmation").
WATERMARK_PROVISIONAL_NOTE = (
    "VOID: raw watermark scores recorded below establish nothing about "
    "watermarks on this route, in either direction. The shipped detector "
    "(commit ef363ca) is known, by independent review, to fail open on a "
    "legible watermark (0.000000 on a 24 px flight-year label) and fail "
    "closed on ordinary texture (0.19-0.50 on a clean scene at realistic "
    "detail) - see task-14-report.md. A corrected statistic and threshold "
    "are being developed in a concurrent, unmerged rework (branch "
    "sdd/t14fix), which is itself still under repair, and were not "
    "available for this run. This verdict MUST NOT be cited as registry "
    "evidence that z19 is - or is not - watermark-clean, in either "
    "direction, until a corrected detector lands and this probe is rerun. "
    "Raw per-level, per-AOI scores (see the sibling watermark_by_level "
    "check's 'scores' metric) are recorded so the verdict can be "
    "re-evaluated then, without re-probing."
)

# registry.yaml's at_basemap notes (and design doc §5.7) assert a watermark
# claim sourced to the design document itself (evidence ev_basemap_wm_01,
# already flagged self-referential/provisional). This task's measurement was
# meant to replace that circular citation with an independent probe result.
# It did not, because the watermark verdict here is void (see
# WATERMARK_PROVISIONAL_NOTE) - recorded durably here, in the probe record
# itself, not only in a task report, so a future reader of the record alone
# knows the design-doc claim is still uncorroborated.
DESIGN_DOC_CLAIM_STATUS = (
    "registry.yaml's at_basemap notes (and design doc Sec 5.7) assert "
    "'Watermark verified present at z17-z18 and absent at z19-z20', sourced "
    "to the design document itself (evidence ev_basemap_wm_01, already "
    "flagged self-referential/provisional pending this task). This "
    "measurement was intended to replace that claim with an independent "
    "probe result. It did NOT: the watermark verdict recorded in this run "
    "is VOID (see watermark_by_level / watermark_provisional_note) because "
    "the shipped detector is known to fail open on legible watermarks and "
    "fail closed on ordinary texture. The design-doc claim therefore "
    "remains uncorroborated by any real measurement, in either direction, "
    "and should still be treated as provisional until a corrected detector "
    "(branch sdd/t14fix) lands and this probe is rerun."
)


def _tile_bbox_3857(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    """Native EPSG:3857 extent of a single WMTS tile (x, y, z)."""
    span = EARTH_CIRCUMFERENCE / 2 ** z
    xmin = x * span - ORIGIN
    ymax = ORIGIN - y * span
    return xmin, ymax - span, xmin + span, ymax


def _expected_read_bbox(bbox_3857: tuple[float, float, float, float],
                        z: int) -> tuple[float, float, float, float]:
    """The exact ground extent `WmtsTileRaster.read_native` will return for
    `bbox_3857` at level z - computed the same way `tile_range_for_bbox`
    does, including its documented N+1 over-fetch at exact tile-boundary
    bboxes (wmts_tile.py). Used as `check_georeferencing`'s ground truth so
    the expected multi-tile mosaic this harness deliberately requests is not
    mistaken for a geometry bug.
    """
    x0, y0, x1, y1 = tile_range_for_bbox(bbox_3857, z)
    span = EARTH_CIRCUMFERENCE / 2 ** z
    xmin = x0 * span - ORIGIN
    xmax = (x1 + 1) * span - ORIGIN
    ymax = ORIGIN - y0 * span
    ymin = ORIGIN - (y1 + 1) * span
    return xmin, ymin, xmax, ymax


def _tile_ground_km2(lat: float, z: int, tile_size: int = 256) -> float:
    """Cos(lat)-corrected ground area of one WMTS tile, in km^2.

    Uses `webmercator_ground_res` (true ground metres, scaled by cos(lat)),
    NOT the raw EPSG:3857 span - the latter overstates ground distance by
    ~1/cos(lat) at these latitudes (76.4 m projected vs ~50.9 m true ground
    at 48.2 N for a z19 tile - the exact discrepancy that inflated the first
    version of this harness's throughput figure 2.25x).
    """
    side_m = webmercator_ground_res(lat, z) * tile_size
    return (side_m ** 2) / 1e6


def _fetch_level_read(transport, aoi: str, z: int,
                      bbox_3857: tuple[float, float, float, float]) -> NativeRead:
    """Fetch one native WMTS window covering `bbox_3857` at level z (Phase 0:
    probes fetch single windows only - one `read_native` call, never
    additional crops).

    Note this is one *window*, not necessarily one physical tile: because
    `bbox_3857` here is built to exactly match a tile's own edges,
    `tile_range_for_bbox`'s documented edge-boundary behaviour (wmts_tile.py:
    a bbox edge landing exactly on a grid line resolves to the next tile
    index) makes every call here resolve to a 2x2 tile mosaic (512x512 px),
    not a single 256x256 tile. That is still exactly one fetch window, so it
    does not violate "single windows only" - it just means the per-window
    byte cost is ~4x one tile, not 1x.
    """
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

    Fetches one native WMTS window per level (see `_fetch_level_read` - never
    more than one `read_native` call per level, so this stays within Phase
    0's single-window fetch limit). Both windows are resampled onto the same
    real-metre UTM grid via `data.aerial.grid.resample` - the only module
    allowed to reproject or resample - so the comparison is pixel-for-pixel
    over identical ground.

    Any failure is caught and reported in the returned dict rather than
    raised, so a live-network failure is a recorded outcome, not a crash -
    but the failure is also classified: a `RequestException` (the tile
    genuinely could not be fetched - a 404, a timeout, a connection error)
    is recorded with `error_kind: "transport"`; anything else (a resample
    bug, a bad bbox, a mismatched declared bit depth) is recorded with
    `error_kind: "harness"`, so the two are never filed under the same
    unlabelled `ok: false` and a real bug cannot be misread as a coverage
    gap (or vice versa).
    """
    lat, lon = AOIS[aoi]
    try:
        x, y = webmercator_tile_xy(lat, lon, z_fine)
        bbox_3857 = _tile_bbox_3857(x, y, z_fine)

        transport = HttpsTransport(host_pin=HOST_PIN)
        fine_read = _fetch_level_read(transport, aoi, z_fine, bbox_3857)
        coarse_read = _fetch_level_read(transport, aoi, z_coarse, bbox_3857)

        if fine_read.radiometry.bit_depth != coarse_read.radiometry.bit_depth:
            raise ValueError(
                f"bit depth mismatch: z{z_fine}={fine_read.radiometry.bit_depth}, "
                f"z{z_coarse}={coarse_read.radiometry.bit_depth}")
        # Derived from the declared bit depth, not assumed 8-bit (checks.py's
        # check_overview_fidelity was already fixed to do this; re-hardcoding
        # 255.0 here would reintroduce the exact assumption that fix removed).
        max_value = float(2 ** fine_read.radiometry.bit_depth - 1)

        target_crs = TARGET_CRS_BY_AOI[aoi]
        target_bbox = transform_bounds("EPSG:3857", target_crs, *bbox_3857)
        target = grid_for_bbox(target_crs, target_bbox, target_gsd_m)

        fine_target = to_target_grid([fine_read], target)
        coarse_target = to_target_grid([coarse_read], target)

        p = psnr(fine_target.pixels, coarse_target.pixels, max_value)
        s = ssim(fine_target.pixels, coarse_target.pixels, max_value)
        return {"z_fine": z_fine, "z_coarse": z_coarse, "aoi": aoi,
                "target_gsd_m": target_gsd_m, "target_crs": target_crs, "ok": True,
                "psnr_db": p, "ssim": s, "shape": list(fine_target.pixels.shape)}
    except RequestException as exc:  # a real network failure: 404, timeout, DNS, ...
        return {"z_fine": z_fine, "z_coarse": z_coarse, "aoi": aoi,
                "target_gsd_m": target_gsd_m, "ok": False, "error_kind": "transport",
                "error": f"{type(exc).__name__}: {exc}"}
    except Exception as exc:  # a harness bug (bad bbox, resample error, ...), not the network
        return {"z_fine": z_fine, "z_coarse": z_coarse, "aoi": aoi,
                "target_gsd_m": target_gsd_m, "ok": False, "error_kind": "harness",
                "error": f"{type(exc).__name__}: {exc}"}


def _classify_psnr(psnr_db: float) -> tuple[str, str]:
    """Same thresholds and semantics as `checks.check_overview_fidelity`,
    reimplemented here rather than called directly: that function takes a
    single NativeRead pair carrying a `radiometry` field, and derives
    `max_value` from it; our post-resample comparisons are `TargetRead`s
    (no `radiometry` field) aggregated over multiple AOIs, a shape that
    function does not fit. The constants (`FIDELITY_SAFE_PSNR_DB`,
    `FIDELITY_LOSSY_PSNR_DB`) are imported from checks.py, not re-derived,
    so the two cannot drift apart.
    """
    if psnr_db >= FIDELITY_SAFE_PSNR_DB:
        return "safe", "pass"
    if psnr_db >= FIDELITY_LOSSY_PSNR_DB:
        return "lossy", "pass"
    return "unusable", "fail"


def _fidelity_check(name: str, by_aoi: dict) -> CheckResult:
    """Aggregate `compare_levels` results across AOIs into one CheckResult.

    The check's status is driven by the WORST AOI's classification against
    Task 13's PSNR thresholds, not by whether at least one AOI produced a
    number: a mean that clears `FIDELITY_LOSSY_PSNR_DB` only because it
    averages away one AOI classified `unusable` must not report `pass`
    (Task 16 fix-round review, Critical 2).
    """
    ok = {aoi: r for aoi, r in by_aoi.items() if r.get("ok")}
    if not ok:
        errs = "; ".join(f"{aoi}: {r.get('error', 'unknown')}" for aoi, r in by_aoi.items())
        return CheckResult(name=name, status="fail",
                           detail=f"no successful comparison ({errs})",
                           metrics={"by_aoi": by_aoi})

    rank = {"unusable": 0, "lossy": 1, "safe": 2}
    per_aoi_classification = {aoi: _classify_psnr(r["psnr_db"])[0] for aoi, r in ok.items()}
    worst_aoi = min(per_aoi_classification, key=lambda a: rank[per_aoi_classification[a]])
    worst_cls = per_aoi_classification[worst_aoi]
    status = "fail" if worst_cls == "unusable" else "pass"

    mean_psnr = sum(r["psnr_db"] for r in ok.values()) / len(ok)
    mean_ssim = sum(r["ssim"] for r in ok.values()) / len(ok)
    return CheckResult(
        name=name, status=status,
        detail=(f"worst AOI {worst_aoi} at {ok[worst_aoi]['psnr_db']:.2f} dB -> "
                f"{worst_cls} (Task 13 thresholds: safe >= {FIDELITY_SAFE_PSNR_DB} dB, "
                f"lossy >= {FIDELITY_LOSSY_PSNR_DB} dB, else unusable); mean PSNR "
                f"{mean_psnr:.2f} dB, mean SSIM {mean_ssim:.4f} over {len(ok)}/"
                f"{len(by_aoi)} AOI(s) - relationship between two rendered levels "
                "only, see fidelity_caveat"),
        metrics={"mean_psnr_db": mean_psnr, "mean_ssim": mean_ssim,
                "classification": worst_cls, "per_aoi_classification": per_aoi_classification,
                "by_aoi": by_aoi})


def _void_watermark_detail(scores: dict[str, float], errors: list[str]) -> str:
    """Build the watermark_by_level detail text: VOID, with the two facts
    that make it unmistakable, drawn from this run's own raw scores rather
    than restated as a fixed example (Task 16 fix-round review, Important
    3/4)."""
    if not scores:
        detail = ("VOID: no watermark samples were obtained this run, so nothing about "
                  "watermarks - in either direction - can be concluded. " +
                  WATERMARK_PROVISIONAL_NOTE)
    else:
        lo_key = min(scores, key=scores.get)
        hi_key = max(scores, key=scores.get)
        lo, hi = scores[lo_key], scores[hi_key]
        detail = (
            f"VOID: this run's raw scores ({lo:.3f} at {lo_key} to {hi:.3f} at {hi_key}, "
            f"n={len(scores)}) establish nothing about watermarks in either direction. "
            "The shipped detector (commit ef363ca) is known, by independent review, to "
            "fail open on a legible watermark (0.000000 on a 24 px flight-year label) "
            "and fail closed on ordinary texture (0.19-0.50 on a clean scene at "
            f"realistic detail) - every score here sits inside that known false-positive "
            f"band. The highest, {hi:.3f} at {hi_key}, would mean {hi * 100:.0f}% of that "
            "frame is watermark stroke, which is not physically plausible for a "
            "flight-year overlay. This verdict MUST NOT be cited as registry evidence in "
            "either direction until a corrected detector (branch sdd/t14fix, itself still "
            "under repair) lands and this probe is rerun.")
    if errors:
        detail += f" (fetch gaps: {'; '.join(errors)})"
    return detail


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

    # 2. Reachability + cache behaviour + throughput, from n=3 repeated
    #    fetches of ONE z19 window over Vienna (single WMTS window,
    #    refetched, not a crop).
    lat, lon = AOIS["urban_vienna"]
    x, y = webmercator_tile_xy(lat, lon, 19)
    ref_bbox = _tile_bbox_3857(x, y, 19)
    cache_url = WmtsTileRaster(template=TEMPLATE, level=19)._url(x, y)  # noqa: SLF001
    transport = HttpsTransport(host_pin=HOST_PIN)

    try:
        cache = measure_cache_behaviour(transport, cache_url, n=3)
        measurements["cache"] = cache
        checks.append(CheckResult(name="reachability", status="pass",
                                  detail=f"HTTPS GET to {cache_url} succeeded", metrics={}))
        checks.append(CheckResult(
            name="cache_behaviour",
            status="pass" if cache["identical_bytes"] else "fail",
            detail=(f"{cache['distinct_hashes']} distinct byte-payload(s) across "
                    f"{len(cache['elapsed_s'])} fetches of the same URL"),
            metrics=dict(cache)))

        # Ground area of the ONE tile actually fetched, cos(lat)-corrected
        # (see _tile_ground_km2 - NOT the raw EPSG:3857 span, which
        # overstates it 2.25x at this latitude). This batch refetches that
        # SAME window n times through a warm cache; it covers exactly one
        # window's worth of distinct ground, not n windows', so km2 is not
        # multiplied by n (Task 16 fix-round review, Critical 1).
        tile_km2 = _tile_ground_km2(lat, 19)
        throughput = check_throughput(bytes_moved=sum(cache["bytes_per_fetch"]),
                                      seconds=sum(cache["elapsed_s"]), km2=tile_km2)
        warm_fetches = ", ".join(f"{e:.3f}" for e in cache["elapsed_s"][1:])
        checks.append(CheckResult(
            name=throughput.name, status=throughput.status,
            detail=(f"Single URL refetched {len(cache['elapsed_s'])}x: "
                    f"{cache['elapsed_s'][0]:.3f} s cold, then {warm_fetches} s "
                    "warm (cache-warm, not distinct fetches). mb_per_s reflects real "
                    "bytes transferred over the wire across all fetches. km2_per_hour "
                    f"uses ONE tile's ground area ({tile_km2:.6f} km^2, cos(lat)-"
                    "corrected) because this batch covers exactly one tile's worth of "
                    "distinct ground, not several - it is NOT a multi-tile ingest "
                    "rate, which a single-window cache probe cannot measure."),
            metrics=throughput.metrics))
    except Exception as exc:
        measurements["cache_error"] = f"{type(exc).__name__}: {exc}"
        checks.append(CheckResult(name="reachability", status="fail",
                                  detail=f"live fetch failed: {exc}"))
        checks.append(CheckResult(name="cache_behaviour", status="fail",
                                  detail=f"live fetch failed: {exc}"))
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no successful fetch to time"))

    # 3. Discovery: parse the route's declared WMTS capabilities document
    #    (registry.yaml discovery.endpoint) via the real discovery driver,
    #    not a hand-rolled byte check. Separate host from the pinned tile
    #    host, so a separate, unpinned transport is used deliberately.
    try:
        disc = OgcCapsDiscovery(kind="ogc_wmts_caps", endpoint=DISCOVERY_ENDPOINT,
                                source_id=SOURCE_ID, product_id=PRODUCT_ID,
                                transport=HttpsTransport())
        levels = disc.tile_matrix_levels("google3857")
        checks.append(CheckResult(
            name="discovery", status="pass",
            detail=(f"WMTS capabilities parsed from {DISCOVERY_ENDPOINT}; "
                    f"{len(levels)} levels declared for tile matrix set google3857"),
            metrics={"endpoint": DISCOVERY_ENDPOINT, "n_levels": len(levels)}))
    except Exception as exc:
        checks.append(CheckResult(name="discovery", status="fail",
                                  detail=f"live fetch/parse failed: {exc}"))

    # 4. Native-read / pixel-semantics / radiometry / georeferencing sanity
    #    on one real read - completes every GATING_CHECKS member.
    try:
        ref_read = _fetch_level_read(transport, "urban_vienna", 19, ref_bbox)
        checks.append(check_native_read(ref_read, expect_bands=3, expect_dtype="uint8",
                                        expect_nodata=None))
        checks.append(check_pixel_semantics(ref_read, expect_band_order=("R", "G", "B")))
        checks.append(check_radiometry(ref_read))
        expected_bbox = _expected_read_bbox(ref_bbox, 19)
        checks.append(check_georeferencing(ref_read, expected_bbox, tol_m=1.0))
    except Exception as exc:
        checks.append(CheckResult(name="native_read", status="fail",
                                  detail=f"live fetch failed: {exc}"))

    # 5. Fidelity: z19 vs z17 (the level a 1 m output would naturally want,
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

    # 6. Watermark: z17 (urban+rural, the two AOIs check_watermark_by_level
    #    requires) and z19 (urban+rural+alpine, the candidate level). The
    #    verdict below is recorded as VOID (see WATERMARK_PROVISIONAL_NOTE).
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
        raw_wm_check = check_watermark_by_level(watermark_samples)
    else:
        raw_wm_check = CheckResult(name="watermark_by_level", status="fail",
                                   detail="no watermark sample could be fetched", metrics={})
    raw_scores = dict(raw_wm_check.metrics.get("scores", {}))
    wm_check = CheckResult(
        name="watermark_by_level", status="skip",
        detail=_void_watermark_detail(raw_scores, watermark_errors),
        metrics=raw_wm_check.metrics)
    checks.append(wm_check)
    checks.append(CheckResult(
        name="watermark_provisional_note", status="skip", detail=WATERMARK_PROVISIONAL_NOTE,
        metrics={"threshold": WATERMARK_SCORE_THRESHOLD, "scores": raw_scores}))
    checks.append(CheckResult(
        name="design_doc_claim_status", status="skip", detail=DESIGN_DOC_CLAIM_STATUS,
        metrics={"design_doc_ref": "design §5.7", "evidence_ref": "ev_basemap_wm_01"}))

    # 7. Reproducibility: compare this run's cache hash against the previous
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

    # 8. Promotion decision (brief Step 6) - informational only. This run
    #    NEVER edits registry.yaml or sets route_quality; it only records
    #    whether the stated promotion conditions were met. The watermark
    #    verdict is void, so it can never itself satisfy the "z19 clean"
    #    condition - promotion is withheld on that basis alone.
    cache_stable = bool(measurements.get("cache", {}).get("identical_bytes"))
    reasons = ["the watermark verdict is VOID (see watermark_provisional_note), not merely "
              "unfavourable, so it cannot certify z19 clean in either direction - "
              "promotion is withheld until a corrected detector lands and this probe "
              "is rerun"]
    if not cache_stable:
        reasons.append("cache behaviour was not demonstrably stable this run")
    checks.append(CheckResult(
        name="promotion_decision", status="skip",
        detail=("Route left at verification: pending in registry.yaml (unedited by this "
                "run); route_quality remains unset. Reasons: " + "; ".join(reasons)),
        metrics={"cache_stable": cache_stable, "watermark_verdict": "void"}))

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
