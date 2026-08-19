"""Tests for the v2.1 audit fixes: SCL fit masks + correlated noise."""
import numpy as np
import pytest

from data.sidecars import cond_grid, lr_fidelity, lr_harmonize, lr_synth

BBOX = (380928.0, 121856.0, 381952.0, 122880.0)
CRS = "EPSG:3794"


def synthetic_stack(scl_pattern, cloudprob=0):
    """Minimal pinned-schema stack: one valid 'near' frame."""
    epsg, t10, (h, w) = cond_grid.s2_utm_grid_for_bbox(BBOX, CRS, margin_m=130.0)
    t20 = (20.0, 0.0, t10[2], 0.0, -20.0, t10[5])
    h20, w20 = h // 2, w // 2
    scl = np.full((10, h20, w20), 4, np.uint8)
    scl[0] = scl_pattern(np.full((h20, w20), 4, np.uint8))
    return {
        "b10": np.full((10, 4, h, w), 2000, np.uint16),
        "slot_type": np.array(["near"] + ["anchor_jan"] * 9),
        "frame_valid": np.array([True] + [False] * 9),
        "coverage_10m": np.ones((10, h, w), np.uint8),
        "boa_add_offset": np.zeros(10, np.int16),
        "processing_baseline": np.array(["05.00"] * 10),
        "transform_10m": np.array(t10), "crs_10m": np.str_(epsg),
        "transform_20m": np.array(t20), "crs_20m": np.str_(epsg),
        "scl": scl,
        "cloudprob": np.full((10, h20, w20), cloudprob, np.uint8),
    }


