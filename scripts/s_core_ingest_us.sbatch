#!/bin/bash
#SBATCH --job-name=osm_us_bands
#SBATCH --account=s26t09-02-users
#SBATCH --partition=cpu
#SBATCH --array=0-5
#SBATCH --nodes=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=110G
#SBATCH --time=10:00:00
#SBATCH --output=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_osm_us.out
#SBATCH --error=/ceph/hpc/data/s26t09-02-users/logs/%A_%a_osm_us.err

# US ingest, banded: one whole-US pass held ~300 GB of kept ways in RAM (the
# builder flushes once, at the end), so the US cell set is split into six
# disjoint longitude bands — osm_store_v2_us{0..5}, each with its own
# corpus_cells.json. Every task streams the same pbf but keeps only its
# band's cells: memory divides by ~6 and no two tasks ever write one cell
# file. The bands merge into osm_store_v2 afterwards by plain move.
set -euo pipefail
source /ceph/hpc/home/drolej/projects/semantic_conditioning/_env_vega.sh
cd "$AERIAL_PRODUCER"
export PYTHONUNBUFFERED=1

python scripts/osm_build_store.py \
    --pbf "$VEGA_DATA/corpus/osm_pbf" \
    --store "$VEGA_DATA/corpus/osm_store_v2_us$SLURM_ARRAY_TASK_ID" \
    --only us-latest \
    --corpus /nonexistent-corpus-cells-cache-exists
