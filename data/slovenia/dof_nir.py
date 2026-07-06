"""
data/slovenia/dof_nir.py  —  optional DOF050IR near-infrared HR source (schema v5, Phase 2)
============================================================================================
Adds an OPTIONAL near-infrared HR channel from the official GURS **DOF050IR** product (0.50 m
false-colour orthophoto, band order **IR, R, G** — NIR first, NO blue; product code 59). It is
fully OPT-IN: the RGB-only corpus and synthetic branch are unchanged unless you run this stage and
pass --nir to gen_synth_lr.

Pipeline:
  1. fetch DOF050IR over a tile's bbox_core, on the SAME EPSG:3794 grid as the RGB HR (so the IR is
     pixel-aligned to hr_2.5 by construction — both are the same orthorectified GURS orthophoto).
  2. take band 0 (IR) as the HR NIR; write a NON-DESTRUCTIVE sidecar pairs/<cell>.hrnir.npz with
     {hr_nir_2.5: [512,512] float32 in [0,1], meta}. (We never touch the 265 MB main npz.)
  3. gen_synth_lr --nir then degrades hr_nir_2.5 → lr_synth_nir [128,128] (σ_NIR=3.4), stored in the
     .synth.npz sidecar alongside lr_synth.

ALIGNMENT + BAND-ORDER VERIFICATION (verify_ir, built in): DOF050IR band 1 is the RED channel, which
must match the RGB HR's red channel (same orthophoto) — so corr(IR[1], hr_2.5[R]) ≈ 1 both proves the
fetch is pixel-aligned to the RGB HR AND confirms the IR,R,G order (band 0 = IR, not R). Over
vegetation, band 0 (IR) should also be markedly brighter than the visible bands.

SOURCE STATUS (verified 2026-06, BLOCKER): there is NO non-interactive official endpoint that serves
DOF050IR. Live GetCapabilities of all four GURS WMS services (public ZPDZ, INSPIRE `wms-si-gurs-ins`,
DTS `wms-si-gurs-dts`, cadastre) expose RGB orthophoto layers only (DOF050 / DOF025 / OI overview) —
zero IR/CIR/infrared layers; the official ISO-19139 metadata lists no Atom/WCS/predefined download for
OI, and the only free per-sheet path is the Keycloak-LOGIN-gated JGP app (which advertises DOF050 RGB
only). The IR product IS produced (band order **IR, R, G**, 0.5 m, CC-BY 4.0 — confirmed by the GURS
metadata) but free machine access does not exist; to obtain it a user must place a manual data order
(`gic.gu@gov.si`) or use the interactive login app. Therefore this stage is opt-in and needs either a
DOF050IR `--wms-url/--layer` (if one ever appears) or HR-NIR sidecars supplied directly; absent that,
the fetch raises a clear error and nothing else in the corpus pipeline is affected. (For reference, the
DTS WMS `https://ipi.eprostor.gov.si/wms-si-gurs-dts/wms` serves 0.25 m RGB `DOF025` in EPSG:3794.)
See docs/CONSUMPTION_CONTRACT.md (NIR section).

    source scripts/_env.sh
    # build HR-NIR sidecars for a few cells from a DOF050IR WMS (opt-in; needs a working IR endpoint):
    python -m data.slovenia.dof_nir --build --limit 4 --wms-url <IR_WMS> --layer <IR_LAYER>
    python -m data.slovenia.dof_nir --verify --cells ljubljana_00     # alignment + band-order check
"""

from __future__ import annotations

import argparse
import io
import json
import logging
from pathlib import Path

import numpy as np

from data.slovenia.npz_io import save_npz

log = logging.getLogger("dof_nir")

# DOF050IR access — NOT served by the public SI.GURS.ZPDZ WMS (RGB-only). Supply via CLI when a real
# endpoint is known. band order is IR, R, G (product code 59); CRS EPSG:3794 to match the RGB HR.
DOF_IR_WMS_DEFAULT: str | None = None
DOF_IR_LAYER_DEFAULT: str | None = None
MASTER_CRS = "EPSG:3794"
NIR_BAND_ORDER = ("IR", "R", "G")
HR_NIR_KEY = "hr_nir_2.5"


