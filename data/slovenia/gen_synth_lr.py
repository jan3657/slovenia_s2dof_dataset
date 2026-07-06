"""
data/slovenia/gen_synth_lr.py  —  synthetic-LR enrichment stage (schema v5)
===========================================================================
Adds the synthetic Sentinel-2 branch to each corpus pair, ADDITIVELY. For each cell:
  1. read HR @2.5 m (hr_2.5, display sRGB) — the synth LR is built ONLY from HR → perfectly aligned.
  2. degrade(HR) → lr_synth [3,128,128] reflectance (a drop-in twin of lr_coreg).
  3. (optional) build lr_synth_nir if a DOF050IR NIR HR source is present (disabled by default).
  4. write back NON-DESTRUCTIVELY: every existing key (lr, hr, lr_coreg, hr_*, lr_temporal, osm_raster,
     S_oracle_core, …) is preserved untouched; only new keys + new meta fields are added.

Also records the real-S2 temporal-gap provenance (s2_date / hr_date / temporal_gap_days / cloud /
coreg residual) so downstream code knows the real branch is NOT pixel-faithful supervision.

Two write modes:
  * embed (default) — add lr_synth into the main pairs/<cell>.npz (true drop-in: consumer swaps
    z["lr_coreg"] → z["lr_synth"] in the same file). Rewrites the npz (uncompressed → fast).
  * --sidecar       — write pairs/<cell>.synth.npz instead (never touches the 265 MB main file;
    fastest + safest). Consumer reads lr_synth from the sidecar.

    source scripts/_env.sh
    python -m data.slovenia.gen_synth_lr --limit 8 --debug          # dry run on 8 tiles
    python -m data.slovenia.gen_synth_lr --workers 4                # full corpus
    python -m data.slovenia.gen_synth_lr --shard 0/4               # parallel across 4 processes
"""

from __future__ import annotations

import argparse
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

from data.slovenia.npz_io import save_npz
from data.slovenia.synthetic_config import SynthConfig, SYNTH_SCHEMA_VERSION
from data.slovenia.synthetic_s2_degradation import degrade, make_rng
from data.slovenia.harmonize_fit import Harmonizer

log = logging.getLogger("gen_synth_lr")

# torch (used by the bilinear downsampler) — keep single-threaded so --workers doesn't oversubscribe
try:
    import torch
    torch.set_num_threads(1)
except Exception:
    pass


def _parse_date(s):
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def temporal_gap_meta(meta: dict, dof_rec: dict | None) -> dict:
    """Build the real-S2-vs-HR temporal-gap provenance from existing meta (+ optional DOF date rec)."""
    s2_date = _parse_date(meta.get("s2_datetime"))
    # HR/DOF acquisition date: prefer a recovered DOF date, else the meta reference date (CAS fallback)
    hr_date = None; hr_prec = None
    if dof_rec:
        hr_date = _parse_date(dof_rec.get("reference_date")); hr_prec = dof_rec.get("reference_date_precision")
    if hr_date is None:
        hr_date = _parse_date(meta.get("reference_date")); hr_prec = meta.get("reference_date_precision")
    gap = (s2_date - hr_date).days if (s2_date and hr_date) else None
    cloud = meta.get("cloud_pct")
    return {
        "s2_scene_id": meta.get("s2_scene_id"),
        "s2_date": s2_date.isoformat() if s2_date else None,
        "hr_date": hr_date.isoformat() if hr_date else None,
        "hr_acquisition_date": hr_date.isoformat() if hr_date else None,
        "hr_acquisition_date_quality": hr_prec,
        "temporal_gap_days": gap,
        "s2_cloud_fraction": round(cloud / 100.0, 4) if isinstance(cloud, (int, float)) else None,
        "coreg_residual_px": meta.get("residual_px"),
    }


