"""Parity lock: data/sidecars/cond_grid.py vs the canonical shared operator.

The deploy loader's semcond/loader/conditioning_grid.py (ds/loader branch of
semantic_conditioning) is the canonical conditioning-grid operator; lr_synth
stage 3/4 must be bit-identical to it (spec §4 "exactly the same operator").
Pinned 2026-08-18 by the ds/loader agent:
commit 61d88aaff301931f8abc9153da9350a294c6d3e1, GRID_OPERATOR_VERSION 1.0.
"""
import hashlib
import sys
from pathlib import Path

import numpy as np
import pytest

from data.sidecars import cond_grid as mine

DS_LOADER_DIR = Path("/ceph/hpc/home/drolej/projects/worktrees/ds-loader")
CANONICAL_FILE = DS_LOADER_DIR / "semcond/loader/conditioning_grid.py"
PINNED_SHA256 = "8582a9c0da5fc667e4fb83dd4d9d84ff026ce344949ed218a525fe99f5830d9f"

pytestmark = pytest.mark.skipif(
    not CANONICAL_FILE.exists(),
    reason="ds-loader worktree not present on this machine")


@pytest.fixture(scope="module")
def canon():
    sys.path.insert(0, str(DS_LOADER_DIR))
    from semcond.loader import conditioning_grid
    yield conditioning_grid
    sys.path.remove(str(DS_LOADER_DIR))


def test_canonical_file_is_the_pinned_version():
    got = hashlib.sha256(CANONICAL_FILE.read_bytes()).hexdigest()
    assert got == PINNED_SHA256, (
        "canonical conditioning_grid.py changed — re-verify parity, then "
        "update PINNED_SHA256 and the pin recorded in lr_synth params")


def test_version_matches(canon):
    assert canon.GRID_OPERATOR_VERSION == mine.GRID_OPERATOR_VERSION


def test_bit_parity_random_grids(canon):
    rng = np.random.default_rng(7)
    for k in range(25):
        H, W = rng.integers(5, 40, 2)
        src = rng.random((H, W)).astype(np.float32)
        ts = (float(rng.uniform(0.5, 12)), 0.0, float(rng.uniform(-1e3, 1e3)),
              0.0, -float(rng.uniform(0.5, 12)), float(rng.uniform(-1e3, 1e3)))
        h, w = rng.integers(3, 30, 2)
        td = (float(rng.uniform(0.5, 15)), 0.0, ts[2] + float(rng.uniform(-20, 20)),
              0.0, -float(rng.uniform(0.5, 15)), ts[5] + float(rng.uniform(-20, 20)))
        sv = rng.random((H, W)) > 0.2
        a1, v1 = mine.resample_bilinear(src, ts, td, src_valid=sv, dst_shape=(h, w))
        a2, v2 = canon.resample_to_conditioning_grid(
            src, ts, td, src_valid=sv, dst_shape=(h, w))
        assert np.array_equal(a1, a2) and np.array_equal(v1, v2), f"case {k}"


def test_bit_parity_crs_path_multiband(canon):
    rng = np.random.default_rng(11)
    from pyproj import Transformer
    src = rng.random((3, 120, 120)).astype(np.float32)
    ts = (10.0, 0.0, 461000.0, 0.0, -10.0, 5101000.0)
    tr = Transformer.from_crs("EPSG:32633", "EPSG:3794", always_xy=True)
    cx, cy = tr.transform(461000 + 600, 5101000 - 600)
    td = (8.0, 0.0, cx - 512, 0.0, -8.0, cy + 512)
    a1, v1 = mine.resample_bilinear(src, ts, td, src_crs="EPSG:32633",
                                    dst_crs="EPSG:3794", dst_shape=(128, 128))
    a2, v2 = canon.resample_to_conditioning_grid(
        src, ts, td, src_crs="EPSG:32633", dst_crs="EPSG:3794",
        dst_shape=(128, 128))
    assert np.array_equal(a1, a2) and np.array_equal(v1, v2)
