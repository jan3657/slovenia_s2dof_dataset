#!/usr/bin/env bash
#SBATCH --job-name=s2stack
#SBATCH --partition=cpu
#SBATCH --account=s26t09-02-users
#SBATCH --time=12:00:00
#SBATCH --cpus-per-task=16
#SBATCH --mem=32G
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%x-%A_%a.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%x-%A_%a.out
#
# s2stack_v1 bulk build, one shard per array task; resumable, so
# re-submitting the same array finishes whatever earlier tasks left.
#
#   vsubmit --array=0-15 scripts/s2stack_array.sbatch
#   S2STACK_CROPS=/path/ids.txt vsubmit scripts/s2stack_array.sbatch   # pilot
#
# Vega compute nodes have direct outbound access (no proxy; a stale
# http_proxy silently breaks every request — migration §5).
set -uo pipefail

PROJECT_DIR=/cephhome/drolej/projects/worktrees/ds-s2stack
VENV=/ceph/hpc/home/drolej/venvs/satellite_upscaling
export TMPDIR=/ceph/hpc/data/s26t09-02-users/tmp

unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY \
      NO_PROXY no_proxy

cd "$PROJECT_DIR" || exit 2
module load Python/3.11.5-GCCcore-13.2.0   # venv python needs module libs
source "$VENV/bin/activate" || exit 2

N_SHARDS=${S2STACK_N_SHARDS:-16}
WORKERS=${S2STACK_WORKERS:-14}
TASK=${SLURM_ARRAY_TASK_ID:-0}

echo "=== s2stack shard $TASK/$N_SHARDS on $(hostname), job ${SLURM_JOB_ID:-none}, $(date '+%F %T') ==="
if [[ -n "${S2STACK_CROPS:-}" ]]; then
    exec python scripts/s2stack_build.py --crops "$S2STACK_CROPS" \
        --workers "$WORKERS"
fi
exec python scripts/s2stack_build.py --shard "$TASK" --n-shards "$N_SHARDS" \
    --workers "$WORKERS"
