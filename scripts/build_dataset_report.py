"""§15 integrity certification: DATASET_REPORT.json + DATASET_REPORT.md.

Each section runs independently and caches its result under
$VEGA_DATA/sidecars/_integrity/<section>.json, so the report can be
re-assembled cheaply while late sidecars (semantic_v1, s_core_v3) converge —
re-run only the sections whose inputs changed, then `assemble`.

    python scripts/build_dataset_report.py census stats assemble
    python scripts/build_dataset_report.py all          # everything

Sections: census, geometry, determinism, nonmutation, stats, assemble.
Everything is read-only on the export and on every sidecar payload.

The lr_synth determinism rebuild must run the builder AT THE PUBLISHED
SIDECAR'S VERSION: point LR_SYNTH_WORKTREE at a checkout of the last
lr_synth_v2.1 commit (b53ca2e), e.g.
``git worktree add /tmp/lr21 b53ca2e``. The builder's own load_params
version guard aborts loudly on a mismatched checkout.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars import contract, integrity_core as ic

CACHE = contract.SIDECAR_ROOT / "_integrity"
LR_WORKTREE = Path(os.environ.get(
    "LR_SYNTH_WORKTREE",
    Path.home() / "projects/worktrees/ds-lr-synth"))
SEMCOND_REPO = Path(os.environ.get(
    "SEMCOND_REPO", Path.home() / "projects/semantic_conditioning"))
GEOMETRY_SAMPLE_N = 100
DETERMINISM_N = 20
SAMPLE_SEED = 20260819


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _save(name: str, payload: dict) -> dict:
    payload = {"generated_utc": _now(), **payload}
    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / f"{name}.json").write_text(
        json.dumps(payload, indent=2, default=str))
    print(f"[{name}] cached -> {CACHE / f'{name}.json'}")
    return payload


def _load(name: str) -> dict:
    path = CACHE / f"{name}.json"
    if not path.exists():
        raise SystemExit(f"section '{name}' has not been run yet ({path})")
    return json.loads(path.read_text())


def _crop_ids() -> pd.Series:
    return pd.read_parquet(contract.EXPORT_ROOT / "metadata.parquet",
                           columns=["crop_id"]).crop_id


def _index_or_none(name: str) -> pd.DataFrame | None:
    p = contract.SIDECAR_ROOT / name / "index.parquet"
    return pd.read_parquet(p) if p.exists() else None


# ---------------------------------------------------------------------------
def section_census() -> dict:
    indexes = {name: _index_or_none(name) for name in ic.SIDECARS}
    rep = ic.unified_census(_crop_ids(), indexes)
    rep["index_mtimes_utc"] = {
        name: datetime.datetime.fromtimestamp(
            (contract.SIDECAR_ROOT / name / "index.parquet").stat().st_mtime,
            datetime.timezone.utc).isoformat()
        for name in ic.SIDECARS
        if (contract.SIDECAR_ROOT / name / "index.parquet").exists()}
    return _save("census", rep)


# ---------------------------------------------------------------------------
def _check_lr_geometry(row, results: list) -> None:
    p = contract.SIDECAR_ROOT / "lr_synth_v2/npz" / f"{row.crop_id}.npz"
    bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
    try:
        with np.load(p, allow_pickle=False) as z:
            t = z["transform_cond"].tolist()
            crs = str(z["crs"])
            shape = z["lr"].shape[-2:]
        if crs != row.crs:
            results.append({"crop_id": row.crop_id, "kind": "lr_synth",
                            "error": f"crs {crs} != HR {row.crs}"})
            return
        results.append({"crop_id": row.crop_id, "kind": "lr_synth",
                        "error_m": ic.hr_anchored_error_m(bbox, t, shape,
                                                          t[0])})
    except Exception as e:
        results.append({"crop_id": row.crop_id, "kind": "lr_synth",
                        "error": repr(e)})


def _check_s2_geometry(row, results: list) -> None:
    from pyproj import Transformer
    p = contract.SIDECAR_ROOT / "s2stack_v1/npz" / f"{row.crop_id}.npz"
    try:
        with np.load(p, allow_pickle=False) as z:
            grids = [(z["transform_10m"].tolist(), str(z["crs_10m"]),
                      z["coverage_10m"].shape[-2:], 10.0),
                     (z["transform_20m"].tolist(), str(z["crs_20m"]),
                      z["scl"].shape[-2:], 20.0)]
        for t, crs, shape, gsd in grids:
            tr = Transformer.from_crs(row.crs, crs, always_xy=True)
            corners = [tr.transform(x, y)
                       for x in (row.bbox_west, row.bbox_east)
                       for y in (row.bbox_south, row.bbox_north)]
            out = ic.native_grid_alignment(corners, t, shape,
                                           native_gsd_m=gsd)
            results.append({"crop_id": row.crop_id,
                            "kind": f"s2stack_{int(gsd)}m", **out})
    except Exception as e:
        results.append({"crop_id": row.crop_id, "kind": "s2stack",
                        "error": repr(e)})


def _check_score_geometry(row, index: pd.DataFrame, results: list) -> None:
    """s_core payloads carry no affine: they are rasterised directly onto
    the HR 1024²@1 m grid, so alignment is by construction and the
    verifiable property is exact HR-grid shape conformance. If a payload
    ever grows a transform key, measure it like the other anchored grids."""
    p = contract.SIDECAR_ROOT / "s_core_v3/npz" / f"{row.crop_id}.npz"
    bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
    try:
        with np.load(p, allow_pickle=False) as z:
            tkeys = [k for k in z.files if "transform" in k]
            if tkeys:
                t = z[tkeys[0]].tolist()
                crs = str(z["crs"]) if "crs" in z.files else row.crs
                shape = z["s_core"].shape[-2:]
                if crs != row.crs:
                    results.append({"crop_id": row.crop_id, "kind": "s_core",
                                    "error": f"crs {crs} != HR {row.crs}"})
                    return
                results.append({"crop_id": row.crop_id, "kind": "s_core",
                                "error_m": ic.hr_anchored_error_m(
                                    bbox, t, shape, t[0])})
                return
            shape = z["s_core"].shape
        if shape[-2:] != (ic.HR_SIZE_PX, ic.HR_SIZE_PX):
            results.append({"crop_id": row.crop_id, "kind": "s_core",
                            "error": f"shape {shape} not on HR grid"})
            return
        results.append({"crop_id": row.crop_id, "kind": "s_core",
                        "basis": "implicit_hr_grid_shape", "error_m": 0.0})
    except Exception as e:
        results.append({"crop_id": row.crop_id, "kind": "s_core",
                        "error": repr(e)})


def section_geometry() -> dict:
    meta = pd.read_parquet(contract.EXPORT_ROOT / "metadata.parquet")
    sample = ic.stratified_crop_sample(meta, GEOMETRY_SAMPLE_N,
                                       seed=SAMPLE_SEED)
    s2_index = _index_or_none("s2stack_v1")
    s2_ok = (set(s2_index[s2_index.status.isin(("ok", "degraded"))].crop_id)
             if s2_index is not None else set())
    lr_index = _index_or_none("lr_synth_v2")
    lr_ok = (set(lr_index[lr_index.status == "usable"].crop_id)
             if lr_index is not None else set())
    score_index = _index_or_none("s_core_v3")
    score_ok = (set(score_index[score_index.status == "usable"].crop_id)
                if score_index is not None else set())

    results: list[dict] = []
    for i, row in enumerate(sample.itertuples(index=False), 1):
        if row.crop_id in lr_ok:
            _check_lr_geometry(row, results)
        if row.crop_id in s2_ok:
            _check_s2_geometry(row, results)
        if row.crop_id in score_ok:
            _check_score_geometry(row, score_index, results)
        if i % 25 == 0:
            print(f"[geometry] {i}/{len(sample)} crops", flush=True)
    folded = ic.geometry_pass(results)
    folded.update({
        "sample_n": len(sample),
        "sample_seed": SAMPLE_SEED,
        "checked_by_kind": pd.Series([r["kind"] for r in results])
                             .value_counts().to_dict(),
        "s_core_included": score_index is not None,
        "s_core_basis": ("implicit_hr_grid_shape — payload stores no "
                         "affine; the raster is defined on the HR grid, so "
                         "the check verifies exact 1024² shape conformance"
                         if score_index is not None else None),
        "per_crop": results,
    })
    return _save("geometry", folded)


# ---------------------------------------------------------------------------
_LR_DRIVER = r"""
import inspect, json, sys, tempfile, shutil
from pathlib import Path
sys.path.insert(0, sys.argv[1])          # lr_synth checkout at the
import pandas as pd                      # published sidecar's version
from data.sidecars import contract, lr_synth_build

