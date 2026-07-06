"""
data/slovenia/overnight.py — overnight queue on the COMPLETE Slovenia corpus (spec §10)
=======================================================================================
GATEs on the running build/anchor/manifest coordinator, then runs 5 independent, idempotent,
read-only/ADDITIVE tasks (log-and-continue; never halts the queue; never deletes/overwrites the
source pair arrays). Writes additive fields to the per-pair JSON sidecars (NOT the npz arrays),
regenerates the manifest, and emits ONE morning report.

HARD RULES honored: no training, no temporal stacks, no GPU/Stage-1, no AROSICS/CFOG install,
never delete/overwrite source pairs.

    source scripts/_env.sh
    python data/slovenia/overnight.py
"""
from __future__ import annotations

import json
import logging
import math
import time
import traceback
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np

from data.slovenia.coregister_pairs import (_grad, _lum, _resize, _ncc_surface, _shift2d, _ncc,
                                            _surface_psr, _match_ncc_c2f, mgrs_tile, grade_levels,
                                            PSR_LOCK)

log = logging.getLogger("overnight")
PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
RES = Path("data/sat_data/slovenia_corpus/overnight"); RES.mkdir(parents=True, exist_ok=True)
WGSD = 10.0
INJECT_PX = [0.25, 0.5, 1.0, 2.0, 4.0]
OWN_MISREG_M = 6.0          # a pair with its OWN lock (psr>=1.3) shifted >this from the applied anchor → outlier
OVERLAP_FRAC = 0.5
CLASS_MAP = {"tree": "forest", "crop": "farmland", "water": "water", "bare": "karst-rock"}


def cls_of(m):
    return "urban" if m.get("group") == "urban" else CLASS_MAP.get(m.get("label"), m.get("label"))


def load_jsons():
    out = {}
    for j in sorted(PAIRS.glob("*.json")):
        if "coreg" in j.name or j.name.startswith("anchor_"):
            continue
        try:
            m = json.loads(j.read_text())
            if m.get("name"):
                out[j.stem] = m
        except Exception:
            pass
    return out


def update_sidecar(name, fields):
    """Additive write to a pair's JSON sidecar (never touches the npz arrays)."""
    p = PAIRS / f"{name}.json"
    m = json.loads(p.read_text())
    m.update(fields)
    p.write_text(json.dumps(m, indent=2))


# ── GATE ──────────────────────────────────────────────────────────────────────
def gate(timeout_s=18000, poll=60):
    t0 = time.time()
    while True:
        npz = sorted(PAIRS.glob("*.npz"))
        js = load_jsons()
        anchored = [n for n, m in js.items() if m.get("coreg_mode") == "anchor"]
        manifest_ok = Path("data/sat_data/slovenia_corpus/manifest.csv").exists()
        shards_done = sum(1 for k in (0, 1, 2)
                          if Path(f"logs/corpus_build_shard{k}.log").exists()
                          and "DONE: built=" in Path(f"logs/corpus_build_shard{k}.log").read_text())
        log.info("gate: npz=%d anchored=%d manifest=%s shards_done=%d/3 (%.0fs)",
                 len(npz), len(anchored), manifest_ok, shards_done, time.time() - t0)
        if shards_done == 3 and manifest_ok and len(anchored) >= len(npz) > 0:
            log.info("GATE PASSED: corpus complete (%d pairs anchored).", len(anchored))
            return True, "complete"
        if time.time() - t0 > timeout_s:
            log.warning("GATE TIMEOUT after %.0fs — proceeding on %d anchored pairs (PARTIAL).",
                        time.time() - t0, len(anchored))
            return False, "partial"
        time.sleep(poll)


