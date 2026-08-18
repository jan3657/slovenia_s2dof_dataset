#!/usr/bin/env bash
#SBATCH --job-name=lr-synth-v2
#SBATCH --partition=cpu
# fri-users is the login default with no fairshare; this account schedules.
#SBATCH --account=s26t09-02-users
#SBATCH --time=04:00:00
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --array=0-63
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%x-%A_%a.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%x-%A_%a.out
#
# lr_synth_v2 corpus build: 64 shards over 64,626 crops (~1,010 crops/shard,
# ~1-2 s/crop, so a shard finishes well inside an hour; 4 h is headroom).
# Each shard is resumable — payloads whose params_hash matches are skipped —
# so re-queueing a failed array index is safe and cheap.
#
#   ~/projects/vega_init/vsubmit scripts/slurm_lr_synth.sbatch
#   ~/projects/vega_init/vsubmit --array=17 scripts/slurm_lr_synth.sbatch   # one redo
set -uo pipefail

PROJECT_DIR=${LR_SYNTH_PROJECT:-/ceph/hpc/home/drolej/projects/worktrees/ds-lr-synth}
cd "$PROJECT_DIR" || exit 2
# shellcheck disable=SC1090
source ~/projects/semantic_conditioning/_env_vega.sh

# single-threaded numeric kernels: deterministic and shard-parallel already
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 \
       NUMEXPR_NUM_THREADS=1

echo "=== lr_synth_v2 shard ${SLURM_ARRAY_TASK_ID}/${SLURM_ARRAY_TASK_COUNT} on $(hostname) job ${SLURM_JOB_ID} $(date '+%F %T') ==="
python scripts/sidecar_lr_synth_build.py build \
    --shard "${SLURM_ARRAY_TASK_ID}" --num-shards "${SLURM_ARRAY_TASK_COUNT}"
rc=$?
echo "=== done rc=$rc $(date '+%F %T') ==="
exit $rc
