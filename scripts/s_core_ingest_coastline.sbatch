#!/bin/bash
#SBATCH --job-name=osm_coastline
#SBATCH --account=s26t09-02-users
#SBATCH --partition=cpu
#SBATCH --array=0-2
#SBATCH --nodes=1
#SBATCH --cpus-per-task=2
#SBATCH --mem=16G
#SBATCH --time=05:00:00
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_coastline.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_coastline.err

# Coastline append pass — same concurrency rule as the main ingest: European
# extracts serialise (shared border cells), US and NZ are their own continents.
set -euo pipefail
source /ceph/hpc/home/drolej/projects/semantic_conditioning/_env_vega.sh
cd "$AERIAL_PRODUCER"
export PYTHONUNBUFFERED=1

case "$SLURM_ARRAY_TASK_ID" in
  0) NAMES="slovenia austria croatia italy germany netherlands spain switzerland" ;;
  1) NAMES="new-zealand" ;;
  2) NAMES="us" ;;
esac

for NAME in $NAMES; do
  python scripts/s_core_ingest_coastline.py --only "$NAME-latest"
done
