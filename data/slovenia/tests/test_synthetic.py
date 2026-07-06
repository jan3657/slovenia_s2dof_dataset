"""
data/slovenia/tests/test_synthetic.py  —  unit tests for the synthetic-LR chain (schema v5)
============================================================================================
Runs with pytest if available, OR standalone:
    source scripts/_env.sh && python -m data.slovenia.tests.test_synthetic
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from data.slovenia.synthetic_config import SynthConfig
from data.slovenia.synthetic_s2_degradation import (
    srgb_to_linear, linear_to_srgb, gaussian_blur_per_band, bilinear_downsample,
    degrade, make_rng,
)
from data.slovenia.harmonize_fit import Harmonizer


def _fake_hr(c=3, n=512, seed=0):
    rng = np.random.default_rng(seed)
    base = rng.random((c, n, n)).astype(np.float32)
    # add some structure so blur/downsample are non-trivial
    base[:, n // 4:n // 2, n // 4:n // 2] = 0.9
    return np.clip(base, 0, 1)


def test_srgb_roundtrip():
    x = np.linspace(0, 1, 4096).astype(np.float32)
    for mode in ("srgb", "g22", "linear"):
        rt = linear_to_srgb(srgb_to_linear(x, mode), mode)
        assert np.abs(rt - x).max() < 1e-4, f"{mode} round-trip err too high"
    # sRGB must actually be non-identity (i.e. it darkens midtones in linear space)
    assert srgb_to_linear(np.array([0.5], np.float32), "srgb")[0] < 0.5


def test_degrade_shape_dtype_range():
    cfg = SynthConfig(gamma_mode="srgb", harmonization_mode="none", noise_enabled=False)
    out = degrade(_fake_hr(), cfg, kind="rgb")["lr_synth"]
    assert out.shape == (3, 128, 128), out.shape
    assert out.dtype == np.float32
    assert np.isfinite(out).all()
    assert out.min() >= 0.0 and out.max() <= 1.0


def test_degrade_deterministic_with_noise():
    cfg = SynthConfig(harmonization_mode="none", noise_enabled=True)
    hr = _fake_hr()
    a = degrade(hr, cfg, kind="rgb", rng=make_rng("cellX", cfg))["lr_synth"]
    b = degrade(hr, cfg, kind="rgb", rng=make_rng("cellX", cfg))["lr_synth"]
    assert np.array_equal(a, b), "noise must be reproducible for the same tile name+seed"
    c = degrade(hr, cfg, kind="rgb", rng=make_rng("cellY", cfg))["lr_synth"]
    assert not np.array_equal(a, c), "different tiles must get different noise draws"


def test_blur_downsample_deterministic():
    hr = _fake_hr()
    b1 = gaussian_blur_per_band(hr, [3.0, 2.9, 2.9], 2.0)
    b2 = gaussian_blur_per_band(hr, [3.0, 2.9, 2.9], 2.0)
    assert np.array_equal(b1, b2)
    d1 = bilinear_downsample(b1, 4)
    d2 = bilinear_downsample(b2, 4)
    assert np.array_equal(d1, d2)
    assert d1.shape == (3, 128, 128)


def test_bilinear_constant_preserved():
    const = np.full((3, 512, 512), 0.3, np.float32)
    out = bilinear_downsample(const, 4)
    assert out.shape == (3, 128, 128)
    assert np.allclose(out, 0.3, atol=1e-5), "bilinear downsample of a flat image must stay flat"


def test_nir_kind():
    cfg = SynthConfig(harmonization_mode="none", noise_enabled=False)
    nir = _fake_hr(c=1)[0]                                  # [512,512]
    out = degrade(nir, cfg, kind="nir")["lr_synth"]
    assert out.shape == (128, 128), out.shape


def test_no_harmonization_identity():
    cfg = SynthConfig(harmonization_mode="none", noise_enabled=False)
    res = degrade(_fake_hr(), cfg, kind="rgb", debug=True)
    assert np.array_equal(res["lr_synth"], res["lr_synth_linblur"]), \
        "with harmonization off and noise off, output must equal the linear-blur-downsample"


def test_harmonizer_monotonic_and_maps():
    # synthetic monotone map: src in [0,1] → tgt = src*0.3 (reflectance-like compression)
    src_q = np.linspace(0, 1, 64).astype(np.float32)
    tgt_q = (src_q * 0.3).astype(np.float32)
    h = Harmonizer({"rgb": [(src_q, tgt_q)] * 3}, {"version": "test"})
    x = np.random.default_rng(0).random((3, 16, 16)).astype(np.float32)
    y = h.apply(x, kind="rgb")
    assert y.shape == x.shape
    assert np.allclose(y, x * 0.3, atol=1e-3), "linear quantile map must reproduce the linear scaling"
    # monotonicity: sorting x preserves order in y
    flat_x = x[0].ravel(); flat_y = y[0].ravel()
    order = np.argsort(flat_x)
    assert np.all(np.diff(flat_y[order]) >= -1e-6), "harmonization map must be monotonic"
    # unknown kind → identity passthrough
    assert np.array_equal(h.apply(x, kind="nir"), x)


def test_harmonizer_roundtrip_serialization(tmp_path=None):
    import tempfile, os
    src_q = np.linspace(0, 1, 32).astype(np.float32)
    h = Harmonizer({"rgb": [(src_q, src_q * 0.3)] * 3}, {"version": "v1", "n_pairs": 5})
    d = tempfile.mkdtemp() if tmp_path is None else str(tmp_path)
    p = os.path.join(d, "h.json")
    h.save(p)
    h2 = Harmonizer.load(p)
    x = np.random.default_rng(1).random((3, 8, 8)).astype(np.float32)
    assert np.allclose(h.apply(x), h2.apply(x))
    assert h2.meta.get("version") == "v1"


# ── Phase 3: noise modes + calibration ──────────────────────────────────────────
def test_noise_modes_shape_range_and_determinism():
    import dataclasses
    hr = _fake_hr()
    for mode in ("none", "fixed_gaussian", "calibrated_gaussian", "signal_dependent"):
        cfg = dataclasses.replace(SynthConfig(harmonization_mode="none"),
                                  noise_enabled=(mode != "none"), noise_mode=mode,
                                  noise_signal_dep_b=(2e-4, 2e-4, 2e-4))
        a = degrade(hr, cfg, kind="rgb", rng=make_rng("c", cfg))["lr_synth"]
        b = degrade(hr, cfg, kind="rgb", rng=make_rng("c", cfg))["lr_synth"]
        assert a.shape == (3, 128, 128) and a.dtype == np.float32
        assert np.isfinite(a).all() and a.min() >= 0.0, f"{mode} range"
        assert np.array_equal(a, b), f"{mode} must be deterministic for the same name+seed"


def test_noise_none_equals_no_noise():
    import dataclasses
    cfg_none = dataclasses.replace(SynthConfig(harmonization_mode="none"),
                                   noise_enabled=False, noise_mode="none")
    res = degrade(_fake_hr(), cfg_none, kind="rgb", rng=make_rng("c", cfg_none), debug=True)
    assert np.array_equal(res["lr_synth"], res["lr_synth_linblur"]), "noise=none must be a pure pass-through"


def test_signal_dependent_brighter_is_noisier():
    from data.slovenia.synthetic_s2_degradation import add_noise_signal_dependent
    rng = np.random.default_rng(0)
    dark = np.full((1, 64, 64), 0.02, np.float32)
    bright = np.full((1, 64, 64), 0.40, np.float32)
    a = (0.0,); b = (5e-3,)
    nd = add_noise_signal_dependent(dark, a, b, np.random.default_rng(1)) - dark
    nb = add_noise_signal_dependent(bright, a, b, np.random.default_rng(1)) - bright
    assert nb.std() > nd.std(), "signal-dependent noise must grow with brightness (shot noise)"


def test_immerkaer_recovers_known_sigma():
    from data.slovenia.calibrate_noise import immerkaer_sigma
    rng = np.random.default_rng(0)
    # smooth ramp + known white noise → estimator should recover σ within ~25%
    base = np.tile(np.linspace(0, 0.3, 128, dtype=np.float32), (128, 1))
    for sigma in (0.002, 0.01):
        est = immerkaer_sigma(base + rng.normal(0, sigma, base.shape).astype(np.float32))
        assert abs(est - sigma) / sigma < 0.25, f"immerkaer {est:.4f} vs {sigma}"


def test_calibration_apply_to_config():
    import dataclasses
    from data.slovenia.calibrate_noise import apply_to_config
    cfg = SynthConfig(noise_mode="calibrated_gaussian")
    calib = {"sigma_add_residual_matched": [0.0011, 0.0013, 0.0014],
             "signal_dependent": {"a": [0, 0, 0], "b": [1e-4, 2e-4, 3e-4]}}
    c2 = apply_to_config(cfg, calib)
    assert tuple(round(x, 4) for x in c2.noise_sigma_refl) == (0.0011, 0.0013, 0.0014)
    assert c2.noise_signal_dep_b == (1e-4, 2e-4, 3e-4)
    assert cfg.noise_sigma_refl == (0.0015, 0.0015, 0.0015), "apply_to_config must not mutate the input cfg"


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {e!r}")
    print(f"\n{passed}/{len(tests)} tests passed")
    return passed == len(tests)


if __name__ == "__main__":
    raise SystemExit(0 if _run_all() else 1)
