"""Tests for harmonisation fitting + noise calibration (synthetic data)."""
import numpy as np
import pytest

from data.sidecars import lr_harmonize, lr_synth


def _bands(rng, n, loc=0.2, scale=0.05):
    return [np.clip(rng.normal(loc, scale, n), 0, 1) for _ in range(3)]


class TestQuantileFit:
    def test_recovers_affine_shift(self):
        rng = np.random.default_rng(0)
        synth = {"si_dof": _bands(rng, 200_000)}
        target = {"si_dof": [0.5 * b + 0.03 for b in synth["si_dof"]]}
        fit = lr_harmonize.fit_quantile_maps(synth, target, n_quantiles=501,
                                             n0_pixels=1)
        m = lr_synth.QuantileMap(fit["providers"]["si_dof"])
        x = np.full((3, 8, 8), 0.2, np.float32)
        np.testing.assert_allclose(m.apply(x), 0.5 * 0.2 + 0.03, atol=2e-3)

    def test_low_support_shrinks_to_pool(self):
        rng = np.random.default_rng(1)
        big = _bands(rng, 500_000, loc=0.3)
        small = [b[:200] + 0.2 for b in _bands(rng, 200, loc=0.3)]
        synth = {"us_naip": big, "nz_linz": small}
        # target: identity for the pool, so the pooled map ~ identity-ish
        target = {"us_naip": big, "nz_linz": small}
        fit = lr_harmonize.fit_quantile_maps(synth, target, n_quantiles=101,
                                             n0_pixels=1_000_000)
        sup = fit["support"]
        assert sup["us_naip"]["n_pixels"] == 1_500_000
        assert sup["nz_linz"]["shrinkage_w"] < 0.001
        assert sup["us_naip"]["shrinkage_w"] > 0.5

    def test_maps_are_monotone_and_loadable(self):
        rng = np.random.default_rng(2)
        synth = {"si_dof": _bands(rng, 50_000)}
        target = {"si_dof": _bands(rng, 50_000, loc=0.25)}
        fit = lr_harmonize.fit_quantile_maps(synth, target, n_quantiles=201,
                                             n0_pixels=10)
        m = lr_synth.QuantileMap(fit["providers"]["si_dof"])  # raises if bad
        assert len(m.src_q[0]) == 201

    def test_missing_provider_target_uses_pool(self):
        rng = np.random.default_rng(3)
        synth = {"us_naip": _bands(rng, 100_000),
                 "it_fvg": _bands(rng, 100_000)}
        target = {"us_naip": [b + 0.1 for b in _bands(rng, 100_000)]}
        fit = lr_harmonize.fit_quantile_maps(synth, target, n_quantiles=101,
                                             n0_pixels=10)
        assert "it_fvg" in fit["providers"]
        assert fit["support"]["it_fvg"]["target_source"] == "pooled"


class TestNoiseCalibration:
    def test_recovers_sigma_from_frame_pairs(self):
        rng = np.random.default_rng(4)
        sigma_true = 0.004
        crops = []
        for _ in range(30):
            base = np.clip(rng.normal(0.2, 0.05, (3, 128, 128)), 0, 1)
            f1 = base + rng.normal(0, sigma_true, base.shape)
            f2 = base + rng.normal(0, sigma_true, base.shape)
            crops.append((f1.astype(np.float32), f2.astype(np.float32),
                          np.ones((128, 128), bool)))
        sig = lr_harmonize.calibrate_noise_sigma(crops)
        for c in range(3):
            assert sigma_true * 0.7 <= sig[c] <= sigma_true * 1.3

    def test_content_change_is_rejected_by_flat_mask(self):
        rng = np.random.default_rng(5)
        sigma_true = 0.003
        crops = []
        for _ in range(30):
            base = np.clip(rng.normal(0.2, 0.05, (3, 128, 128)), 0, 1)
            f1 = base + rng.normal(0, sigma_true, base.shape)
            f2 = base + rng.normal(0, sigma_true, base.shape)
            # a big seasonal content change in one quadrant
            f2[:, :64, :64] += 0.15
            crops.append((f1.astype(np.float32), f2.astype(np.float32),
                          np.ones((128, 128), bool)))
        sig = lr_harmonize.calibrate_noise_sigma(crops)
        for c in range(3):
            assert sig[c] <= sigma_true * 1.5  # robust to the change region