def hr_source_meta(meta: dict, cfg: SynthConfig, has_nir: bool, dof_rec: dict | None) -> dict:
    """Official-product provenance for the HR source (the corpus HR is GURS DOF5 @0.5 m = DOF050).
    A metadata_dof.py per-cell record (if present) supplies source_sheet_id / product / resolution."""
    rec = dof_rec or {}
    return {
        "hr_source_product": rec.get("hr_source_product", "DOF050"),  # GURS DOF5 WMS @0.5 m GSD
        "hr_source_layer": "DOF5",
        "hr_source_resolution_m": float(rec.get("hr_source_resolution_m") or meta.get("dof_gsd", 0.5)),
        "hr_source_url": "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows",
        "has_ir_or_nir": bool(has_nir),
        "source_sheet_id": rec.get("source_sheet_id") or meta.get("source_sheet_id"),
        "dof050ir_published_nationally": rec.get("dof050ir_published_nationally"),
        "hr_synth_grid": cfg.hr_key,
    }


def synth_provenance(cfg: SynthConfig, harmonizer: Harmonizer | None, sigmas_rgb) -> dict:
    return {
        "synth_schema_version": SYNTH_SCHEMA_VERSION,
        "lr_synth_key": cfg.out_key,
        "lr_synth_units": "sentinel2_surface_reflectance (DN/10000 convention; float32, NOT scaled)",
        "lr_synth_band_order": ["R", "G", "B"],
        "synth_degradation_mode": cfg.degradation_mode,
        "synth_sigma_rgb": [round(float(s), 4) for s in sigmas_rgb],
        "synth_sigma_nir": cfg.sigma_nir,
        "synth_gamma_mode": cfg.gamma_mode,
        "synth_downsample": f"{cfg.downsample}_x{cfg.sr_factor}",
        "synth_blur_truncate": cfg.blur_truncate,
        "synth_harmonization_mode": cfg.harmonization_mode,
        "synth_harmonization_version": (harmonizer.meta.get("version") if harmonizer else None)
                                       or ("identity" if cfg.harmonization_mode == "none" else None),
        "synth_noise_enabled": cfg.noise_enabled,
        "synth_noise_mode": cfg.noise_mode if cfg.noise_enabled else "none",
        "synth_noise_model": cfg.noise_model if cfg.noise_enabled else None,
        "synth_noise_sigma_rgb": [round(float(s), 6) for s in cfg.noise_sigma_refl]
                                 if cfg.noise_enabled and cfg.noise_mode != "signal_dependent" else None,
        "synth_noise_calibration_version": cfg.noise_calibration_version,
        "synth_provenance_note": "lr_synth is built ONLY from HR (hr_2.5) → pixel-faithful to HR by "
                                 "construction. lr_coreg is real S2: radiometry/domain anchor, NOT "
                                 "pixel-aligned supervision (see temporal_gap_days).",
    }


def _load_hr_nir(name: str, pairs_dir: Path, zf, cfg: SynthConfig):
    """HR NIR [H,W] for a cell: from the main npz (hr_nir_2.5) OR the optional pairs/<cell>.hrnir.npz
    sidecar (DOF050IR, Phase 2). Returns (array_or_None, nir_source_meta). Never raises on absence."""
    if cfg.hr_nir_key in zf.files:
        return zf[cfg.hr_nir_key].astype(np.float32), {"nir_source_product": "embedded"}
    side = pairs_dir / f"{name}.hrnir.npz"
    if side.exists():
        try:
            zn = np.load(side, allow_pickle=True)
            if cfg.hr_nir_key in zn.files:
                meta = json.loads(str(zn["meta"])) if "meta" in zn.files else {}
                return zn[cfg.hr_nir_key].astype(np.float32), meta
        except Exception as e:
            log.warning("  %s: hr_nir sidecar unreadable (%s)", name, repr(e)[:100])
    return None, {}


