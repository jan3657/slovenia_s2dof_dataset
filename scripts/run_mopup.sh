#!/usr/bin/env bash
# scripts/run_mopup.sh — BOUNDED, re-runnable temporal mop-up for cells that still lack lr_temporal.
# (Replaces an earlier version that used a 720 s timeout / self-relaunched — that just hammered a
# degraded proxy, timing out ~every cell.)
#
# Each invocation: up to MAXROUNDS rounds of 4 hard-timeout-guarded shards. cell-timeout 300 s: a
# healthy cell finishes <120 s, so 300 s fails FAST when the proxy is dropping COG range-requests
# (libcurl CPLE_AppDefined errors) instead of wasting 12 min/cell. enrich_temporal writes uncompressed
# + atomic (save_npz), so killing mid-write is safe. Remaining cells stay pending (recoverable on a
# later run when the network is healthy) and are listed in overnight/temporal_pending.json. NO infinite
# loop — runs at most MAXROUNDS rounds then exits.
#
#   ./scripts/run_mopup.sh [MAXROUNDS=2] [CELL_TIMEOUT=300]
set -uo pipefail
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
source scripts/_env.sh
OVN=data/sat_data/slovenia_corpus/overnight
MAXROUNDS=${1:-2}
CT=${2:-300}

recompute() {
  python - <<'PY'
import numpy as np, json
from data.slovenia.npz_io import pair_paths
# NOTE (2026-07-21 fix): plain nat_*.npz also matched the additive v5.1 sidecars
# (<cell>.sv2.npz / <cell>.synth.npz), which never contain lr_temporal — the old glob
# inflated "pending" to ~1255 and fed bogus cell names to enrich_temporal. pair_paths()
# centralizes the "main pair, not a sidecar species" rule.
miss=[p.name[:-4] for p in pair_paths("data/sat_data/slovenia_corpus/pairs")
      if "lr_temporal" not in np.load(p, allow_pickle=True).files]
json.dump(miss, open("data/sat_data/slovenia_corpus/overnight/temporal_pending.json", "w"))
print(len(miss))
PY
}

for r in $(seq 1 "$MAXROUNDS"); do
  N=$(recompute)
  echo "===== MOPUP round $r/$MAXROUNDS: $N pending ($(date '+%H:%M:%S')) ====="
  [ "$N" -eq 0 ] && { echo "MOPUP: all temporal done"; break; }
  CELLS=$(python -c "import json;print(','.join(json.load(open('$OVN/temporal_pending.json'))))")
  pids=()
  for k in 0 1 2 3; do
    python -m data.slovenia.enrich_temporal --drive --cells "$CELLS" --shard "$k/4" \
           --cell-timeout "$CT" > "$OVN/mopup_shard_$k.log" 2>&1 &
    pids+=($!)
  done
  for p in "${pids[@]}"; do wait "$p"; done
done

FINAL=$(recompute)
echo "===== MOPUP DONE: $FINAL still pending (recoverable on a later run) $(date '+%H:%M:%S') ====="