crop_ids = json.loads(sys.argv[2])
real_root = contract.SIDECAR_ROOT / "lr_synth_v2"
kwargs = {}
if "s2_root" in inspect.signature(lr_synth_build.build_shard).parameters:
    kwargs["s2_root"] = contract.SIDECAR_ROOT / "s2stack_v1"
with tempfile.TemporaryDirectory(dir=sys.argv[3]) as tmp:
    out_root = Path(tmp) / "lr_synth_v2"
    out_root.mkdir()
    shutil.copy(real_root / "degrade_params.json",
                out_root / "degrade_params.json")
    lr_synth_build.build_shard(
        contract.EXPORT_ROOT / "metadata.parquet", contract.EXPORT_ROOT,
        out_root, shard=0, num_shards=1, crop_ids=crop_ids, log_every=0,
        **kwargs)
    shard = pd.read_parquet(out_root / "index_shards/shard_0000.parquet")
    print(json.dumps({"rebuilt": dict(zip(shard.crop_id, shard.checksum)),
                      "statuses": dict(zip(shard.crop_id, shard.status))}))
"""

_SEM_DRIVER = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])          # semantic_conditioning repo
import pandas as pd
from scripts.sidecars import build_semantic_v1 as b

crop_ids = set(json.loads(sys.argv[2]))
out = Path(sys.argv[3])                   # $VEGA_DATA/sidecars/semantic_v1
raw_root = out / "observer_raw"
manifest = b.load_manifest(raw_root / "manifest.jsonl")
sc = b.load_contract()
crops = sc.load_crops(b.DEFAULT_METADATA)
config_digest = b._sha256(json.dumps(b.build_config(),
                                     sort_keys=True).encode())
results = {}
for row in crops[crops.crop_id.isin(crop_ids)].to_dict("records"):
    crop_id = row["crop_id"]
    subset = {k: row.get(k) for k in b.ROW_FIELDS}
    enr = b.DEFAULT_ENRICHMENT / f"{crop_id}.json"
    dem = b.DEFAULT_DEM / f"{crop_id}.json"
    proposal_sha = manifest.get(("proposals", crop_id))
    verification_sha = manifest.get(("verification", crop_id))
    task = {"row": subset, "ref_date": row["ref_date"].isoformat(),
            "ref_is_fallback": bool(row["ref_date_is_fallback"]),
            "enrichment": enr if enr.exists() else None,
            "dem": dem if dem.exists() else None,
            "proposal": (raw_root / "proposals" / f"{crop_id}.json"
                         if proposal_sha else None),
            "verification": (raw_root / "verification" / f"{crop_id}.json"
                             if verification_sha else None),
            "fingerprint": "rederive"}
    index_row, captions_row = b.build_crop(task)
    results[crop_id] = {
        "record_sha256": index_row["record_sha256"],
        "semantic_hash": index_row["semantic_hash"],
        "status": index_row["status"],
        "caption_hr_t5": captions_row["caption_hr_t5"],
        "caption_deploy_t5": captions_row["caption_deploy_t5"],
    }
print(json.dumps(results))
"""


