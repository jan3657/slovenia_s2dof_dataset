"""Tests for the §4 lr_synth_v2 degradation chain (stages 1-4 + noise + rng)."""
import numpy as np
import pytest

from data.sidecars import cond_grid, lr_synth

BBOX = (380928.0, 121856.0, 381952.0, 122880.0)
CRS = "EPSG:3794"


def make_row(crop_id="test_crop", source_id="si_dof"):
    return {"crop_id": crop_id, "source_id": source_id, "crs": CRS,
            "bbox_west": BBOX[0], "bbox_south": BBOX[1],
            "bbox_east": BBOX[2], "bbox_north": BBOX[3]}


@pytest.fixture(scope="module")
def flat_hr():
    return np.full((1024, 1024, 3), 128, np.uint8)


@pytest.fixture(scope="module")
def random_hr():
    rng = np.random.default_rng(42)
    base = rng.random((3, 32, 32))
    up = np.repeat(np.repeat(base, 32, axis=1), 32, axis=2)  # smooth-ish blocks
    return (up * 255).astype(np.uint8).transpose(1, 2, 0)


class TestColourPipeline:
    def test_all_eight_sources_declared(self):
        assert set(lr_synth.COLOUR_PIPELINE) == {
            "us_naip", "es_pnoa", "ch_swisstopo", "nl_pdok",
            "de_niedersachsen", "it_fvg", "si_dof", "nz_linz"}
        for d in lr_synth.COLOUR_PIPELINE.values():
            assert d["transfer"] in ("srgb", "g22", "linear")

    def test_srgb_roundtrip_values(self):
        x = np.array([0.0, 0.04045, 0.5, 1.0])
        lin = lr_synth.srgb_to_linear(x, "srgb")
        assert lin[0] == 0.0 and abs(lin[-1] - 1.0) < 1e-7
        assert abs(lin[2] - 0.2140411) < 1e-4


class TestStage14:
    def test_flat_field_is_flat_and_correct_level(self, flat_hr):
        out = lr_synth.degrade_stage14(flat_hr, BBOX, CRS, "si_dof")
        cond = out["cond_linear"]
        assert cond.shape == (3, 128, 128) and cond.dtype == np.float32
        expect = lr_synth.srgb_to_linear(np.array([128 / 255.0]), "srgb")[0]
        np.testing.assert_allclose(cond, expect, atol=2e-6)

    def test_geometry(self, flat_hr):
        out = lr_synth.degrade_stage14(flat_hr, BBOX, CRS, "si_dof")
        assert tuple(out["transform_cond"]) == cond_grid.conditioning_transform(
            BBOX[0], BBOX[3])
        assert out["grid10"]["epsg"] == "EPSG:32633"

    def test_mean_preserved(self, random_hr):
        out = lr_synth.degrade_stage14(random_hr, BBOX, CRS, "si_dof")
        lin = lr_synth.srgb_to_linear(
            random_hr.astype(np.float64).transpose(2, 0, 1) / 255.0, "srgb")
        for c in range(3):
            assert abs(out["cond_linear"][c].mean() - lin[c].mean()) < 5e-3

    def test_deterministic(self, random_hr):
        a = lr_synth.degrade_stage14(random_hr, BBOX, CRS, "si_dof")["cond_linear"]
        b = lr_synth.degrade_stage14(random_hr, BBOX, CRS, "si_dof")["cond_linear"]
        assert a.tobytes() == b.tobytes()

    def test_blur_actually_blurs(self, random_hr):
        out = lr_synth.degrade_stage14(random_hr, BBOX, CRS, "si_dof")["cond_linear"]
        lin = lr_synth.srgb_to_linear(
            random_hr.astype(np.float64).transpose(2, 0, 1) / 255.0, "srgb")
        # per-band variance must drop well below the HR variance
        for c in range(3):
            assert out[c].std() < 0.9 * lin[c].std()


class TestQuantileMap:
    def test_identity(self):
        q = np.linspace(0, 1, 101)
        m = lr_synth.QuantileMap({"src_q": [q.tolist()] * 3, "dst_q": [q.tolist()] * 3})
        x = np.random.default_rng(0).random((3, 8, 8)).astype(np.float32)
        np.testing.assert_allclose(m.apply(x), x, atol=1e-6)

    def test_affine_map(self):
        src = np.linspace(0, 1, 101)
        dst = 0.5 * src + 0.1
        m = lr_synth.QuantileMap({"src_q": [src.tolist()] * 3,
                                  "dst_q": [dst.tolist()] * 3})
        x = np.full((3, 4, 4), 0.4, np.float32)
        np.testing.assert_allclose(m.apply(x), 0.3, atol=1e-6)

    def test_monotone_guard(self):
        with pytest.raises(ValueError):
            lr_synth.QuantileMap({"src_q": [[0.0, 0.5, 0.4]] * 3,
                                  "dst_q": [[0.0, 0.5, 1.0]] * 3})


class TestNoiseAndRng:
    def test_rng_stable_and_distinct(self):
        r1 = lr_synth.rng_for("crop_a", "hash1", 7).normal(size=4)
        r2 = lr_synth.rng_for("crop_a", "hash1", 7).normal(size=4)
        r3 = lr_synth.rng_for("crop_b", "hash1", 7).normal(size=4)
        np.testing.assert_array_equal(r1, r2)
        assert not np.array_equal(r1, r3)

    def test_noise_zero_sigma(self):
        x = np.random.default_rng(0).random((3, 8, 8)).astype(np.float32)
        out = lr_synth.add_noise(x, (0.0, 0.0, 0.0), np.random.default_rng(1))
        np.testing.assert_array_equal(out, x)

    def test_noise_clips_at_zero(self):
        x = np.zeros((3, 8, 8), np.float32)
        out = lr_synth.add_noise(x, (0.5, 0.5, 0.5), np.random.default_rng(1))
        assert (out >= 0).all()


class TestFullChain:
    def test_full_equals_stage14_when_disabled(self, random_hr):
        params = lr_synth.make_params(harmonisation_mode="none", noise_mode="none")
        lr, meta = lr_synth.degrade_full(random_hr, make_row(), params)
        ref = lr_synth.degrade_stage14(random_hr, BBOX, CRS, "si_dof")["cond_linear"]
        np.testing.assert_array_equal(lr, ref)
        assert meta["version"] == "lr_synth_v3.0"
        assert meta["params_hash"] == lr_synth.params_hash(params)

    def test_full_deterministic_with_noise(self, random_hr):
        params = lr_synth.make_params(harmonisation_mode="none",
                                      noise_mode="calibrated_gaussian",
                                      noise_sigma=(0.002, 0.002, 0.002))
        a, _ = lr_synth.degrade_full(random_hr, make_row(), params)
        b, _ = lr_synth.degrade_full(random_hr, make_row(), params)
        assert a.tobytes() == b.tobytes()
        c, _ = lr_synth.degrade_full(random_hr, make_row(crop_id="other"), params)
        assert a.tobytes() != c.tobytes()

    def test_unknown_source_rejected(self, random_hr):
        params = lr_synth.make_params(harmonisation_mode="none", noise_mode="none")
        with pytest.raises(KeyError):
            lr_synth.degrade_full(random_hr, make_row(source_id="xx_new"), params)

    def test_params_hash_changes_with_sigma(self):
        p1 = lr_synth.make_params(harmonisation_mode="none", noise_mode="none")
        p2 = lr_synth.make_params(harmonisation_mode="none", noise_mode="none")
        p2["sigma_rgb"] = [9.0, 9.0, 9.0]
        assert lr_synth.params_hash(p1) != lr_synth.params_hash(p2)
