#!/bin/bash
#SBATCH --job-name=s_core_v3
#SBATCH --account=s26t09-02-users
#SBATCH --partition=cpu
#SBATCH --array=0-31
#SBATCH --nodes=1
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=04:00:00
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_score.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_score.err

# s_core_v3.0 full build: 64,626 crops over 32 shards, ~2,020 crops each at
# ~0.4 s/crop -> well under an hour per task; the 4 h limit is stall margin.
# Resumable — a re-submitted task re-hashes existing NPZs instead of
# rebuilding. Runs ONLY after the visual validation sign-off (spec §15).
set -euo pipefail
source /ceph/hpc/home/drolej/projects/semantic_conditioning/_env_vega.sh
cd "$AERIAL_PRODUCER"
export PYTHONUNBUFFERED=1

python scripts/s_core_build.py --shard "$SLURM_ARRAY_TASK_ID" --nshards 32 \
    --out "$VEGA_DATA/sidecars/s_core_v3" \
    --store "$VEGA_DATA/corpus/osm_store_v2"
