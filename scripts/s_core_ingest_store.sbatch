#!/bin/bash
#SBATCH --job-name=osm_store_v2
#SBATCH --account=s26t09-02-users
#SBATCH --partition=cpu
#SBATCH --array=0-2
#SBATCH --nodes=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=128G
#SBATCH --time=10:00:00
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_osm_ingest.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_osm_ingest.err

# osm_store_v2 ingest: the flush is a read-concat-write per cell parquet, so
# two extracts that can touch the same cell must never run concurrently.
# Geofabrik extracts carry a buffer past their boundary, which makes every
# European pair a potential overlap at some border — the European extracts
# therefore run serially in one task. The US and New Zealand share no cells
# with anything else (different continents), so they parallelise freely.
set -euo pipefail
source /ceph/hpc/home/drolej/projects/semantic_conditioning/_env_vega.sh
cd "$AERIAL_PRODUCER"
export PYTHONUNBUFFERED=1

PBF_DIR="$VEGA_DATA/corpus/osm_pbf"
STORE="$VEGA_DATA/corpus/osm_store_v2"

case "$SLURM_ARRAY_TASK_ID" in
  0) NAMES="slovenia austria croatia italy germany netherlands spain switzerland" ;;
  1) NAMES="new-zealand" ;;
  2) NAMES="us" ;;
esac

# "-latest" keeps the match exact: --only us alone would also catch
# a[us]tria-latest.osm.pbf and race task 0 on the same cells.
for NAME in $NAMES; do
  python scripts/osm_build_store.py \
      --pbf "$PBF_DIR" --store "$STORE" --only "$NAME-latest" \
      --corpus /nonexistent-corpus-cells-cache-exists
done
