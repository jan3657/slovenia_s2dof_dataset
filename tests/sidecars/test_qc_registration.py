import numpy as np
import pytest

from data.sidecars import qc_registration as qc


def checker(n=102, cell=6, seed=3):
    rng = np.random.default_rng(seed)
    base = rng.normal(0, 1, (n // cell + 2, n // cell + 2))
    img = np.kron(base, np.ones((cell, cell)))[:n, :n]
    return img.astype(np.float32)


class TestPhaseCorrelate:
    def test_zero_shift_identical(self):
        img = checker()
        dy, dx, score = qc.phase_correlate(img, img)
        assert abs(dy) < 0.3 and abs(dx) < 0.3
        assert score > 0.5

    @pytest.mark.parametrize("shift", [(3, 0), (0, -4), (5, 2)])
    def test_known_integer_shift_recovered(self, shift):
        img = checker(128)
        sy, sx = shift
        moved = np.roll(np.roll(img, sy, axis=0), sx, axis=1)
        dy, dx, score = qc.phase_correlate(img[13:115, 13:115],
                                           moved[13:115, 13:115])
        assert abs(dy - sy) < 0.6 and abs(dx - sx) < 0.6
        assert score > 0.1

    def test_uncorrelated_scores_low(self):
        # white noise, not two same-cell checkers: those share their block
        # grid and are genuinely correlated at some lag (~0.16).
        a = np.random.default_rng(1).normal(0, 1, (102, 102)).astype(np.float32)
        b = np.random.default_rng(2).normal(0, 1, (102, 102)).astype(np.float32)
        _, _, score = qc.phase_correlate(a, b)
        assert score < 0.1

    def test_deterministic(self):
        a, b = checker(seed=5), np.roll(checker(seed=5), 2, axis=1)
        assert qc.phase_correlate(a, b) == qc.phase_correlate(a, b)


class TestHrGrey:
    def test_downsample_shape_and_range(self, tmp_path):
        from PIL import Image
        rgb = (np.random.default_rng(0).uniform(0, 255, (1024, 1024, 3))
               .astype(np.uint8))
        p = tmp_path / "crop.png"
        Image.fromarray(rgb).save(p)
        g = qc.hr_grey_10m(p)
        assert g.shape == (102, 102) and g.dtype == np.float32
        assert 100 < g.mean() < 155         # block means of uniform noise
