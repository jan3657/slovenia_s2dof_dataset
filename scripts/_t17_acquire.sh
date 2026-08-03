#!/usr/bin/env bash
# Task 17: the bounded acquisition, through the production command, at the
# defaults this task now ships (workers 8 per host, max_in_flight 16,
# group_timeout_s 900 of SILENCE). Nothing is overridden on the command line:
# the point is that an unattended run picks the right numbers by itself.
source "$(dirname "$0")/_t17_env.sh"
OUT="${1:-/ceph/grid/home/jd3099/.cache/tmp/t17/acquire}"
LIMIT="${2:-3000}"
mkdir -p "$OUT"
exec python scripts/smoke_build.py --national --stop-after fetch \
     --limit "$LIMIT" --out "$OUT"