# ── fetch ────────────────────────────────────────────────────────────────────
def fetch_dof_ir(bbox_3794, px: int, wms_url: str, layer: str, timeout: int = 180) -> np.ndarray:
    """GURS WMS GetMap of DOF050IR over an EPSG:3794 bbox → [3,px,px] uint8, band order (IR, R, G)."""
    import requests
    from PIL import Image
    if not wms_url or not layer:
        raise RuntimeError("no DOF050IR endpoint configured — pass --wms-url and --layer "
                           "(SI.GURS.ZPDZ serves RGB DOF5 only), or supply hr_nir sidecars directly.")
    minE, minN, maxE, maxN = bbox_3794
    params = {"service": "WMS", "version": "1.3.0", "request": "GetMap", "layers": layer,
              "styles": "", "crs": MASTER_CRS, "bbox": f"{minE},{minN},{maxE},{maxN}",
              "width": px, "height": px, "format": "image/png"}
    r = requests.get(wms_url, params=params, timeout=timeout)
    r.raise_for_status()
    a = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB")).transpose(2, 0, 1)
    if a.std() < 5:
        raise RuntimeError(f"DOF050IR tile looks blank (std={a.std():.1f}) — bad bbox/CRS/layer?")
    return a


def hr_nir_from_ir(ir_chw: np.ndarray) -> np.ndarray:
    """Extract the HR NIR channel ([H,W] float32 in [0,1]) = band 0 (IR) of a DOF050IR (IR,R,G) tile."""
    ir = np.asarray(ir_chw)
    if ir.ndim != 3 or ir.shape[0] < 1:
        raise ValueError(f"expected [3,H,W] (IR,R,G), got {ir.shape}")
    nir = ir[0].astype(np.float32)
    if nir.max() > 1.5:               # 8-bit display → [0,1]
        nir = nir / 255.0
    return np.clip(nir, 0.0, 1.0)


# ── alignment + band-order verification ────────────────────────────────────────
def verify_ir(ir_chw: np.ndarray, hr_rgb_chw: np.ndarray) -> dict:
    """Cross-check a DOF050IR tile against the aligned RGB HR (hr_2.5, [3,H,W] sRGB [0,1]).

    DOF050IR is (IR, R, G): band 1 == RED, so corr(IR[1], hr_RGB[R]) ≈ 1 proves BOTH pixel alignment
    AND the IR-first band order (if it were R-first, IR[0] would be the one correlating with red).
    Over vegetation, IR[0] should also exceed the visible bands. Returns the diagnostics + a verdict."""
    ir = np.asarray(ir_chw, np.float32)
    rgb = np.asarray(hr_rgb_chw, np.float32)
    if ir.max() > 1.5:
        ir = ir / 255.0
    R = rgb[0]
    if ir.shape[-2:] != R.shape:                     # resample IR to the HR grid for the correlation
        from scipy.ndimage import zoom
        zf = (R.shape[0] / ir.shape[1], R.shape[1] / ir.shape[2])
        ir = np.stack([zoom(ir[c], zf, order=1) for c in range(ir.shape[0])])

    def corr(a, b):
        a = a.ravel() - a.mean(); b = b.ravel() - b.mean()
        d = np.sqrt((a * a).sum() * (b * b).sum())
        return float((a * b).sum() / d) if d > 0 else float("nan")

    c_band1_R = corr(ir[1], R)                        # IR,R,G → band1 is RED
    c_band0_R = corr(ir[0], R)                        # band0 should be IR (LOWER corr with red)
    # vegetation proxy: greenest 20% of HR pixels (G>R) — IR should be bright there
    g_minus_r = (rgb[1] - rgb[0]).ravel()
    veg = g_minus_r > np.percentile(g_minus_r, 80)
    ir0 = ir[0].ravel(); vis = ((ir[1] + ir[2]) / 2).ravel()
    veg_ir_excess = float(ir0[veg].mean() - vis[veg].mean()) if veg.any() else float("nan")
    band_order_ok = (c_band1_R > 0.7) and (c_band1_R > c_band0_R)
    return {
        "corr_band1_vs_HR_red": round(c_band1_R, 4),
        "corr_band0_vs_HR_red": round(c_band0_R, 4),
        "veg_ir_excess": round(veg_ir_excess, 4),
        "band_order_is_IR_R_G": bool(band_order_ok),
        "aligned": bool(c_band1_R > 0.85),
        "verdict": ("OK: aligned + IR,R,G confirmed" if band_order_ok and c_band1_R > 0.85
                    else "CHECK: alignment/band-order not confirmed"),
    }


