#!/bin/bash
#SBATCH --job-name=osm_waterrel
#SBATCH --account=s26t09-02-users
#SBATCH --partition=cpu
#SBATCH --array=0-2
#SBATCH --nodes=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=110G
#SBATCH --time=08:00:00
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_waterrel.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_waterrel.err

# Relation-water append pass — same border-cell concurrency rule as every
# store pass (EU serial; US and NZ on their own continents). 110G because the
# osmium node-location index for the US needs it (48G thrashes; see the
# coastline pass history).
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
  python scripts/s_core_water_relations_shapely.py --only "$NAME-latest"
done
