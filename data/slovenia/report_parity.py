"""
data/slovenia/report_parity.py
==============================
Which cells are missing which enrichment keys. This is the corpus-completeness check: the v6 expansion
shipped 173 cells that were coregistered and had synth/sv2 sidecars — so the manifest called them
`grade=fidelity` — while lacking `osm_raster` and `S_oracle_core` entirely. Nothing reported that,
because `grade` describes the coregistration lock, not enrichment coverage. Run this before declaring a
version frozen.

Reads only the zip central directory of each npz (`zipfile.namelist()`), never the arrays, and threads
the stat calls — a full 903-cell scan is seconds, versus minutes for `np.load(...).files` serially over
ceph.

    source scripts/_env.sh
    python -m data.slovenia.report_parity                    # whole corpus
    python -m data.slovenia.report_parity --cells a,b,c
    python -m data.slovenia.report_parity --json gaps.json   # machine-readable
    python -m data.slovenia.report_parity --require-complete  # exit 1 if any gap (for scripts/CI)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from data.slovenia.npz_io import pair_paths

log = logging.getLogger("report_parity")

# keys every finished cell must carry. hr_2.5/lr_coreg come from build+coreg; lr_temporal from
# enrich_temporal; osm_raster from rasterize_osm; S_oracle_core from pack_S.
REQUIRED = ["hr_2.5", "lr_coreg", "lr_temporal", "osm_raster", "S_oracle_core"]
# additive v5.1 sidecar species that should exist alongside each pair
SIDECARS = {"synth": ".synth.npz", "sv2": ".sv2.npz"}


def cell_keys(path: Path) -> set[str]:
    """Key names inside an npz, from its zip directory only (no array reads)."""
    try:
        with zipfile.ZipFile(path) as z:
            return {n[:-4] for n in z.namelist()}
    except Exception as e:                       # truncated/absent → report as empty, caller flags it
        log.warning("unreadable: %s (%r)", path.name, e)
        return set()


def scan(pairs_dir, cells=None, workers=32):
    paths = pair_paths(pairs_dir, cells)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        keysets = list(ex.map(cell_keys, paths))
    out = {}
    for p, ks in zip(paths, keysets):
        missing = [k for k in REQUIRED if k not in ks]
        missing += [f"{tag}_sidecar" for tag, suf in SIDECARS.items()
                    if not p.with_name(p.name[:-4] + suf).exists()]
        out[p.name[:-4]] = missing
    return out


def stale_temporal_meta(pairs_dir, cells=None):
    """Cells whose JSON sidecar advertises a temporal stack the npz does not actually contain.

    enrich_temporal writes the npz and the JSON sidecar separately. A process killed between the two
    (the --drive hard timeout does exactly this) leaves the sidecar claiming `temporal_schema` with a
    full frame count while the arrays never landed — so the manifest advertises temporal data that
    isn't there and a consumer filtering on `temporal_schema` gets a KeyError on `lr_temporal`.
    Found on exp_urban_044 during the v6 freeze.
    """
    bad = []
    for p in pair_paths(pairs_dir, cells):
        sc = p.with_suffix(".json")
        if not sc.exists():
            continue
        try:
            claims = bool(json.loads(sc.read_text()).get("temporal_schema"))
        except Exception:
            continue
        if claims and "lr_temporal" not in cell_keys(p):
            bad.append(p.name[:-4])
    return bad


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    gaps = scan(args.pairs, args.cells, args.workers)
    incomplete = {c: m for c, m in gaps.items() if m}

    per_key = Counter(k for m in gaps.values() for k in m)
    log.info("scanned %d cell(s): %d complete, %d incomplete",
             len(gaps), len(gaps) - len(incomplete), len(incomplete))
    if per_key:
        for k, n in per_key.most_common():
            examples = [c for c, m in incomplete.items() if k in m]
            # group the offenders by name prefix so "all 173 exp_*" reads as one fact, not 173
            pref = Counter(c.split("_")[0] for c in examples)
            log.info("  missing %-16s %4d  by prefix: %s  e.g. %s",
                     k, n, dict(pref), ", ".join(sorted(examples)[:3]))
    else:
        log.info("  full parity: every cell has %s + %s sidecars",
                 ", ".join(REQUIRED), "/".join(SIDECARS))

    stale = stale_temporal_meta(args.pairs, args.cells)
    if stale:
        log.error("STALE TEMPORAL META on %d cell(s) — sidecar claims temporal_schema but the npz has "
                  "no lr_temporal: %s", len(stale), stale)
        log.error("  fix: python -m data.slovenia.report_parity --clear-stale-temporal")
    if args.clear_stale_temporal and stale:
        pairs = Path(args.pairs)
        for c in stale:
            sc = pairs / f"{c}.json"
            m = json.loads(sc.read_text())
            for k in ("temporal_schema", "ablation_mode", "n_frames_valid", "n_burst_valid",
                      "n_seasonal_valid", "mean_frame_ncc", "n_anchor_fallback", "main_scene_id",
                      "main_source", "reference_date", "reference_date_precision"):
                m.pop(k, None)
            sc.write_text(json.dumps(m, indent=2))
            log.info("  cleared stale temporal meta: %s", c)
        log.info("re-run make_manifest so the manifest reflects this")

    if args.json:
        Path(args.json).write_text(json.dumps(
            {"required": REQUIRED, "sidecars": list(SIDECARS),
             "n_scanned": len(gaps), "n_incomplete": len(incomplete),
             "per_key": dict(per_key), "incomplete": incomplete}, indent=1))
        log.info("wrote %s", args.json)

    if args.require_complete and incomplete:
        log.error("--require-complete: %d cell(s) short of parity", len(incomplete))
        sys.exit(1)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--cells", default=None, help="comma-separated cell names (default: all)")
    p.add_argument("--json", default=None, help="also write the gap report here")
    p.add_argument("--workers", type=int, default=32)
    p.add_argument("--require-complete", dest="require_complete", action="store_true",
                   help="exit 1 if any cell is short of parity")
    p.add_argument("--clear-stale-temporal", dest="clear_stale_temporal", action="store_true",
                   help="strip temporal meta from sidecars whose npz has no lr_temporal")
    main(p.parse_args())