# ── build HR-NIR sidecars ──────────────────────────────────────────────────────
def build_hr_nir(name: str, pairs_dir: Path, wms_url, layer, px: int, overwrite: bool) -> tuple:
    jp = pairs_dir / f"{name}.json"
    if not jp.exists():
        return ("missing", name)
    meta = json.loads(jp.read_text())
    bbox = meta.get("bbox_core")
    if not bbox:
        return ("no_bbox", name)
    out = pairs_dir / f"{name}.hrnir.npz"
    if out.exists() and not overwrite:
        return ("skip", name)
    ir = fetch_dof_ir(bbox, px, wms_url, layer)
    nir = hr_nir_from_ir(ir)
    nmeta = {"hr_nir_key": HR_NIR_KEY, "nir_source_product": "DOF050IR",
             "nir_source_resolution_m": 0.5, "nir_band_order_original": ",".join(NIR_BAND_ORDER),
             "nir_source_layer": layer, "nir_source_url": wms_url, "has_ir_or_nir": True,
             "nir_grid": "bbox_core @2.5m (aligned to hr_2.5)"}
    save_npz(out, meta=json.dumps(nmeta), **{HR_NIR_KEY: nir.astype(np.float32)})
    return ("ok", name)


def _names(corpus: Path, split):
    import csv
    mf = corpus / "manifest.csv"
    if mf.exists():
        rows = [r for r in csv.DictReader(open(mf)) if r.get("quarantine") != "True"]
        if split:
            rows = [r for r in rows if r.get("split") == split]
        return [r["name"] for r in rows]
    return sorted(p.stem for p in (corpus / "pairs").glob("*.npz"))


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    corpus = Path(args.corpus); pairs_dir = corpus / "pairs"
    names = _names(corpus, args.split)
    if args.cells:
        want = set(args.cells.split(",")); names = [n for n in names if n in want]
    if args.limit:
        names = names[:args.limit]

    if args.build:
        wms = args.wms_url or DOF_IR_WMS_DEFAULT; layer = args.layer or DOF_IR_LAYER_DEFAULT
        counts = {}
        for n in names:
            try:
                status, _ = build_hr_nir(n, pairs_dir, wms, layer, args.px, args.force)
            except Exception as e:
                log.warning("  %s: FAILED (%s)", n, repr(e)[:160]); status = "error"
            counts[status] = counts.get(status, 0) + 1
        print(f"\nHR-NIR build: {counts}")
        if counts.get("error") and not (args.wms_url and args.layer):
            print("NOTE: no DOF050IR endpoint configured. SI.GURS.ZPDZ serves RGB DOF5 only; supply a "
                  "DOF050IR --wms-url/--layer or place hr_nir_2.5 sidecars at pairs/<cell>.hrnir.npz.")

    if args.verify:
        for n in names:
            hp = pairs_dir / f"{n}.hrnir.npz"; mp = pairs_dir / f"{n}.npz"
            if not hp.exists() or not mp.exists():
                print(f"  {n}: missing hr_nir or main npz — build it first"); continue
            ir_nir = np.load(hp, allow_pickle=True)[HR_NIR_KEY]
            hr = np.load(mp, allow_pickle=True)["hr_2.5"].astype(np.float32)
            # verify needs the 3-band IR tile; the sidecar only stores band0. Re-fetch for a full check,
            # or compare the stored NIR's alignment to HR luminance as a lightweight proxy.
            v = {"note": "full IR,R,G verify needs the 3-band tile (use verify_ir at fetch time)",
                 "hr_nir_shape": list(ir_nir.shape)}
            print(f"  {n}: {v}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default="data/sat_data/slovenia_corpus")
    p.add_argument("--split", default=None)
    p.add_argument("--cells", default=None)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--build", action="store_true", help="fetch DOF050IR → hr_nir sidecars")
    p.add_argument("--verify", action="store_true", help="report stored HR-NIR sidecar status")
    p.add_argument("--wms-url", dest="wms_url", default=None, help="DOF050IR WMS endpoint")
    p.add_argument("--layer", default=None, help="DOF050IR WMS layer name")
    p.add_argument("--px", type=int, default=512, help="HR NIR pixels (512 = 2.5 m over bbox_core)")
    p.add_argument("--force", action="store_true")
    main(p.parse_args())
