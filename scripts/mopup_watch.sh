#!/usr/bin/env bash
# scripts/mopup_watch.sh — proxy-gated, bounded auto-retry for the temporal mop-up.
# The 63 remaining cells fail only because the proxy is currently dropping COG range-requests
# (libcurl CPLE_AppDefined response_code=0). It was healthy overnight. So: each cycle, cheaply PROBE
# one pending cell (150 s); if it enriches, the proxy is healthy → run the bounded mop-up; otherwise
# sleep 1 h and retry. Bounded to 24 cycles (≈ one night) then stops, leaving any genuinely
# unrecoverable cells in overnight/temporal_pending.json. Safe to kill: pkill -f mopup_watch.
set -uo pipefail
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
source scripts/_env.sh
OVN=data/sat_data/slovenia_corpus/overnight

pending_count() {
  python - <<'PY'
import glob, numpy as np, json
miss=[p.split("/")[-1][:-4] for p in glob.glob("data/sat_data/slovenia_corpus/pairs/nat_*.npz")
      if "lr_temporal" not in np.load(p, allow_pickle=True).files]
json.dump(miss, open("data/sat_data/slovenia_corpus/overnight/temporal_pending.json", "w"))
print(len(miss))
PY
}
has_temporal() {  # $1 = cell name → exit 0 if it now has lr_temporal
  python -c "import numpy as np,sys;sys.exit(0 if 'lr_temporal' in np.load('data/sat_data/slovenia_corpus/pairs/$1.npz',allow_pickle=True).files else 1)" 2>/dev/null
}

for attempt in $(seq 1 24); do
  N=$(pending_count)
  echo "[$(date '+%F %H:%M:%S')] cycle $attempt/24: $N pending"
  [ "$N" -eq 0 ] && { echo "[$(date '+%F %H:%M:%S')] ALL TEMPORAL DONE"; break; }
  PROBE=$(python -c "import json;d=json.load(open('$OVN/temporal_pending.json'));print(d[($attempt-1)%len(d)])")
  echo "[$(date '+%F %H:%M:%S')] probing $PROBE (150 s) ..."
  timeout 220 python -m data.slovenia.enrich_temporal --drive --cells "$PROBE" --cell-timeout 150 >/dev/null 2>&1 || true
  if has_temporal "$PROBE"; then
    echo "[$(date '+%F %H:%M:%S')] proxy HEALTHY → bounded mop-up (4 rounds)"
    bash scripts/run_mopup.sh 4 300
  else
    echo "[$(date '+%F %H:%M:%S')] proxy DEGRADED → sleep 3600 s"
    sleep 3600
  fi
done
echo "[$(date '+%F %H:%M:%S')] mopup_watch finished; final pending=$(pending_count)"