def process_cell(name: str, pairs_dir: Path, cfg: SynthConfig, harmonizer, dof_dates, sidecar: bool):
    p = pairs_dir / f"{name}.npz"
    if not p.exists():
        return ("missing", name)
    zf = np.load(p, allow_pickle=True)                 # LAZY: arrays read only on access
    meta = json.loads(str(zf["meta"])) if "meta" in zf.files else {}
    out_path = pairs_dir / (f"{name}.synth.npz" if sidecar else f"{name}.npz")
    if not cfg.overwrite:
        if sidecar and out_path.exists():
            return ("skip", name)
        if not sidecar and cfg.out_key in zf.files:
            return ("skip", name)

    if cfg.hr_key not in zf.files:
        return ("no_hr", name)
    hr = zf[cfg.hr_key].astype(np.float32)             # sidecar mode reads ONLY hr_2.5 (~40 MB), not 265 MB
    rng = make_rng(name, cfg)
    res = degrade(hr, cfg, harmonizer=harmonizer, kind="rgb", rng=rng,
                  debug=cfg.debug_intermediates)
    lr_synth = res["lr_synth"].astype(np.float32)

    new_arrays = {cfg.out_key: lr_synth}
    if cfg.debug_intermediates:
        if "lr_synth_unharmonized" in res:
            new_arrays["lr_synth_unharmonized"] = res["lr_synth_unharmonized"].astype(np.float32)
        if "lr_synth_linblur" in res:
            new_arrays["lr_synth_linblur"] = res["lr_synth_linblur"].astype(np.float32)

    has_nir = False
    nir_meta = {}
    if cfg.nir_enabled:
        hr_nir, nir_meta = _load_hr_nir(name, pairs_dir, zf, cfg)
        if hr_nir is not None:
            nres = degrade(hr_nir, cfg, harmonizer=harmonizer, kind="nir", rng=rng, debug=False)
            new_arrays[cfg.out_nir_key] = np.asarray(nres["lr_synth"], np.float32)   # [128,128]
            has_nir = True
        elif cfg.nir_strict:
            return ("no_nir", name)

    dof_rec = (dof_dates or {}).get(name)
    meta.update(synth_provenance(cfg, harmonizer, res["_sigmas"]))
    meta.update(temporal_gap_meta(meta, dof_rec))
    meta.update(hr_source_meta(meta, cfg, has_nir, dof_rec))
    if has_nir:
        meta.update(nir_meta)
        meta["lr_synth_nir_key"] = cfg.out_nir_key
        meta["lr_synth_nir_shape"] = [128, 128]
        meta["synth_sigma_nir"] = round(float(cfg.sigma_nir), 4)

    if sidecar:
        save_npz(out_path, meta=json.dumps(meta), **new_arrays)
    else:
        z = dict(zf)                                   # materialise all keys only when rewriting in place
        z.update(new_arrays)
        z["meta"] = json.dumps(meta)
        save_npz(out_path, **z)
        # keep the .json sidecar in sync (it mirrors meta for the rest of the pipeline)
        p.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    return ("ok", name)


