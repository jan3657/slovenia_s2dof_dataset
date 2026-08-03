#!/usr/bin/env bash
# Task 17: the GLOBAL-width sweep. `workers` stays at its production 8 so a
# host's permit pool is never the thing under test; `max_in_flight` is what
# varies, because that is what governs how many DISTINCT opens the site proxy
# sees at once - the animal the WorldCover refiner met and range reads did not.
#
# `--group-timeout-s 180` is a silence budget three times the slowest healthy
# read measured anywhere on these eight routes (it_fvg, 59.3 s), so a wedge is
# shed in minutes instead of holding the sweep for half an hour, and no healthy
# read comes close to it.
source "$(dirname "$0")/_t17_env.sh"
set +e
GPH="${1:-6}"
for MIF in 8 16 32 64; do
  echo "=================== sweep mif=${MIF} ==================="
  python scripts/measure_fetch_concurrency.py \
    --pool /ceph/grid/home/jd3099/.cache/tmp/t17/pool3k/pool.json \
    --out "/ceph/grid/home/jd3099/.cache/tmp/t17/probe_m${MIF}" \
    --label "m${MIF}" --workers 8 --max-in-flight "$MIF" \
    --groups-per-host "$GPH" --group-timeout-s 180 --host-failure-limit 99
done
