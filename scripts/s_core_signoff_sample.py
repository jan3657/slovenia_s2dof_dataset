#!/usr/bin/env python
"""~100-crop sign-off sample: one HR|s_core composite PNG per crop.

    python scripts/s_core_signoff_sample.py [--out reports/s_core_v3_signoff]

Strata: per-source densest/median/rural, extra dense-urban, coastal
(coastline-probed, includes the previously flagged NZ crop), riverine,
alpine, railway-heavy, fallback-date, and the no-cells crop. Each crop
renders as a 1024x512 pair — HR left; right, the six channels in
distinct colors over the distance transform as a faint backdrop.
Rendering reads HR pixels for the reviewer only; channels never do.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np

from data.aerial.corpus import osm_local
from data.aerial.corpus.s_core import (
    RAIL_HALF, channel_stats, query_bbox, rasterize_crop,
)
from data.sidecars.contract import EXPORT_ROOT, load_crops

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
SEED = 20260819

# paint order: later wins where channels overlap
PAINT = [(4, (64, 120, 255)),     # water — blue
         (2, (250, 220, 60)),     # minor roads — yellow
         (1, (255, 140, 0)),      # major roads — orange
         (3, (175, 60, 220)),     # railways — purple
         (0, (235, 45, 45))]      # buildings — red

FORCE_INCLUDE = ["nz_imagery__epsg2193__1609_5176",   # flagged coastal NZ
                 "pnoa_ma__epsg25830__427_4357"]      # flagged Spain arterial


def cover(row, key):
    return json.loads(row.cover_proportions).get(key, 0.0)


def probe(row, store, want) -> bool:
    from shapely.geometry import box

    from data.aerial.corpus.osm_vectors import to_geometries
    try:
        elements = osm_local.load_elements(query_bbox(row), store=store)
    except Exception:
        return False
    hits = [e for e in elements if want(e["tags"])]
    if not hits:
        return False
    crop = box(row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
    return any(g["geom"].intersects(crop)
               for g in to_geometries(hits, row.crs))


def pick(crops, store) -> dict[str, str]:
    chosen: dict[str, str] = {}

    def add(cid, why):
        chosen.setdefault(cid, why)

    for cid in FORCE_INCLUDE:
        add(cid, "previously flagged")

    df = crops.copy()
    df["pw"] = df.cover_proportions.map(
        lambda c: json.loads(c).get("permanent_water", 0.0))
    df["bare"] = df.cover_proportions.map(
        lambda c: json.loads(c).get("bare_sparse_vegetation", 0.0)
        + json.loads(c).get("snow_and_ice", 0.0))
    df["crop_frac"] = df.cover_proportions.map(
        lambda c: json.loads(c).get("cropland", 0.0))

    for source_id, group in df.groupby("source_id"):
        add(group.loc[group.builtup_frac.idxmax()].crop_id,
            f"{source_id} densest")
        built = group[group.builtup_frac > 0].sort_values("builtup_frac")
        if len(built):
            add(built.iloc[len(built) // 2].crop_id, f"{source_id} median")
        add(group.sort_values("builtup_frac").iloc[0].crop_id,
            f"{source_id} rural")

    for _, row in df.nlargest(12, "builtup_frac").iterrows():
        add(row.crop_id, "dense urban")

    coastal = df[df.pw > 0.2].sample(min(400, int((df.pw > 0.2).sum())),
                                     random_state=SEED)
    n = 0
    for row in coastal.itertuples(index=False):
        if n >= 12:
            break
        if row.crop_id in chosen:
            continue
        if probe(row, store, lambda t: t.get("natural") == "coastline"):
            add(row.crop_id, f"coastal {row.source_id}")
            n += 1

    riverine = df[(df.pw > 0.02) & (df.pw <= 0.2)].sample(
        min(300, len(df)), random_state=SEED)
    n = 0
    for row in riverine.itertuples(index=False):
        if n >= 10:
            break
        if row.crop_id in chosen:
            continue
        if probe(row, store,
                 lambda t: t.get("waterway") in ("river", "canal")):
            add(row.crop_id, f"riverine {row.source_id}")
            n += 1

    for _, row in df[df.source_id.isin(["ch_swisstopo", "nz_linz", "si_dof"])
                     ].nlargest(8, "bare").iterrows():
        add(row.crop_id, f"alpine/bare {row.source_id}")

    rail_sample = df.sample(min(800, len(df)), random_state=SEED)
    n = 0
    for row in rail_sample.itertuples(index=False):
        if n >= 8:
            break
        if row.crop_id in chosen:
            continue
        if probe(row, store, lambda t: t.get("railway") in RAIL_HALF
                 and t.get("tunnel") is None):
            add(row.crop_id, f"railway {row.source_id}")
            n += 1

    for _, row in df.nlargest(6, "crop_frac").iterrows():
        add(row.crop_id, "cropland")

    fallback = df[df.ref_date_is_fallback].nlargest(2, "builtup_frac")
    for _, row in fallback.iterrows():
        add(row.crop_id, "fallback ref_date")

    for row in df.sort_values("crop_id").itertuples(index=False):
        cells = osm_local.cells_for(query_bbox(row))
        if not any(osm_local.cell_path(store, c).exists() for c in cells):
            add(row.crop_id, "no store cells (expected empty)")
            break

    return chosen


def composite(row, arr, hr_png: Path, out_png: Path) -> None:
    from PIL import Image

    hr = Image.open(hr_png).convert("RGB").resize((512, 512), Image.LANCZOS)
    dist = arr[5].astype(np.float32) / 255.0
    panel = np.empty((1024, 1024, 3), dtype=np.float32)
    panel[...] = (28.0 + 62.0 * dist)[..., None]      # faint EDT backdrop
    for channel, rgb in PAINT:
        mask = arr[channel] > 0
        panel[mask] = rgb
    right = Image.fromarray(panel.astype(np.uint8)).resize(
        (512, 512), Image.LANCZOS)
    out = Image.new("RGB", (1024, 512))
    out.paste(hr, (0, 0))
    out.paste(right, (512, 0))
    out.save(out_png, "PNG", optimize=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", type=Path,
                    default=VEGA_DATA / "corpus" / "osm_store_v2")
    ap.add_argument("--out", type=Path,
                    default=Path("reports/s_core_v3_signoff"))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    crops = load_crops()
    picks = pick(crops, args.store)
    print(f"{len(picks)} sign-off crops", flush=True)
    by_id = crops.set_index("crop_id", drop=False)

    manifest = []
    for cid, why in sorted(picks.items()):
        row = by_id.loc[cid]
        elements = osm_local.load_elements(query_bbox(row), store=args.store)
        arr = rasterize_crop(row, elements)
        composite(row, arr, EXPORT_ROOT / row.png_path,
                  args.out / f"{cid}.png")
        manifest.append({"crop_id": cid, "why": why,
                         "source_id": row.source_id,
                         "n_elements": len(elements), **channel_stats(arr)})
    (args.out / "sample_manifest.json").write_text(
        json.dumps(manifest, indent=2))
    print(f"-> {args.out} ({len(manifest)} composites)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
