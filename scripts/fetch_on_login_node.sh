#!/usr/bin/env bash
#
# Fetch the corpus from a LOGIN NODE, where egress is direct.
#
# Compute nodes reach IPv4-only hosts only through the institutional proxy, and
# that proxy is what stops the acquisition: at 50,000 crops every one of the
# eight source hosts tripped its circuit breaker and 74,269 crops were shed.
# Login nodes do not need the proxy, so this script runs the network half there
# and leaves the CPU/GPU half on a compute node.
#
#   compute node   discovery  ->  pool.json      (needs the GHSL + WorldCover
#                                                 caches and ~85 min)
#   LOGIN NODE     fetch      ->  crops/         (this script, no proxy)
#   compute node   QC, dedup, labelling, packaging
#
# The three stages share /ceph, so nothing is copied between them.
#
# SAFE TO RE-RUN. A crop already on disk is skipped, so an interrupted run
# resumes where it stopped, and a second pass refills whatever the first shed.
# Running it twice is the intended way to close gaps.
#
# Usage:
#   bash scripts/fetch_on_login_node.sh <out-dir> [workers]
#
#   <out-dir>   the SAME directory the discovery run wrote pool.json into
#   [workers]   per-host concurrency, default 8. This is a politeness limit on
#               public national mapping services, not a throughput dial. Raise
#               it only against a measurement.
#
# Example:
#   bash scripts/fetch_on_login_node.sh /ceph/hpc/data/s26t09-02-users/corpus/pilot50k
#
set -uo pipefail

REPO="/ceph/hpc/home/drolej/projects/slovenia_s2dof_dataset"
OUT="${1:-}"
WORKERS="${2:-8}"

if [[ -z "$OUT" ]]; then
    echo "usage: bash scripts/fetch_on_login_node.sh <out-dir> [workers]" >&2
    echo "  <out-dir> must already contain pool.json from a discovery run" >&2
    exit 2
fi

cd "$REPO" || { echo "cannot cd to $REPO" >&2; exit 2; }

if ! python -c "import pyproj" 2>/dev/null; then
    if [[ -f "/ceph/hpc/home/drolej/venvs/satellite_upscaling/bin/activate" ]]; then
        source "/ceph/hpc/home/drolej/venvs/satellite_upscaling/bin/activate"
    fi
fi

# Refuse to run half-configured. The venv activation above is best-effort, and
# on 2026-08-03 it silently did not take: the fetch died three seconds in on
# `ModuleNotFoundError: No module named 'pyproj'`, and because this script does
# not set -e it went on to print the PREVIOUS run's report as if it were this
# one's. Fail here, where the cause is still legible.
if ! python -c "import pyproj, rasterio" 2>/dev/null; then
    echo "FAILED: pyproj/rasterio are not importable, even after trying the venv." >&2
    echo "  python: $(command -v python)" >&2
    echo "  Activate the environment yourself and re-run:" >&2
    echo "    source /ceph/hpc/home/drolej/venvs/satellite_upscaling/bin/activate" >&2
    exit 2
fi

say() { printf '\n=== %s ===\n' "$*"; }

# ── 1. the pool must already exist ───────────────────────────────────────────
say "checking the pool"
if [[ ! -f "$OUT/pool.json" ]]; then
    cat >&2 <<EOF
No pool.json in $OUT

Run discovery on a COMPUTE node first - it needs the GHSL and WorldCover caches
that live in the repo, and takes about 85 minutes for a 50k pool:

  cd $REPO
  python scripts/smoke_build.py --national --stop-after discovery \\
      --limit 50000 --out $OUT --seed 20260803

Then re-run this script against the same --out.
EOF
    exit 2
fi
python3 - "$OUT/pool.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
entries = d.get("entries", d if isinstance(d, list) else [])
print(f"  pool.json: {len(entries):,} entries")
PY

# ONE fetch per output directory. Two runs launched 52s apart on 2026-08-03
# both took this directory: they interleaved their logs, raced on
# `ingest_report.fetch.json`, and - the part that did the damage - put 2 x
# `workers` requests on every host, which is what tripped all eight circuit
# breakers. The politeness limit is per-process, so it only means anything if
# there is one process.
exec 9>"$OUT/.fetch.lock" || { echo "cannot create $OUT/.fetch.lock" >&2; exit 2; }
if ! flock -n 9; then
    echo "FAILED: another fetch already holds $OUT/.fetch.lock" >&2
    echo "  A second concurrent run would double the request rate on every host" >&2
    echo "  and trip their circuit breakers. Wait for it, or use a different" >&2
    echo "  --out. To find it:  systemctl --user list-units 'fetch*'" >&2
    exit 2
fi

