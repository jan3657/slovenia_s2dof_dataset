"""
data/slovenia/drive_build.py  —  hang-proof driver for build_corpus.py
======================================================================
build_corpus.py reads S2 (STAC COGs) + DOF (WMS) over the proxy; a dropped connection makes libcurl
hang FOREVER (GDAL_HTTP_TIMEOUT does not bound it — same failure that forced enrich_temporal's --drive
mode). This driver runs each cell in its OWN subprocess with a HARD wall-clock timeout: a hung cell is
SIGKILLed (whole process group, so curl children die too) and skipped; the run PROGRESSES. Resumable:
cells whose npz already exists are skipped without spawning. TMPDIR=/dev/shm keeps scratch off CephFS.

Concurrency: --workers N runs N cells at once (each its own timeout-bounded subprocess). Default 1
(single-process — the proven-safe mode after CephFS reported false -1 inodes under parallel load).
Bump only after a controlled probe shows the filesystem is healthy.

    source scripts/_env.sh
    python -m data.slovenia.drive_build --manifest <csv> --workers 1            # all, single-process
    python -m data.slovenia.drive_build --manifest <csv> --limit 3              # smoke
    python -m data.slovenia.drive_build --manifest <csv> --groups urban --workers 6
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

log = logging.getLogger("drive_build")


def build_one(name, args):
    out_npz = Path(args.out) / f"{name}.npz"
    if not args.force and out_npz.exists():
        return name, "skip", 0.0
    cmd = [sys.executable, "-m", "data.slovenia.build_corpus",
           "--manifest", args.manifest, "--out", args.out, "--cells", name,
           "--leafon-window", args.leafon_window, "--cloud-lt", str(args.cloud_lt),
           "--min-valid", str(args.min_valid)]
    if args.force:
        cmd.append("--force")
    env = {**os.environ, "TMPDIR": "/dev/shm"}
    t0 = time.monotonic()
    p = subprocess.Popen(cmd, start_new_session=True, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        rc = p.wait(timeout=args.cell_timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()
        return name, "TIMEOUT", time.monotonic() - t0
    dt = time.monotonic() - t0
    if rc == 0 and out_npz.exists():
        return name, "built", dt
    return name, f"skip/fail(rc={rc})", dt          # build_corpus skips cloudy/seam cells with rc=0


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    rows = list(csv.DictReader(open(args.manifest)))
    if args.groups:
        g = set(args.groups.split(",")); rows = [r for r in rows if r["group"] in g]
    names = [r["name"] for r in rows]                # manifest is already priority-ordered
    out = Path(args.out)
    todo = [n for n in names if args.force or not (out / f"{n}.npz").exists()]
    if args.limit:
        todo = todo[:args.limit]
    log.info("DRIVE build: %d cell(s) to build (of %d in manifest), workers=%d, cell_timeout=%ds, out=%s",
             len(todo), len(names), args.workers, args.cell_timeout, out)
    if not todo:
        log.info("nothing to do — all built."); return

    n = len(todo); built = skipped = failed = timeouts = 0; done = 0; t_start = time.monotonic()
    durations = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(build_one, nm, args): nm for nm in todo}
        for fut in as_completed(futs):
            nm, status, dt = fut.result()
            done += 1
            if status == "built":
                built += 1; durations.append(dt)
            elif status == "skip":
                skipped += 1
            elif status == "TIMEOUT":
                timeouts += 1; log.warning("  %s: TIMEOUT >%ds — killed; retry next run", nm, args.cell_timeout)
            else:
                failed += 1
            if status != "skip":
                rate = (sum(durations) / len(durations)) if durations else 0.0
                eta_min = (n - done) * rate / max(1, args.workers) / 60 if rate else 0
                log.info("[%d/%d] %s %-16s dt=%5.1fs  built=%d fail=%d timeout=%d  ~%.0fs/cell ETA~%.0fmin",
                         done, n, nm, status, dt, built, failed, timeouts, rate, eta_min)
    wall = (time.monotonic() - t_start) / 60
    log.info("DRIVE COMPLETE built=%d skipped=%d skip/fail=%d timeouts=%d in %.1f min "
             "(re-run to mop up timeouts/fails)", built, skipped, failed, timeouts, wall)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", default="data/sat_data/slovenia_corpus/aoi_manifest_national.csv")
    p.add_argument("--out", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--groups", default=None, help="comma filter e.g. 'urban' or 'urban,suburb'")
    p.add_argument("--workers", type=int, default=1, help="concurrent per-cell subprocesses (1=safe)")
    p.add_argument("--cell-timeout", dest="cell_timeout", type=int, default=420,
                   help="hard wall-clock seconds per cell (hung cell killed + skipped)")
    p.add_argument("--limit", type=int, default=0, help="cap #cells this run (smoke test)")
    p.add_argument("--leafon-window", dest="leafon_window", default="2024-05-01/2024-09-30")
    p.add_argument("--cloud-lt", dest="cloud_lt", type=float, default=15.0)
    p.add_argument("--min-valid", type=float, default=0.98)
    p.add_argument("--force", action="store_true")
    main(p.parse_args())
