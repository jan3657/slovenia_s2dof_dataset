"""
data/structure/pack_S.py — pack S_core_v0 (oracle) into the corpus npz as key `S_oracle_core`.
================================================================================================
v4-native: builds the structure oracle from the per-pair `osm_raster` (already pre-aligned @2.5m on
bbox_core; D1 offset ≈0) + `hr_2.5` (RGB → ExG vegetation), so NO Overpass sweep and NO per-tile
sidecar files → eliminates the inode stall. Writes a uint8 [9,512,512] `S_oracle_core` key back into
each pair npz IN PLACE (atomic temp-then-replace; all existing arrays preserved — same additive
pattern v4 used for osm_raster). Versioned via meta.

S_core_v0 (9 ch, [0,1]→uint8×255), fixed order:
  0 building_occupancy   (osm building fill)
  1 building_boundary    (morph-gradient of building → dilated/softened ridge)
  2 road_corridor        (osm)
  3 road_centerline      (osm → dilated/softened)
  4 rail                 (osm → dilated/softened)        ← added per v4
  5 vegetation           (HR ExG sigmoid, ~0 under building/road)
  6 water                (osm, ~0 under building/road)
  7 bare_or_other        (catch-all)
  8 confidence           (vector-backed high / image-only mid / building w/o edge support down)

    source scripts/_env.sh
    TMPDIR=/tmp python data/structure/pack_S.py            # all pairs (idempotent unless --force)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np
from scipy import ndimage

from data.slovenia.coregister_pairs import _lum, _grad

log = logging.getLogger("pack_S")
PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
VERSION = "S_core_v0"
KEY = "S_oracle_core"
CHANNELS = ["building_occupancy", "building_boundary", "road_corridor", "road_centerline", "rail",
            "vegetation", "water", "bare_or_other", "confidence"]


def _soft_ridge(binary, dilate_iter=3, sigma=2.0):
    d = ndimage.binary_dilation(binary, iterations=dilate_iter).astype(np.float32)
    g = ndimage.gaussian_filter(d, sigma=sigma)
    return np.clip(g / (g.max() + 1e-6), 0, 1)


def build_S(osm, layers, hr):
    """osm [6,512,512] uint8, layers=name list, hr [3,512,512] float32 → S [9,512,512] float32 [0,1]."""
    ch = {n: osm[layers.index(n)].astype(np.float32) / 255.0 for n in layers}
    bld, corr, cl, wat, rail = ch["building"], ch["road_corridor"], ch["road_centerline"], ch["water"], ch["rail"]
    occ = bld
    bmask = bld > 0.4
    boundary = _soft_ridge(bmask ^ ndimage.binary_erosion(bmask))            # morph-gradient ridge
    rcl = _soft_ridge(cl > 0.4)
    rail_r = _soft_ridge(rail > 0.4)
    ownership = np.clip(occ + corr, 0, 1)
    free = 1.0 - ownership
    R, G, B = hr[0], hr[1], hr[2]
    veg = 1.0 / (1.0 + np.exp(-((2.0 * G - R - B) - 0.04) / 0.06))           # ExG → veg-likelihood
    veg = veg * free
    water = wat * free
    bare = np.clip(free - np.maximum(veg, water), 0, 1)
    edge = _grad(_lum(hr)); edge = (edge - edge.min()) / (np.ptp(edge) + 1e-6)
    vec_struct = np.clip(np.maximum.reduce([occ, corr, wat, rail]), 0, 1)
    conf = 0.55 + 0.45 * vec_struct
    es = ndimage.gaussian_filter(edge, 1.0)
    conf[bmask] *= (0.6 + 0.4 * np.clip(es[bmask] * 3, 0, 1))
    S = np.stack([occ, boundary, corr, rcl, rail_r, veg, water, bare, np.clip(conf, 0, 1)])
    return S.astype(np.float32)


def pack_one(path: Path, force=False):
    d = dict(np.load(path, allow_pickle=True))
    if KEY in d and not force:
        return "skip"
    meta = json.loads(str(d["meta"]))
    layers = meta.get("osm_layers")
    if "osm_raster" not in d or not layers or "hr_2.5" not in d:
        return "no_inputs"
    S = build_S(d["osm_raster"], layers, d["hr_2.5"].astype(np.float32))
    d[KEY] = (np.clip(S, 0, 1) * 255).astype(np.uint8)
    meta["S_oracle_core_version"] = VERSION
    meta["S_oracle_core_channels"] = CHANNELS
    meta["S_oracle_core_note"] = "from osm_raster+HR ExG (D1 offset~0); uint8/255; thin ch dilated for x8 encode"
    d["meta"] = json.dumps(meta)
    from data.slovenia.npz_io import save_npz
    save_npz(path, **d)                                                      # atomic; uncompressed (SLOVENIA_NPZ_COMPRESS overrides)
    return "packed"


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--cells", default=None)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    # via npz_io.pair_paths: the bare glob this replaced excluded `__S_core_v0` but still matched the
    # v5.1 <cell>.sv2.npz / <cell>.synth.npz sidecars (their stems carry no "__").
    from data.slovenia.npz_io import pair_paths
    names = [p.name[:-4] for p in pair_paths(PAIRS, a.cells)]
    n_packed = n_skip = n_bad = 0
    for i, nm in enumerate(names):
        p = PAIRS / f"{nm}.npz"
        try:
            r = pack_one(p, a.force)
            if r == "packed":
                n_packed += 1
            elif r == "skip":
                n_skip += 1
            else:
                n_bad += 1; log.warning("  %s: %s", nm, r)
            if (i + 1) % 20 == 0 or r == "packed":
                log.info("[%d/%d] %s → %s", i + 1, len(names), nm, r)
        except Exception as e:
            n_bad += 1; log.warning("  %s FAILED: %r", nm, e)
    log.info("DONE: packed=%d skip=%d bad=%d  key=%s [9,512,512]uint8", n_packed, n_skip, n_bad, KEY)


if __name__ == "__main__":
    main()
