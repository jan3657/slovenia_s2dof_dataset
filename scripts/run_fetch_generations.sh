#!/usr/bin/env bash
# Acquire a fetched pool in GENERATIONS - one fresh process per generation.
#
#     scripts/run_fetch_generations.sh <out-dir-with-pool.json> [generations]
#
# WHY THIS EXISTS, measured 2026-08-03 from a compute node behind this site's
# proxy. Every fetch process tried - five concurrency-sweep points, a ramp
# point, a full `--national --stop-after fetch` acquisition, and a probe with
# a tighter GDAL per-request ceiling - stopped dead after 138-160 COG reads
# (~50 crops):
#
#     zero CPU (1 jiffy in 20 s), no fetch sockets at all, a few left over in
#     CLOSE-WAIT with unread bytes, and EVERY body thread parked in the same
#     `rasterio.open` frame.
#
# It is not the network. A second process started while the first was frozen
# read 62 tiles in 40 s through the same proxy, to the same eight hosts, at
# the same width. It is not the width either: it reproduces from 1 to 64 work
# items in flight. It is a per-PROCESS ceiling, somewhere in GDAL's
# process-global /vsicurl state or in what the proxy will give one client
# session, and nothing above the driver layer can clear it.
#
# What CAN be done is start a new process. The fetch is resumable per crop -
# every finished crop leaves a sidecar and is skipped - and a timeout shed is
# deliberately NOT persisted as a rejection, which is exactly what lets the
# next generation pick up the crops the last one abandoned. So the loop below
# is not a retry-harder; it is the same work, continued, by a process that
# still has its allowance.
#
# TWO FLAGS THAT NEED SAYING OUT LOUD:
#
#   --allow-incomplete  is normally a footgun: it lets a resume retry crops
#     the fetching machine never fetched, and on a machine that cannot ROUTE
#     to the endpoints those retries fail as `read_failed`, which IS persisted
#     and retires the crop for good. Here it is correct, because this machine
#     is the fetching machine and can route. Do not carry this loop to a host
#     without egress.
#
#   --group-timeout-s 120  so a stalled generation sheds and exits in minutes
#     rather than sitting out the 900 s default. 120 s is more than twice the
#     slowest healthy read measured on any of the eight routes (53.9 s,
#     it_fvg), so no healthy work is at risk of being called wedged.
#
# THE HONEST ALTERNATIVE: this cluster's login nodes have direct egress. If
# the ceiling is the proxy's rather than GDAL's, a single process there does
# not need this loop at all. Measure before assuming - the loop is what makes
# the acquisition possible from a compute node, not what makes it right.
set -eo pipefail
source "$(dirname "$0")/_env.sh"

OUT="${1:?usage: run_fetch_generations.sh <out-dir-with-pool.json> [generations]}"
N="${2:-20}"
[ -f "$OUT/pool.json" ] || { echo "no pool.json under $OUT" >&2; exit 2; }

for i in $(seq 1 "$N"); do
  BEFORE=$(find "$OUT/crops" -name '*.png' 2>/dev/null | wc -l)
  T0=$(date +%s)
  echo "=== generation $i  start $(date +%H:%M:%S)  crops=$BEFORE ==="
  python scripts/smoke_build.py --resume-fetched --allow-incomplete \
      --stop-after fetch --out "$OUT" --group-timeout-s 120 || true
  AFTER=$(find "$OUT/crops" -name '*.png' 2>/dev/null | wc -l)
  echo "=== generation $i  end $(date +%H:%M:%S)  crops=$AFTER" \
       "(+$((AFTER-BEFORE)) in $(( $(date +%s)-T0 ))s) ==="
  if [ "$AFTER" -eq "$BEFORE" ]; then
    echo "a whole generation added nothing; stopping rather than spinning" >&2
    exit 1
  fi
done