def _run_driver(code: str, argv: list[str]) -> dict:
    proc = subprocess.run([sys.executable, "-c", code, *argv],
                          capture_output=True, text=True, timeout=3600,
                          cwd=tempfile.gettempdir())
    if proc.returncode != 0:
        raise RuntimeError(f"driver failed:\n{proc.stderr[-3000:]}")
    return json.loads(proc.stdout.splitlines()[-1])


def section_determinism() -> dict:
    scratch = os.environ.get("TMPDIR", tempfile.gettempdir())

    lr_index = _index_or_none("lr_synth_v2")
    lr_usable = lr_index[lr_index.status == "usable"]
    lr_sample = lr_usable.sample(DETERMINISM_N, random_state=SAMPLE_SEED)
    lr_expect = dict(zip(lr_sample.crop_id, lr_sample.checksum))
    print(f"[determinism] rebuilding {len(lr_expect)} lr_synth payloads "
          f"(worktree {LR_WORKTREE})", flush=True)
    lr_out = _run_driver(_LR_DRIVER, [str(LR_WORKTREE),
                                      json.dumps(sorted(lr_expect)), scratch])
    lr_match = {c: lr_out["rebuilt"].get(c) == lr_expect[c]
                for c in lr_expect}

    sem_index = _index_or_none("semantic_v1")
    sem_usable = sem_index[sem_index.status == "usable"]
    sem_sample = sem_usable.sample(min(DETERMINISM_N, len(sem_usable)),
                                   random_state=SAMPLE_SEED)
    sem_expect = sem_sample.set_index("crop_id")
    captions = pd.read_parquet(
        contract.SIDECAR_ROOT / "semantic_v1/captions.parquet"
    ).set_index("crop_id")
    print(f"[determinism] re-deriving {len(sem_expect)} semantic records "
          f"(repo {SEMCOND_REPO})", flush=True)
    sem_out = _run_driver(_SEM_DRIVER, [
        str(SEMCOND_REPO), json.dumps(sorted(sem_expect.index)),
        str(contract.SIDECAR_ROOT / "semantic_v1")])
    sem_match = {}
    for crop_id, exp in sem_expect.iterrows():
        got = sem_out.get(crop_id, {})
        sem_match[crop_id] = (
            got.get("record_sha256") == exp["record_sha256"]
            and got.get("semantic_hash") == exp["semantic_hash"]
            and got.get("caption_hr_t5")
                == captions.loc[crop_id, "caption_hr_t5"]
            and got.get("caption_deploy_t5")
                == captions.loc[crop_id, "caption_deploy_t5"])

    out = {
        "sample_seed": SAMPLE_SEED,
        "lr_synth": {
            "n_checked": len(lr_match),
            "n_match": sum(lr_match.values()),
            "mismatches": sorted(c for c, ok in lr_match.items() if not ok),
            "method": "build_shard(crop_ids=...) into scratch via "
                      "ds/lr-synth worktree; sha256 of rebuilt NPZ vs index "
                      "checksum",
        },
        "semantic": {
            "n_checked": len(sem_match),
            "n_match": sum(sem_match.values()),
            "mismatches": sorted(c for c, ok in sem_match.items() if not ok),
            "method": "build_crop() re-derivation from observer_raw + "
                      "enrichment inputs; record_sha256, semantic_hash and "
                      "both T5 captions vs published parquets",
        },
    }
    out["pass"] = (out["lr_synth"]["n_checked"] > 0
                   and out["semantic"]["n_checked"] > 0
                   and not out["lr_synth"]["mismatches"]
                   and not out["semantic"]["mismatches"])
    return _save("determinism", out)


