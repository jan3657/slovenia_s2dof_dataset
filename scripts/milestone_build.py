#!/usr/bin/env python
"""Build, validate and freeze one milestone of the aerial corpus.

A milestone is a target crop count that has been through every stage and
satisfies every invariant in `data.aerial.corpus.milestone`. This script is the
only thing that writes `COMPLETE.json`, and it writes it last, after the
invariants pass against the packaged documents on disk.

It is deliberately restartable and deliberately dumb about ordering: given a
milestone that is already complete it exits 0 without touching anything, so the
scheduler can re-run the whole chain after a node failure and only the
unfinished work runs again. An already-frozen milestone is never rewritten -
`freeze` refuses if the release directory exists and is complete, which is what
keeps a failure in M2 from invalidating M1.

    python scripts/milestone_build.py --milestone 50k --stage build
    python scripts/milestone_build.py --milestone 50k --stage freeze
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from data.aerial.corpus.milestone import (  # noqa: E402
    complete_document, validate,
)

# Where milestones and the shared crop store live. On a volume with no quota:
# the home directory has a 2.00 TB cap that 1M crops (1.89 TB of PNGs, plus
# their shards) does not fit inside, and discovering that at 28% of a fetch is
# how a week is lost.
WORK_ROOT = Path(os.environ.get("AERIAL_WORK_ROOT",
                                "/ceph/projects/e7/jd3099/s2dof"))

# The one shared, content-addressed crop store. Later milestones re-use every
# crop an earlier one fetched rather than downloading it again: crop filenames
# are `<product>__<crs>__<tile>`, which is a deterministic function of the
# ground and the source, so the same crop always lands on the same path.
# On the project filesystem, not in home: home is capped at 2.00 TB by
# `ceph.quota.max_bytes` and already holds 1.60, which does not fit 200k crops.
# `/ceph/projects/e7` carries no quota.
STORE = Path(os.environ.get("AERIAL_STORE",
                            "/ceph/projects/e7/jd3099/s2dof/store/pilot50k"))

MILESTONES = {
    "50k": {"target": 50_000, "dir": "50k"},
    "200k": {"target": 200_000, "dir": "200k"},
    "1m": {"target": 1_000_000, "dir": "1m"},
}

# The eight sources with crops on disk today. Named explicitly rather than
# taken from the gate, because the gate also passes products that have never
# been fetched and a build that silently skipped one would prove nothing about
# it. M2 widens this list; M1 must not wait for that.
M1_SOURCES = ["us_naip", "es_pnoa", "ch_swisstopo", "nz_linz",
              "nl_pdok", "de_niedersachsen", "it_fvg", "si_dof"]

# M2 and M3 add Austria, which is why `at_bev` was wired: it is the one source
# that is alpine AND urban, and those are the two units M1 came up short on
# (mountain ~2% against 4%, built ~25% against 36%). It reaches the fetch only
# under `private_research`, its redistribution right being `unknown`, which
# every milestone here already uses.
EXPANDED_SOURCES = M1_SOURCES + ["at_bev"]

# Which source list each milestone draws on. M1 is deliberately frozen against
# the eight it was built from: re-running it later must reproduce it, and a
# ninth source would silently change what "M1" means.
MILESTONE_SOURCES = {"50k": M1_SOURCES,
                     "200k": EXPANDED_SOURCES,
                     "1m": EXPANDED_SOURCES}


def milestone_root(name: str) -> Path:
    return WORK_ROOT / "milestones" / MILESTONES[name]["dir"]


def complete_path(name: str) -> Path:
    return milestone_root(name) / "COMPLETE.json"


def is_complete(name: str) -> bool:
    path = complete_path(name)
    if not path.exists():
        return False
    try:
        return bool(json.loads(path.read_text()).get("ok"))
    except (json.JSONDecodeError, OSError):
        return False


def build_command(name: str, *, target: int, sources: list[str]) -> list[str]:
    """The exact command that produces this milestone's package.

    Returned as a list so it can be both executed and recorded verbatim: a
    milestone whose `build_command` is a prose approximation is not
    reproducible, whatever the document claims.

    `--workers` comes from the environment because the right number is a fact
    about the MACHINE, not about the milestone. M1 was built at 4 inside a
    shared interactive allocation and took 162 minutes for 30k crops; the
    milestone sbatch asks for 32 cores and exports `AERIAL_WORKERS=30`, and at
    200k the difference is most of a day. It does not change what is built -
    allocation is seeded, QC is per-crop, and the scene model is deterministic -
    only how long it takes, which is why it is safe to vary between a rerun and
    the original while the command stays recorded verbatim either way.
    """
    return [
        sys.executable, "-u", str(REPO_ROOT / "scripts" / "smoke_build.py"),
        "--resume-fetched", "--fetched-only", "--private-research",
        "--out", str(STORE),
        "--limit", str(target),
        "--workers", os.environ.get("AERIAL_WORKERS", "4"),
        "--only-source", *sources,
    ]


def stage_build(name: str, sources: list[str]) -> int:
    """Run the pipeline to a package. Idempotent at the milestone level."""
    if is_complete(name):
        print(f"milestone {name} already complete; nothing to build", flush=True)
        return 0
    target = MILESTONES[name]["target"]
    cmd = build_command(name, target=target, sources=sources)
    root = milestone_root(name)
    root.mkdir(parents=True, exist_ok=True)
    log = root / "build.log"
    print(f"milestone {name}: building to {target} crops\n  {' '.join(cmd)}",
          flush=True)
    started = time.time()
    with open(log, "a") as handle:
        handle.write(f"\n=== build {name} started {time.ctime(started)} ===\n")
        handle.flush()
        rc = subprocess.call(cmd, cwd=REPO_ROOT, stdout=handle,
                             stderr=subprocess.STDOUT)
    print(f"milestone {name}: build exit={rc} in "
          f"{(time.time() - started) / 60:.1f} min (log: {log})", flush=True)
    return rc


def stage_topup(name: str, sources: list[str]) -> int:
    """Fetch the pool entries this milestone still needs, and only those.

    Runs when a build validated short. The shortfall at M1 is not QC - 93.9% of
    the store passes - it is the source cap: 65.9% of the crops on disk are
    NAIP, so a 50% ceiling bounds the corpus at twice the non-NAIP count
    whatever else improves. The remedy is more non-NAIP ground, and 16,470 of
    the 16,478 unfetched pool entries are exactly that.

    So this is a real fetch, with the breaker no longer retiring a lane after
    two slow groups, and it is deliberately NOT `--fetched-only`.
    """
    root = milestone_root(name)
    root.mkdir(parents=True, exist_ok=True)
    log = root / "topup.log"
    cmd = [
        sys.executable, "-u", str(REPO_ROOT / "scripts" / "smoke_build.py"),
        "--resume-fetched", "--allow-incomplete", "--private-research",
        "--stop-after", "fetch",
        "--out", str(STORE),
        "--limit", str(MILESTONES[name]["target"]),
        "--workers", "4",
        "--only-source", *sources,
    ]
    print(f"milestone {name}: topping up the fetch\n  {' '.join(cmd)}", flush=True)
    started = time.time()
    with open(log, "a") as handle:
        handle.write(f"\n=== topup {name} started {time.ctime(started)} ===\n")
        handle.flush()
        rc = subprocess.call(cmd, cwd=REPO_ROOT, stdout=handle,
                             stderr=subprocess.STDOUT)
    print(f"milestone {name}: topup exit={rc} in "
          f"{(time.time() - started) / 60:.1f} min (log: {log})", flush=True)
    return rc


# Why M1 freezes below its target, recorded in the document itself rather than
# left to whoever reads the number later. The 2 km minimum separation on a
# 1,024 m lattice makes GROUND the limit, not imagery: the allocator's own cap
# counts put 10,831 rejections on `min_separation` against 0 on `source_share`
# and 0 on `spatial_cell`. More sources, not more relaxation, is the remedy -
# and that is M2's work.
SHORTFALL_REASON = (
    "ground-limited: the 2 km minimum separation on a 1,024 m lattice caps how "
    "many mutually-separated crops the current pool's footprint contains "
    "(10,831 min_separation cap rejections against 0 for source_share and 0 "
    "for spatial_cell). Accepted 2026-08-14; the remedy is source expansion, "
    "which M2 carries.")


def stage_expand(name: str, sources: list[str]) -> int:
    """Rebuild the pool over the whole national footprint of every source.

    M1 drew from AOI boxes and topped out at 74,439 entries, which is why it is
    ground-limited rather than imagery-limited: the 2 km separation on a
    1,024 m lattice means the corpus size is set by how much SEPARATED ground
    the pool contains, and the boxes contain a fixed amount of it. `--national`
    replaces the boxes with each product's real footprint, which is the only
    thing that moves that number.

    Discovery only - `--stop-after discovery` - because the pool is the
    artefact this stage owes. Fetching it is `topup`'s job, and keeping them
    apart means a pool that fails to build cannot half-fetch.
    """
    target = MILESTONES[name]["target"]
    root = milestone_root(name)
    root.mkdir(parents=True, exist_ok=True)
    log = root / "expand.log"
    cmd = [
        sys.executable, "-u", str(REPO_ROOT / "scripts" / "smoke_build.py"),
        "--national", "--private-research",
        "--stop-after", "discovery",
        "--out", str(STORE),
        "--limit", str(target),
        "--allow-stale-index",
        "--only-source", *sources,
    ]
    print(f"milestone {name}: expanding the pool to {target}\n  {' '.join(cmd)}",
          flush=True)
    started = time.time()
    with open(log, "a") as handle:
        handle.write(f"\n=== expand {name} started {time.ctime(started)} ===\n")
        handle.flush()
        rc = subprocess.call(cmd, cwd=REPO_ROOT, stdout=handle,
                             stderr=subprocess.STDOUT)
    print(f"milestone {name}: expand exit={rc} in "
          f"{(time.time() - started) / 60:.1f} min (log: {log})", flush=True)
    return rc


def stage_fetch(name: str, sources: list[str]) -> int:
    """Fetch the expanded pool, one lane per source, in bursts.

    Not `topup`: that runs one process over every source, which is the
    configuration measured at 48 crops/h against 960 for one lane per source.
    `run_lane_until_done.sh` runs each lane in bursts with a cooldown, because
    the expensive hosts stop answering after a few hundred crops rather than
    merely slowing down.

    Lanes run CONCURRENTLY, which is the whole measurement. What was slow was
    one process spanning four hosts; separate processes on separate hosts were
    never the problem, and `run_lanes.sh` has launched them side by side from
    the start. Running them one at a time here made the milestone pay the sum
    of nine lanes instead of the slowest, and most of each lane's wall-clock is
    a 420 s cooldown during which its host is deliberately left alone - time
    another source could be using and, serialised, simply is not.

    Concurrency is safe because each lane already takes a per-lane `flock` in
    `run_lanes.sh` and writes its own log and state directory; the interlock is
    there rather than here, so a lane started twice declines rather than
    doubling a host's request rate.
    """
    root = milestone_root(name)
    root.mkdir(parents=True, exist_ok=True)
    log = root / "fetch.log"
    print(f"milestone {name}: fetching {len(sources)} lanes concurrently",
          flush=True)
    started = time.time()
    rc = 0
    env = {**os.environ, "MAX_CYCLES": os.environ.get("MAX_CYCLES", "12")}
    with open(log, "a") as handle:
        handle.write(f"\n=== fetch {name} started {time.ctime(started)} ===\n")
        handle.flush()
        # Each lane gets its own log. Nine lanes interleaving line-buffered
        # output into one file would leave a record no one can read a single
        # lane out of, and the lane logs are the first thing consulted when a
        # source stalls.
        running = []
        for source in sources:
            lane_log = root / f"fetch.{source}.log"
            stream = open(lane_log, "a")
            stream.write(f"\n=== lane {source} started {time.ctime()} ===\n")
            stream.flush()
            proc = subprocess.Popen(
                [str(REPO_ROOT / "scripts" / "run_lane_until_done.sh"), source],
                cwd=REPO_ROOT, stdout=stream, stderr=subprocess.STDOUT, env=env)
            running.append((source, proc, stream))
            handle.write(f"lane {source} -> pid {proc.pid} (log: {lane_log})\n")
        handle.flush()
        for source, proc, stream in running:
            code = proc.wait()
            rc |= code
            stream.close()
            handle.write(f"lane {source} finished exit={code}\n")
            handle.flush()
    print(f"milestone {name}: fetch exit={rc} in "
          f"{(time.time() - started) / 60:.1f} min (log: {log})", flush=True)
    return rc


def stage_freeze(name: str, sources: list[str],
                 accept_shortfall: bool = False) -> int:
    """Validate the package, copy it into an immutable release dir, and only
    then write COMPLETE.json.

    The order matters. Validating after the copy would leave a half-frozen
    directory that looks finished; writing COMPLETE.json before the copy would
    claim a freeze that does not exist yet.
    """
    if is_complete(name):
        print(f"milestone {name} already frozen; refusing to rewrite it",
              flush=True)
        return 0
    target = MILESTONES[name]["target"]
    # `package()` writes to `private/` under a non-distributable profile: it
    # refuses to write one into a directory named "release", and that refusal
    # is the point rather than an inconvenience to route around.
    package_dir = STORE / "private"
    if not (package_dir / "metadata.parquet").exists():
        print(f"milestone {name}: no package at {package_dir}; run --stage build",
              file=sys.stderr, flush=True)
        return 2

    result = validate(package_dir, name=name, target=target,
                      accept_shortfall=accept_shortfall)
    root = milestone_root(name)
    root.mkdir(parents=True, exist_ok=True)

    # The report is written whether or not it passed. A milestone that fell
    # short must leave behind the evidence of exactly how short, or the next
    # run rediscovers it from scratch.
    report = complete_document(
        result, package_dir=root / "package",
        build_command=" ".join(build_command(name, target=target,
                                             sources=sources)),
        shortfall_accepted=SHORTFALL_REASON if accept_shortfall else None)
    (root / "VALIDATION.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n")

    for inv in result.invariants:
        if inv.ok:
            mark = "PASS"
        else:
            # A missed target is not a failure, and printing it as one trains
            # the reader to ignore real failures.
            mark = "MISS" if inv.advisory else "FAIL"
        print(f"  [{mark}] {inv.name}: {inv.detail}", flush=True)
    if result.deviations:
        print("  targets missed (recorded, not blocking): "
              + ", ".join(i.name for i in result.deviations), flush=True)

    if not result.ok:
        names = ", ".join(i.name for i in result.failures)
        print(f"milestone {name}: NOT frozen - failing invariants: {names}\n"
              f"  evidence: {root / 'VALIDATION.json'}", file=sys.stderr,
              flush=True)
        return 1

    frozen = root / "package"
    if frozen.exists():
        shutil.rmtree(frozen)
    shutil.copytree(package_dir, frozen)
    # Read-only, because "immutable" that relies on nobody typing into it is a
    # description rather than a property.
    for path in frozen.rglob("*"):
        if path.is_file():
            path.chmod(0o444)

    complete_path(name).write_text(json.dumps(report, indent=2,
                                              sort_keys=True) + "\n")
    print(f"milestone {name}: COMPLETE - {result.shipped} crops frozen at "
          f"{frozen}", flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--milestone", required=True, choices=sorted(MILESTONES))
    parser.add_argument("--stage", required=True,
                        choices=["build", "expand", "fetch", "topup",
                                 "freeze", "status"])
    parser.add_argument("--accept-shortfall", action="store_true",
                        help="freeze a milestone that ships fewer crops than "
                             "its target. The shortfall, and the reason it was "
                             "accepted, are written into COMPLETE.json - a "
                             "milestone never redefines its own target")
    parser.add_argument("--sources", nargs="+", default=None,
                        help="source ids this milestone covers; defaults to the "
                             "eight with crops on disk")
    args = parser.parse_args(argv)
    sources = args.sources or MILESTONE_SOURCES.get(args.milestone, M1_SOURCES)

    if args.stage == "status":
        for name in sorted(MILESTONES):
            print(f"{name}: {'COMPLETE' if is_complete(name) else 'pending'}")
        return 0
    if args.stage == "build":
        return stage_build(args.milestone, sources)
    if args.stage == "expand":
        return stage_expand(args.milestone, sources)
    if args.stage == "fetch":
        return stage_fetch(args.milestone, sources)
    if args.stage == "topup":
        return stage_topup(args.milestone, sources)
    return stage_freeze(args.milestone, sources, args.accept_shortfall)


if __name__ == "__main__":
    raise SystemExit(main())
