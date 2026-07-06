"""
data/slovenia/enrich_temporal.py
================================
Stage that adds the v4 multi-temporal Sentinel-2 stack to each pairs/<cell>.npz — ADDITIVELY and
NON-DESTRUCTIVELY (existing arrays lr/lr_nir/lr_coreg/lr_nir_coreg/hr/hr_* keep their contents
byte-identical; only NEW keys + extended meta are added). See docs/plans/slovenia_multitemporal_s2_plan.md.

Design (locked with user):
  • Everything is pinned to the cell's CAS cycle YEAR (default 2024). The "main" frame = the legacy
    summer main if it lies in the CAS year (it does for the whole current corpus), else re-picked to the
    nearest-clear acquisition in the CAS year. precision stays year_fallback (no day-level DOF date).
  • Burst window is centred on the MAIN frame's real summer date.
  • Per-frame sub-pixel refine vs an HR gradient reference (reuses coregister_pairs machinery), with
    granule-anchor shift as QC fallback. Method per frame stored as an integer enum code.

Legacy main keys are NEVER overwritten unless --update_legacy_main (default False).

    source scripts/_env.sh && python -m data.slovenia.enrich_temporal --cells ljubljana_00,tail_tree_00 --force
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from data.slovenia.coregister_pairs import (load_pair, working_features, measure_anchor_shift,  # noqa: E402
                                            _shift2d, _ncc, _grad, _resize, _lum, mgrs_tile)
from data.slovenia.s2_temporal import select_burst, select_seasonal_medoids, read_s2_frame, _search, _dt  # noqa: E402
from data.slovenia.npz_io import save_npz  # noqa: E402
from data.slovenia.temporal_config import (TemporalConfig, classify_scl, METHOD_CODES, QUALITY_COLS,  # noqa: E402
                                           SEASONS, SCENE_ID_DTYPE, ROLE_BURST)

log = logging.getLogger("enrich_temporal")


# ── main-frame determination (legacy vs CAS-year re-pick) ────────────────────
def get_main_frame(bbox_read, s2_px, tile, legacy_id, legacy_date, cas_year, cfg):
    """Return (frame, source, burst_center_date). Main = legacy if legacy in CAS year, else nearest-clear
    in CAS year."""
    if legacy_date is not None and legacy_date.year == cas_year:
        win = f"{date(cas_year,1,1).isoformat()}/{date(cas_year,12,31).isoformat()}"
        items = _search(bbox_read, tile, win, cfg.repick_cloud_lt)
        match = [it for it in items if it.id == legacy_id]
        if match:
            return read_s2_frame(match[0], bbox_read, s2_px, cfg), "legacy", legacy_date
        items = sorted([it for it in items], key=lambda it: (abs((_dt(it) - legacy_date).days),
                                                             it.properties.get("eo:cloud_cover", 99), it.id))
        if items:
            fr = read_s2_frame(items[0], bbox_read, s2_px, cfg)
            return fr, "legacy_nearest", fr["datetime"]
        raise RuntimeError("no items in CAS year for legacy main")
    # legacy in a different year → re-pick to CAS year campaign
    mm, dd = cfg.campaign_center_md
    ref = date(cas_year, mm, dd)
    win = f"{date(cas_year,5,1).isoformat()}/{date(cas_year,9,30).isoformat()}"
    items = sorted(_search(bbox_read, tile, win, cfg.repick_cloud_lt),
                   key=lambda it: (abs((_dt(it) - ref).days), it.properties.get("eo:cloud_cover", 99), it.id))
    if not items:
        raise RuntimeError("no clear CAS-year summer items to re-pick main")
    fr = read_s2_frame(items[0], bbox_read, s2_px, cfg)
    return fr, "repick_cas_year", fr["datetime"]


# ── per-frame registration (refine vs HR gradient ref; anchor fallback) ──────
def _vis_rgb(frame, cfg):
    """[3,s2,s2] float RGB in [0,1] (R=B04,G=B03,B=B02) for the gradient registration feature."""
    r = frame["bands"]["B04"].astype(np.float32) / cfg.reflectance_scale
    g = frame["bands"]["B03"].astype(np.float32) / cfg.reflectance_scale
    b = frame["bands"]["B02"].astype(np.float32) / cfg.reflectance_scale
    return np.stack([r, g, b])


def register_frame(frame, dof_g, wpx, margin_px, anchor_shift_px, cfg):
    """Estimate + QC the sub-pixel shift for one frame. Returns (dy,dx in s2px, method_code, psr, ncc)."""
    s2_vis_g = _grad(_resize(_lum(_vis_rgb(frame, cfg)), wpx))
    max_px = min(cfg.reg_max_shift_px, float(margin_px))
    (dy, dx), peak, psr, locked, curv = measure_anchor_shift(dof_g, s2_vis_g, max_px, cfg.diag_range_m, cfg.working_gsd)
    ncc = _ncc(dof_g, _shift2d(s2_vis_g, dy, dx, order=1))
    accept = (locked and psr >= cfg.reg_psr_min and ncc >= cfg.reg_ncc_min
              and math.hypot(dy, dx) <= margin_px + 1e-6)
    if accept and anchor_shift_px is not None:
        disagree_m = math.hypot(dy - anchor_shift_px[0], dx - anchor_shift_px[1]) * cfg.working_gsd
        if disagree_m > cfg.reg_neighbor_disagree_m:
            accept = False                      # per-frame estimate disagrees with granule prior → suspect
    if accept:
        return (dy, dx), METHOD_CODES["per_frame_refine"], psr, ncc
    if anchor_shift_px is not None:
        return anchor_shift_px, METHOD_CODES["anchor_fallback"], psr, ncc
    return (0.0, 0.0), METHOD_CODES["unshifted"], psr, ncc


def apply_shift(frame, dy, dx, margin_px, cfg):
    """Apply (clamped) shift to all bands (cubic) + SCL (nearest), crop margin → core arrays.
    Returns (bands_core {B:[h,w] uint16}, scl_core [h,w] uint8)."""
    ady = max(-margin_px, min(margin_px, dy)) if margin_px else 0.0
    adx = max(-margin_px, min(margin_px, dx)) if margin_px else 0.0
    s = slice(margin_px, None) if margin_px == 0 else slice(margin_px, -margin_px)
    bands_core = {}
    for b, arr in frame["bands"].items():
        sh = _shift2d(arr.astype(np.float32), ady, adx, order=3)
        bands_core[b] = np.clip(sh[s, s], 0, 65535).astype(np.uint16)
    scl_sh = _shift2d(frame["scl"].astype(np.float32), ady, adx, order=0)
    scl_core = np.clip(scl_sh[s, s], 0, 255).astype(np.uint8)
    return bands_core, scl_core, (ady, adx)


# ── assemble + write ─────────────────────────────────────────────────────────
def _doy_sin_cos(d: date):
    ang = 2 * math.pi * d.timetuple().tm_yday / 365.25
    return [math.sin(ang), math.cos(ang)]


def build_slots(cfg, main_frame, burst_others, seasonal):
    """Ordered (role_code, frame_or_None) list of length T."""
    slots = []
    burst = ([main_frame] + list(burst_others))[:cfg.burst_n] if cfg.burst_n else []
    for i in range(cfg.burst_n):
        slots.append((ROLE_BURST[i], burst[i] if i < len(burst) else None))
    if cfg.use_seasonal is True:
        for role, _name, _mr in SEASONS:
            slots.append((role, seasonal.get(role)))
    elif cfg.use_seasonal == "monthly":
        raise NotImplementedError("ablation E (monthly) not in v0; flip ablation in temporal_config")
    return slots


def enrich_cell(path: Path, ref_rec: dict, cfg: TemporalConfig, args):
    z, meta = load_pair(path)
    name = meta["name"]
    bbox_read = meta["bbox_read"]
    s2_px = z["lr"].shape[-1]
    margin_px = int(meta.get("margin_s2px", 0))
    s2_gsd = meta.get("s2_gsd", 10.0); dof_gsd = meta.get("dof_gsd", 0.5)
    tile = meta.get("mgrs_tile") or meta.get("granule")
    legacy_id = meta.get("s2_scene_id")
    legacy_date = date.fromisoformat(meta["s2_datetime"][:10]) if meta.get("s2_datetime") else None
    cas_year = int(str(ref_rec.get("cas_cycle", f"fallback_{cfg.default_dof_year}")).split("_")[-1]) \
        if ref_rec else cfg.default_dof_year

    # HR gradient reference (once) + granule anchor shift (fallback)
    dof_g, _vis, _nir, read_m, wpx = working_features(z, meta, cfg.working_gsd)
    anchor_shift_px = None
    ap = path.parent / f"anchor_{tile}.coreg.json"
    if ap.exists():
        sm = json.loads(ap.read_text()).get("shift_m") or [0.0, 0.0]
        anchor_shift_px = (sm[0] / s2_gsd, sm[1] / s2_gsd)

    # main + burst + seasonal selection (pinned to CAS year)
    main_frame, main_src, burst_center = get_main_frame(bbox_read, s2_px, tile, legacy_id, legacy_date, cas_year, cfg)
    burst_others = []
    if cfg.burst_n > 1:
        burst_others = select_burst(bbox_read, s2_px, tile, burst_center, cfg,
                                    exclude_dates={main_frame["datetime"]})[:cfg.burst_n - 1]
    seasonal = select_seasonal_medoids(bbox_read, s2_px, tile, cas_year, cfg, SEASONS) if cfg.use_seasonal is True else {}
    slots = build_slots(cfg, main_frame, burst_others, seasonal)

    T, C, H, W = cfg.T, cfg.C, cfg.H, cfg.W
    Q = len(QUALITY_COLS)
    lr_temporal = np.zeros((T, C, H, W), np.uint16)
    lr_valid = np.zeros((T, H, W), np.uint8)
    lr_loose = np.zeros((T, H, W), np.uint8)
    lr_frame_valid = np.zeros(T, np.uint8)
    lr_role = np.full(T, -1, np.int16)
    lr_method = np.zeros(T, np.int16)
    lr_dates = np.zeros(T, np.int32)
    lr_days = np.zeros(T, np.int16)
    lr_doy = np.zeros((T, 2), np.float32)
    lr_quality = np.zeros((T, Q), np.float32)
    scene_ids = [""] * T
    per_role_report = []

    main_core_bands = None
    for si, (role, fr) in enumerate(slots):
        lr_role[si] = role
        if fr is None:
            continue
        (dy, dx), method, psr, ncc = register_frame(fr, dof_g, wpx, margin_px, anchor_shift_px, cfg)
        bands_core, scl_core, (ady, adx) = apply_shift(fr, dy, dx, margin_px, cfg)
        st = classify_scl(scl_core, cfg)
        for ci, b in enumerate(cfg.bands):
            lr_temporal[si, ci] = bands_core[b]
        lr_valid[si] = st["valid"].astype(np.uint8)
        lr_loose[si] = st["loose"].astype(np.uint8)
        lr_frame_valid[si] = 1
        lr_method[si] = method
        d = fr["datetime"]
        lr_dates[si] = d.year * 10000 + d.month * 100 + d.day
        lr_days[si] = (d - burst_center).days
        lr_doy[si] = _doy_sin_cos(d)
        scene_ids[si] = fr["scene_id"]
        qd = {**st, "valid_frac_postcoreg": float(st["valid"].mean()),
              "selection_score": fr.get("selection_score", 0.0), "ncc_score": ncc, "psr": psr,
              "shift_dy_s2px": ady, "shift_dx_s2px": adx,
              "shift_dy_hrpx": ady * s2_gsd / dof_gsd, "shift_dx_hrpx": adx * s2_gsd / dof_gsd}
        lr_quality[si] = [qd.get(c, 0.0) for c in QUALITY_COLS]
        per_role_report.append((role, d.isoformat(), method, psr, ncc, (ady, adx), st["clear_frac"]))
        if si == 0:
            main_core_bands = bands_core

    # ── main_v4 keys (raw margin-extended main + co-registered core), RGB=[B04,B03,B02], NIR=B08 ──
    def _rgbn_raw(fr):
        rgb = np.stack([fr["bands"][b] for b in ("B04", "B03", "B02")])
        return rgb.astype(np.uint16), fr["bands"]["B08"].astype(np.uint16)
    main_rgb_raw, main_nir_raw = _rgbn_raw(main_frame)
    if main_core_bands is not None:
        main_rgb_coreg = np.stack([main_core_bands[b] for b in ("B04", "B03", "B02")]).astype(np.uint16)
        main_nir_coreg = main_core_bands["B08"].astype(np.uint16)
    else:  # ablation C (no burst slot) — register the main standalone
        (dy, dx), _m, _p, _n = register_frame(main_frame, dof_g, wpx, margin_px, anchor_shift_px, cfg)
        bc, _scl, _a = apply_shift(main_frame, dy, dx, margin_px, cfg)
        main_rgb_coreg = np.stack([bc[b] for b in ("B04", "B03", "B02")]).astype(np.uint16)
        main_nir_coreg = bc["B08"].astype(np.uint16)

    n_burst_valid = int(lr_frame_valid[:cfg.burst_n].sum()) if cfg.burst_n else 0
    n_seasonal_valid = int(lr_frame_valid[cfg.burst_n:].sum())
    mean_ncc = float(np.mean([r[4] for r in per_role_report])) if per_role_report else 0.0
    n_fallback = int((lr_method == METHOD_CODES["anchor_fallback"]).sum())

    # ── meta: ADDITIVE only — never mutate existing fields (change #5) ──
    add = {
        "temporal_schema": cfg.temporal_schema, "temporal_schema_version": cfg.schema_version,
        "temporal_band_names": list(cfg.bands), "reflectance_scale": cfg.reflectance_scale,
        "temporal_T": T, "temporal_C": C, "ablation_mode": cfg.ablation,
        "lr_quality_cols": QUALITY_COLS, "method_codes": METHOD_CODES,
        "reference_date": burst_center.isoformat(),
        "reference_date_precision": (ref_rec or {}).get("reference_date_precision", "year_fallback"),
        "cas_cycle_year": cas_year, "main_scene_id": main_frame["scene_id"], "main_source": main_src,
        "legacy_main_scene_id": legacy_id, "main_v4_rgb_order": ["B04", "B03", "B02"], "main_v4_nir": "B08",
        "n_frames_valid": int(lr_frame_valid.sum()), "n_burst_valid": n_burst_valid,
        "n_seasonal_valid": n_seasonal_valid, "mean_frame_ncc": round(mean_ncc, 4),
        "n_anchor_fallback": n_fallback, "temporal_provenance": cfg.provenance(),
    }
    for k, v in add.items():
        if k in meta and meta[k] != v:
            log.warning("    meta key %s already present (kept existing, skipping additive)", k)
        else:
            meta[k] = v

    # ── npz: copy existing arrays byte-identical, add new keys, extend meta ──
    out = dict(z)
    out["meta"] = json.dumps(meta)
    out.update({
        "lr_temporal": lr_temporal, "lr_valid_mask": lr_valid, "lr_frame_valid": lr_frame_valid,
        "lr_frame_role": lr_role, "lr_frame_method": lr_method, "lr_dates": lr_dates,
        "lr_days_from_ref": lr_days, "lr_doy_sin_cos": lr_doy, "lr_quality": lr_quality,
        "lr_scene_ids": np.array(scene_ids, dtype=SCENE_ID_DTYPE),
        "lr_main_v4": main_rgb_raw, "lr_nir_main_v4": main_nir_raw,
        "lr_main_coreg_v4": main_rgb_coreg, "lr_nir_main_coreg_v4": main_nir_coreg,
    })
    if cfg.store_loose_mask:
        out["lr_loose_mask"] = lr_loose
    if args.update_legacy_main:
        out["lr_coreg"] = main_rgb_coreg.astype(z["lr_coreg"].dtype) / (cfg.reflectance_scale if z["lr_coreg"].dtype.kind == "f" else 1)
        log.warning("    --update_legacy_main: lr_coreg OVERWRITTEN with v4 main")

    save_npz(path, **out)
    # MERGE into the existing sidecar — never clobber additive fields written by other stages
    # (e.g. overnight QC: split/misreg_flag/own_psr/residual_m_hardened live only in the sidecar).
    sc = path.with_suffix(".json")
    base = json.loads(sc.read_text()) if sc.exists() else {}
    base.update(meta)
    sc.write_text(json.dumps(base, indent=2))
    return meta, per_role_report


# ── per-role QC report (change #10) ──────────────────────────────────────────
def role_name(role):
    names = {6: "winter", 7: "spring", 8: "summer", 9: "autumn"}
    return names.get(role, f"burst{role}")


def print_report(name, report):
    print(f"\n  [{name}] per-frame registration by role:")
    for role, d, method, psr, ncc, (dy, dx), cf in report:
        mname = {v: k for k, v in METHOD_CODES.items()}[method]
        print(f"    role={role_name(role):7s} date={d} method={mname:16s} psr={psr:4.2f} "
              f"ncc={ncc:5.3f} shift=({dy:+.2f},{dx:+.2f})px clear={cf:.2f}")


def drive(names, pairs: Path, cfg: TemporalConfig, args):
    """Robust driver: enrich each cell in its OWN subprocess with a HARD wall-clock timeout. A cell
    hung on a dropped-proxy read (libcurl ignores GDAL_HTTP_TIMEOUT) is SIGKILLed and skipped — the run
    PROGRESSES instead of hanging forever. Resumable: already-enriched cells (temporal_schema in the
    sidecar) are skipped without spawning. Re-run later to mop up timed-out/failed cells."""
    import subprocess
    done = skipped = failed = timeouts = 0
    for i, nm in enumerate(names):
        sc = pairs / f"{nm}.json"
        if not args.force and sc.exists():
            try:
                if "temporal_schema" in json.loads(sc.read_text()):
                    skipped += 1; continue
            except Exception:
                pass
        cmd = [sys.executable, "-m", "data.slovenia.enrich_temporal", "--cells", nm,
               "--pairs", str(pairs), "--ablation", cfg.ablation]
        if args.force:
            cmd.append("--force")
        try:
            r = subprocess.run(cmd, timeout=args.cell_timeout)
            done += (r.returncode == 0); failed += (r.returncode != 0)
        except subprocess.TimeoutExpired:
            timeouts += 1
            log.warning("[%d/%d] %s: TIMEOUT >%ds — killed; retry on next run", i + 1, len(names), nm, args.cell_timeout)
        if (i + 1) % 5 == 0:
            log.info("driver progress %d/%d  done=%d skipped=%d failed=%d timeouts=%d",
                     i + 1, len(names), done, skipped, failed, timeouts)
    log.info("DRIVER COMPLETE done=%d skipped=%d failed=%d timeouts=%d (re-run to mop up failed/timeouts)",
             done, skipped, failed, timeouts)


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = TemporalConfig(ablation=args.ablation)
    pairs = Path(args.pairs)
    if args.drive:
        names = args.cells.split(",") if args.cells else \
            [p.stem for p in sorted(pairs.glob("*.npz"))
             if not p.stem.startswith("anchor_") and not p.stem.endswith("__S_core_v0")]
        if args.shard:
            k, nsh = (int(x) for x in args.shard.split("/")); names = names[k::nsh]
        log.info("DRIVE mode: %d cell(s), cell_timeout=%ds, ablation=%s", len(names), args.cell_timeout, cfg.ablation)
        drive(names, pairs, cfg, args)
        return
    dof_dates = {}
    dp = pairs.parent / "overnight" / "dof_dates.json"
    if dp.exists():
        dof_dates = json.loads(dp.read_text()).get("cells", {})
    names = args.cells.split(",") if args.cells else \
        [p.stem for p in sorted(pairs.glob("*.npz"))
         if not p.stem.startswith("anchor_") and not p.stem.endswith("__S_core_v0")]
    if args.shard:
        k, nsh = (int(x) for x in args.shard.split("/")); names = names[k::nsh]
    log.info("enrich %d cell(s)  ablation=%s  bands=%s  T=%d", len(names), cfg.ablation, cfg.bands, cfg.T)

    agg = []
    skipped = 0
    for nm in names:
        path = pairs / f"{nm}.npz"
        if not path.exists():
            log.warning("  %s: no npz, skip", nm); continue
        if not args.force and "lr_temporal" in np.load(path, allow_pickle=True).files:
            skipped += 1; continue                      # resumable: already enriched
        try:
            meta, report = enrich_cell(path, dof_dates.get(nm), cfg, args)
            log.info("  %s: main=%s(%s) frames_valid=%d burst=%d seasonal=%d mean_ncc=%.3f fallback=%d",
                     nm, meta["main_scene_id"], meta["main_source"], meta["n_frames_valid"],
                     meta["n_burst_valid"], meta["n_seasonal_valid"], meta["mean_frame_ncc"], meta["n_anchor_fallback"])
            print_report(nm, report)
            agg.append((nm, report))
        except Exception as e:
            log.warning("  %s: FAILED %s", nm, repr(e)[:200])

    if skipped:
        log.info("skipped %d already-enriched cell(s) (use --force to redo)", skipped)
    # by-role aggregate (change #10: are leaf-off/winter frames systematically falling back?)
    if agg:
        from collections import defaultdict
        byrole = defaultdict(lambda: {"n": 0, "refine": 0, "fallback": 0, "ncc": []})
        for _nm, rep in agg:
            for role, d, method, psr, ncc, sh, cf in rep:
                r = byrole[role_name(role) if role >= 6 else "burst"]
                r["n"] += 1; r["ncc"].append(ncc)
                r["refine"] += method == METHOD_CODES["per_frame_refine"]
                r["fallback"] += method == METHOD_CODES["anchor_fallback"]
        print("\n================ registration by frame role (refine vs anchor-fallback) ================")
        for rn, r in sorted(byrole.items()):
            mn = sum(r["ncc"]) / len(r["ncc"]) if r["ncc"] else 0
            print(f"  {rn:8s} n={r['n']:2d} refine={r['refine']:2d} fallback={r['fallback']:2d} mean_ncc={mn:.3f}")
        print("  ↑ if winter/leaf-off systematically falls back while summer refines, switch the reg")
        print("    reference to persistent-structure edges (roads/buildings) rather than raw gradient.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default="data/sat_data/slovenia_corpus/pairs")
    p.add_argument("--cells", default=None, help="comma list (default: all)")
    p.add_argument("--shard", default=None, help="'k/n'")
    p.add_argument("--ablation", default="D", choices=list("ABCDE"))
    p.add_argument("--force", action="store_true")
    p.add_argument("--drive", action="store_true",
                   help="robust mode: enrich each cell in a subprocess with a hard per-cell timeout")
    p.add_argument("--cell-timeout", dest="cell_timeout", type=int, default=420,
                   help="hard wall-clock seconds per cell in --drive mode (hung cell killed + skipped)")
    p.add_argument("--update_legacy_main", action="store_true",
                   help="overwrite legacy lr_coreg with the v4 main (default False)")
    main(p.parse_args())