# ---------------------------------------------------------------------------
def section_nonmutation() -> dict:
    from scripts.manifest_sd35_v1 import scan_pngs
    man_dir = contract.SIDECAR_ROOT / "sd35_v1_manifest"
    recorded = pd.read_parquet(man_dir / "png_manifest.parquet")
    summary = json.loads((man_dir / "manifest.json").read_text())

    print("[nonmutation] rescanning PNG tree", flush=True)
    current = pd.DataFrame(scan_pngs(contract.EXPORT_ROOT))
    rec = set(map(tuple, recorded[["path", "bytes"]].itertuples(index=False)))
    cur = set(map(tuple, current[["path", "bytes"]].itertuples(index=False)))
    gone, new = sorted(rec - cur), sorted(cur - rec)

    checks = {"png_set_identical": not gone and not new}
    for name, want in summary["file_sha256"].items():
        checks[f"sha256_{name}"] = (
            contract.sha256_file(contract.EXPORT_ROOT / name) == want)
    ok = all(checks.values())
    detail = (f"{len(cur)} PNGs match the 2026-08-18 manifest "
              f"(paths+sizes) and all {len(summary['file_sha256'])} "
              "frozen-file checksums reproduce" if ok else
              f"MUTATION SUSPECTED: {len(gone)} missing/changed, "
              f"{len(new)} new/changed PNGs; checks={checks}")
    return _save("nonmutation", {
        "pass": ok, "detail": detail, "checks": checks,
        "n_png": len(cur),
        "changed_sample": [p for p, _ in gone[:5]] + [p for p, _ in new[:5]],
        "manifest_generated_utc": summary["generated_utc"]})


