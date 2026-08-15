#!/usr/bin/env bash
# Launch one detached fetch lane per source, and supervise nothing.
#
# `fetch_lane.sh` has always described one lane; nothing started N of them, so
# the multi-source design had never actually run. This is that launcher.
#
# Why separate PROCESSES rather than more threads in one, measured 2026-08-12
# on the 16k backlog:
#
#   one process, 4 hosts, --workers 4 --max-in-flight 32   ->    48 crops/h
#   one process, 1 host,  --workers 2 --max-in-flight 4    ->   960 crops/h
#
# A 20x difference with the same hosts, the same proxy and the same crops. The
# hosts are not the limit: a real ign.es GetMap answers in 3.3 s cold and
# 0.13 s warm, while reads inside the wide run took ~300 s each at near-zero
# CPU with no established sockets. Whatever that interaction is, it lives
# inside one process, and lanes do not share one.
#
# Each lane is narrow ON PURPOSE. `--max-in-flight 4` is the setting that was
# measured, not a default; widening it is what produced the 48 crops/h run.
#
#   scripts/run_lanes.sh                       # every lane with a backlog
#   scripts/run_lanes.sh es_pnoa nz_linz       # only these
set -uo pipefail

PROJECT_DIR=/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
VENV=/ceph/grid/home/jd3099/venvs/satellite_upscaling
OUT=${AERIAL_STORE:-/ceph/projects/e7/jd3099/s2dof/store/pilot50k}
LOGDIR=${AERIAL_LOGDIR:-/ceph/projects/e7/jd3099/s2dof/logs}

# One host per lane. Sources sharing a host must NOT be given separate lanes:
# the per-host permit is process-local, so two lanes on one host double that
# host's request rate and trip its breaker - the failure this design exists to
# avoid.
DEFAULT_LANES=(es_pnoa nz_linz ch_swisstopo nl_pdok)

# Per-lane breaker bounds, because they are facts about a SOURCE and not about
# the pipeline. `ch_swisstopo` reads ~105 Mpx per 1 Mpx crop (0.1 m native, and
# `overview_fidelity: unusable` so it cannot take the cheap levels) and
# `nz_linz` is a 0.25 m COG over a 1.4-million-object bucket. Both are slow
# BECAUSE THEY ARE WORKING, so the defaults - a 900 s group budget and 3
# consecutive timeouts - are a hang detector firing on healthy reads. Measured
# 2026-08-14: they shed 6,077 crops between them on 10 timeouts.
declare -A LANE_GROUP_TIMEOUT=( [ch_swisstopo]=2700 [nz_linz]=2700 )
declare -A LANE_FAILURE_LIMIT=( [ch_swisstopo]=8 [nz_linz]=8 )

# Per-lane width, measured rather than assumed. The narrow default is right
# for a lane whose reads are cheap; these two are the opposite, and their cost
# is WAITING on a big read rather than saturating anything - nz_linz measured
# 720 crops/h at width 8 against 36 at width 2. Widening is only safe because
# a wedged read now costs a thread instead of the source (a2f133c) and the
# breaker bounds above are sized for the read.
#
# This does NOT reintroduce the 2026-08-12 wedge: that was ONE PROCESS spanning
# four hosts at 32 in flight, not one host read wide. One lane, one host.
declare -A LANE_WIDTH=( [ch_swisstopo]=6 [nz_linz]=8 )
LANES=("${@:-${DEFAULT_LANES[@]}}")

mkdir -p "$LOGDIR" || exit 2
cd "$PROJECT_DIR" || exit 2

for SOURCE in "${LANES[@]}"; do
    LOCK="$OUT/.fetch.$SOURCE.lock"
    # Per-lane lock, so re-running this script cannot double a lane while
    # leaving the others alone. `flock -n` in a subshell that exits when the
    # lane exits.
    (
        exec 9>"$LOCK" || exit 2
        if ! flock -n 9; then
            echo "lane $SOURCE already running; leaving it alone" >&2
            exit 0
        fi
        # shellcheck disable=SC1091
        source "$VENV/bin/activate" || exit 2
        unset NO_PROXY no_proxy      # see egress.py: a wildcard here is the stall
        echo "=== lane $SOURCE started $(date '+%F %T') ==="
        W="${LANE_WIDTH[$SOURCE]:-2}"
        TUNING=()
        [ -n "${LANE_GROUP_TIMEOUT[$SOURCE]:-}" ] \
            && TUNING+=(--group-timeout "${LANE_GROUP_TIMEOUT[$SOURCE]}")
        [ -n "${LANE_FAILURE_LIMIT[$SOURCE]:-}" ] \
            && TUNING+=(--host-failure-limit "${LANE_FAILURE_LIMIT[$SOURCE]}")
        python -u scripts/smoke_build.py \
            --resume-fetched --allow-incomplete --private-research \
            --stop-after fetch \
            --out "$OUT" --limit 50000 \
            --workers "$W" --max-in-flight "$W" \
            "${TUNING[@]}" \
            --only-source "$SOURCE"
        echo "=== lane $SOURCE finished $(date '+%F %T') exit=$? ==="
    ) > "$LOGDIR/lane_$SOURCE.log" 2>&1 &
    echo "lane $SOURCE -> pid $! (log: $LOGDIR/lane_$SOURCE.log)"
done

wait