# ── 2. prove egress is really direct ─────────────────────────────────────────
# Unset every proxy variable, then verify the source hosts THIS RUN STILL NEEDS
# actually answer. If a node cannot reach them, stop now rather than spending
# hours discovering it one timeout at a time.
#
# Probe every remaining host, not one. A single hardcoded probe host is wrong in
# both directions, and both were observed on 2026-08-05:
#   * false NEGATIVE - the probe was naipeuwest, NAIP finished (8 of 38,481
#     left), and naipeuwest is blocked from nsc-vfp002. The script refused a
#     node that could reach 22,911 of the 28,135 crops still outstanding.
#   * false POSITIVE - egress here is per-host, not per-node. swisstopo, pdok
#     and ign.es answer in under 0.2s while naipeuwest, nz-imagery, dop20,
#     fvg.it and eprostor all time out. Any one of the first three would have
#     certified this node as having "direct egress" for all eight.
# So: reachability is a property of a (node, host) PAIR, and the only question
# worth asking is how much of the remaining work this node can actually do.
# Which egress this NODE has is not a constant. Login nodes reach the source
# hosts directly and must not be proxied; compute nodes have no direct route to
# 14 of the 17 source hosts (measured 2026-08-11 from vfp004) and must be. On
# 2026-08-10 this script was run on vfp004 with the purge below unconditional,
# so every foreign host timed out, tripped `consecutive_timeouts`, and the run
# wrote 3,080 crops while shedding 16,494. The decision now comes from
# `data/aerial/drivers/transport/egress.py`, which is also what the Python half
# uses, so the two halves cannot disagree.
EGRESS_MODE="$(python -c 'from data.aerial.drivers.transport import egress; print(egress.mode_for_node())')"
say "egress mode: $EGRESS_MODE  (node $(hostname -s), override with AERIAL_EGRESS)"

if [[ "$EGRESS_MODE" == "direct" ]]; then
    unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
    export NO_PROXY='*' no_proxy='*'
else
    export http_proxy=http://www-proxy.ijs.si:8080
    export https_proxy="$http_proxy" HTTP_PROXY="$http_proxy" HTTPS_PROXY="$http_proxy"
    export all_proxy="$http_proxy" ALL_PROXY="$http_proxy"
    # Loopback only, NEVER '*': libcurl lets no_proxy override GDAL_HTTP_PROXY,
    # so a wildcard here silently disables the proxy for every /vsicurl read.
    export NO_PROXY='127.0.0.1,localhost,::1' no_proxy="$NO_PROXY"
fi

# Trust curl's EXIT CODE, not the status line. A failed request still prints a
# %{http_code}, and on a retry it prints one PER ATTEMPT - "000000" - which an
# equality test against "000" silently passes. That bug was in this script and
# would have certified a proxied node as having direct egress.
probe_report=$(python3 - "$OUT" <<'PY'
import json, os, subprocess, sys, collections
out = sys.argv[1]
entries = json.load(open(os.path.join(out, "pool.json")))
entries = entries.get("entries", entries if isinstance(entries, list) else [])
have = set()
for root, _, files in os.walk(os.path.join(out, "crops")):
    for f in files:
        if f.endswith(".png"):
            have.add(os.path.splitext(f)[0])
# Only hosts with work LEFT matter. A finished product's host being unreachable
# is not a reason to refuse the node.
pending = collections.Counter()
for e in entries:
    if (e.get("crop_id") or "") in have:
        continue
    href = e.get("href") or ""
    if "//" in href:
        pending[href.split("//")[1].split("/")[0]] += 1
reachable = blocked = 0
for host, n in pending.most_common():
    p = subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "--max-time", "20", "-w", "%{http_code}",
         f"https://{host}/"], capture_output=True, text=True)
    code = p.stdout.strip()[-3:]
    ok = p.returncode == 0 and code[:1] in "234"
    print(f"  {'reachable' if ok else 'BLOCKED  '}  {n:>6} crops  {host}"
          f"{'' if ok else f'  (curl exit {p.returncode})'}")
    if ok:
        reachable += n
    else:
        blocked += n
print(f"REACHABLE={reachable} BLOCKED={blocked}")
PY
)
echo "$probe_report" | grep -v '^REACHABLE='
reachable=$(sed -n 's/.*REACHABLE=\([0-9]*\).*/\1/p' <<<"$probe_report")
blocked=$(sed -n 's/.*BLOCKED=\([0-9]*\)$/\1/p' <<<"$probe_report")

if [[ -z "$reachable" || "$reachable" -eq 0 ]]; then
    cat >&2 <<EOF

  FAILED: no source host with outstanding work answered over "$EGRESS_MODE" egress.

Running here buys nothing in this mode. Check the other one before concluding
the node is unusable - the two are genuinely different networks:

    AERIAL_EGRESS=proxy  bash scripts/fetch_on_login_node.sh $OUT $WORKERS
    AERIAL_EGRESS=direct bash scripts/fetch_on_login_node.sh $OUT $WORKERS

