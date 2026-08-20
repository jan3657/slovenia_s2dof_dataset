#!/usr/bin/env python
"""Stratified visual validation of s_core_v3.0 before the full run (§15).

    python scripts/s_core_validate.py [--store .../osm_store_v2] \
        [--out reports/s_core_v3_validation]

~20 crops, chosen deterministically: per source region the densest and a
median built-up crop, plus targeted picks (most water, a railway crop, a
fallback-date crop, an empty-cells crop). Each gets the real rasteriser
output rendered over its HR PNG — reading HR pixels to make a report a
human reviews is fine; no channel is derived from them. The full run is
gated on a human sign-off over this report.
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
    CHANNELS, RAIL_HALF, build_config, channel_stats, query_bbox,
    rasterize_crop,
)
from data.sidecars.contract import EXPORT_ROOT, load_crops

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))
SEED = 20260818

OVERLAY_RGB = {0: (0.90, 0.10, 0.10),   # buildings — red
               1: (1.00, 0.55, 0.00),   # major roads — orange
               2: (1.00, 0.90, 0.10),   # minor roads — yellow
               3: (0.60, 0.20, 0.80),   # railways — purple
               4: (0.15, 0.40, 1.00)}   # water — blue
ALPHA = 0.55


def water_frac(cover: str) -> float:
    return json.loads(cover).get("permanent_water", 0.0)


def pick_crops(crops, store: Path) -> list[tuple[str, str]]:
    """[(crop_id, why)] — deterministic, metadata-first, one store probe."""
    chosen: dict[str, str] = {}

    def add(crop_id: str, why: str) -> None:
        chosen.setdefault(crop_id, why)

    for source_id, group in crops.groupby("source_id"):
        dense = group.loc[group.builtup_frac.idxmax()]
        add(dense.crop_id, f"{source_id}: densest built-up "
            f"({dense.builtup_frac:.2f})")
        built = group[group.builtup_frac > 0].sort_values("builtup_frac")
        typical = (built.iloc[len(built) // 2] if len(built)
                   else group.sort_values("crop_id").iloc[len(group) // 2])
        add(typical.crop_id, f"{source_id}: median built-up "
            f"({typical.builtup_frac:.2f})")

    wf = crops.cover_proportions.map(water_frac)
    add(crops.loc[wf.idxmax()].crop_id, f"most water ({wf.max():.2f})")

    fallback = crops[crops.ref_date_is_fallback]
    if len(fallback):
        pick = fallback.loc[fallback.builtup_frac.idxmax()]
        add(pick.crop_id, "fallback ref_date, densest built-up")

    # one crop whose cells hold a railway, probed from a seeded sample
    sample = crops.sample(min(400, len(crops)),
                          random_state=SEED).itertuples(index=False)
    for row in sample:
        if row.crop_id in chosen:
            continue
        try:
            elements = osm_local.load_elements(query_bbox(row), store=store)
        except Exception:
            continue
        rails = [e for e in elements
                 if e["tags"].get("railway") in RAIL_HALF
                 and e["tags"].get("tunnel") is None]
        if not rails:
            continue
        # the store prefilters by way-extent bbox, so a distant mainline can
        # ride along — only a geometric hit makes this crop a rail example
        from shapely.geometry import box as _box

        from data.aerial.corpus.osm_vectors import to_geometries
        crop_poly = _box(row.bbox_west, row.bbox_south,
                         row.bbox_east, row.bbox_north)
        if any(g["geom"].intersects(crop_poly)
               for g in to_geometries(rails, row.crs)):
            add(row.crop_id, "railway present (probed)")
            break

    # two coastal crops: the coastline-fill path must be seen working
    coastal = crops[crops.cover_proportions.map(water_frac) > 0.2]
    found_sources: set[str] = set()
    for row in coastal.sample(min(300, len(coastal)),
                              random_state=SEED).itertuples(index=False):
        if row.crop_id in chosen or row.source_id in found_sources:
            continue
        try:
            elements = osm_local.load_elements(query_bbox(row), store=store)
        except Exception:
            continue
        if any(e["tags"].get("natural") == "coastline" for e in elements):
            add(row.crop_id, "coastline present (probed)")
            found_sources.add(row.source_id)
            if len(found_sources) == 2:
                break

    # one crop with no present cells — the honest-empty raster
    for row in crops.sort_values("crop_id").itertuples(index=False):
        cells = osm_local.cells_for(query_bbox(row))
        if not any(osm_local.cell_path(store, c).exists() for c in cells):
            add(row.crop_id, "no present store cells (expected empty)")
            break

    return list(chosen.items())[:22]


def render(row, arr, hr_png: Path, out_png: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    hr = plt.imread(hr_png)
    overlay = hr[..., :3].astype(float).copy()
    for ch, rgb in OVERLAY_RGB.items():
        mask = arr[ch] > 0
        overlay[mask] = (1 - ALPHA) * overlay[mask] + ALPHA * np.array(rgb)

    fig, axes = plt.subplots(2, 5, figsize=(26, 11))
    axes[0, 0].imshow(hr)
    axes[0, 0].set_title("HR")
    axes[0, 1].imshow(overlay)
    axes[0, 1].set_title("HR + s_core overlay")
    axes[0, 2].imshow(arr[5], cmap="magma", vmin=0, vmax=255)
    axes[0, 2].set_title(CHANNELS[5])
    legend = "\n".join(
        f"{name}: {c}" for name, c in
        zip(CHANNELS[:5], ["red", "orange", "yellow", "purple", "blue"]))
    axes[0, 3].text(0.05, 0.55, f"{row.crop_id}\n{row.source_id}\n\n{legend}",
                    fontsize=13, va="center", family="monospace")
    axes[0, 3].axis("off")
    axes[0, 4].axis("off")
    for i in range(5):
        axes[1, i].imshow(arr[i], cmap="gray", vmin=0, vmax=255)
        axes[1, i].set_title(CHANNELS[i])
    for ax in axes.flat:
        ax.set_xticks([])
        ax.set_yticks([])
    fig.tight_layout()
    fig.savefig(out_png, dpi=72)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", type=Path,
                    default=VEGA_DATA / "corpus" / "osm_store_v2")
    ap.add_argument("--out", type=Path,
                    default=Path("reports/s_core_v3_validation"))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    crops = load_crops()
    picks = pick_crops(crops, args.store)
    print(f"{len(picks)} validation crops")
    by_id = crops.set_index("crop_id", drop=False)

    rows = []
    for crop_id, why in picks:
        row = by_id.loc[crop_id]
        elements = osm_local.load_elements(query_bbox(row), store=args.store)
        arr = rasterize_crop(row, elements)
        out_png = args.out / f"{crop_id}.png"
        render(row, arr, EXPORT_ROOT / row.png_path, out_png)
        stats = channel_stats(arr)
        rows.append({"crop_id": crop_id, "why": why,
                     "source_id": row.source_id,
                     "n_elements": len(elements), **stats})
        print(f"  {crop_id}: {why} ({len(elements)} elements)")

    lines = ["# s_core_v3.0 visual validation (pre-run)", "",
             "Sign-off gate for the full 64,626-crop build (spec §15: "
             "structural rasterisation is visually validated on a "
             "stratified sample).", "",
             "## Build config", "", "```json",
             json.dumps(build_config(), indent=2), "```", "",
             "## Known limitations to judge", "",
             "- The store holds OSM *ways* only: multipolygon-relation "
             "geometry (large riverbanks, some lakes, courtyard buildings) "
             "is absent. Judge whether water/building coverage is "
             "acceptable on these overlays.",
             "- Tunnels and covered ways are excluded on purpose.",
             "- Buffer half-widths are the build_config values above.", "",
             "## Crops", ""]
    for r in rows:
        lines += [f"### {r['crop_id']}", "",
                  f"*{r['why']}* — source `{r['source_id']}`, "
                  f"{r['n_elements']} elements, fractions: "
                  + ", ".join(f"{k.removeprefix('frac_')} {v:.4f}"
                              for k, v in r.items()
                              if k.startswith("frac_")), "",
                  f"![{r['crop_id']}]({r['crop_id']}.png)", ""]
    (args.out / "report.md").write_text("\n".join(lines))
    (args.out / "stats.json").write_text(json.dumps(rows, indent=2))
    print(f"-> {args.out / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
