#!/usr/bin/env bash
# Task 17: build a bounded national pool to diagnose the fetch against.
source "$(dirname "$0")/_t17_env.sh"
LIMIT="${1:-3000}"
OUT="${2:-/ceph/grid/home/jd3099/.cache/tmp/t17/pool3k}"
mkdir -p "$OUT"
exec python scripts/smoke_build.py --national --stop-after discovery \
     --limit "$LIMIT" --out "$OUT"
