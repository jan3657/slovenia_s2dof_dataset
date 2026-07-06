"""
data/slovenia/tests/test_nir.py — unit tests for the optional DOF050IR / NIR branch (schema v5, Phase 2)
========================================================================================================
Covers IR-band extraction, the alignment + IR,R,G band-order verifier, NIR degradation shape/dtype/range,
the HR-NIR sidecar schema + loader, and the missing-NIR graceful fallback. No network — synthetic tiles.

    source scripts/_env.sh && python -m data.slovenia.tests.test_nir
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from data.slovenia.synthetic_config import SynthConfig
from data.slovenia.synthetic_s2_degradation import degrade, make_rng
from data.slovenia.dof_nir import hr_nir_from_ir, verify_ir, HR_NIR_KEY, NIR_BAND_ORDER
from data.slovenia.npz_io import save_npz


def _fake_hr_rgb(n=128, seed=0):
    rng = np.random.default_rng(seed)
    hr = rng.random((3, n, n)).astype(np.float32) * 0.4
    hr[1, : n // 2] += 0.4   # a "vegetation" half: green boosted
    return np.clip(hr, 0, 1)


# ── band extraction + order ─────────────────────────────────────────────────────
def test_hr_nir_from_ir_extracts_band0():
    ir = (np.stack([np.full((8, 8), 0.9), np.full((8, 8), 0.2), np.full((8, 8), 0.3)]) * 255).astype(np.uint8)
    nir = hr_nir_from_ir(ir)
    assert nir.shape == (8, 8) and nir.dtype == np.float32
    assert abs(float(nir.mean()) - 0.9) < 0.01, "must take band 0 (IR) and scale 8-bit→[0,1]"
    assert 0.0 <= nir.min() and nir.max() <= 1.0


def test_hr_nir_from_ir_rejects_bad_shape():
    try:
        hr_nir_from_ir(np.zeros((8, 8)))
    except ValueError:
        return
    raise AssertionError("expected ValueError for non-[3,H,W] input")


def test_verify_ir_confirms_IR_R_G():
    hr = _fake_hr_rgb()
    # correct DOF050IR (IR, R, G): band1 == HR red, band0 = IR (veg-bright)
    ir = np.stack([np.clip(hr[1] * 1.4 + 0.1, 0, 1), hr[0], hr[1]]).astype(np.float32)
    v = verify_ir(ir, hr)
    assert v["band_order_is_IR_R_G"] is True and v["aligned"] is True
    assert v["corr_band1_vs_HR_red"] > 0.99           # band1 IS the red channel
    assert v["veg_ir_excess"] > 0                     # IR brighter than visible over vegetation


def test_verify_ir_flags_wrong_order():
    hr = _fake_hr_rgb()
    # WRONG order (e.g. plain RGB where band0=R): band1 is NOT red → verifier must not confirm
    rgb_like = np.stack([hr[0], hr[1], hr[2]]).astype(np.float32)
    v = verify_ir(rgb_like, hr)
    assert v["band_order_is_IR_R_G"] is False, v


# ── NIR degradation ──────────────────────────────────────────────────────────────
def test_nir_degrade_shape_range():
    cfg = SynthConfig(harmonization_mode="none", noise_enabled=True, nir_enabled=True)
    nir_hr = _fake_hr_rgb()[0] * 0 + 0.6   # flat-ish [128,128]
    nir_hr = _fake_hr_rgb(n=512)[1]        # use a 512 grid so ×4 → 128
    out = degrade(nir_hr, cfg, kind="nir", rng=make_rng("c", cfg))["lr_synth"]
    assert out.shape == (128, 128), out.shape
    assert out.dtype == np.float32 and np.isfinite(out).all()
    assert out.min() >= 0.0


def test_nir_uses_sigma_nir():
    # NIR σ (3.4) differs from RGB σ → NIR degradation must be more blurred than an RGB band at σ_rgb
    cfg = SynthConfig(harmonization_mode="none", noise_enabled=False)
    hr = _fake_hr_rgb(n=512)[1]
    nir = degrade(hr, cfg, kind="nir")["lr_synth"]
    rgb_band = degrade(np.stack([hr, hr, hr]), cfg, kind="rgb")["lr_synth"][0]
    assert np.std(nir) <= np.std(rgb_band) + 1e-6, "σ_nir=3.4 > σ_rgb → NIR should be at least as smooth"


# ── HR-NIR sidecar schema + loader + fallback ────────────────────────────────────
def test_hr_nir_sidecar_roundtrip_and_loader():
    from data.slovenia import gen_synth_lr
    cfg = SynthConfig(nir_enabled=True)
    d = Path(tempfile.mkdtemp())
    # main npz WITHOUT hr_nir
    save_npz(d / "cell.npz", meta=json.dumps({"name": "cell"}),
             **{"hr_2.5": _fake_hr_rgb(n=512)})
    zf = np.load(d / "cell.npz", allow_pickle=True)
    # 1) no NIR anywhere → loader returns None (graceful)
    arr, meta = gen_synth_lr._load_hr_nir("cell", d, zf, cfg)
    assert arr is None
    # 2) write an hr_nir sidecar → loader finds it + returns its meta
    nmeta = {"hr_nir_key": HR_NIR_KEY, "nir_source_product": "DOF050IR",
             "nir_band_order_original": ",".join(NIR_BAND_ORDER), "has_ir_or_nir": True}
    save_npz(d / "cell.hrnir.npz", meta=json.dumps(nmeta),
             **{HR_NIR_KEY: np.full((512, 512), 0.5, np.float32)})
    arr, meta = gen_synth_lr._load_hr_nir("cell", d, zf, cfg)
    assert arr is not None and arr.shape == (512, 512)
    assert meta.get("nir_source_product") == "DOF050IR"
    assert meta.get("nir_band_order_original") == "IR,R,G"


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}"); passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {e!r}")
    print(f"\n{passed}/{len(tests)} tests passed")
    return passed == len(tests)


if __name__ == "__main__":
    raise SystemExit(0 if _run_all() else 1)
