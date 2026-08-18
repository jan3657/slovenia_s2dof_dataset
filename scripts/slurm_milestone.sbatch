#!/usr/bin/env bash
#SBATCH --job-name=s2dof-milestone
#SBATCH --partition=gpu
# The account is not optional. `fri-users` is the login default and carries
# effectively no fairshare, so a job charged to it sits at Reason=Priority
# behind every other group indefinitely - one 200k chain waited on it and never
# started. `e7` owns this partition and schedules immediately.
#SBATCH --account=s26t09-02-users
#SBATCH --time=2-00:00:00
#SBATCH --cpus-per-task=32
#SBATCH --mem=126G
# One GPU, because the scene-family labeller is RemoteCLIP ViT-L/14 and it is
# the only stage that is not numpy. Measured 12.6 ms/crop on an L40S against
# 105 ms just to decode and preprocess, so the GPU is not the bottleneck - but
# without one the encode falls back to CPU and competes with QC for the same
# cores. `label_scene.select_device()` picks cuda when it is there.
#SBATCH --gres=gpu:1
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%x-%j.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%x-%j.out
#
# The milestone chain, owned by the scheduler rather than by a login shell.
#
# Why the scheduler and not nohup: `nohup` on nsc-login2 dies at logout
# (Linger=no, and nsc-login round-robins across three addresses, so which login
# node you land on is luck). `e7` gives 14 days with no per-user cap, 64 cores
# against a login node's 12, and a job id that survives everything.
#
# Why the proxy and not direct egress: compute nodes hold RFC1918 IPv4 with no
# NAT, so a direct route reaches only the dual-stack hosts - measured, 3 of 17.
# `egress.py` decides this per node and needs no help here; what it must NOT
# find is a stale NO_PROXY, which libcurl lets override GDAL_HTTP_PROXY.
#
# Each stage is idempotent and refuses to touch a milestone that is already
# complete, so re-queueing this script after a failure re-runs only what did
# not finish. A failure in a later milestone cannot reach an earlier one: the
# freeze stage refuses to rewrite a COMPLETE.json.
#
#   sbatch scripts/slurm_milestone.sbatch            # whole chain
#   sbatch scripts/slurm_milestone.sbatch 50k        # one milestone
set -uo pipefail

PROJECT_DIR=/ceph/hpc/home/drolej/projects/slovenia_s2dof_dataset
VENV=/ceph/hpc/home/drolej/venvs/satellite_upscaling
export AERIAL_WORK_ROOT=${AERIAL_WORK_ROOT:-/ceph/hpc/data/s26t09-02-users}
# The store lives on the project filesystem, not in home. Home is capped at
# 2.00 TB by `ceph.quota.max_bytes` and sits at 1.60 TB, which is not enough
# room for 200k crops, let alone 1M; `/ceph/projects/e7` carries no quota. The
# `df` figure in BLOCKERS.md is the cluster, not the allowance.
export AERIAL_STORE=${AERIAL_STORE:-/ceph/hpc/data/s26t09-02-users/sd35_v1}

# Leave two cores for the parent, as `parallel.default_workers` does; setting it
# explicitly means the value does not change with whatever the scheduler
# happened to allocate.
export AERIAL_WORKERS=${AERIAL_WORKERS:-30}

# A wildcard no_proxy is the 2026-08-10 stall: 14 of 17 hosts had no route,
# timed out, and shed 16,494 crops. Clear it and let egress.py decide.
unset NO_PROXY no_proxy

cd "$PROJECT_DIR" || exit 2
# shellcheck disable=SC1091
module load Python/3.11.5-GCCcore-13.2.0   # venv python needs module libs (libbz2 etc.)
source "$VENV/bin/activate" || exit 2

MILESTONES=("${@:-50k 200k 1m}")
# shellcheck disable=SC2206
MILESTONES=(${MILESTONES[*]})

