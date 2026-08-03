#!/usr/bin/env bash
# Task 17: the concurrency ramp. One point per per-host width, same groups
# each time, same generous budget, so only the width varies.
source "$(dirname "$0")/_t17_env.sh"
set +e
GPH="${1:-6}"
for W in 1 2 4 8; do
  MIF=$(( W * 8 ))
  echo "=================== ramp w${W} (max_in_flight=${MIF}) ==================="
  python scripts/measure_fetch_concurrency.py \
    --pool /ceph/grid/home/jd3099/.cache/tmp/t17/pool3k/pool.json \
    --out "/ceph/grid/home/jd3099/.cache/tmp/t17/probe_w${W}" \
    --label "w${W}" --workers "$W" --max-in-flight "$MIF" \
    --groups-per-host "$GPH" --group-timeout-s 1800 --host-failure-limit 99
done
