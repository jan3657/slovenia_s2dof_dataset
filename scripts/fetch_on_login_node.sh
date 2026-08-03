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
#   bash scripts/fetch_on_login_node.sh /ceph/grid/home/jd3099/corpus/pilot50k
#
set -uo pipefail

REPO="/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset"
OUT="${1:-}"
WORKERS="${2:-8}"

if [[ -z "$OUT" ]]; then
    echo "usage: bash scripts/fetch_on_login_node.sh <out-dir> [workers]" >&2
    echo "  <out-dir> must already contain pool.json from a discovery run" >&2
    exit 2
fi

cd "$REPO" || { echo "cannot cd to $REPO" >&2; exit 2; }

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

# ── 2. prove egress is really direct ─────────────────────────────────────────
# Unset every proxy variable, then verify a real source host answers. If this
# node turns out to need the proxy after all, stop now rather than spending
# hours discovering it one timeout at a time.
say "checking direct egress (no proxy)"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export NO_PROXY='*' no_proxy='*'

PROBE="https://naipeuwest.blob.core.windows.net/naip"
# Trust curl's EXIT CODE, not the status line. A failed request still prints a
# %{http_code}, and on a retry it prints one PER ATTEMPT - "000000" - which an
# equality test against "000" silently passes. That bug was in this script and
# would have certified a proxied node as having direct egress.
code=$(curl -s -o /dev/null --max-time 25 -w '%{http_code}' "$PROBE" 2>/dev/null)
curl_rc=$?
if [[ $curl_rc -ne 0 || ! "$code" =~ ^[2-4][0-9][0-9]$ ]]; then
    cat >&2 <<EOF
  FAILED: $PROBE did not answer with the proxy unset.
  (curl exit $curl_rc, http_code "$code")

This node does not have direct egress, so running here buys nothing. Either use
a node that does, or run the fetch on a compute node and accept the proxy's
limits. Do NOT re-export the proxy variables into this script - the whole point
is that this half runs without them.
EOF
    exit 1
fi
echo "  reachable without a proxy (HTTP $code) - good"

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
echo "  This is long. Run it under nohup or screen so a dropped SSH session"
echo "  does not kill it:"
echo "      nohup bash scripts/fetch_on_login_node.sh $OUT $WORKERS &"
echo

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

python3 - "$OUT" <<'PY'
import json, os, sys
p = os.path.join(sys.argv[1], "ingest_report.fetch.json")
if not os.path.exists(p):
    p = os.path.join(sys.argv[1], "ingest_report.json")
if not os.path.exists(p):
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