echo "=== milestone chain on $(hostname) job ${SLURM_JOB_ID:-none} ==="
echo "  work root : $AERIAL_WORK_ROOT"
echo "  store     : $AERIAL_STORE"
echo "  milestones: ${MILESTONES[*]}"
echo "  started   : $(date '+%F %T')"

for M in "${MILESTONES[@]}"; do
    echo ""
    echo "=== milestone $M ==="
    if python scripts/milestone_build.py --milestone "$M" --stage status \
            | grep -q "^$M: COMPLETE"; then
        echo "  already complete; skipping"
        continue
    fi

    # build -> freeze, and if the freeze refuses, top up the fetch and try
    # once more. Two attempts, not a loop: the first refusal names what is
    # missing and a top-up either supplies it or does not. Retrying past that
    # would spin against a shortfall the fetch cannot close, which is a supply
    # problem to report rather than to grind at.
    #
    # AERIAL_STAGES overrides the sequence, so a run whose build already
    # produced a package can resume at `topup` instead of spending two hours
    # rebuilding a package it is about to replace. The default is the full
    # sequence and is what an unattended re-queue gets.
    # The default sequence per milestone. M1 already has its crops, so it
    # builds straight away; M2 and M3 have to widen the pool and fetch first,
    # because their limit is GROUND - the 2 km separation means corpus size is
    # set by how much separated ground the pool holds, and M1's AOI boxes hold
    # a fixed amount of it.
    #
    # `expand` is discovery only and `fetch` is lanes only, deliberately: a
    # pool that fails to build must not half-fetch, and a fetch that stalls
    # must not be mistaken for a pool that came up short.
    case "$M" in
        50k)  DEFAULT_STAGES="build freeze topup build freeze" ;;
        *)    DEFAULT_STAGES="expand fetch build freeze" ;;
    esac

    freeze_rc=1
    for STAGE in ${AERIAL_STAGES:-$DEFAULT_STAGES}; do
        # `--accept-shortfall` is passed only to `freeze`, and only when the
        # operator set it: a milestone never decides on its own that it is
        # allowed to be smaller than its name.
        EXTRA=""
        [ "$STAGE" = "freeze" ] && [ -n "${AERIAL_ACCEPT_SHORTFALL:-}" ] \
            && EXTRA="--accept-shortfall"
        # shellcheck disable=SC2086
        python scripts/milestone_build.py --milestone "$M" --stage "$STAGE" $EXTRA
        rc=$?
        case "$STAGE" in
            freeze)
                freeze_rc=$rc
                [ "$rc" -eq 0 ] && break        # frozen; the rest is moot
                echo "  freeze refused (exit $rc); continuing the sequence"
                ;;
            build)
                if [ "$rc" -ne 0 ]; then
                    echo "  build failed (exit $rc); stopping before later milestones"
                    exit "$rc"
                fi
                ;;
            topup|fetch)
                # A fetch that gained nothing is not fatal on its own: the
                # build that follows reports the shortfall properly, with
                # numbers, which is more use than an exit code from the stage
                # that tried to close it.
                [ "$rc" -ne 0 ] && echo "  $STAGE exit $rc; building anyway"
                ;;
            expand)
                if [ "$rc" -ne 0 ]; then
                    # Without a pool there is nothing to fetch or build, and
                    # continuing would rebuild the PREVIOUS milestone's corpus
                    # under this milestone's name.
                    echo "  expand failed (exit $rc); stopping"
                    exit "$rc"
                fi
                ;;
        esac
    done

    if [ "$freeze_rc" -ne 0 ]; then
        # A milestone that validated short is a real result, recorded in
        # VALIDATION.json with the exact shortfall. Stopping here is
        # deliberate: the next milestone builds on this one's crops, and
        # continuing past a failed invariant would carry the defect forward
        # rather than leave it visible.
        echo "  freeze refused after topup (exit $freeze_rc); see VALIDATION.json"
        exit "$freeze_rc"
    fi
    echo "  milestone $M COMPLETE"
done

echo ""
echo "=== chain finished $(date '+%F %T') ==="
