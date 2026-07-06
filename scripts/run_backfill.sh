#!/usr/bin/env bash
# scripts/run_backfill.sh — finish the proxy-pending temporal stacks now that the S2 proxy is healthy.
# nat cells via the bounded mop-up + the 2 v1 stragglers + manifest refresh + final tally. Re-runnable.
set -uo pipefail
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
source scripts/_env.sh
echo "===== BACKFILL START $(date '+%H:%M:%S') ====="

echo "--- nat mop-up (bounded, 4 shards) ---"
bash scripts/run_mopup.sh 2 300

echo "--- v1 stragglers (kamnik_03, postojna_00) ---"
python -m data.slovenia.enrich_temporal --drive --cells kamnik_03,postojna_00 --cell-timeout 300

echo "--- refresh manifest (730 rows) ---"
python -m data.slovenia.make_manifest >/dev/null 2>&1 && echo "manifest refreshed"

echo "--- final temporal tally ---"
python - <<'PY'
import glob, numpy as np
allp=[p for p in glob.glob("data/sat_data/slovenia_corpus/pairs/*.npz")
      if "/anchor_" not in p and "__S_core_v0" not in p]
t=sum("lr_temporal" in np.load(p,allow_pickle=True).files for p in allp)
miss=[p.split("/")[-1][:-4] for p in allp if "lr_temporal" not in np.load(p,allow_pickle=True).files]
print(f"BACKFILL TALLY: temporal={t}/{len(allp)}  pending={len(miss)}")
if miss: print("STILL PENDING:", miss)
PY
echo "===== BACKFILL COMPLETE $(date '+%H:%M:%S') ====="
