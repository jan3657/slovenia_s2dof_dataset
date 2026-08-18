"""Tests for the fidelity metric functions."""
import numpy as np
from scipy.ndimage import gaussian_filter

from data.sidecars import lr_fidelity


def test_white_noise_has_flat_ish_spectrum():
    rng = np.random.default_rng(0)
    img = rng.normal(size=(128, 128))
    f, p = lr_fidelity.radial_power_spectrum(img)
    lo = p[(f > 0.05) & (f < 0.15)].mean()
    hi = p[(f > 0.35) & (f < 0.45)].mean()
    assert 0.5 < hi / lo < 2.0


def test_blur_removes_hf_power():
    rng = np.random.default_rng(1)
    img = rng.normal(size=(128, 128))
    f, p = lr_fidelity.radial_power_spectrum(img)
    fb, pb = lr_fidelity.radial_power_spectrum(gaussian_filter(img, 2.0))
    assert (lr_fidelity.hf_power_fraction(fb, pb, 0.4)
            < 0.1 * lr_fidelity.hf_power_fraction(f, p, 0.4))


def test_hf_fraction_bounds():
    f = np.linspace(0, 0.7, 64)
    p = np.ones(64)
    frac = lr_fidelity.hf_power_fraction(f, p, 0.4)
    assert abs(frac - (f > 0.4).mean()) < 1e-9
    assert lr_fidelity.hf_power_fraction(f, np.zeros(64)) == 0.0


def test_edge_energy_constant_is_zero():
    assert lr_fidelity.edge_energy(np.full((32, 32), 3.7)).max() == 0.0


def test_wasserstein_shift():
    rng = np.random.default_rng(2)
    a = rng.normal(size=20000)
    assert abs(lr_fidelity.wasserstein1(a, a + 0.5) - 0.5) < 0.02


def test_effective_psf_width_matches_blur():
    # σ 7.5 m on the 1 m grid → FWHM ≈ 2.355·7.5 ≈ 17.7 m; the 10 m bilinear
    # and 8 m conditioning steps widen it slightly. Sanity band, not exactness.
    k, fwhm_m = lr_fidelity.effective_psf(n_phases=2)
    assert k.shape == (33, 33)
    assert abs(k.sum() - 1.0) < 1e-6
    assert 16.0 <= fwhm_m <= 40.0


def test_s2_burst_to_cond_synthetic_stack():
    # constant-reflectance synthetic stack with the pinned s2stack schema
    from data.sidecars import cond_grid
    bbox = (380928.0, 121856.0, 381952.0, 122880.0)
    epsg, t10, (h, w) = cond_grid.s2_utm_grid_for_bbox(
        bbox, "EPSG:3794", margin_m=130.0)
    npz = {
        "b10": np.full((10, 4, h, w), 2000, np.uint16),
        "slot_type": np.array(["near"] * 6 + ["anchor_jan", "anchor_apr",
                                              "anchor_jul", "anchor_oct"]),
        "frame_valid": np.array([True] * 5 + [False] + [True] * 4),
        "coverage_10m": np.ones((10, h, w), np.uint8),
        "boa_add_offset": np.full(10, -1000, np.int16),
        "processing_baseline": np.array(["05.00"] * 10),
        "transform_10m": np.array(t10),
        "crs_10m": np.str_(epsg),
    }
    frames, valid = lr_fidelity.s2_burst_to_cond(npz, bbox, "EPSG:3794")
    assert frames.shape[0] == 5  # 6 near minus 1 invalid
    assert valid.all()
    np.testing.assert_allclose(frames, (2000 - 1000) / 10000.0, atol=1e-6)
