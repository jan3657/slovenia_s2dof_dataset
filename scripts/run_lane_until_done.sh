#!/usr/bin/env bash
# Re-run one lane until its pool is drained, its budget is spent, or it stops
# making progress.
#
# WHY A LOOP AND NOT A LONGER RUN. `ch_swisstopo` and `nz_linz` throttle after
# a few hundred crops: measured 2026-08-14, each run writes 100-180 crops at
# 400-700 crops/h, then every group starts exceeding even a 2700 s budget until
# 8 consecutive timeouts trip the breaker and the rest of the backlog sheds.
# Raising the budget and the limit did not change that - 13 and 15 timeouts
# against a limit of 8 - because the host is not slow, it has stopped
# answering. It answers again later.
#
# So the shape that fits is short bursts with a cooldown, not one long run.
# Every crop is resumable from its sidecar, so a burst that sheds 3,776 crops
# has still kept the 104 it wrote, and the next burst starts from there.
#
# STOPS ON ITS OWN when the lane stops earning its keep: `MIN_PROGRESS` crops
# in a cycle, or `MAX_CYCLES`. A loop that runs forever against a source that
# has nothing left to give is indistinguishable from one that is working.
#
#   scripts/run_lane_until_done.sh ch_swisstopo
#   MAX_CYCLES=40 COOLDOWN_S=600 scripts/run_lane_until_done.sh nz_linz
set -uo pipefail

SOURCE="${1:?usage: run_lane_until_done.sh <source_id>}"
MAX_CYCLES="${MAX_CYCLES:-30}"
COOLDOWN_S="${COOLDOWN_S:-420}"
MIN_PROGRESS="${MIN_PROGRESS:-5}"

PROJECT_DIR=/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
OUT="${AERIAL_STORE:-/ceph/projects/e7/jd3099/s2dof/store/pilot50k}"
LOGDIR="${AERIAL_LOGDIR:-/ceph/projects/e7/jd3099/s2dof/logs}"

cd "$PROJECT_DIR" || exit 2
mkdir -p "$LOGDIR" || exit 2

# Product prefix, for counting what landed. Crop filenames carry the product,
# which is what makes counting a lane's own output possible at all.
declare -A PRODUCT=( [ch_swisstopo]=swissimage_dop10 [nz_linz]=nz_imagery
                     [es_pnoa]=pnoa_ma [nl_pdok]=ortho25 [si_dof]=dof050
                     [de_niedersachsen]=dop20 [it_fvg]=trueorto_1720
                     [us_naip]=naip_pc [at_bev]=dop_rgb )
PREFIX="${PRODUCT[$SOURCE]:-}"
[ -n "$PREFIX" ] || { echo "no product prefix known for $SOURCE" >&2; exit 2; }

count() { find "$OUT/crops" -name "$PREFIX*.png" ! -name '*.valid.png' 2>/dev/null | wc -l; }

echo "=== $SOURCE: up to $MAX_CYCLES cycles, ${COOLDOWN_S}s cooldown ==="
start_total=$(count)
for cycle in $(seq 1 "$MAX_CYCLES"); do
    before=$(count)
    echo "--- cycle $cycle/$MAX_CYCLES  start=$before  $(date '+%F %T') ---"
    ./scripts/run_lanes.sh "$SOURCE" >/dev/null 2>&1
    after=$(count)
    gained=$((after - before))
    echo "--- cycle $cycle: +$gained (total $after, session +$((after - start_total))) ---"
    if [ "$gained" -lt "$MIN_PROGRESS" ]; then
        echo "=== $SOURCE: stopping, a cycle gained only $gained (< $MIN_PROGRESS) ==="
        break
    fi
    sleep "$COOLDOWN_S"
done
echo "=== $SOURCE finished $(date '+%F %T'): $(count) crops, session +$(( $(count) - start_total )) ==="
