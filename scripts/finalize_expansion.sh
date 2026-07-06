#!/usr/bin/env bash
# scripts/finalize_expansion.sh — run AFTER the temporal mop-up completes (writes corpus npz +
# sidecars, so must NOT overlap mop-up). Brings the 610 new cells to full parity with the 128
# originals: pack S_oracle_core (uncompressed), stamp geographic split, refresh the manifest.
set -uo pipefail
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
source scripts/_env.sh
ROOT=data/sat_data/slovenia_corpus

# built new cells only (glob actual npz — 8 manifest cells were cloudy/seam skips with no npz)
NEW=$(python -c "import glob;print(','.join(sorted(p.split('/')[-1][:-4] for p in glob.glob('$ROOT/pairs/nat_*.npz'))))")

echo "===== FINALIZE START $(date '+%H:%M:%S') ====="

echo "=== 1) pack S_oracle_core (oracle structure label, uncompressed) ==="
python -m data.structure.pack_S --cells "$NEW"

echo "=== 2) stamp geographic split on new-cell sidecars (granule-level; existing 128 untouched) ==="
python - <<'PY'
import json, glob
from collections import Counter
from pathlib import Path
P = Path("data/sat_data/slovenia_corpus/pairs")
ga = json.load(open("data/sat_data/slovenia_corpus/overnight/task2_split.json"))["granule_assignment"]
n = 0; c = Counter(); warn = 0
for j in sorted(P.glob("nat_*.json")):
    m = json.loads(j.read_text())
    s = ga.get(m.get("mgrs_tile"))
    if s is None:
        warn += 1; continue
    m["split"] = s
    m.setdefault("quarantine", False); m.setdefault("misreg_flag", False)
    j.write_text(json.dumps(m, indent=2)); n += 1; c[s] += 1
print(f"split stamped on {n} new sidecars: {dict(c)}  (no-granule warnings: {warn})")
PY

echo "=== 3) refresh manifest (all 730 cells) ==="
python -m data.slovenia.make_manifest

echo "=== 4) final corpus tally ==="
python - <<'PY'
import glob, json, numpy as np
from collections import Counter
P = "data/sat_data/slovenia_corpus/pairs"
allp = [p for p in glob.glob(P+"/*.npz") if "/anchor_" not in p and "__S_core_v0" not in p]
nat = [p for p in allp if "/nat_" in p]
def has(p, k): return k in np.load(p, allow_pickle=True).files
keys = ("lr_coreg","lr_temporal","osm_raster","S_oracle_core")
tot = {k: sum(has(p,k) for p in allp) for k in keys}
natt = {k: sum(has(p,k) for p in nat) for k in keys}
print(f"TOTAL pairs: {len(allp)}  (existing {len(allp)-len(nat)} + new {len(nat)})")
print(f"  full corpus coverage: {tot}")
print(f"  new-cell coverage:    {natt}")
print(f"  footprint: {len(allp)*1.6384:.0f} km^2")
PY
echo "===== FINALIZE COMPLETE $(date '+%H:%M:%S') ====="