def load_names(corpus: Path, split):
    import csv
    mf = corpus / "manifest.csv"
    if mf.exists():
        rows = list(csv.DictReader(open(mf)))
        rows = [r for r in rows if r.get("quarantine") != "True"]
        if split:
            rows = [r for r in rows if r.get("split") == split]
        return [r["name"] for r in rows]
    return sorted(p.stem for p in (corpus / "pairs").glob("*.npz"))


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = SynthConfig(overwrite=args.force, debug_intermediates=args.debug,
                      nir_enabled=args.nir, nir_strict=args.nir_strict, workers=args.workers)
    if args.no_harmonize:
        cfg.harmonization_mode = "none"
    if args.noise_mode:
        cfg.noise_mode = args.noise_mode
        cfg.noise_enabled = (args.noise_mode != "none")
    # load + fold in the real-S2 noise calibration for the calibrated/signal-dependent modes
    if cfg.noise_enabled and cfg.noise_mode in ("calibrated_gaussian", "signal_dependent"):
        from data.slovenia.calibrate_noise import load_calibration, apply_to_config
        cpath = Path(args.noise_calibration or cfg.noise_calibration_path)
        if not cpath.exists():
            raise SystemExit(f"noise calibration not found: {cpath}\n"
                             f"Fit it first: python -m data.slovenia.calibrate_noise --split train")
        calib = load_calibration(cpath)
        cfg = apply_to_config(cfg, calib)
        cfg.noise_calibration_version = calib.get("version")
        log.info("loaded noise calibration %s (%s); sigma_add=%s", cpath, cfg.noise_calibration_version,
                 [round(s, 5) for s in cfg.noise_sigma_refl])
    corpus = Path(args.corpus); pairs_dir = corpus / "pairs"

    harmonizer = None
    if cfg.harmonization_mode != "none":
        hpath = Path(args.harmonization or cfg.harmonization_path)
        if not hpath.exists():
            raise SystemExit(f"harmonization transform not found: {hpath}\n"
                             f"Fit it first: python -m data.slovenia.harmonize_fit")
        harmonizer = Harmonizer.load(hpath)
        log.info("loaded harmonization %s (%s)", hpath, harmonizer.meta.get("n_pairs", "?"))

    dof_dates = None
    for ddp in (corpus / "metadata" / "dof_metadata_percell.json",
                corpus / "overnight" / "dof_dates.json"):
        if ddp.exists():
            try:
                dof_dates = json.loads(ddp.read_text()).get("cells")
                log.info("loaded per-cell DOF metadata from %s (%d cells)", ddp, len(dof_dates or {}))
                break
            except Exception:
                pass

    names = load_names(corpus, args.split)
    if args.cells:
        want = set(args.cells.split(",")); names = [n for n in names if n in want]
    if args.shard:
        k, nsh = (int(x) for x in args.shard.split("/")); names = names[k::nsh]
        log.info("shard %d/%d → %d cells", k, nsh, len(names))
    if args.limit:
        names = names[:args.limit]
    log.info("synthetic LR: %d cells; harmonization=%s noise=%s nir=%s sidecar=%s debug=%s",
             len(names), cfg.harmonization_mode, cfg.noise_enabled, cfg.nir_enabled,
             args.sidecar, cfg.debug_intermediates)

    counts = {}
    def run(n):
        try:
            return process_cell(n, pairs_dir, cfg, harmonizer, dof_dates, args.sidecar)
        except Exception as e:
            log.warning("  %s: FAILED (%s)", n, repr(e)[:160]); return ("error", n)

    if args.workers and args.workers > 1:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for i, (status, n) in enumerate(ex.map(run, names)):
                counts[status] = counts.get(status, 0) + 1
                if (i + 1) % 50 == 0:
                    log.info("  [%d/%d] %s", i + 1, len(names), counts)
    else:
        for i, n in enumerate(names):
            status, _ = run(n)
            counts[status] = counts.get(status, 0) + 1
            if (i + 1) % 25 == 0:
                log.info("  [%d/%d] %s", i + 1, len(names), counts)
    log.info("DONE: %s", counts)
    print(f"\nsynthetic LR generation complete: {counts}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default="data/sat_data/slovenia_corpus")
    p.add_argument("--split", default=None, help="restrict to a manifest split (default: all)")
    p.add_argument("--cells", default=None, help="comma list of cell names")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--shard", default=None, help="'k/n' for parallel processes")
    p.add_argument("--workers", type=int, default=1, help="intra-process threads (I/O-bound)")
    p.add_argument("--harmonization", default=None, help="path to fitted transform json")
    p.add_argument("--no-harmonize", action="store_true", help="skip harmonization (debug/ablation)")
    p.add_argument("--noise-mode", dest="noise_mode", default=None,
                   choices=["none", "fixed_gaussian", "calibrated_gaussian", "signal_dependent"],
                   help="noise model (default: SynthConfig.noise_mode = fixed_gaussian)")
    p.add_argument("--noise-calibration", dest="noise_calibration", default=None,
                   help="path to a calibrate_noise.py JSON (for calibrated/signal_dependent modes)")
    p.add_argument("--nir", action="store_true",
                   help="also build lr_synth_nir from HR NIR (main npz hr_nir_2.5 or <cell>.hrnir.npz)")
    p.add_argument("--nir-strict", dest="nir_strict", action="store_true",
                   help="with --nir, error on cells lacking HR NIR instead of skipping them")
    p.add_argument("--sidecar", action="store_true", help="write <cell>.synth.npz, not the main npz")
    p.add_argument("--debug", action="store_true", help="store lr_synth_unharmonized + linblur")
    p.add_argument("--force", action="store_true", help="regenerate even if lr_synth exists")
    main(p.parse_args())
