"""
data/slovenia/build_pair.py
===========================
v0.1 builder for the Slovenia S2→DOF dataset (see docs/plans/slovenia_dataset_build_spec.md).
Fetches ONE raw, margin-extended LR/HR pair for an AOI. **Coregistration + pyramid are now a
separate stage** (data/slovenia/coregister_pairs.py) — this module only downloads + tiles +
writes a schema_version=2 .npz with alignment placeholders for that stage to fill.

Per AOI (default: Ljubljana centre, 1.28 km core tile + margin):
  - HR : DOF via GURS WMS GetMap (layer DOF5, EPSG:3794) @ hr_gsd (default 0.5 m)
  - LR : Sentinel-2 L2A best clear scene (Earth Search, harmonized) RGB(+NIR) @ 10 m
  - reads are taken over bbox_core EXPANDED by `--margin_s2px` S2 pixels each side, so the coreg
    stage can apply a sub-pixel shift and crop the margin back without running off the edge.

    source scripts/_env.sh && python data/slovenia/build_pair.py

NOTE (harmonization gap, tracked): S2 is surface reflectance, DOF is 8-bit display sRGB — both
kept in [0,1]; radiometric harmonization is a later phase.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import warnings
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_bounds as affine_from_bounds
from rasterio.windows import from_bounds
from PIL import Image

warnings.filterwarnings("ignore")
log = logging.getLogger(__name__)

WMS = "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows"
DOF_LAYER = "DOF5"                                    # GURS orthophoto; EPSG:3794 / CRS:84
STAC = "https://earth-search.aws.element84.com/v1"   # harmonized S2 L2A COGs
MASTER_CRS = "EPSG:3794"                              # D96/TM, DOF native (master grid)
SCHEMA_VERSION = 2


# ── HR: DOF via WMS ──────────────────────────────────────────────────────────
def fetch_dof(bbox_3794, px: int) -> np.ndarray:
    """GURS WMS GetMap over an EPSG:3794 bbox (minE,minN,maxE,maxN) → [3,px,px] uint8 RGB."""
    import requests
    minE, minN, maxE, maxN = bbox_3794
    params = {"service": "WMS", "version": "1.3.0", "request": "GetMap", "layers": DOF_LAYER,
              "styles": "", "crs": MASTER_CRS, "bbox": f"{minE},{minN},{maxE},{maxN}",
              "width": px, "height": px, "format": "image/png"}
    r = requests.get(WMS, params=params, timeout=180)
    r.raise_for_status()
    a = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB")).transpose(2, 0, 1)
    if a.std() < 5:
        raise RuntimeError(f"DOF tile looks blank (std={a.std():.1f}) — bad bbox/CRS?")
    return a


# ── LR: Sentinel-2 via STAC ──────────────────────────────────────────────────
def _reproject_bbox(bbox_3794, dst_crs):
    from pyproj import Transformer
    t = Transformer.from_crs(MASTER_CRS, dst_crs, always_xy=True)
    minE, minN, maxE, maxN = bbox_3794
    xs, ys = zip(*[t.transform(e, n) for e in (minE, maxE) for n in (minN, maxN)])
    return min(xs), min(ys), max(xs), max(ys)


def fetch_s2(bbox_3794, px: int, date_range: str, cloud_lt: float, with_nir: bool = True,
             tile: str | None = None):
    """Best clear S2 L2A scene over the AOI → (bands dict {name:[px,px] refl}, meta).
    `tile` (e.g. "33TVL") restricts to one MGRS granule — required for the anchor-scene design so a
    shift measured on a granule is never propagated across the 33TVL/33TVM seam."""
    from pystac_client import Client
    bbox4326 = _reproject_bbox(bbox_3794, "EPSG:4326")
    cat = Client.open(STAC)
    items = list(cat.search(collections=["sentinel-2-l2a"], bbox=list(bbox4326),
                            datetime=date_range, query={"eo:cloud_cover": {"lt": cloud_lt}},
                            max_items=40).items())
    if tile:
        items = [it for it in items if f"_{tile}_" in it.id]
    if not items:
        raise RuntimeError(f"no clear S2 scenes found for AOI/date window"
                           + (f"/tile {tile}" if tile else ""))
    it = sorted(items, key=lambda x: x.properties["eo:cloud_cover"])[0]
    log.info("S2 best scene %s  cloud=%.1f%%  date=%s", it.id,
             it.properties["eo:cloud_cover"], it.properties["datetime"][:10])
    return _read_s2_item(it, bbox_3794, px, with_nir)


def _read_s2_item(it, bbox_3794, px, with_nir=True):
    """Window-read RGB(+NIR) from one STAC item over the AOI → (bands dict, meta)."""
    wanted = ["red", "green", "blue"] + (["nir"] if with_nir else [])
    bands = {}
    for asset in wanted:
        if asset not in it.assets:
            continue
        with rasterio.open(it.assets[asset].href) as ds:
            w = from_bounds(*_reproject_bbox(bbox_3794, ds.crs), ds.transform)
            arr = ds.read(1, window=w, out_shape=(px, px),
                          resampling=rasterio.enums.Resampling.bilinear).astype(np.float32)
        bands[asset] = np.clip(arr / 10000.0, 0, 1)
    meta = {"s2_scene_id": it.id, "s2_datetime": it.properties["datetime"],
            "cloud_pct": float(it.properties["eo:cloud_cover"])}
    return bands, meta


def list_s2_candidates(bbox_3794, px, date_range, cloud_lt, tile=None, k=4, with_nir=True):
    """The k CLEAREST tile-filtered S2 scenes over the AOI, each read → [(bands, meta), ...].
    Used by the anchor-scene coreg to try several leaf-off candidates and keep the one that LOCKS
    (lowest-cloud alone is a poor anchor selector — a clear scene can still be radiometrically flat)."""
    from pystac_client import Client
    bbox4326 = _reproject_bbox(bbox_3794, "EPSG:4326")
    cat = Client.open(STAC)
    items = list(cat.search(collections=["sentinel-2-l2a"], bbox=list(bbox4326),
                            datetime=date_range, query={"eo:cloud_cover": {"lt": cloud_lt}},
                            max_items=40).items())
    if tile:
        items = [it for it in items if f"_{tile}_" in it.id]
    items = sorted(items, key=lambda x: x.properties["eo:cloud_cover"])[:k]
    return [_read_s2_item(it, bbox_3794, px, with_nir) for it in items]


# ── orchestrate one AOI (download + tile + v2 save) ──────────────────────────
def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    half = args.size_m / 2.0
    bbox_core = [args.center_e - half, args.center_n - half,
                 args.center_e + half, args.center_n + half]
    m = args.margin_s2px * 10.0
    bbox_read = [bbox_core[0] - m, bbox_core[1] - m, bbox_core[2] + m, bbox_core[3] + m]
    read_m = args.size_m + 2 * m
    s2_px = round(read_m / 10.0)
    hr_px = round(read_m / args.hr_gsd)
    log.info("AOI %s  core=%s read(+%dpx margin)=%s  S2 %dpx@10m  DOF %dpx@%.2fm",
             args.name, [round(b) for b in bbox_core], args.margin_s2px,
             [round(b) for b in bbox_read], s2_px, hr_px, args.hr_gsd)

    log.info("fetch DOF (HR) ...")
    hr = fetch_dof(bbox_read, hr_px).astype(np.float32) / 255.0
    log.info("fetch S2 (LR) ...")
    bands, s2meta = fetch_s2(bbox_read, s2_px, args.dates, args.cloud_lt)
    lr = np.stack([bands[b] for b in ("red", "green", "blue")])          # [3,s2,s2]
    nir = bands.get("nir")                                                # [s2,s2] or None

    meta = {
        "schema_version": SCHEMA_VERSION, "name": args.name, "crs": MASTER_CRS,
        "bbox_core": bbox_core, "bbox_read": bbox_read,
        "size_m": args.size_m, "margin_s2px": args.margin_s2px,
        "s2_gsd": 10.0, "dof_gsd": args.hr_gsd,
        "s2_transform": list(affine_from_bounds(*bbox_read, s2_px, s2_px)),
        "dof_transform": list(affine_from_bounds(*bbox_read, hr_px, hr_px)),
        "s2_scene_id": s2meta["s2_scene_id"], "s2_datetime": s2meta["s2_datetime"],
        "cloud_pct": s2meta["cloud_pct"],
        # alignment placeholders — filled by coregister_pairs.py
        "coreg_applied": False, "coreg_method": "", "shift_m": [0.0, 0.0],
        "residual_m": None, "residual_px": None, "confidence": None,
        "harmonization": "S2=reflectance, DOF=8bit sRGB — radiometric gap UNRESOLVED (v0)",
    }
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    save = {"lr": lr, "hr": hr, "meta": json.dumps(meta)}
    if nir is not None:
        save["lr_nir"] = nir
    np.savez_compressed(out / f"{args.name}.npz", **save)
    (out / f"{args.name}.json").write_text(json.dumps(meta, indent=2))

    # quick raw preview (no coreg) — coregister_pairs.py regenerates the pre/post overlay
    l3 = round(args.size_m / 2.5)
    lr_up = Image.fromarray((np.clip(lr * 3.5, 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8)
                            ).resize((l3, l3), Image.NEAREST)
    hr_im = Image.fromarray((hr.transpose(1, 2, 0) * 255).astype(np.uint8)).resize((l3, l3), Image.LANCZOS)
    panel = Image.new("RGB", (l3 * 2 + 12, l3), (255, 255, 255))
    panel.paste(lr_up, (0, 0)); panel.paste(hr_im, (l3 + 12, 0))
    Path("reports/assets").mkdir(parents=True, exist_ok=True)
    panel.save(f"reports/assets/slovenia_raw_{args.name}.png")
    log.info("SAVED v%d pair → %s/%s.npz  (lr %s, hr %s, nir=%s)  cloud=%.1f%%",
             SCHEMA_VERSION, out, args.name, lr.shape, hr.shape, nir is not None, s2meta["cloud_pct"])
    log.info("Next: python data/slovenia/coregister_pairs.py %s/%s.npz", out, args.name)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--name", default="ljubljana_centre")
    p.add_argument("--center_e", type=float, default=462000.0)   # EPSG:3794 easting
    p.add_argument("--center_n", type=float, default=101000.0)   # EPSG:3794 northing
    p.add_argument("--size_m", type=float, default=1280.0)       # 1.28 km core tile → 128px S2
    p.add_argument("--margin_s2px", type=int, default=4)         # read margin each side (S2 px)
    p.add_argument("--hr_gsd", type=float, default=0.5)          # DOF fetch GSD (m)
    p.add_argument("--dates", default="2024-05-01/2024-09-30")
    p.add_argument("--cloud_lt", type=float, default=10.0)
    p.add_argument("--out", default="data/sat_data/slovenia_v0")
    main(p.parse_args())
