import numpy as np
import pytest

from data.sidecars import s2stack_change as chg


def make_stack(base=2000, n=10):
    return np.full((n, 4, 128, 128), base, np.uint16)


class TestChangeConf:
    def test_identical_frames_full_confidence(self):
        stack = make_stack()
        valid = np.ones(10, bool)
        burst = np.ones(10, bool)
        conf = chg.change_conf(stack, valid, burst, np.zeros(10, np.int16))
        assert conf.dtype == np.uint8 and conf.shape == (10, 128, 128)
        assert (conf == 255).all()

    def test_discordant_frame_scores_low(self):
        stack = make_stack()
        stack[3] = 6000                      # one frame far off the composite
        valid = np.ones(10, bool)
        burst = np.ones(10, bool)
        conf = chg.change_conf(stack, valid, burst, np.zeros(10, np.int16))
        assert conf[3].mean() < 100
        assert (conf[0] > 200).all()

    def test_invalid_frames_zeroed_and_excluded_from_reference(self):
        stack = make_stack()
        stack[0] = 60000                     # garbage in an invalid frame
        valid = np.ones(10, bool)
        valid[0] = False
        burst = np.ones(10, bool)
        conf = chg.change_conf(stack, valid, burst, np.zeros(10, np.int16))
        assert (conf[0] == 0).all()
        assert (conf[1] == 255).all()        # reference unpolluted by frame 0

    def test_offsets_harmonise_before_compare(self):
        stack = make_stack(3000)
        stack[2] = 2000                      # baseline-4 frame, DN +1000
        offsets = np.zeros(10, np.int16)
        offsets[2] = 0
        offsets[:2] = -1000
        offsets[3:] = -1000
        conf = chg.change_conf(stack, np.ones(10, bool), np.ones(10, bool),
                               offsets)
        assert (conf[2] == 255).all()        # 2000+0 == 3000-1000

    def test_no_valid_burst_all_zero(self):
        conf = chg.change_conf(make_stack(), np.zeros(10, bool),
                               np.zeros(10, bool), np.zeros(10, np.int16))
        assert (conf == 0).all()

    def test_deterministic(self):
        rng = np.random.default_rng(7)
        stack = rng.integers(500, 5000, (10, 4, 128, 128)).astype(np.uint16)
        args = (stack, np.ones(10, bool), np.ones(10, bool),
                np.zeros(10, np.int16))
        assert (chg.change_conf(*args) == chg.change_conf(*args)).all()


class TestChangeSuspect:
    def test_agreeing_burst_not_suspect(self):
        conf = np.full((10, 128, 128), 255, np.uint8)
        assert chg.change_suspect(conf, np.ones(10, bool)) is False

    def test_disagreeing_burst_suspect(self):
        conf = np.full((10, 128, 128), 40, np.uint8)
        assert chg.change_suspect(conf, np.ones(10, bool)) is True

    def test_normal_atmospheric_variation_not_suspect(self):
        # mean disagreement ~0.24 everywhere (conf ~194) is what stable
        # scenes measure; no pixel crosses the 0.5 pixel threshold.
        conf = np.full((10, 128, 128), 194, np.uint8)
        assert chg.change_suspect(conf, np.ones(10, bool)) is False

    def test_localised_change_suspect(self):
        # a stable scene except a 20x20 px changed patch (~3.8% of core)
        conf = np.full((10, 128, 128), 230, np.uint8)
        conf[:, 50:70, 50:70] = 60
        assert chg.change_suspect(conf, np.ones(10, bool)) is True

    def test_uses_burst_frames_only(self):
        conf = np.full((10, 128, 128), 255, np.uint8)
        conf[6:] = 0                          # terrible anchors, fine burst
        burst = np.zeros(10, bool)
        burst[:6] = True
        assert chg.change_suspect(conf, burst) is False

    def test_no_burst_frames_not_suspect(self):
        conf = np.zeros((10, 128, 128), np.uint8)
        assert chg.change_suspect(conf, np.zeros(10, bool)) is False

    def test_margin_excluded(self):
        # disagreement only in the 128 m context margin -> not suspect
        conf = np.full((10, 128, 128), 255, np.uint8)
        conf[:, :12, :] = 0
        conf[:, -12:, :] = 0
        conf[:, :, :12] = 0
        conf[:, :, -12:] = 0
        assert chg.change_suspect(conf, np.ones(10, bool)) is False
