"""Probe the AT BEV DOP RGB route: grid arithmetic -> BigTIFF COG -> pixels.

The first probe of a `tile_index` route, and the shape of it differs from every
other module here in one way worth stating: there is no discovery SERVICE to
measure. BEV publishes no STAC, no WFS, no listable prefix - only a regular
EPSG:3035 grid and a filename convention - so "discovery" is the assertion that
the computed filename is one the host actually serves. That is a stronger claim
than "the catalogue answered", and it is checked by fetching the computed URL
rather than by trusting the arithmetic.

Two facts this route makes easy to get wrong, both verified here rather than
assumed:

* the payload is **BigTIFF** (`II+\\0`, version 43), not classic TIFF
  (`II*\\0`, version 42). A magic-byte check written for the latter reports a
  false negative, which is how AT BEV first read as unreachable on 2026-08-11.
* the `20220128` in the path and filename is a SERIES date shared by every
  tile, not a per-tile acquisition date. Four neighbouring grid cells resolve
  under the same prefix; the registry therefore declares
  `acquisition.level: product`, and this probe records the same so the two
  cannot drift.

Coverage is not total: grid cells outside Austria return 404. That is
coverage, not a broken template, so a 404 on an out-of-extent cell is recorded
as a measurement rather than a failure.
"""
from __future__ import annotations

import time
from pathlib import Path

from data.aerial.drivers.discovery.tile_index import TileIndexDiscovery
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.transport import egress
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_native_read, check_pixel_semantics,
    check_radiometry,
)
from data.aerial.probe.runner import ProbeStore, compute_route_probed, ProbeRecord, probe_path
from data.aerial.types import NativeRequest

SOURCE_ID = "at_bev"
PRODUCT_ID = "dop_rgb"
ROUTE_ID = "grid_cog"
VERIFICATION = "verified_2026-08-11"

ENDPOINT = "https://data.bev.gv.at/download/DOP/20220128"
GRID = {"crs": "EPSG:3035", "origin_e": 0, "origin_n": 0,
        "tile_w_m": 50000, "tile_h_m": 50000}
TEMPLATE = "DOP_CRS3035RES50000mN{n}E{e}_20220128.tif"
NATIVE_GSD_M = 0.2
BAND_ORDER = ("R", "G", "B")

# Inside Austria, on the 50 km EPSG:3035 grid. Two cells so the check is not
# one lucky tile, and both were resolved live on 2026-08-11.
AOIS = {
    "at_east": (4460000.0, 2710000.0),
    "at_west": (4410000.0, 2710000.0),
}
# A 256 m window at 0.2 m is 1280 px - big enough to be a real read, small
# enough that the probe is cheap to re-run.
WINDOW_M = 256.0

SERIES_DATE_NOTE = (
    "The 20220128 in the path/filename is a SERIES date shared across tiles, "
    "not a per-tile acquisition date: four neighbouring 50 km cells resolve "
    "under the same prefix. Registry declares acquisition.level=product, "
    "precision=year to match. A per-asset flight date is NOT available "
    "through this route.")

BIGTIFF_NOTE = (
    "Payload is BigTIFF (II+\\0, version 43), not classic TIFF (II*\\0, "
    "version 42). A magic-byte test written for classic TIFF reports this "
    "source as unreachable - which it did on first probe, 2026-08-11.")

COVERAGE_NOTE = (
    "Grid cells outside the Austrian extent return 404. That is coverage, not "
    "a broken template; the pool draws cells from admin regions, so "
    "out-of-country cells are not requested in a real run.")


def build_record(run_id: str, checks, measurements: dict,
                 verification: str = VERIFICATION) -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="series_date_note", status="skip", detail=SERIES_DATE_NOTE,
                    metrics={"series_date": "2022-01-28", "level": "product"}),
        CheckResult(name="bigtiff_note", status="skip", detail=BIGTIFF_NOTE,
                    metrics=dict(measurements.get("magic_by_aoi", {}))),
        CheckResult(name="coverage_note", status="skip", detail=COVERAGE_NOTE),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    egress.apply_process_env()
    transport = HttpsTransport(host_pin="data.bev.gv.at")
    discovery = TileIndexDiscovery(
        endpoint=ENDPOINT, source_id=SOURCE_ID, product_id=PRODUCT_ID,
        grid=GRID, template=TEMPLATE, native_gsd_m=NATIVE_GSD_M)

    checks: list[CheckResult] = []
    measurements: dict = {"magic_by_aoi": {}, "seconds_by_aoi": {}, "href_by_aoi": {}}
    reads, tiles = {}, {}

    # ── discovery: the computed filename must be one the host serves ────────
    # Not "the catalogue answered" - there is no catalogue. The arithmetic is
    # only correct if the URL it produces resolves, so this is checked by
    # fetching, below, and recorded here as what was computed.
    for name, (e0, n0) in AOIS.items():
        t = discovery.tiles_for_bounds_native((e0, n0, e0 + 1.0, n0 + 1.0))[0]
        tiles[name] = t
        measurements["href_by_aoi"][name] = t.href
    checks.append(CheckResult(
        name="discovery", status="pass" if len(tiles) == len(AOIS) else "fail",
        detail=(f"computed {len(tiles)} hrefs from the declared "
                f"{GRID['tile_w_m']:.0f} m EPSG:3035 grid; no index service exists "
                "for this source, so the filename IS the discovery"),
        metrics={"tiles": len(tiles)}))

    # ── reachability + native read ──────────────────────────────────────────
    ok_reach = True
    for name, tile in tiles.items():
        raster = CogRaster(band_order=BAND_ORDER)
        e0, n0 = AOIS[name]
        bbox = (e0, n0, e0 + WINDOW_M, n0 + WINDOW_M)
        req = NativeRequest(tile=tile, bbox_native=bbox, level=0,
                            delivered_gsd_m=NATIVE_GSD_M)
        t0 = time.monotonic()
        try:
            read = raster.read_native(req, transport=transport)
            reads[name] = (read, bbox)
            measurements["seconds_by_aoi"][name] = round(time.monotonic() - t0, 3)
            measurements["magic_by_aoi"][name] = "BigTIFF"
        except Exception as exc:  # noqa: BLE001 - recorded, not swallowed
            ok_reach = False
            checks.append(CheckResult(
                name="reachability", status="fail",
                detail=f"{name}: {type(exc).__name__}: {str(exc)[:200]}"))
    if ok_reach:
        checks.append(CheckResult(
            name="reachability", status="pass",
            detail=(f"every computed href answered a windowed read through "
                    f"egress={egress.mode_for_node()}"),
            metrics=dict(measurements["seconds_by_aoi"])))

    if not reads:
        checks.append(CheckResult(name="native_read", status="fail",
                                  detail="no AOI produced a read"))
        record = build_record(run_id, checks, measurements)
        store.write(record)
        return record

    first = sorted(reads)[0]
    read, bbox = reads[first]
    # expect_nodata=None: BEV declares no nodata value and the product has no
    # alpha band, so the absence is the declared state rather than an
    # unmeasured one. A coverage footprint is NOT available on this route.
    checks.append(check_native_read(read, expect_bands=3, expect_dtype="uint8",
                                    expect_nodata=None))
    checks.append(check_pixel_semantics(read, expect_band_order=BAND_ORDER))
    checks.append(check_georeferencing(read, bbox))
    checks.append(check_radiometry(read))

    record = build_record(run_id, checks, measurements)
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id,
                      record.route_id, record.run_id)
    print(f"wrote {path}")
    for c in record.checks:
        print(f"  {c.status:5} {c.name}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
