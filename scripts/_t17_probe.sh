#!/usr/bin/env bash
# Task 17: one concurrency point of the fetch measurement.
#   _t17_probe.sh <label> <workers> <max_in_flight> <groups_per_host> [extra args]
source "$(dirname "$0")/_t17_env.sh"
LABEL="$1"; W="$2"; MIF="$3"; GPH="$4"; shift 4
BASE=/ceph/grid/home/jd3099/.cache/tmp/t17
exec python scripts/measure_fetch_concurrency.py \
  --pool "$BASE/pool3k/pool.json" \
  --out "$BASE/probe_$LABEL" \
  --label "$LABEL" --workers "$W" --max-in-flight "$MIF" \
  --groups-per-host "$GPH" "$@"
