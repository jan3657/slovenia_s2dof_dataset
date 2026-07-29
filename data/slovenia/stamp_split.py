"""
data/slovenia/stamp_split.py
============================
Stamp `split` (+ default `quarantine`/`misreg_flag`) onto the per-cell JSON sidecars, which are what
make_manifest reads. This CODIFIES a rule that was previously applied by an ad-hoc uncommitted command:
`split=excluded_expansion` existed on 37 cells but the string appeared nowhere in the repo, so the split
provenance of the v6 expansion was unreproducible. Do not hand-stamp splits again — change this file.

THE RULE
--------
The split is **granule-level**, never cell-level: every cell inheriting the split of its MGRS granule is
what keeps a val/test tile from sharing a Sentinel-2 scene (and therefore an anchor solution, a cloud
state, and overlapping pixels) with a train tile. `overnight/task2_split.json:granule_assignment` is the
frozen granule→split map and is the source of truth.

  1. FROZEN MEMBERSHIP. Cells already in the frozen reference manifest (`--frozen`, default
     manifest_v5.1.csv) keep the split they were released with. Re-deriving them is a no-op here; the
     point of naming them is that a later granule re-assignment must never silently move a released
     val/test cell.
  2. NEW CELLS IN A TRAIN GRANULE  → `train`.
  3. NEW CELLS IN A VAL/TEST GRANULE → `excluded_expansion`.

Rule 3 is the non-obvious one. A cell built after val/test were frozen cannot be *added* to val or test
without changing what those splits mean (published numbers stop being comparable), and it cannot go to
train either, because its granule is held out — that is precisely the leak the granule-level split
exists to prevent. So it is built, kept, and excluded from all three splits: honest, and cheaper than
deleting imagery we may want when the splits are next re-cut from scratch.

Consequence worth stating in the dataset card: expansion grows **train only**. v6 added 136 usable cells
to train and 37 `excluded_expansion`; val/test stayed at 73/187.

    source scripts/_env.sh
    python -m data.slovenia.stamp_split --check     # report, write nothing
    python -m data.slovenia.stamp_split             # stamp where different
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
from collections import Counter
from pathlib import Path

log = logging.getLogger("stamp_split")

EXCLUDED = "excluded_expansion"


def load_granule_map(path) -> dict[str, str]:
    return json.loads(Path(path).read_text())["granule_assignment"]


def load_frozen(path) -> dict[str, str]:
    """name → split from a released manifest (frozen membership; empty dict if absent)."""
    p = Path(path)
    if not p.exists():
        log.warning("frozen reference manifest absent: %s (treating every cell as new)", p)
        return {}
    with p.open() as fh:
        return {r["name"]: r["split"] for r in csv.DictReader(fh) if r.get("split")}


def split_for(name: str, mgrs: str | None, granules: dict[str, str], frozen: dict[str, str]) -> str | None:
    """Resolve a cell's split under the rule above. None = undecidable (no granule)."""
    if name in frozen:
        return frozen[name]                       # rule 1: released split stands
    if not mgrs or mgrs not in granules:
        return None
    return granules[mgrs] if granules[mgrs] == "train" else EXCLUDED   # rules 2 + 3


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pairs = Path(args.pairs)
    granules = load_granule_map(args.granules)
    frozen = load_frozen(args.frozen)
    log.info("granule map: %s", granules)
    log.info("frozen membership: %d cells from %s", len(frozen), args.frozen)

    sidecars = [j for j in sorted(pairs.glob("*.json"))
                if "coreg" not in j.name and "anchor_" not in j.name
                and not j.stem.endswith("__S_core_v0")]

    counts, changed, undecided, unchanged = Counter(), [], [], 0
    for j in sidecars:
        m = json.loads(j.read_text())
        name = m.get("name")
        if not name:
            continue
        s = split_for(name, m.get("mgrs_tile"), granules, frozen)
        if s is None:
            undecided.append(name); continue
        counts[s] += 1
        # quarantine/misreg default to False so the manifest carries booleans, not blanks — the 173
        # expansion cells were left blank by the interrupted finalize.
        want = {"split": s, "quarantine": m.get("quarantine", False) or False,
                "misreg_flag": m.get("misreg_flag", False) or False}
        if all(m.get(k) == v for k, v in want.items()):
            unchanged += 1
            continue
        changed.append((name, m.get("split"), s))
        if not args.check:
            m.update(want)
            j.write_text(json.dumps(m, indent=2))

    log.info("resolved splits: %s (total %d)", dict(counts), sum(counts.values()))
    log.info("unchanged=%d  changed=%d  undecidable=%d", unchanged, len(changed), len(undecided))
    for name, was, now in changed[:20]:
        log.info("  %s: %r → %r", name, was, now)
    if len(changed) > 20:
        log.info("  ... and %d more", len(changed) - 20)
    if undecided:
        log.warning("no granule for %d cell(s): %s", len(undecided), undecided[:10])
    if args.check and changed:
        log.warning("--check: %d sidecar(s) would change (nothing written)", len(changed))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--granules", default="data/sat_data/slovenia_corpus/overnight/task2_split.json")
    p.add_argument("--frozen", default="data/sat_data/slovenia_corpus/manifest_v5.1.csv",
                   help="released manifest whose splits are frozen membership (rule 1)")
    p.add_argument("--check", action="store_true", help="report only; write nothing")
    main(p.parse_args())
