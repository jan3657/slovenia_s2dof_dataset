"""
data/slovenia/freeze_release.py
==============================
Produce the release artifacts for a corpus version: the frozen manifest copy, the sha256 checksum list,
VERSION, and dataset_version.json (counts + integrity rollup).

WHY THIS EXISTS. Through v5.1 this was "step 4: release artifacts (this build step)" in PROVENANCE — done
by hand. That is how v6 came to be built but never declared: 903 cells sat on disk while VERSION said
5.1, dataset_version.json counted 730, and every doc quoted 730, so a consumer following the contract
would silently have used 730 of 903 cells. Freezing a version is now one reproducible command.

Checksum scope follows v5.1 exactly: the `lr_synth` sidecars (the thing consumers actually load and the
only artifact claimed byte-stable) plus the small metadata artifacts. Main `pairs/<cell>.npz` are NOT
checksummed — they are rewritten in place by every additive enrichment stage (osm_raster, S_oracle_core,
lr_temporal), so a main-npz hash would be invalidated by design. The frozen S_struct v2.1 sidecars have
their own baseline in logs/sv2_baseline_sha256.txt and are counted here but not re-hashed.

    source scripts/_env.sh
    python -m data.slovenia.freeze_release --version 6.0 --dry-run   # report, write nothing
    python -m data.slovenia.freeze_release --version 6.0
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import shutil
from collections import Counter
from datetime import date
from pathlib import Path

from data.slovenia.npz_io import pair_paths

log = logging.getLogger("freeze_release")

# artifacts hashed alongside the synth sidecars (skipped with a warning if absent)
ARTIFACTS = ["metadata/dof_metadata_percell.json", "metadata/dof_join_qc.json",
             "metadata/dof_dates_national.csv", "noise/s2_noise_calib_v1.json",
             "harmonization/dof2s2_global_v1.json"]


def sha256(path: Path, buf=1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(buf), b""):
            h.update(chunk)
    return h.hexdigest()


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = Path(args.root)
    pairs = root / "pairs"
    V = args.version
    dry = args.dry_run

    # ── inventory ────────────────────────────────────────────────────────────────────────────────
    mains = pair_paths(pairs)
    synth = sorted(p for p in pairs.glob("*.synth.npz"))
    sv2 = sorted(p for p in pairs.glob("*.sv2.npz"))
    with (root / "manifest.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    splits = Counter(r["split"] for r in rows)
    # Date quality comes from the join output, NOT the manifest — `manifest.csv` has no
    # hr_acquisition_date_quality column (it lives in the synth sidecar meta and in this file).
    percell = root / "metadata" / "dof_metadata_percell.json"
    if percell.exists():
        cells = json.loads(percell.read_text()).get("cells", {})
        quality = Counter(c.get("reference_date_precision") or "unknown" for c in cells.values())
    else:
        log.warning("no %s — date-quality counts will be empty", percell)
        quality = Counter()
    log.info("mains=%d synth=%d sv2=%d manifest_rows=%d", len(mains), len(synth), len(sv2), len(rows))
    log.info("splits=%s", dict(splits))

    names = {p.name[:-4] for p in mains}
    if {r["name"] for r in rows} != names:
        raise SystemExit(f"manifest/disk mismatch: {len(rows)} rows vs {len(names)} mains — run make_manifest")
    if len(synth) != len(mains):
        log.warning("synth sidecars %d != mains %d", len(synth), len(mains))

    # ── enrichment coverage ──────────────────────────────────────────────────────────────────────
    # Recorded in the release metadata because "how many tiles are actually complete" is exactly the
    # question v6 got wrong: `grade=fidelity` describes the coreg lock, so 173 cells looked finished
    # while missing osm_raster and S_oracle_core outright.
    from data.slovenia.report_parity import REQUIRED, scan
    gaps = scan(pairs)
    coverage = {k: len(mains) - sum(1 for m in gaps.values() if k in m) for k in REQUIRED}
    coverage["complete_cells"] = sum(1 for m in gaps.values() if not m)
    log.info("coverage=%s of %d", coverage, len(mains))

    # ── frozen manifest copy ─────────────────────────────────────────────────────────────────────
    for ext in ("csv", "parquet"):
        src, dst = root / f"manifest.{ext}", root / f"manifest_v{V}.{ext}"
        if not src.exists():
            log.warning("no manifest.%s to freeze", ext); continue
        log.info("freeze %s → %s%s", src.name, dst.name, " (dry-run)" if dry else "")
        if not dry:
            shutil.copy2(src, dst)

    # ── checksums ────────────────────────────────────────────────────────────────────────────────
    targets = list(synth) + [root / f"manifest_v{V}.csv"]
    for rel in ARTIFACTS:
        p = root / rel
        if p.exists():
            targets.append(p)
        else:
            log.warning("artifact absent, not checksummed: %s", rel)
    if dry:
        targets = [t for t in targets if t.exists()]
    log.info("hashing %d file(s) ...", len(targets))
    lines = [f"{sha256(t)}  {t.relative_to(root).as_posix()}" for t in targets]
    body = "\n".join(lines) + "\n"
    rollup = hashlib.sha256(body.encode()).hexdigest()
    ck = root / f"CHECKSUMS_v{V}.sha256"
    log.info("%s: %d entries, rollup=%s%s", ck.name, len(lines), rollup[:16], " (dry-run)" if dry else "")
    if not dry:
        ck.write_text(body)

    # ── VERSION + dataset_version.json ───────────────────────────────────────────────────────────
    prev = {}
    dvp = root / "dataset_version.json"
    if dvp.exists():
        prev = json.loads(dvp.read_text())
    dv = {
        "dataset_version": V,
        "schema_version": args.schema_version,
        "release_date": args.release_date or date.today().isoformat(),
        "name": prev.get("name", "Slovenia Sentinel-2 -> DOF super-resolution corpus"),
        "summary": args.summary or prev.get("summary", ""),
        "counts": {
            "main_npz": len(mains),
            "synth_sidecars": len(synth),
            "sv2_sidecars": len(sv2),
            "manifest_tiles": len(rows),
            "exact_sheet_date": quality.get("exact_sheet_date", 0),
            "year_fallback": quality.get("year_fallback", 0),
            "splits": dict(splits),
        },
        "footprint_km2": round(len(mains) * 1.28 * 1.28, 1),
        "coverage": coverage,
        "noise_model": prev.get("noise_model", {}),
        "date_join": prev.get("date_join", {}),
        "nir": prev.get("nir", {}),
        "artifacts": [f"manifest_v{V}.csv", f"manifest_v{V}.parquet", f"CHECKSUMS_v{V}.sha256"] + ARTIFACTS,
        "checksums_rollup_sha256": rollup,
        "checksums_scope": "lr_synth sidecars + metadata artifacts (main npz excluded: rewritten in "
                           "place by additive enrichment; sv2 baseline in logs/sv2_baseline_sha256.txt)",
        "docs": prev.get("docs", []),
    }
    log.info("dataset_version.json counts=%s footprint=%s km2", dv["counts"], dv["footprint_km2"])
    if not dry:
        dvp.write_text(json.dumps(dv, indent=2) + "\n")
        (root / "VERSION").write_text(V + "\n")
        log.info("wrote VERSION=%s and dataset_version.json", V)
    else:
        log.info("dry-run: VERSION/dataset_version.json not written")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--root", default="data/sat_data/slovenia_corpus")
    p.add_argument("--version", required=True, help="e.g. 6.0")
    p.add_argument("--schema-version", dest="schema_version", type=int, default=5)
    p.add_argument("--release-date", dest="release_date", default=None)
    p.add_argument("--summary", default=None)
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    main(p.parse_args())
