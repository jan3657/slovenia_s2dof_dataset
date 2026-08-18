import datetime
import hashlib

import numpy as np
import pytest

from data.sidecars import s2stack_core as core


class TestS2Window:
    def test_snap_and_shape(self):
        # Slovenian national grid crop reprojected into the S2 UTM zone.
        t10, t20 = core.s2_window(
            (380928.0, 121856.0, 381952.0, 122880.0),
            "EPSG:3794", "EPSG:32633")
        # origins snapped to the 20 m lattice (so both the 10 m and 20 m
        # granule lattices are hit exactly) and shared between grids
        assert t10.c % 20 == 0 and t10.f % 20 == 0
        assert (t20.c, t20.f) == (t10.c, t10.f)
        assert (t10.a, t10.e) == (10.0, -10.0)
        assert (t20.a, t20.e) == (20.0, -20.0)

    def test_window_covers_reprojected_footprint_centre(self):
        bbox = (380928.0, 121856.0, 381952.0, 122880.0)
        t10, _ = core.s2_window(bbox, "EPSG:3794", "EPSG:32633")
        from pyproj import Transformer
        tr = Transformer.from_crs("EPSG:3794", "EPSG:32633", always_xy=True)
        cx, cy = tr.transform((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
        # centre of the 128x128@10m window is within one 20 m snap of the
        # reprojected crop centre
        wx = t10.c + 64 * 10
        wy = t10.f - 64 * 10
        assert abs(wx - cx) < 20 and abs(wy - cy) < 20

    def test_same_crs_passthrough(self):
        t10, _ = core.s2_window((500000.0, 4649776.0, 501024.0, 4650800.0),
                                "EPSG:32610", "EPSG:32610")
        assert t10.c == 499860.0        # 500512 - 640 = 499872, snapped to 20
        assert t10.f == 4650940.0       # 4650288 + 640 = 4650928, snapped up


class TestCloudStats:
    def test_all_clear(self):
        scl = np.full((64, 64), 4, np.uint8)          # vegetation
        cloud, cov = core.cloud_stats(scl)
        assert cloud == 0.0 and cov == 1.0

    def test_mixed(self):
        scl = np.full((64, 64), 4, np.uint8)
        scl[:32] = 9                                   # cloud high prob
        scl[:, :8] = 0                                 # nodata stripe
        cloud, cov = core.cloud_stats(scl)
        valid = (scl != 0).sum()
        assert cov == pytest.approx(valid / 4096)
        assert cloud == pytest.approx((np.isin(scl, (3, 8, 9, 10)).sum()) / valid)

    def test_all_nodata(self):
        cloud, cov = core.cloud_stats(np.zeros((64, 64), np.uint8))
        assert cloud == 1.0 and cov == 0.0

    def test_shadow_and_cirrus_count_as_cloud(self):
        scl = np.full((64, 64), 4, np.uint8)
        scl[:16] = 3
        scl[16:32] = 10
        cloud, _ = core.cloud_stats(scl)
        assert cloud == pytest.approx(0.5)


class TestBoaOffset:
    @pytest.mark.parametrize("baseline,offset", [
        ("05.10", -1000), ("04.00", -1000), ("03.01", 0), ("02.14", 0),
        (None, 0), ("", 0), ("99.99", -1000),
    ])
    def test_rule(self, baseline, offset):
        assert core.boa_offset(baseline) == offset


class TestDeterministicSavez:
    def test_bytes_identical_across_writes(self, tmp_path):
        arrays = {"b": np.arange(12, dtype=np.uint16).reshape(3, 4),
                  "a": np.array(["x", ""], dtype="U8"),
                  "m": np.bool_(True)}
        p1, p2 = tmp_path / "one.npz", tmp_path / "two.npz"
        core.deterministic_savez(p1, **arrays)
        core.deterministic_savez(p2, **arrays)
        h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        assert h(p1) == h(p2)

    def test_roundtrip(self, tmp_path):
        p = tmp_path / "x.npz"
        core.deterministic_savez(p, z=np.full((2, 2), 7, np.uint8),
                                 s=np.array("EPSG:32633"))
        loaded = np.load(p, allow_pickle=False)
        assert loaded["z"].dtype == np.uint8 and loaded["z"].sum() == 28
        assert str(loaded["s"]) == "EPSG:32633"


def test_constants_match_spec():
    assert core.VERSION == "s2stack_v1.0"
    assert core.CLOUD_MAX == 0.35
    assert core.MIN_COVERAGE == 0.90
    assert core.BANDS_10M == ("B02", "B03", "B04", "B08")
    assert core.BANDS_20M == ("B05", "B06", "B07", "B8A", "B11", "B12")
    assert core.ANCHOR_MMDD == ((1, 15), (4, 15), (7, 15), (10, 15))
    assert core.ANCHOR_MAX_DOY_DIST == 45
    assert core.S2_EPOCH == datetime.date(2015, 6, 27)
