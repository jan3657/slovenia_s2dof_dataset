#!/usr/bin/env python
"""What the site proxy actually sustains for FETCH work, measured.

    python scripts/measure_fetch_concurrency.py --pool <dir>/pool.json \
        --out <dir>/probe --groups-per-host 4 --workers 1 --max-in-flight 1

A `--national --stop-after fetch` run shed 74,269 of 74,439 crops
`host_circuit_open`: all eight hosts tripped on consecutive `fetch_timeout`s.
Two very different faults produce exactly that report and the run cannot tell
them apart from the inside:

  * healthy-but-slow reads that legitimately exceed `group_timeout_s` (a
    Slovenian DOF sheet is ~113 MB and a NAIP quad runs to hundreds of MB), or
  * the proxy collapsing once many DISTINCT opens are live at once, which is
    the fault the WorldCover refiner hit and which no deadline can cure.

This script separates them by TIMING EVERY READ instead of only the group. It
runs the real `fetch_pool` over a real pool, at a caller-chosen per-host width
and global width, with a group budget large enough that a slow read completes
rather than being abandoned - so the read-time DISTRIBUTION is observed rather
than truncated at the deadline. Every read is traced to `reads.jsonl` with the
group it belonged to (`fetch_pool` names each body thread `fetch-group-<key>`,
which is what makes per-group attribution exact rather than inferred).

Nothing here is a substitute for the fetch: `fetch_pool` is the real one, the
drivers are `smoke_build`'s real ones, and the crops it writes are real crops.
What this owns is the sampling (a bounded, per-host-balanced slice of a pool)
and the trace.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class ReadTrace:
    """One line per `read_native`, appended under a lock.

    The thread NAME is recorded, not a synthesised id: `fetch_pool` runs each
    work item on a thread called `fetch-group-<key>`, so the name is the group
    key and the trace can be re-grouped exactly the way the pool grouped it.
    """

    def __init__(self, path: Path, t0: float) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("w")
        self._lock = threading.Lock()
        self._t0 = t0
        self.rows: list[dict] = []

    def record(self, **row) -> None:
        with self._lock:
            self.rows.append(row)
            self._fh.write(json.dumps(row, sort_keys=True) + "\n")
            self._fh.flush()

    def close(self) -> None:
        self._fh.close()


class _TracedRaster:
    """Times every `read_native` and attributes it to its group and host.

    `name` is forwarded for the same reason `smoke_build._MeteredRaster`
    forwards it: `fetch._read_crop` keys the one-fetch-per-tile whole-file
    path on `raster.name`, and a wrapper that hid it would turn a 113 MB
    sheet into one download per crop and make this measurement a lie.
    """

    def __init__(self, inner, trace: ReadTrace, key: str, host: str,
                 t0: float) -> None:
        self._inner = inner
        self._trace = trace
        self._key = key
        self._host = host
        self._t0 = t0
        self.name = getattr(inner, "name", "")

    def read_native(self, req, *, transport):
        start = time.monotonic()
        row = {"product": self._key, "host": self._host,
               "group": threading.current_thread().name,
               "driver": self.name,
               "tile": getattr(req.tile, "tile_id", ""),
               "t_start": round(start - self._t0, 3)}
        try:
            read = self._inner.read_native(req, transport=transport)
        except BaseException as exc:            # noqa: BLE001 - re-raised
            row.update(ok=False, seconds=round(time.monotonic() - start, 3),
                       error=type(exc).__name__)
            self._trace.record(**row)
            raise
        row.update(ok=True, seconds=round(time.monotonic() - start, 3),
                   decoded_bytes=int(read.pixels.nbytes))
        self._trace.record(**row)
        return read


def traced_driver_factory(plans, registry, trace: ReadTrace, t0: float):
    from data.aerial.corpus.fetch import host_of
    from data.aerial.drivers.registry import get_driver
    from data.aerial.sources.loader import iter_routes

    builders = {(p.source_id, p.product_id): p.raster for p in plans}
    routes = {(s.id, p.id, r.id): r for s, p, r in iter_routes(registry)}

    def factory(entry):
        key = f"{entry.source_id}/{entry.product_id}"
        raster = builders[(entry.source_id, entry.product_id)]()
        route = routes[(entry.source_id, entry.product_id, entry.route_id)]
        transport = get_driver("transport", route.transport.driver,
                               host_pin=route.transport.host_pin)
        return (_TracedRaster(raster, trace, key, host_of(entry), t0), transport)

    return factory


def sample_groups(entries, *, groups_per_host: int, hosts: set[str] | None):
    """A bounded slice of the pool, balanced across hosts.

    Whole GROUPS, never part of one: a work item is a tile set and half of one
    would read the same tiles for fewer crops, which would make the per-crop
    cost this script reports wrong in the flattering direction.
    """
    from data.aerial.corpus.fetch import host_of
    from data.aerial.corpus.tile_cache import crop_group_key

    groups: dict[str, list] = {}
    for entry in entries:
        groups.setdefault(crop_group_key(entry), []).append(entry)

    taken: dict[str, int] = {}
    chosen: list = []
    for key in sorted(groups):
        group = groups[key]
        host = host_of(group[0])
        if hosts and host not in hosts:
            continue
        if taken.get(host, 0) >= groups_per_host:
            continue
        taken[host] = taken.get(host, 0) + 1
        chosen.extend(group)
    return chosen, taken


def summarise(rows: list[dict]) -> dict:
    """Per host: how many reads finished, how long they took, how big they
    were. Failures are reported separately from successes on purpose - a
    failure's duration measures a timeout, not a read, and mixing the two
    would flatter the percentiles."""
    by_host: dict[str, dict] = {}
    for row in rows:
        h = by_host.setdefault(row["host"], {"ok": [], "failed": [], "bytes": 0,
                                             "errors": {}})
        if row.get("ok"):
            h["ok"].append(row["seconds"])
            h["bytes"] += row.get("decoded_bytes", 0)
        else:
            h["failed"].append(row["seconds"])
            e = row.get("error", "?")
            h["errors"][e] = h["errors"].get(e, 0) + 1

    out: dict = {}
    for host, h in sorted(by_host.items()):
        ok = sorted(h["ok"])
        out[host] = {
            "reads_ok": len(ok), "reads_failed": len(h["failed"]),
            "errors": h["errors"],
            "median_s": round(statistics.median(ok), 2) if ok else None,
            "p90_s": round(ok[int(0.9 * (len(ok) - 1))], 2) if ok else None,
            "max_s": round(ok[-1], 2) if ok else None,
            "decoded_mb": round(h["bytes"] / 1e6, 1),
        }
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--pool", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--groups-per-host", type=int, default=4)
    p.add_argument("--workers", type=int, default=1,
                   help="per-HOST concurrency")
    p.add_argument("--max-in-flight", type=int, default=None,
                   help="global concurrency; default workers x hosts")
    p.add_argument("--group-timeout-s", type=float, default=1800.0,
                   help="deliberately generous: this run exists to OBSERVE "
                        "read times, and a tight budget would truncate the "
                        "distribution it is trying to measure")
    p.add_argument("--host-failure-limit", type=int, default=3)
    p.add_argument("--hosts", default="",
                   help="comma-separated host filter")
    p.add_argument("--label", default="")
    args = p.parse_args(argv)

    from data.aerial.corpus.fetch import fetch_pool, host_of
    from data.aerial.corpus.plan_pool import read_pool
    from data.aerial.sources.loader import load_registry
    from scripts.smoke_build import REGISTRY_PATH, build_plans

    pool = read_pool(args.pool)
    hosts = {h for h in args.hosts.split(",") if h}
    entries, taken = sample_groups(pool.entries,
                                   groups_per_host=args.groups_per_host,
                                   hosts=hosts or None)
    if not entries:
        raise SystemExit(f"no pool entries matched hosts={sorted(hosts)}")

    registry = load_registry(REGISTRY_PATH)
    plans = build_plans()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    trace = ReadTrace(out / "reads.jsonl", t0)
    driver_for = traced_driver_factory(plans, registry, trace, t0)

    per_host_crops: dict[str, int] = {}
    for e in entries:
        per_host_crops[host_of(e)] = per_host_crops.get(host_of(e), 0) + 1
    print(f"[{args.label or 'run'}] {len(entries)} crops, "
          f"{sum(taken.values())} groups, workers={args.workers} "
          f"max_in_flight={args.max_in_flight} "
          f"group_timeout={args.group_timeout_s}s", flush=True)
    print(f"  groups/host {taken}", flush=True)
    print(f"  crops/host  {per_host_crops}", flush=True)

    report = fetch_pool(entries, driver_for=driver_for, out_root=out / "crops",
                        workers=args.workers, max_in_flight=args.max_in_flight,
                        group_timeout_s=args.group_timeout_s,
                        host_failure_limit=args.host_failure_limit)
    wall = time.monotonic() - t0
    trace.close()

    payload = {
        "label": args.label, "wall_s": round(wall, 1),
        "workers": args.workers, "max_in_flight": args.max_in_flight,
        "group_timeout_s": args.group_timeout_s,
        "host_failure_limit": args.host_failure_limit,
        "crops": len(entries), "groups": sum(taken.values()),
        "groups_per_host": taken, "crops_per_host": per_host_crops,
        "written": report.written, "skipped": report.skipped,
        "rejected": report.rejected, "rejections": report.rejections,
        "breaker_trips": report.breaker_trips,
        "host_timeouts": report.host_timeouts,
        "host_permits_retired": report.host_permits_retired,
        "read_summary": summarise(trace.rows),
        "crops_per_hour": round(report.written / wall * 3600, 1) if wall else 0,
    }
    (out / "summary.json").write_text(json.dumps(payload, indent=2,
                                                 sort_keys=True) + "\n")
    print(json.dumps(payload, indent=2, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