# ---------------------------------------------------------------------------
def section_stats() -> dict:
    stats: dict = {"per_sidecar": {}}
    for name in ic.SIDECARS:
        df = _index_or_none(name)
        if df is None:
            stats["per_sidecar"][name] = {"present": False}
            continue
        spec = ic.SIDECARS[name]
        entry = {"present": True,
                 "status_counts": df.status.value_counts().to_dict(),
                 "reason_counts": df[df.status.isin(("rejected", "missing"))]
                 [spec["reason_col"]].fillna("").value_counts().to_dict()}
        if name == "dem_v1":
            u = df[df.status == "usable"]
            entry["terrain_class_counts"] = \
                u.terrain_class.value_counts().to_dict()
            entry["slope_p50_deg_p50"] = float(u.slope_p50_deg.median())
        if name == "screen_v1":
            entry["n_flagged"] = int(df.flagged.sum())
        if name == "s2stack_v1":
            ok = df[df.status.isin(("ok", "degraded"))]
            stats["s2_ok_rate"] = float(
                (df.status == "ok").sum() / len(df))
            entry["valid_frame_count_p50"] = \
                float(ok.valid_frame_count.median())
            entry["change_suspect_rate"] = float(ok.change_suspect.mean())
        if name == "qc_hr_assisted_v1":
            u = df[df.status == "usable"]
            entry["abs_shift_m_p50"] = float(u.abs_shift_m.median())
            entry["abs_shift_m_p90"] = float(u.abs_shift_m.quantile(0.9))
            entry["evaluation_only"] = True
        if name == "semantic_v1":
            u = df[df.status == "usable"]
            entry["usable_fraction"] = round(len(u) / len(df), 4)
            entry["n_facts_confirmed_mean"] = (
                float(u.n_facts_confirmed.mean()) if len(u) else None)
        stats["per_sidecar"][name] = entry

    cap_path = contract.SIDECAR_ROOT / "semantic_v1/captions.parquet"
    if cap_path.exists():
        cap = pd.read_parquet(cap_path)
        stats["captions"] = {
            "n_rows": len(cap),
            "n_over_budget": int((~cap.within_budget).sum()),
            "n_rule_violations": int((cap.rule_violations != "[]").sum()),
            "max_tokens": {
                c: int(cap[c].max()) for c in cap.columns
                if c.endswith(("tokens_clip", "tokens_t5"))},
            "limits": {"clip": 77, "t5": 154},
            "policy_versions":
                cap.caption_policy_version.value_counts().to_dict(),
        }
    return _save("stats", stats)


# ---------------------------------------------------------------------------
def section_assemble() -> dict:
    census = _load("census")
    geometry = _load("geometry")
    determinism = _load("determinism")
    nonmutation = _load("nonmutation")
    stats = _load("stats")
    gates = ic.evaluate_gates(census, geometry, determinism, nonmutation,
                              stats)
    geometry_slim = {k: v for k, v in geometry.items() if k != "per_crop"}
    report = {
        "generated_utc": _now(),
        "spec": "dataset_spec_v4.md §15",
        "corpus": str(contract.EXPORT_ROOT),
        "certified": gates["certified"],
        "gates": gates,
        "census": census,
        "geometry": geometry_slim,
        "determinism": determinism,
        "nonmutation": nonmutation,
        "stats": stats,
        "section_generated_utc": {
            s: _load(s)["generated_utc"]
            for s in ("census", "geometry", "determinism", "nonmutation",
                      "stats")},
    }
    out_json = contract.SIDECAR_ROOT / "DATASET_REPORT.json"
    out_md = contract.SIDECAR_ROOT / "DATASET_REPORT.md"
    out_json.write_text(json.dumps(report, indent=2, default=str))
    out_md.write_text(ic.render_markdown(report))
    print(f"[assemble] certified={gates['certified']} -> {out_json}")
    for name, g in gates.items():
        if name != "certified":
            print(f"  {'PASS' if g['pass'] else 'FAIL'}  {name}: {g['detail']}")
    return report


SECTIONS = {"census": section_census, "geometry": section_geometry,
            "determinism": section_determinism,
            "nonmutation": section_nonmutation, "stats": section_stats,
            "assemble": section_assemble}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("sections", nargs="+",
                    choices=[*SECTIONS, "all"],
                    help="sections to (re)run, in order")
    args = ap.parse_args()
    names = list(SECTIONS) if "all" in args.sections else args.sections
    report = None
    for name in names:
        report = SECTIONS[name]()
    if report is not None and "certified" in report:
        return 0 if report["certified"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