class TestBurstMasks:
    def test_clean_scene_all_land(self):
        npz = synthetic_stack(lambda s: s)
        clean, land, clean_any = lr_fidelity.burst_masks_cond(npz, BBOX, CRS)
        assert clean.shape == (1, 128, 128)
        assert clean.mean() > 0.98 and land.mean() > 0.98

    def test_cloud_quadrant_masked(self):
        def pat(s):
            s[: s.shape[0] // 2, : s.shape[1] // 2] = 9  # cloud
            return s
        npz = synthetic_stack(pat)
        clean, land, clean_any = lr_fidelity.burst_masks_cond(npz, BBOX, CRS)
        assert 0.15 < (~clean[0]).mean() < 0.4   # ~a quadrant of the window
        assert land.mean() > 0.98                # clouds are not water/snow

    def test_snow_and_water_excluded_from_land(self):
        def pat(s):
            s[:, : s.shape[1] // 2] = 6           # water half
            s[: s.shape[0] // 4, :] = 11          # snow strip
            return s
        npz = synthetic_stack(pat)
        clean, land, clean_any = lr_fidelity.burst_masks_cond(npz, BBOX, CRS)
        assert (~land).mean() > 0.4
        assert not clean[0][~land].any()

    def test_cloudprob_threshold(self):
        npz = synthetic_stack(lambda s: s, cloudprob=80)
        clean, _, _ = lr_fidelity.burst_masks_cond(npz, BBOX, CRS,
                                                   cloudprob_max=30)
        assert not clean[0].any()

    def test_clean_any_keeps_water_drops_cloud(self):
        def pat(s):
            s[:, : s.shape[1] // 2] = 6           # water half
            s[: s.shape[0] // 4, :] = 9           # cloud strip
            return s
        npz = synthetic_stack(pat)
        clean, _, clean_any = lr_fidelity.burst_masks_cond(npz, BBOX, CRS)
        assert clean_any[0][80, 10]               # water kept for noise
        assert not clean[0][80, 10]               # ...but not for radiometry
        assert not clean_any[0][5, 64]            # cloud dropped everywhere

    def test_cloudprob_sentinel_255_is_ignored(self):
        # 255 = product unavailable; SCL alone decides
        npz = synthetic_stack(lambda s: s, cloudprob=255)
        clean, _, _ = lr_fidelity.burst_masks_cond(npz, BBOX, CRS,
                                                   cloudprob_max=30)
        assert clean[0].mean() > 0.98


class TestCorrelatedNoise:
    GRID10 = None

    def setup_method(self):
        epsg, t10, shape = cond_grid.s2_utm_grid_for_bbox(BBOX, CRS)
        self.grid10 = {"epsg": epsg, "transform": t10, "shape": shape}
        self.t_cond = cond_grid.conditioning_transform(BBOX[0], BBOX[3])

    def test_zero_model_is_identity(self):
        x = np.random.default_rng(0).random((3, 128, 128)).astype(np.float32) * 0.3
        out = lr_synth.add_noise_correlated(
            x, [0, 0, 0], [0, 0, 0], np.random.default_rng(1),
            grid10=self.grid10, t_cond=self.t_cond, crs=CRS)
        np.testing.assert_allclose(out, x, atol=1e-7)

    def test_deterministic_and_correlated(self):
        x = np.full((3, 128, 128), 0.1, np.float32)
        a = [1e-6, 1e-6, 1e-6]
        b = [0.0, 0.0, 0.0]
        o1 = lr_synth.add_noise_correlated(
            x, a, b, np.random.default_rng(42),
            grid10=self.grid10, t_cond=self.t_cond, crs=CRS)
        o2 = lr_synth.add_noise_correlated(
            x, a, b, np.random.default_rng(42),
            grid10=self.grid10, t_cond=self.t_cond, crs=CRS)
        assert o1.tobytes() == o2.tobytes()
        n = (o1[0] - x[0]).astype(np.float64)
        lag1 = np.corrcoef(n[:, :-1].ravel(), n[:, 1:].ravel())[0, 1]
        assert lag1 > 0.2                       # the resample correlates it
        assert abs(n.std() - 1e-3) < 3e-4       # unit-field scaling ≈ sqrt(a)

    def test_signal_dependence(self):
        x = np.zeros((3, 128, 128), np.float32)
        x[:, :, 64:] = 0.4
        a = [0.0] * 3
        b = [1e-4] * 3
        out = lr_synth.add_noise_correlated(
            x, a, b, np.random.default_rng(3),
            grid10=self.grid10, t_cond=self.t_cond, crs=CRS)
        n = out - x
        assert n[:, :, 64:].std() > 3 * n[:, :, :64].std()


class TestSpatialNoiseFit:
    def test_recovers_signal_dependent_variance(self):
        rng = np.random.default_rng(5)
        a_true, b_true = 4e-6, 3e-5
        profiles = []
        for _ in range(40):
            base = np.clip(rng.normal(0.15, 0.08, (128, 128)), 0.01, 0.5)
            from scipy.ndimage import gaussian_filter
            base = gaussian_filter(base, 6)     # smooth scene
            frame = np.stack([
                base + rng.normal(0, np.sqrt(a_true + b_true * base))
                for _ in range(3)])
            profiles.append(lr_harmonize.hp_var_profile(
                frame, np.ones((128, 128), bool)))
        a_fit, b_fit = lr_harmonize.fit_signal_dependent_noise(profiles)
        for c in range(3):
            # the intercept absorbs residual scene texture (conservative-high);
            # what matters is the predicted variance at typical signal levels
            for s in (0.08, 0.15, 0.25):
                pred = a_fit[c] + b_fit[c] * s
                true = a_true + b_true * s
                assert 0.6 * true < pred < 1.5 * true, (s, pred, true)

    def test_pair_profile_cancels_static_texture(self):
        # heavy static texture + tiny noise: the single-frame estimator is
        # texture-limited, the temporal-pair estimator recovers the noise
        rng = np.random.default_rng(7)
        sigma_true = 5e-4
        base = np.clip(rng.normal(0.15, 0.2, (128, 128)), 0.01, 0.6)
        f1 = np.stack([base + rng.normal(0, sigma_true, base.shape)] * 3)
        f2 = np.stack([base + rng.normal(0, sigma_true, base.shape)] * 3)
        prof = lr_harmonize.hp_pair_var_profile(
            f1, f2, np.ones((128, 128), bool))
        a, b = lr_harmonize.fit_signal_dependent_noise([prof],
                                                       agg_percentile=50)
        for c in range(3):
            pred = np.sqrt(a[c] + b[c] * 0.15)
            assert 0.6 * sigma_true < pred < 1.6 * sigma_true, pred

    def test_hp_shrink_white_vs_smooth(self):
        rng = np.random.default_rng(6)
        white = rng.normal(0, 1, (128, 128))
        c_white = lr_harmonize.hp_shrink_of_unit_field(white)
        from scipy.ndimage import gaussian_filter
        sm = gaussian_filter(white, 1.2)
        sm = sm / sm.std()
        c_sm = lr_harmonize.hp_shrink_of_unit_field(sm)
        assert 0.9 < c_white < 1.02
        assert c_sm < 0.8 * c_white
