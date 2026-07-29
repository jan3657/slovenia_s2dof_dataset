#!/usr/bin/env bash
# scripts/finalize_expansion.sh — bring newly built cells to full parity with the rest of the corpus.
#
# Run AFTER the temporal mop-up completes: both this and run_mopup.sh rewrite the same main npz in
# place, so they must NOT overlap.
#
# PARITY for a cell = lr_coreg + lr_temporal + osm_raster + S_oracle_core + split/quarantine stamped
# + a manifest row. Every step below is idempotent (each skips cells that already carry its key), so
# re-running is safe and costs only the scan.
#
#   ./scripts/finalize_expansion.sh                          # every cell missing anything
#   ./scripts/finalize_expansion.sh exp_urban_00,exp_tail_01  # explicit cell list
#
# HISTORY (2026-07-29): this script previously derived its cell list from `glob(pairs/nat_*.npz)`, which
# (a) missed all 173 exp_* cells of the v6 expansion entirely — so it silently finalized nothing, leaving
# them with no osm_raster and no S_oracle_core — and (b) also matched the additive v5.1 sidecars
# (<cell>.sv2.npz / <cell>.synth.npz), the same bug class fixed in coregister_pairs.py and run_mopup.sh.
# Cell discovery now goes through npz_io.pair_paths(), the single place that rule lives. Steps 1 and 2
# (OSM + S_oracle_core) are new here; they had been run by hand for earlier batches.
set -uo pipefail
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
source scripts/_env.sh

CELLS_ARG=${1:-}

echo "===== FINALIZE START $(date '+%Y-%m-%d %H:%M:%S') ====="

# Target cells: an explicit list if given, else every main pair npz. Sidecar species are excluded by
# pair_paths, so no glob here can pick up a .sv2/.synth/__S_core_v0 file.
CELLS=$(CELLS_ARG="$CELLS_ARG" python - <<'PY'
import os
from data.slovenia.npz_io import pair_paths
arg = os.environ.get("CELLS_ARG") or None
print(",".join(p.name[:-4] for p in pair_paths("data/sat_data/slovenia_corpus/pairs", arg)))
PY
)
echo "target cells: $(awk -F, '{print NF}' <<<"$CELLS")"

echo "=== 0) parity gaps before ==="
python -m data.slovenia.report_parity --cells "$CELLS"

echo "=== 1) osm_raster (v1 structural prior, from the local Geofabrik cache) ==="
python -m data.slovenia.rasterize_osm --cells "$CELLS" --workers 6

echo "=== 2) S_oracle_core (oracle structure label; needs osm_raster from step 1) ==="
python -m data.structure.pack_S --cells "$CELLS"

echo "=== 3) stamp split + quarantine/misreg defaults (granule-level; rule in stamp_split.py) ==="
python -m data.slovenia.stamp_split

echo "=== 4) refresh manifest (all cells) ==="
python -m data.slovenia.make_manifest

echo "=== 5) parity gaps after ==="
python -m data.slovenia.report_parity --cells "$CELLS"

echo "===== FINALIZE COMPLETE $(date '+%Y-%m-%d %H:%M:%S') ====="