Measured 2026-08-11 from nsc-vfp004: direct reaches 3 of 17 source hosts, the
proxy reaches 17 of 17. On the login nodes it is the other way round.
EOF
    exit 1
fi
echo
echo "  $reachable crops reachable from here without a proxy; $blocked blocked."
if [[ "${blocked:-0}" -gt 0 ]]; then
    echo "  The blocked hosts will time out, trip their breakers early and shed"
    echo "  their crops as 'host_circuit_open'. That is not a loss: those sheds"
    echo "  are never persisted, so a later pass from a node that CAN reach them"
    echo "  picks them all up."
fi

# ── 3. fetch ─────────────────────────────────────────────────────────────────
# --resume-fetched   reuse the pool discovery already built; do not re-discover
#                    (discovery is a live network call and would drift)
# --allow-incomplete on the FIRST pass every entry is unfetched, which the
#                    completeness guard is right to question; here it is
#                    expected, so we say so explicitly rather than silently
# --stop-after fetch stop once the bytes are down; QC, dedup, labelling and
#                    packaging belong on a compute node
say "fetching (workers=$WORKERS per host)"
echo "  started $(date '+%F %T')"
echo "  log: $OUT/fetch_login.log"
echo
echo "  This is long, and nohup is NOT enough on these login nodes: systemd"
echo "  tears down the whole user slice at logout unless lingering is on."
echo "  Measured 2026-08-03, three runs died that way. Launch it detached:"
echo "      loginctl enable-linger          # once per account"
echo "      systemd-run --user --unit=fetch \\"
echo "          bash scripts/fetch_on_login_node.sh $OUT $WORKERS"
echo "      systemctl --user is-active fetch     # check"
echo "      journalctl --user -u fetch -f        # follow"
echo

# A run's own report, told apart from the last one's by MTIME. This script does
# not `set -e`, so a fetch that dies early still reaches section 4 - and on
# 2026-08-03 that printed the PREVIOUS run's counts ("written 117, rejected
# 74322") under a three-second crash, which read exactly like a completed
# fetch. Anything not newer than this marker is not this run's.
started_marker="$OUT/.fetch.started"
: > "$started_marker"

python scripts/smoke_build.py \
    --resume-fetched --allow-incomplete \
    --stop-after fetch \
    --workers "$WORKERS" \
    --out "$OUT" 2>&1 | tee -a "$OUT/fetch_login.log"
rc=${PIPESTATUS[0]}

# ── 4. say plainly what came out ─────────────────────────────────────────────
say "result"
crops=$(find "$OUT/crops" -name '*.png' 2>/dev/null | wc -l)
rejects=$(find "$OUT" -name '*.reject.json' 2>/dev/null | wc -l)
bytes=$(du -sh "$OUT/crops" 2>/dev/null | cut -f1)
echo "  crops on disk : ${crops:-0}  (${bytes:-0})"
echo "  reject sidecars: ${rejects:-0}"
echo "  exit code      : $rc"

python3 - "$OUT" "$started_marker" <<'PY'
import json, os, sys
out, marker = sys.argv[1], sys.argv[2]
p = os.path.join(out, "ingest_report.fetch.json")
if not os.path.exists(p):
    p = os.path.join(out, "ingest_report.json")
if not os.path.exists(p):
    sys.exit()
# Older than this run started means it belongs to a PREVIOUS run: printing it
# here is how a crash three seconds in came to be reported as a finished fetch.
if os.path.getmtime(p) < os.path.getmtime(marker):
    print(f"  no report from THIS run - {os.path.basename(p)} predates it "
          f"and belongs to an earlier one, so it is not shown.")
    print("  Read the traceback above: this run did not reach the fetch.")
    sys.exit()
d = json.load(open(p))
c = d.get("counts", {})
print(f"  written {c.get('fetch_written', '?')}, "
      f"skipped {c.get('fetch_skipped', '?')}, "
      f"rejected {c.get('fetch_rejected', '?')} "
      f"of {c.get('pool_entries', '?')} pool entries")
for k in ("fetch_rejections", "fetch_host_timeouts", "fetch_breaker_trips"):
    if d.get(k):
        print(f"  {k}: {json.dumps(d[k])}")
PY

cat <<EOF

  Timeout and circuit-breaker sheds are NOT written as reject sidecars, which
  is deliberate: those crops stay retryable. Re-running this script picks them
  up. Only 'read_failed' persists a sidecar and retires a crop.

  When the counts stop improving between runs, continue on a COMPUTE node:

      cd $REPO
      python scripts/smoke_build.py --resume-fetched --out $OUT

  which reuses this same pool and runs QC, dedup, labelling and packaging.
EOF
exit "$rc"
