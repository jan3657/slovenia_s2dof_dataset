"""Deploy profiles and the caption_deploy eligibility rule.

    python -m pytest data/aerial/tests/test_deploy_profile.py -v

`deploy_profile_d1.md` states the rule normatively; this file is that
statement as a test. The rule has four independent conjuncts and each one
gets a test that fails alone, because an eligibility check that passes for
the wrong reason is indistinguishable from one that works until the day a
profile changes.
"""
from __future__ import annotations

import pytest

from data.aerial.corpus.ccr_v3 import slot
from data.aerial.corpus.deploy_profile import (
    D1, Approval, ApprovalRegistry, UnknownProfile, profile, profile_eligible,
    renderable_into_caption_deploy, satisfied_inputs,
)


def s2_slot(**overrides) -> dict:
    kwargs = dict(
        measurement={"ndsi_max": 0.61},
        interpretation={"snow_at_window": True},
        source={"product": "s2_l2a", "version": "S2IN-v1", "epoch": "2021",
                "snapshot": "ps2@2026-08-10"},
        method="s2_indices@v1", evidence_class="s2_evidence",
        deploy={"reproducible": True, "requires": ["s2_stack"]},
        confidence={"value": 0.97, "calibration": "isotonic@ps2_cal"})
    kwargs.update(overrides)
    return slot(**kwargs)


APPROVED = ApprovalRegistry([
    Approval(family="s2_temporal.snow_at_window", profile="D1",
             estimator="s2_indices@v1", emission_policy="tau_only", tau=0.94),
])


# --------------------------------------------------------------------------
# the profile itself
# --------------------------------------------------------------------------
def test_d1_declares_no_hr_pixels():
    assert D1["inputs"]["hr_pixels"] is False


def test_d1_does_not_declare_a_dynamic_world_lookup():
    assert D1["inputs"]["dw_lookup"] is False


def test_satisfied_inputs_drops_the_falsy_declarations():
    got = satisfied_inputs(D1)
    assert "s2_stack" in got and "geolocation" in got
    assert "dw_lookup" not in got and "hr_pixels" not in got


def test_an_unknown_profile_is_refused_rather_than_defaulted():
    with pytest.raises(UnknownProfile, match="D9"):
        profile("D9")


def test_a_profile_is_returned_as_a_copy_so_it_cannot_be_mutated_in_place():
    """`deploy_profile_d1.md`: profiles never mutate; changing one is a
    versioned event."""
    profile("D1")["inputs"]["hr_pixels"] = True
    assert profile("D1")["inputs"]["hr_pixels"] is False


# --------------------------------------------------------------------------
# structural eligibility
# --------------------------------------------------------------------------
def test_a_stack_computable_slot_is_profile_eligible_under_d1():
    assert profile_eligible(s2_slot(), D1)


def test_a_dw_only_slot_is_not_profile_eligible_under_d1():
    dw_only = s2_slot(deploy={"reproducible": True,
                              "requires": ["s2_stack", "dw_lookup"]})
    assert not profile_eligible(dw_only, D1)


def test_a_firewalled_slot_is_never_profile_eligible():
    hr = slot(measurement={"edge_density": 0.2},
              interpretation={"categories": {"edge_density": "fine"}},
              source={"product": "hr_png", "version": "1", "epoch": "e",
                      "snapshot": "s"},
              method="texture_stats@v1", evidence_class="hr_pixels",
              deploy={"reproducible": False, "requires": []})
    assert not profile_eligible(hr, D1)


def test_a_slot_requiring_nothing_is_eligible():
    free = s2_slot(deploy={"reproducible": True, "requires": []})
    assert profile_eligible(free, D1)


# --------------------------------------------------------------------------
# the full normative rule
# --------------------------------------------------------------------------
def test_an_approved_confident_stack_fact_renders():
    assert renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", s2_slot(), D1, APPROVED)


def test_an_unapproved_family_does_not_render_however_confident():
    assert not renderable_into_caption_deploy(
        "s2_temporal.leaf_off", s2_slot(), D1, APPROVED)


def test_a_family_approved_under_another_profile_does_not_carry_over():
    """`protocol_g_deploy.md` §6: approvals never carry across profiles."""
    elsewhere = ApprovalRegistry([
        Approval(family="s2_temporal.snow_at_window", profile="D2",
                 estimator="s2_indices@v1", emission_policy="tau_only",
                 tau=0.5)])
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", s2_slot(), D1, elsewhere)


def test_an_approval_for_a_different_estimator_does_not_transfer():
    other = s2_slot(method="s2_indices@v2")
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", other, D1, APPROVED)


def test_confidence_below_tau_abstains():
    shaky = s2_slot(confidence={"value": 0.80, "calibration": "isotonic@cal"})
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", shaky, D1, APPROVED)


def test_an_uncalibrated_confidence_abstains_even_at_one():
    """G-DEPLOY approves an estimator AND a *calibrated* confidence; an
    uncalibrated 1.0 is a number, not a probability."""
    raw = s2_slot(confidence={"value": 1.0, "calibration": "uncalibrated"})
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", raw, D1, APPROVED)


def test_a_null_confidence_abstains():
    none = s2_slot(confidence={"value": None, "calibration": "isotonic@cal"})
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", none, D1, APPROVED)


def test_an_underpowered_family_abstains_even_when_registered():
    """§5: a family without support defaults to abstention, and it is
    recorded rather than deleted so the top-up sampler can find it."""
    weak = ApprovalRegistry([
        Approval(family="s2_temporal.snow_at_window", profile="D1",
                 estimator="s2_indices@v1", emission_policy="tau_only",
                 tau=0.5, status="UNDERPOWERED")])
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", s2_slot(), D1, weak)


def test_a_stratum_scoped_policy_abstains_in_the_failing_stratum():
    scoped = ApprovalRegistry([
        Approval(family="s2_temporal.snow_at_window", profile="D1",
                 estimator="s2_indices@v1", emission_policy="tau_only",
                 tau=0.5,
                 abstain_strata=({"target_reference_date_precision": "range"},))])
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", s2_slot(), D1, scoped,
        strata={"target_reference_date_precision": "range",
                "block": "naip"})
    assert renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", s2_slot(), D1, scoped,
        strata={"target_reference_date_precision": "day", "block": "naip"})


def test_a_negative_fact_is_banned_regardless_of_confidence():
    """`deploy_profile_d1.md`: absence assertions are banned outright."""
    absent = s2_slot(interpretation={"snow_at_window": False})
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", absent, D1, APPROVED)


def test_a_fact_whose_slot_measured_nothing_does_not_render():
    empty = slot(measurement=None, interpretation=None,
                 source={"product": "s2_l2a", "version": "S2IN-v1",
                         "epoch": "n/a", "snapshot": "ps2"},
                 method="s2_indices@v1", evidence_class="s2_evidence",
                 deploy={"reproducible": True, "requires": ["s2_stack"]},
                 confidence={"value": 0.99, "calibration": "isotonic@cal"},
                 missing_reason="pre_s2_epoch")
    assert not renderable_into_caption_deploy(
        "s2_temporal.snow_at_window", empty, D1, APPROVED)