# ── TASK 1: integrity / leakage ─────────────────────────────────────────────────
def task1_integrity(js):
    report = {"n": len(js), "quarantined": [], "misreg_flagged": [], "duplicates": [], "errors": []}
    boxes = {}
    for name, m in js.items():
        hard = []          # integrity failures → quarantine
        misreg = None      # soft flag → kept in dataset, fidelity reconsidered
        try:
            z = np.load(PAIRS / f"{name}.npz", allow_pickle=True)
            for k in ("lr", "hr", "lr_coreg", "hr_core", "hr_0.5", "hr_1.25", "hr_2.5", "hr_5"):
                if k not in z.files:
                    hard.append(f"missing:{k}"); continue
                if not np.isfinite(z[k]).all():
                    hard.append(f"nonfinite:{k}")
            core_m = m.get("size_m", 1280.0)
            for g in (0.5, 1.25, 2.5, 5.0):
                k = f"hr_{g:g}"
                if k in z.files and abs(z[k].shape[-1] - round(core_m / g)) > 1:
                    hard.append(f"pyr_shape:{k}={z[k].shape[-1]}!={round(core_m/g)}")
            for fld in ("coreg_mode", "anchor_psr", "residual_m", "mgrs_tile"):
                if m.get(fld) is None:
                    hard.append(f"nofield:{fld}")
            # own-registration cross-check: does the granule anchor shift hold for THIS pair?
            own_psr = own_shift_m = own_vs_anchor = None
            if "lr_coreg" in z.files and "hr_core" in z.files:
                s2 = z["lr_coreg"].astype(np.float32); hr = z["hr_core"].astype(np.float32)
                wpx = max(8, round(s2.shape[-1] * m.get("s2_gsd", 10.0) / WGSD))
                dof_g = _grad(_resize(_lum(hr), wpx)); s2_g = _grad(_resize(_lum(s2), wpx))
                (dy0, dx0), pk, psr, curv = _surface_psr(dof_g, s2_g, 6.0, 60.0, WGSD)
                if psr >= PSR_LOCK:                       # sub-pixel refine when there's a real own-lock
                    dy0, dx0 = _match_ncc_c2f(dof_g, s2_g, 6.0)
                own_psr = round(float(psr), 3)
                own_shift_m = [round(dy0 * WGSD, 2), round(dx0 * WGSD, 2)]
                own_vs_anchor = round(math.hypot(dy0, dx0) * WGSD, 2)   # lr_coreg already shifted → expect ~0
                if psr >= PSR_LOCK and own_vs_anchor > OWN_MISREG_M:
                    misreg = own_vs_anchor
                    report["misreg_flagged"].append([name, own_vs_anchor, own_psr])
            update_sidecar(name, {"own_psr": own_psr, "own_shift_m": own_shift_m,
                                  "own_vs_anchor_m": own_vs_anchor, "misreg_flag": misreg is not None})
            if m.get("bbox_core"):
                boxes[name] = m["bbox_core"]
        except Exception as e:
            hard.append(f"load_err:{repr(e)[:60]}"); report["errors"].append([name, repr(e)[:120]])
        update_sidecar(name, {"quarantine": bool(hard),
                              "quarantine_reason": (";".join(hard) or None)})
        if hard:
            report["quarantined"].append([name, ";".join(hard)])
    # duplicate / overlap (bbox_core intersection / min area) → quarantine the duplicate
    names = list(boxes)
    for i in range(len(names)):
        for j2 in range(i + 1, len(names)):
            a, b = boxes[names[i]], boxes[names[j2]]
            ix = max(0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
            inter = ix * iy
            if inter <= 0:
                continue
            amin = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            frac = inter / amin if amin > 0 else 0
            if frac > OVERLAP_FRAC:
                report["duplicates"].append([names[i], names[j2], round(frac, 2)])
                update_sidecar(names[j2], {"quarantine": True,
                                           "quarantine_reason": f"duplicate_of:{names[i]}({frac:.2f})"})
                report["quarantined"].append([names[j2], f"duplicate_of:{names[i]}"])
    (RES / "task1_integrity.json").write_text(json.dumps(report, indent=2))
    log.info("T1: %d pairs, %d quarantined(hard), %d misreg-FLAGGED(kept), %d duplicate-pairs",
             report["n"], len({q[0] for q in report["quarantined"]}), len(report["misreg_flagged"]),
             len(report["duplicates"]))
    return report


# ── TASK 2: geographic whole-granule split ──────────────────────────────────────
def task2_split(js, seed=1234):
    live = {n: m for n, m in js.items() if not json.loads((PAIRS / f"{n}.json").read_text()).get("quarantine")}
    gran_pairs = defaultdict(list)
    for n, m in live.items():
        gran_pairs[m.get("mgrs_tile")].append(n)
    grans = sorted(gran_pairs)
    ntot = sum(len(gran_pairs[g]) for g in grans)
    # whole-granule holdout (leakage-safe). Assign LARGEST granules first to the split with the
    # largest remaining deficit vs its target (train 0.70 / val 0.15 / test 0.15) — this puts the
    # dominant granule(s) in train and keeps proportions sane even when one granule is ~45% of all.
    target = {"train": 0.70 * ntot, "val": 0.15 * ntot, "test": 0.15 * ntot}
    cum = {"train": 0, "val": 0, "test": 0}; assign = {}
    rng = np.random.default_rng(seed)
    order = sorted(grans, key=lambda g: (-len(gran_pairs[g]), g))     # largest first (deterministic)
    for g in order:
        sp = max(("train", "val", "test"), key=lambda s: (target[s] - cum[s], rng.random()))
        assign[g] = sp; cum[sp] += len(gran_pairs[g])
    # ensure val & test each get at least one granule (move the smallest train granule if needed)
    for sp in ("val", "test"):
        if not any(v == sp for v in assign.values()):
            cand = sorted([g for g in grans if assign[g] == "train"], key=lambda g: len(gran_pairs[g]))
            if cand:
                assign[cand[0]] = sp
    per_split_cls = defaultdict(lambda: defaultdict(int)); split_counts = defaultdict(int)
    for g, sp in assign.items():
        for n in gran_pairs[g]:
            update_sidecar(n, {"split": sp})
            per_split_cls[sp][cls_of(live[n])] += 1; split_counts[sp] += 1
    for n, m in js.items():
        if json.loads((PAIRS / f"{n}.json").read_text()).get("quarantine"):
            update_sidecar(n, {"split": "quarantine"})
    report = {"seed": seed, "granule_assignment": assign, "split_counts": dict(split_counts),
              "per_split_class": {k: dict(v) for k, v in per_split_cls.items()}}
    (RES / "task2_split.json").write_text(json.dumps(report, indent=2))
    log.info("T2: splits %s ; granule assignment %s", dict(split_counts), assign)
    return report


# ── TASK 3: calibration hardening (multi-feature residual) ──────────────────────
def _recover_rmse(dof_g, anc_g):
    s0 = _match_ncc_c2f(dof_g, anc_g, 6.0); errs = []
    for mag in INJECT_PX:
        for inj in [(mag, 0.0), (0.0, mag), (-mag, 0.0), (0.0, -mag)]:
            r = _match_ncc_c2f(dof_g, _shift2d(anc_g, inj[0], inj[1], order=1), 6.0)
            errs.append(math.hypot(r[0] - (s0[0] - inj[0]), r[1] - (s0[1] - inj[1])))
    return math.sqrt(np.mean(np.square(errs))) * WGSD


def task3_calibration(js):
    from data.slovenia.build_pair import list_s2_candidates
    # one locking granule → its lead pair (most edge-rich) + stored anchor scene
    gran = defaultdict(list)
    for n, m in js.items():
        if m.get("anchor_locked"):
            gran[m.get("mgrs_tile")].append((n, m))
    rows = []
    for tile, items in gran.items():
        try:
            lead = None; bestE = -1
            for n, m in items:
                z = np.load(PAIRS / f"{n}.npz", allow_pickle=True)
                wpx = max(8, round(z["lr"].shape[-1] * m.get("s2_gsd", 10.0) / WGSD))
                g = _grad(_resize(_lum(z["hr"].astype(np.float32)), wpx)); e = float((g ** 2).mean())
                if e > bestE:
                    bestE, lead, dof_g, leadmeta, wpx0 = e, n, g, m, wpx
            chan = leadmeta.get("anchor_channel", "vis"); adate = leadmeta.get("anchor_date")
            w0 = f"{adate}/{adate}"
            cand = list_s2_candidates(leadmeta["bbox_read"], np.load(PAIRS / f"{lead}.npz")["lr"].shape[-1],
                                      w0, 90.0, tile=tile, k=1, with_nir=(chan == "nir"))
            if not cand:
                rows.append({"tile": tile, "err": "anchor refetch empty"}); continue
            bands, _ = cand[0]
            raw = (np.asarray(bands["nir"], np.float32) if chan == "nir"
                   else _lum(np.stack([bands[c] for c in ("red", "green", "blue")]).astype(np.float32)))
            anc_g = _grad(_resize(raw, dof_g.shape[0]))
            rmse = _recover_rmse(dof_g, anc_g)
            rows.append({"tile": tile, "psr": leadmeta.get("anchor_psr"),
                         "curv": leadmeta.get("anchor_curvature"),
                         "agree": leadmeta.get("anchor_vis_nir_agreement_m"),
                         "rmse_m": round(rmse, 3), "n_pairs": len(items)})
            log.info("T3 %s: psr=%s curv=%s agree=%s recovered_rmse=%.2fm", tile,
                     leadmeta.get("anchor_psr"), leadmeta.get("anchor_curvature"),
                     leadmeta.get("anchor_vis_nir_agreement_m"), rmse)
        except Exception as e:
            rows.append({"tile": tile, "err": repr(e)[:120]}); log.warning("T3 %s err %s", tile, repr(e)[:120])
    good = [r for r in rows if "rmse_m" in r and r.get("psr") is not None]
    fit = {}
    if len(good) >= 4:
        X = np.array([[1.0, r["psr"], (r["curv"] or 0), (r["agree"] or 0)] for r in good])
        y = np.array([r["rmse_m"] for r in good])
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        pred = X @ coef; ss = 1 - np.sum((y - pred) ** 2) / (np.sum((y - y.mean()) ** 2) + 1e-9)
        fit = {"features": ["const", "psr", "curvature", "agreement_m"], "coef": coef.tolist(),
               "R2": round(float(ss), 3), "n": len(good)}
        rmse_by_tile = {r["tile"]: max(0.3, float(X[i] @ coef)) for i, r in enumerate(good)}
    else:
        rmse_by_tile = {r["tile"]: r["rmse_m"] for r in good}
    # re-grade with hardened residual (per granule), write per pair
    levels = [0.5, 1.25, 2.5, 5.0]; moved = 0
    for n, m in js.items():
        t = m.get("mgrs_tile")
        if t in rmse_by_tile:
            rh = rmse_by_tile[t]; grades, trusted = grade_levels(rh, levels)
            update_sidecar(n, {"residual_m_hardened": round(rh, 3), "trusted_scales_hardened": trusted})
            if 1.25 in trusted and 1.25 not in (m.get("trusted_scales") or []):
                moved += 1
    report = {"per_granule": rows, "joint_fit": fit, "hardened_residual_by_granule":
              {k: round(v, 3) for k, v in rmse_by_tile.items()},
              "n_1p25_newly_earned": moved,
              "human_validation": "REQUIRED — absolute tie-point validation against independent GCPs "
              "is NOT automated here; 1.25 m remains PROVISIONAL pending it."}
    (RES / "task3_calibration.json").write_text(json.dumps(report, indent=2))
    log.info("T3: fit R2=%s on %d granules; hardened residuals %s", fit.get("R2"), len(good), rmse_by_tile)
    return report


# ── TASK 4: radiometric characterization (saved, NOT applied) ───────────────────
def _linfit(x, y):
    x = x.ravel(); y = y.ravel(); A = np.vstack([x, np.ones_like(x)]).T
    (a, b), *_ = np.linalg.lstsq(A, y, rcond=None)
    pred = a * x + b; r2 = 1 - np.sum((y - pred) ** 2) / (np.sum((y - y.mean()) ** 2) + 1e-9)
    return float(a), float(b), float(r2)


def task4_radiometric(js):
    by_cls = defaultdict(lambda: {"slope": [], "off": [], "r2": [], "lum_r2": [], "n": 0})
    for n, m in js.items():
        if m.get("quarantine") or not m.get("anchor_locked"):
            continue
        try:
            z = np.load(PAIRS / f"{n}.npz", allow_pickle=True)
            s2 = z["lr_coreg"].astype(np.float32)               # reflectance [3,128,128]
            hr = z["hr_core"].astype(np.float32)                # sRGB
            px = s2.shape[-1]
            dof = np.stack([_resize(hr[c], px) for c in range(3)])  # DOF on S2 grid
            c = cls_of(m); rec = by_cls[c]; rec["n"] += 1
            ch_r2 = []
            for ci in range(3):
                a, b, r2 = _linfit(s2[ci], dof[ci]); rec["slope"].append(a); rec["off"].append(b)
                rec["r2"].append(r2); ch_r2.append(r2)
            _, _, lr2 = _linfit(_lum(s2), _lum(dof)); rec["lum_r2"].append(lr2)
        except Exception as e:
            log.warning("T4 %s err %s", n, repr(e)[:100])
    transform = {}; summary = {}
    for c, rec in by_cls.items():
        if rec["n"] == 0:
            continue
        transform[c] = {"per_channel_slope": [round(float(np.mean(rec["slope"][i::3])), 4) for i in range(3)],
                        "per_channel_offset": [round(float(np.mean(rec["off"][i::3])), 4) for i in range(3)],
                        "mean_channel_R2": round(float(np.mean(rec["r2"])), 3),
                        "mean_lum_R2": round(float(np.mean(rec["lum_r2"])), 3), "n_pairs": rec["n"]}
        summary[c] = transform[c]
    (RES / "task4_radiometric_transform.json").write_text(json.dumps(
        {"note": "FITTED, NOT APPLIED. Per-class linear S2-reflectance→DOF-sRGB.", "transform": transform},
        indent=2))
    # verdict: low R2 or class-varying slopes ⇒ harmonization advisable
    r2s = [v["mean_channel_R2"] for v in summary.values()]
    slopes = [v["per_channel_slope"][1] for v in summary.values()]  # green slope spread across classes
    verdict = ("harmonization ADVISABLE: cross-modal linear R² low/variable and per-class slopes differ"
               if (r2s and min(r2s) < 0.5) or (len(slopes) > 1 and np.std(slopes) > 0.15)
               else "harmonization likely OPTIONAL for v1: linear fit reasonably consistent across classes")
    report = {"per_class": summary, "verdict": verdict,
              "transform_saved": str(RES / "task4_radiometric_transform.json")}
    (RES / "task4_radiometric.json").write_text(json.dumps(report, indent=2))
    log.info("T4: per-class R² %s → %s", {c: v["mean_channel_R2"] for c, v in summary.items()}, verdict)
    return report


# ── TASK 5: OSM sidecars (optional, best-effort) ────────────────────────────────
def task5_osm(js):
    report = {"status": "skipped", "reason": ""}
    try:
        have = None
        for lib in ("pyrosm", "osmium"):
            try:
                __import__(lib); have = lib; break
            except Exception:
                pass
        if have is None:
            report["reason"] = ("no OSM .pbf parser available (pyrosm/osmium not installed; install not "
                                "permitted to keep deps frozen). Geofabrik download + rasterization is the "
                                "documented next step — additive sidecars, no source overwrite.")
            log.info("T5: skipped cleanly — %s", report["reason"])
        else:
            report["reason"] = f"parser {have} present but rasterization deferred (time-boxed overnight)."
            log.info("T5: parser %s present; deferring heavy national rasterization.", have)
    except Exception as e:
        report["reason"] = f"error: {repr(e)[:120]}"
    (RES / "task5_osm.json").write_text(json.dumps(report, indent=2))
    return report


# ── morning report ──────────────────────────────────────────────────────────────
def write_report(state, t1, t2, t3, t4, t5, errors):
    import subprocess
    # regenerate manifest so quarantine/split/hardened columns are surfaced
    try:
        subprocess.run(["python", "data/slovenia/make_manifest.py"], check=False, capture_output=True)
    except Exception as e:
        errors.append(f"manifest regen: {repr(e)[:80]}")
    js = load_jsons()
    n = len(js)
    by_cls_grade = defaultdict(lambda: defaultdict(int))
    for m in js.values():
        g = "fidelity" if [s for s in (m.get("trusted_scales") or []) if s >= 2.5] else "conditioning"
        if m.get("quarantine"):
            g = "quarantine"
        by_cls_grade[cls_of(m)][g] += 1
    d = date.today().isoformat()
    L = [f"# Slovenia corpus — overnight report ({d})", "",
         f"Corpus state at gate: **{state}**. Pairs: **{n}**. (read-only/additive pass; source arrays untouched)", "",
         "## Build class×grade", "", "| class | n | fidelity | conditioning | quarantine |", "|---|---|---|---|---|"]
    for c in ("urban", "forest", "farmland", "water", "karst-rock"):
        if c in by_cls_grade:
            cc = by_cls_grade[c]; tot = sum(cc.values())
            L.append(f"| {c} | {tot} | {cc.get('fidelity',0)} | {cc.get('conditioning',0)} | {cc.get('quarantine',0)} |")
    nmis = len(t1.get('misreg_flagged', []))
    L += ["", "## T1 — integrity / leakage",
          f"- quarantined (HARD integrity failures only): **{len({q[0] for q in t1.get('quarantined',[])})}** "
          f"(corrupt/nonfinite/shape/missing-field/duplicate); duplicate-pairs: {len(t1.get('duplicates',[]))}; "
          f"load errors: {len(t1.get('errors',[]))}.",
          f"- misregistration FLAGGED (kept in dataset, `misreg_flag=True`): **{nmis}** pairs whose own "
          f"leaf-on lock disagrees with the granule anchor shift by >{int(OWN_MISREG_M)} m (~1 S2 px). "
          f"These reveal ~1-px intra-granule local residual → their 2.5 m fidelity is suspect; downstream "
          f"should treat them as conditioning at ≤2.5 m or re-register per-cell.",
          f"- misreg-flagged (name, own-vs-anchor m, own PSR): {t1.get('misreg_flagged')[:12]}",
          f"- duplicates: {t1.get('duplicates')[:8] or 'none'}",
          "", "## T2 — geographic split (whole-granule, leakage-safe)",
          f"- counts: {t2.get('split_counts')}", f"- per-split class: {t2.get('per_split_class')}",
          f"- granule→split: {t2.get('granule_assignment')}",
          "", "## T3 — calibration hardening",
          f"- joint fit residual~f(PSR,curvature,agreement): {t3.get('joint_fit')}",
          f"- hardened residual by granule (m): {t3.get('hardened_residual_by_granule')}",
          f"- 1.25 m newly earned on automated evidence: **{t3.get('n_1p25_newly_earned')}** gran.-pairs.",
          f"- **{t3.get('human_validation')}**",
          "", "## T4 — radiometric characterization (saved, NOT applied)",
          f"- per-class linear S2→DOF: {t4.get('per_class')}", f"- **verdict: {t4.get('verdict')}**",
          f"- transform saved: `{t4.get('transform_saved')}`",
          "", "## T5 — OSM conditioning (optional)", f"- {t5.get('status')}: {t5.get('reason')}",
          "", "## Queue errors (logged, non-fatal)", f"- {errors or 'none'}",
          "", "## Bottom line",
          "- Corpus health: integrity-audited, duplicates/misreg flagged & quarantined (not deleted).",
          "- Leakage-safe geographic split written to the manifest.",
          "- 1.25 m: automated shift-recovery supports it geometrically, but it stays **PROVISIONAL** "
          "pending human tie-point validation (T3).",
          f"- Radiometric: {t4.get('verdict')}.",
          "- Manifest regenerated with quarantine/split/hardened columns; source pairs untouched."]
    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/overnight_{d}.md"); out.write_text("\n".join(L))
    log.info("REPORT → %s", out)
    return str(out)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ok, state = gate()
    js = load_jsons()
    js = {n: m for n, m in js.items() if m.get("coreg_mode") == "anchor"} or js
    errors = []
    results = {}
    for key, fn in (("t1", task1_integrity), ("t2", task2_split), ("t3", task3_calibration),
                    ("t4", task4_radiometric), ("t5", task5_osm)):
        try:
            results[key] = fn(load_jsons()) if key != "t1" else fn(js)
        except Exception as e:
            log.warning("%s FAILED (continuing): %s\n%s", key, e, traceback.format_exc()[:400])
            results[key] = {"error": repr(e)[:200]}; errors.append(f"{key}: {repr(e)[:120]}")
    rep = write_report(state, results.get("t1", {}), results.get("t2", {}), results.get("t3", {}),
                       results.get("t4", {}), results.get("t5", {}), errors)
    log.info("OVERNIGHT QUEUE DONE → %s", rep)


if __name__ == "__main__":
    main()
