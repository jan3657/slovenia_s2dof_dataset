"""Tests for the shared conditioning-grid operator (contract agreed with ds/loader).

Sampler semantics under test: bilinear at destination pixel CENTERS
(center = index + 0.5 under the affine), pyproj always_xy CRS bridging,
mask-aware weight renormalisation, float64 accumulation -> float32 out.
"""
import numpy as np
import pytest
from pyproj import Transformer

from data.sidecars import cond_grid


def T(a, b, c, d, e, f):
    return (float(a), float(b), float(c), float(d), float(e), float(f))


class TestResampleBilinear:
    def test_identity_same_grid(self):
        rng = np.random.default_rng(0)
        src = rng.random((8, 8)).astype(np.float32)
        t = T(1, 0, 0, 0, -1, 8)
        out, valid = cond_grid.resample_bilinear(src, t, t, dst_shape=(8, 8))
        assert out.dtype == np.float32
        assert valid.all()
        np.testing.assert_allclose(out, src, atol=1e-6)

    def test_aligned_2x_downsample_averages_quads(self):
        src = np.arange(16, dtype=np.float32).reshape(4, 4)
        t_src = T(1, 0, 0, 0, -1, 4)
        t_dst = T(2, 0, 0, 0, -2, 4)
        out, valid = cond_grid.resample_bilinear(src, t_src, t_dst, dst_shape=(2, 2))
        assert valid.all()
        expect = np.array([[src[:2, :2].mean(), src[:2, 2:].mean()],
                           [src[2:, :2].mean(), src[2:, 2:].mean()]])
        np.testing.assert_allclose(out, expect, atol=1e-6)

    def test_constant_survives_reprojection(self):
        # UTM33N source, Slovene D96/TM destination, overlapping ground.
        lon, lat = 14.5, 46.05
        to_utm = Transformer.from_crs("EPSG:4326", "EPSG:32633", always_xy=True)
        to_d96 = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
        ux, uy = to_utm.transform(lon, lat)
        dx, dy = to_d96.transform(lon, lat)
        # src: 200x200 @ 10 m centred on the point
        x0 = np.floor(ux / 10) * 10 - 1000
        y1 = np.ceil(uy / 10) * 10 + 1000
        src = np.full((200, 200), 0.7, np.float32)
        t_src = T(10, 0, x0, 0, -10, y1)
        # dst: 64x64 @ 8 m centred on the point, in D96
        t_dst = T(8, 0, dx - 256, 0, -8, dy + 256)
        out, valid = cond_grid.resample_bilinear(
            src, t_src, t_dst, src_crs="EPSG:32633", dst_crs="EPSG:3794",
            dst_shape=(64, 64))
        assert valid.all()
        np.testing.assert_allclose(out, 0.7, atol=1e-5)

    def test_mask_renormalisation(self):
        src = np.array([[1, 3], [5, 7]], np.float32)
        t_src = T(1, 0, 0, 0, -1, 2)
        # single dst pixel whose center lands exactly between the 4 src centers
        t_dst = T(1, 0, 0.5, 0, -1, 1.5)
        vmask = np.array([[False, True], [True, True]])
        out, valid = cond_grid.resample_bilinear(
            src, t_src, t_dst, src_valid=vmask, dst_shape=(1, 1))
        assert valid.all()
        np.testing.assert_allclose(out[0, 0], (3 + 5 + 7) / 3.0, atol=1e-6)

    def test_all_invalid_yields_invalid(self):
        src = np.ones((2, 2), np.float32)
        t_src = T(1, 0, 0, 0, -1, 2)
        t_dst = T(1, 0, 0.5, 0, -1, 1.5)
        vmask = np.zeros((2, 2), bool)
        out, valid = cond_grid.resample_bilinear(
            src, t_src, t_dst, src_valid=vmask, dst_shape=(1, 1))
        assert not valid.any()
        assert out[0, 0] == 0.0

    def test_out_of_bounds_is_invalid(self):
        src = np.ones((4, 4), np.float32)
        t_src = T(1, 0, 0, 0, -1, 4)
        # dst shifted 10 px east: entirely outside src
        t_dst = T(1, 0, 20, 0, -1, 4)
        out, valid = cond_grid.resample_bilinear(src, t_src, t_dst, dst_shape=(4, 4))
        assert not valid.any()

    def test_multiband_matches_per_band(self):
        rng = np.random.default_rng(1)
        src = rng.random((3, 6, 6)).astype(np.float32)
        t_src = T(1, 0, 0, 0, -1, 6)
        t_dst = T(2, 0, 0, 0, -2, 6)
        out, valid = cond_grid.resample_bilinear(src, t_src, t_dst, dst_shape=(3, 3))
        assert out.shape == (3, 3, 3)
        for c in range(3):
            oc, _ = cond_grid.resample_bilinear(src[c], t_src, t_dst, dst_shape=(3, 3))
            np.testing.assert_allclose(out[c], oc, atol=0)


class TestGrids:
    BBOX = (380928.0, 121856.0, 381952.0, 122880.0)  # 1024 m in EPSG:3794

    def test_conditioning_transform(self):
        t = cond_grid.conditioning_transform(self.BBOX[0], self.BBOX[3])
        assert t == (8.0, 0.0, 380928.0, 0.0, -8.0, 122880.0)
        # corner check: pixel edge (128,128) reproduces the SE corner
        assert t[0] * 128 + t[2] == self.BBOX[2]
        assert t[4] * 128 + t[5] == self.BBOX[1]

    def test_s2_utm_grid_slovenia(self):
        epsg, t, (h, w) = cond_grid.s2_utm_grid_for_bbox(self.BBOX, "EPSG:3794")
        assert epsg == "EPSG:32633"
        assert t[0] == 10.0 and t[4] == -10.0
        assert t[2] % 10 == 0 and t[5] % 10 == 0
        tr = Transformer.from_crs("EPSG:3794", "EPSG:32633", always_xy=True)
        w_, s_, e_, n_ = self.BBOX
        xs, ys = tr.transform([w_, e_, w_, e_], [s_, s_, n_, n_])
        assert t[2] <= min(xs) - 20 and t[2] + w * 10 >= max(xs) + 20
        assert t[5] >= max(ys) + 20 and t[5] - h * 10 <= min(ys) - 20
        # sane size: ~1064-1100 m extent -> 107..114 px
        assert 104 <= w <= 116 and 104 <= h <= 116

    def test_s2_utm_grid_southern_hemisphere(self):
        # NZ crop (EPSG:2193) from the contract fixtures
        bbox = (1749000.0, 5426000.0, 1750024.0, 5427024.0)
        epsg, t, _ = cond_grid.s2_utm_grid_for_bbox(bbox, "EPSG:2193")
        assert epsg == "EPSG:32760"  # lon 174.79, lat -41.3

    def test_version_constant(self):
        assert isinstance(cond_grid.GRID_OPERATOR_VERSION, str)
