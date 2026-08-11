#!/usr/bin/env bash
# One fetch lane: one source, one detached job, one lock.
#
#   scripts/fetch_lane.sh <out> <source_id> [workers]
#
# The multi-source push runs one job per source rather than one process fanning
# across every host. Sources are then independent: a slow host holds only its
# own worker slots, a wedged lane is restarted alone, and adding a source is
# starting one more job rather than editing a run that is already going.
#
# The pool and the crops tree stay SHARED. Crop filenames already carry the
# product (`<product>__<crs>__<tile>`), so two lanes cannot write the same
# file, and sharing avoids merging a 100 GB tree afterwards. Only three things
# are per-lane: which pool entries the run takes (`--only-source`), the lock,
# and the log.
#
# Egress is decided by `data/aerial/drivers/transport/egress.py` from the node,
# exactly as `fetch_on_login_node.sh` does - see that script for why the proxy
# is a property of the (node, host) pair and not a global setting.

set -uo pipefail

OUT="${1:?usage: fetch_lane.sh <out> <source_id> [workers]}"
SOURCE="${2:?usage: fetch_lane.sh <out> <source_id> [workers]}"

# Worker count is PER SOURCE and measured, not a global constant, because the
# two failure modes pull in opposite directions (both measured 2026-08-11 on
# the expensive backlog tail, each run to completion):
#
#   workers=8 -> 86 crops written, all four hosts `consecutive_timeouts`
#   workers=2 -> 97 crops written, two hosts `permits_exhausted`
#
# A group timeout RETIRES a host permit, so a host survives only `workers`
# timeouts before it is dead. High counts overload the proxy and trip on
# consecutive timeouts; low counts exhaust permits after two bad groups. There
# is no single safe number, so each source carries its own, and 2 is the
# starting point only for sources with no measurement yet.
declare -A LANE_WORKERS=(
    # Fast, cheap file routes: measured sub-second reads, so a small pool
    # keeps up and leaves permit headroom.
    [at_bev]=3
    [de_niedersachsen]=3
    [es_itacyl]=3
    [si_dof]=2
    # Expensive/rendered routes. Not worth tuning - see the backlog result
    # above; these are not the path to 200k.
    [ch_swisstopo]=2
    [nz_linz]=2
    [es_pnoa]=2
    [nl_pdok]=2
    [it_fvg]=2
    [us_naip]=4
)
DEFAULT_WORKERS=2
WORKERS="${3:-${LANE_WORKERS[$SOURCE]:-$DEFAULT_WORKERS}}"

PROJECT_DIR="/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset"
VENV="/ceph/grid/home/jd3099/venvs/satellite_upscaling"

cd "$PROJECT_DIR" || exit 2
# shellcheck disable=SC1091
source "$VENV/bin/activate" || exit 2

LOCK="$OUT/.fetch.$SOURCE.lock"
LOG="$OUT/lane_$SOURCE.log"
mkdir -p "$OUT" || exit 2

# Per-lane, not per-out-dir. A single shared lock would serialise the lanes and
# throw away the whole point; no lock at all would let two copies of the SAME
# lane double that source's request rate and trip its breaker - which is what
# the shared lock in fetch_on_login_node.sh exists to prevent.
exec 9>"$LOCK" || { echo "cannot create $LOCK" >&2; exit 2; }
if ! flock -n 9; then
    echo "FAILED: lane '$SOURCE' is already running (holds $LOCK)" >&2
    echo "  Lanes for OTHER sources are unaffected and can start normally." >&2
    exit 2
fi

WORKERS_PER_HOST="$WORKERS"
echo "=== lane $SOURCE ===" | tee -a "$LOG"
echo "  out     : $OUT" | tee -a "$LOG"
echo "  workers : $WORKERS_PER_HOST" | tee -a "$LOG"
echo "  started : $(date '+%F %T')" | tee -a "$LOG"

python scripts/smoke_build.py \
    --resume-fetched --allow-incomplete \
    --stop-after fetch \
    --private-research \
    --only-source "$SOURCE" \
    --lane "$SOURCE" \
    --workers "$WORKERS_PER_HOST" \
    --out "$OUT" 2>&1 | tee -a "$LOG"
rc=${PIPESTATUS[0]}

# No copy-aside step any more. Reports are written NATIVELY under
# lanes/<source>/ from the first write, so there is nothing to rescue: the
# previous copy-after-the-fact approach was a race, because both lanes wrote
# the same filename throughout the run and only the last write survived.

echo "  finished: $(date '+%F %T')  exit=$rc" | tee -a "$LOG"
exit "$rc"
