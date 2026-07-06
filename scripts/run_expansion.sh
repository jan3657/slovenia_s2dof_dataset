#!/usr/bin/env bash
# scripts/run_expansion.sh — overnight national expansion (urban + suburb + village).
# Phases (sequential; each resumable; every network stage hard-timeout-guarded so a dropped proxy
# connection can never hang the run): BUILD → COREG-REUSE → TEMPORAL(4 shards) → OSM.
# Re-running this script mops up any timed-out / failed cells (idempotent).
set -uo pipefail
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
source scripts/_env.sh

MAN=data/sat_data/slovenia_corpus/aoi_manifest_national.csv
OVN=data/sat_data/slovenia_corpus/overnight
W=4
TZ_NOW() { date '+%Y-%m-%d %H:%M:%S'; }

# comma-list of NEW cell names (priority-ordered) for the --cells stages
NEWCELLS=$(python - <<'PY'
import csv
print(",".join(r["name"] for r in csv.DictReader(open(
    "data/sat_data/slovenia_corpus/aoi_manifest_national.csv"))))
PY
)
NTOT=$(awk 'END{print NR-1}' "$MAN")

echo "===== EXPANSION START $(TZ_NOW)  ($NTOT new cells, workers=$W) ====="

echo "===== PHASE 1 BUILD $(TZ_NOW) ====="
python -m data.slovenia.drive_build --manifest "$MAN" --workers "$W" --cell-timeout 420
echo "PHASE 1 BUILD DONE $(TZ_NOW)  built nat npz: $(ls data/sat_data/slovenia_corpus/pairs/nat_*.npz 2>/dev/null | wc -l)"

echo "===== PHASE 2 COREG-REUSE $(TZ_NOW) ====="
python -m data.slovenia.coreg_reuse
echo "PHASE 2 COREG-REUSE DONE $(TZ_NOW)"

echo "===== PHASE 3 TEMPORAL (4 shards) $(TZ_NOW) ====="
pids=()
for k in 0 1 2 3; do
  python -m data.slovenia.enrich_temporal --drive --cells "$NEWCELLS" --shard "$k/4" \
         --cell-timeout 720 > "$OVN/temporal_shard_$k.log" 2>&1 &
  pids+=($!)
done
for p in "${pids[@]}"; do wait "$p"; done
echo "PHASE 3 TEMPORAL DONE $(TZ_NOW)"

echo "===== PHASE 4 OSM $(TZ_NOW) ====="
python -m data.slovenia.rasterize_osm --cells "$NEWCELLS"
echo "PHASE 4 OSM DONE $(TZ_NOW)"

# tallies for the wrap-up
python - <<'PY'
import json, numpy as np
from pathlib import Path
P=Path("data/sat_data/slovenia_corpus/pairs")
nat=[p for p in P.glob("nat_*.npz")]
b=c=t=o=0
for p in nat:
    f=set(np.load(p,allow_pickle=True).files)
    b+=1; c+="lr_coreg" in f; t+="lr_temporal" in f; o+="osm_raster" in f
print(f"EXPANSION TALLY: built={b} coreg={c} temporal={t} osm={o} (of {len(nat)} nat npz)")
PY
echo "===== EXPANSION COMPLETE $(TZ_NOW) ====="
