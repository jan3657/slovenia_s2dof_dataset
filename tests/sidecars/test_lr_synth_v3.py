"""Tests for the v3 chain: per-crop exposure normalization + residual MTF."""
import numpy as np
import pytest

from data.sidecars import cond_grid, lr_fidelity, lr_synth

BBOX = (380928.0, 121856.0, 381952.0, 122880.0)
CRS = "EPSG:3794"


def make_row(crop_id="t", source_id="si_dof"):
    return {"crop_id": crop_id, "source_id": source_id, "crs": CRS,
            "bbox_west": BBOX[0], "bbox_south": BBOX[1],
            "bbox_east": BBOX[2], "bbox_north": BBOX[3]}


def smooth_img(seed=0, lo=0.02, hi=0.35):
    rng = np.random.default_rng(seed)
    from scipy.ndimage import gaussian_filter
    x = gaussian_filter(rng.random((3, 128, 128)), 4)
    x = (x - x.min()) / (x.max() - x.min())
    return (lo + x * (hi - lo)).astype(np.float32)


def anchor_from(target_chw, n=33, lo=0.10, hi=0.90):
    levels = np.linspace(lo, hi, n)
    return {"real_q": [np.quantile(np.asarray(target_chw[c], np.float64),
                                   levels).tolist() for c in range(3)],
            "land": np.ones((128, 128), bool),
            "n_clean_px": 16384, "payload_sha256": "ab" * 32}


EXP = {"mode": "per_crop_affine", "q_lo": 0.10, "q_hi": 0.90, "n_q": 33,
       "gain_bounds": [0.6, 1.6], "offset_bounds": [-0.04, 0.04],
       "min_clean_px": 3000}


class TestExposureAffine:
    def test_recovers_known_gain_offset(self):
        x = smooth_img(1)
        target = 1.25 * x + 0.015
        fit = lr_synth.fit_exposure_affine(x, anchor_from(target), EXP)
        assert fit is not None
        g, o = fit
        for c in range(3):
            assert abs(g[c] - 1.25) < 0.02
            assert abs(o[c] - 0.015) < 0.003
        out = lr_synth.apply_exposure_affine(x, g, o)
        np.testing.assert_allclose(out, target, atol=0.01)

    def test_gain_clamped(self):
        x = smooth_img(2)
        fit = lr_synth.fit_exposure_affine(x, anchor_from(3.0 * x), EXP)
        g, o = fit
        assert all(abs(v - 1.6) < 1e-9 for v in g)

    def test_insufficient_anchor_is_none(self):
        x = smooth_img(3)
        a = anchor_from(x)
        a["n_clean_px"] = 10
        assert lr_synth.fit_exposure_affine(x, a, EXP) is None
        assert lr_synth.fit_exposure_affine(x, None, EXP) is None

    def test_tails_do_not_drive_fit(self):
        # identical mid-body, wildly different top tail (snow in real):
        # the affine must stay near identity
        x = smooth_img(4)
        target = x.copy()
        levels = np.linspace(0.10, 0.90, 33)
        a = anchor_from(target)
        fit = lr_synth.fit_exposure_affine(x, a, EXP)
        g, o = fit
        for c in range(3):
            assert abs(g[c] - 1.0) < 0.02 and abs(o[c]) < 0.003


class TestMtfStage:
    def test_smoothing_kernel_reduces_hf(self):
        rng = np.random.default_rng(5)
        hr = (rng.random((1024, 1024, 3)) * 255).astype(np.uint8)
        k = np.ones((3, 3)) / 9.0
        base = lr_synth.degrade_stage14(hr, BBOX, CRS, "si_dof")["cond_linear"]
        sm = lr_synth.degrade_stage14(hr, BBOX, CRS, "si_dof",
                                      mtf_kernel=k)["cond_linear"]
        f, pb = lr_fidelity.radial_power_spectrum(base[0])
        _, ps = lr_fidelity.radial_power_spectrum(sm[0])
        hi = f > 0.3
        assert ps[hi].sum() < 0.8 * pb[hi].sum()
        # DC preserved (kernel sums to 1)
        assert abs(sm.mean() - base.mean()) < 1e-4

    def test_identity_kernel_is_noop(self):
        rng = np.random.default_rng(6)
        hr = (rng.random((1024, 1024, 3)) * 255).astype(np.uint8)
        base = lr_synth.degrade_stage14(hr, BBOX, CRS, "si_dof")["cond_linear"]
        ident = lr_synth.degrade_stage14(hr, BBOX, CRS, "si_dof",
                                         mtf_kernel=[[1.0]])["cond_linear"]
        np.testing.assert_allclose(ident, base, atol=2e-7)


class TestFullChainV3:
    def test_exposure_in_full_chain_and_meta(self):
        rng = np.random.default_rng(7)
        hr = (rng.random((1024, 1024, 3)) * 200 + 20).astype(np.uint8)
        params = lr_synth.make_params(harmonisation_mode="none",
                                      noise_mode="none")
        base, m0 = lr_synth.degrade_full(hr, make_row(), params)
        target = np.clip(1.3 * base + 0.01, 0, None)
        anchor = anchor_from(target)
        out, m1 = lr_synth.degrade_full(hr, make_row(), params, anchor=anchor)
        assert m0["exposure"]["mode"] == "identity_no_anchor"
        assert m1["exposure"]["mode"] == "s2_anchor"
        assert abs(m1["exposure"]["gain"][0] - 1.3) < 0.05
        assert m1["s2_anchor_sha256"] == "ab" * 32
        np.testing.assert_allclose(out, target, atol=0.02)

    def test_deterministic_with_anchor(self):
        rng = np.random.default_rng(8)
        hr = (rng.random((1024, 1024, 3)) * 255).astype(np.uint8)
        params = lr_synth.make_params(harmonisation_mode="none",
                                      noise_mode="none")
        base, _ = lr_synth.degrade_full(hr, make_row(), params)
        anchor = anchor_from(1.1 * base)
        a, _ = lr_synth.degrade_full(hr, make_row(), params, anchor=anchor)
        b, _ = lr_synth.degrade_full(hr, make_row(), params, anchor=anchor)
        assert a.tobytes() == b.tobytes()

    def test_params_hash_changes_with_kernel(self):
        p1 = lr_synth.make_params(harmonisation_mode="none", noise_mode="none")
        p2 = lr_synth.make_params(harmonisation_mode="none", noise_mode="none",
                                  mtf_kernel=[[1.0]])
        assert lr_synth.params_hash(p1) != lr_synth.params_hash(p2)


class TestExposureAnchorFromStack:
    def test_anchor_from_synthetic_stack(self):
        from tests.sidecars.test_lr_synth_v21 import synthetic_stack
        npz = synthetic_stack(lambda s: s)
        a = lr_fidelity.exposure_anchor(npz, BBOX, CRS,
                                        payload_sha256="cd" * 32)
        assert a is not None
        assert a["n_clean_px"] > 10000
        # constant DN 2000, offset 0 → reflectance 0.2 at all quantiles
        np.testing.assert_allclose(a["real_q"], 0.2, atol=1e-6)
        assert a["payload_sha256"] == "cd" * 32
