"""Supply census: how much of each settlement class actually exists per block.

GHS-SMOD is 1 km EQUAL-AREA (Mollweide, ESRI:54009), so a cell count IS a km^2
count - no cosine correction, no reprojection of the raster. That is why this
runs in seconds where a per-cell WorldCover census over S3 would have taken
hours of network.

Answers the question the sampler design hangs on: are the corpus quotas
satisfiable from the ground that actually exists?
"""
import json
import sys

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.warp import transform_geom
from rasterio.windows import from_bounds

SMOD = ("/ceph/grid/home/jd3099/.cache/tmp/claude-1977553156/"
        "-ceph-grid-home-jd3099-projects-slovenia-s2dof-dataset/"
        "2fd0fb53-74b5-4a77-acf9-3c68c59f6891/scratchpad/smod/"
        "GHS_SMOD_E2020_GLOBE_R2023A_54009_1000_V2_0.tif")
BOUNDARIES = ("/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset/"
              "data/aerial/corpus/boundaries/admin_ne10m.geojson")

CLASSES = {30: "urban_centre", 23: "dense_urban_cluster", 22: "semi_dense_urban",
           21: "suburban", 13: "rural_cluster", 12: "low_density_rural",
           11: "very_low_density_rural", 10: "water"}

# Which countries feed which corpus block. si_neighbours is SI+AT+CH+IT per
# spec section 3; the Italian contribution is really only the north-east, so
# treat the IT number as an over-estimate and say so.
BLOCKS = {"si_neighbours": ["SI", "AT", "CH", "IT"],
          "eu_rest": ["DE", "NL", "ES"],
          "naip": ["US"],
          "southern": ["NZ"]}


def census(iso_codes):
    feats = [f for f in json.load(open(BOUNDARIES))["features"]
             if f["properties"].get("iso_a2") in iso_codes]
    if not feats:
        return None, 0
    counts = {}
    with rasterio.open(SMOD) as src:
        for f in feats:
            geom = transform_geom("EPSG:4326", src.crs, f["geometry"])
            xs, ys = [], []
            def walk(c):
                if isinstance(c[0], (int, float)):
                    xs.append(c[0]); ys.append(c[1])
                else:
                    for x in c: walk(x)
            walk(geom["coordinates"])
            try:
                win = from_bounds(min(xs), min(ys), max(xs), max(ys),
                                  src.transform).round_offsets().round_lengths()
                arr = src.read(1, window=win)
                if arr.size == 0:
                    continue
                mask = geometry_mask([geom], out_shape=arr.shape, invert=True,
                                     transform=src.window_transform(win))
            except Exception as e:                       # noqa: BLE001
                print(f"    skip {f['properties'].get('unit')}: {e}", file=sys.stderr)
                continue
            vals, cnt = np.unique(arr[mask], return_counts=True)
            for v, n in zip(vals, cnt):
                counts[int(v)] = counts.get(int(v), 0) + int(n)
    return counts, len(feats)


print(f"{'block':16s} {'urban_ctr':>10s} {'dense_uc':>10s} {'semi_dense':>11s} "
      f"{'suburban':>10s} {'rural_clu':>10s} {'low_rural':>11s} {'vlow_rural':>11s}")
print("-" * 92)
totals = {}
for block, isos in BLOCKS.items():
    c, n = census(isos)
    if c is None:
        print(f"{block:16s}  (no features for {isos})"); continue
    totals[block] = c
    row = [c.get(k, 0) for k in (30, 23, 22, 21, 13, 12, 11)]
    print(f"{block:16s} " + " ".join(f"{v:>10,}" for v in row[:1])
          + " " + " ".join(f"{v:>10,}" for v in row[1:2])
          + " " + " ".join(f"{v:>11,}" for v in row[2:3])
          + " " + " ".join(f"{v:>10,}" for v in row[3:5])
          + " " + " ".join(f"{v:>11,}" for v in row[5:]))

print()
print("All figures are km^2 of ground (1 km equal-area cells).")
print()

# The question that matters: crops are 1024 m -> 1.048 km^2 each, non-overlapping.
CROP_KM2 = 1.024 * 1.024
PILOT = 50_000
SHARES = {"si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}
BUILT_SHARE = 0.36           # the merged built quota agreed with the owner

print(f"{'block':16s} {'crops':>8s} {'built needed km2':>17s} "
      f"{'built available':>16s} {'ratio':>8s}")
print("-" * 70)
for block, share in SHARES.items():
    if block not in totals:
        continue
    crops = round(PILOT * share)
    need = crops * BUILT_SHARE * CROP_KM2
    have = sum(totals[block].get(k, 0) for k in (30, 23, 22, 21))
    ratio = have / need if need else float("inf")
    flag = "  <-- SHORT" if ratio < 1.0 else ("  (tight)" if ratio < 3 else "")
    print(f"{block:16s} {crops:>8,} {need:>17,.0f} {have:>16,} {ratio:>7.1f}x{flag}")
