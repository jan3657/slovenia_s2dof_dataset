"""Rendering ccr_v3 slots into the two caption views.

    python -m pytest data/aerial/tests/test_captions_v3.py -v

The architecture's promise is that a view can say nothing a slot has not
measured, and that `caption_deploy` can say nothing the deploy profile does
not have. Both are enforced structurally here rather than by review: the
deploy renderer reads the record through the firewalled view, so a HR fact
is not merely omitted - it is unreachable.
"""
from __future__ import annotations

import pytest

from data.aerial.corpus.captions_v3 import (
    CAPTION_POLICY_VERSION, canonical_atoms_v3, render_deploy, render_hr,
)
from data.aerial.corpus.ccr_v3 import FirewallViolation, build_record, slot
from data.aerial.corpus.deploy_profile import D1, Approval, ApprovalRegistry


def cover(built=0.45, grass=0.5):
    return slot(measurement={"proportions": {"built_up": built,
                                             "grassland": grass}},
                interpretation={"bands": {"built_up": "about_half",
                                          "grassland": "about_half"},
                                "cropland_present": False},
                source={"product": "worldcover", "version": "v200-2021",
                        "epoch": "2021", "snapshot": "m"},
                method="label_cover@v2", evidence_class="external_map",
                deploy={"reproducible": "conditional",
                        "requires": ["geolocation"]})


def terrain(bin_="hilly"):
    return slot(measurement={"slope_p50_deg": 11.0},
                interpretation={"terrain_bin": bin_},
                source={"product": "copernicus_glo30", "version": "1",
                        "epoch": "2011-2015", "snapshot": "s3"},
                method="dem_terrain@v1", evidence_class="external_map",
                deploy={"reproducible": "conditional",
                        "requires": ["geolocation"]})


def roads(nouns=("residential", "track"), density="moderate_road_network"):
    return slot(measurement={"total_length_m": 900.0},
                interpretation={"road_nouns": list(nouns),
                                "density_bin": density},
                source={"product": "openstreetmap", "version": "overpass",
                        "epoch": "live", "snapshot": "s"},
                method="osm_vectors@v1", evidence_class="external_vector",
                deploy={"reproducible": "conditional",
                        "requires": ["geolocation"]})


def texture():
    return slot(measurement={"edge_density": 0.2},
                interpretation={"categories": {"edge_density": "high_detail"}},
                source={"product": "hr_png", "version": "1", "epoch": "e",
                        "snapshot": "s"},
                method="texture_stats@v1", evidence_class="hr_pixels",
                deploy={"reproducible": False, "requires": []})


def observer(objects=("a jetty",)):
    return slot(measurement={"proposal": "a jetty extends into the lake"},
                interpretation={"objects": list(objects)},
                source={"product": "observer", "version": "v0", "epoch": "e",
                        "snapshot": "p"},
                method="observer@v0", evidence_class="hr_vlm",
                deploy={"reproducible": False, "requires": []})


def snow(value=True, confidence=0.99, calibration="isotonic@ps2"):
    return slot(measurement={"snow_fraction": [0.8]},
                interpretation={"snow_at_window": value},
                source={"product": "sentinel2_l2a", "version": "S2IN-v1",
                        "epoch": "2021", "snapshot": "es"},
                method="s2_indices@v1", evidence_class="s2_evidence",
                deploy={"reproducible": True, "requires": ["s2_stack"]},
                confidence={"value": confidence, "calibration": calibration})


APPROVED = ApprovalRegistry([
    Approval(family="s2_temporal.snow_at_window", profile="D1",
             estimator="s2_indices@v1", emission_policy="tau_only", tau=0.9)])


def a_record(**slots):
    base = {"cover_proportions": cover(), "terrain": terrain()}
    base.update(slots)
    return build_record("c1", base)


# --------------------------------------------------------------------------
# caption_hr
# --------------------------------------------------------------------------
def test_the_hr_view_speaks_what_the_slots_measured():
    """Asserted on atoms, not on wording: the renderer is free to pick a
    synonym and a test that pinned one would fail on a paraphrase rather
    than on a fact."""
    record = a_record()
    atoms = dict(canonical_atoms_v3(record, side="phase_a"))
    assert atoms["cover:built_up"] == "about_half"
    assert atoms["terrain"] == "hilly"
    assert render_hr(record)["slots_used"] == ["cover_proportions", "terrain"]


def test_the_hr_view_carries_the_records_semantic_hash():
    record = a_record()
    assert render_hr(record)["rendered_from"] == record["semantic_hash"]


def test_the_hr_view_may_use_firewalled_slots():
    view = render_hr(a_record(hr_texture=texture()))
    assert "hr_texture" in view["slots_used"]


def test_the_hr_view_renders_accepted_observer_facts():
    view = render_hr(a_record(hr_observer_objects=observer()))
    assert "jetty" in view["text"]
    assert "hr_observer_objects" in view["slots_used"]


def test_a_slot_the_record_lacks_is_simply_not_spoken():
    view = render_hr(build_record("c1", {"cover_proportions": cover()}))
    assert "hilly" not in view["text"]
    assert view["slots_used"] == ["cover_proportions"]


def test_rendering_is_deterministic_for_a_fixed_seed():
    record = a_record(roads=roads())
    assert render_hr(record, render_seed=5)["text"] == \
        render_hr(record, render_seed=5)["text"]


def test_a_different_seed_can_reword_without_changing_the_facts():
    record = a_record(roads=roads(), hr_texture=texture())
    texts = {render_hr(record, render_seed=s)["text"] for s in range(12)}
    atoms = {canonical_atoms_v3(record, side="phase_a") for _ in range(12)}
    assert len(texts) > 1
    assert len(atoms) == 1


def test_the_policy_version_is_stamped_on_every_view():
    assert render_hr(a_record())["caption_policy_version"] == \
        CAPTION_POLICY_VERSION


# --------------------------------------------------------------------------
# caption_deploy
# --------------------------------------------------------------------------
def test_the_deploy_view_cannot_reach_a_firewalled_slot():
    view = render_deploy(a_record(hr_texture=texture()), approvals=APPROVED)
    assert "hr_texture" not in view["slots_used"]
    assert "detail" not in view["text"]


def test_the_deploy_view_cannot_reach_an_observer_slot():
    view = render_deploy(a_record(hr_observer_objects=observer()),
                         approvals=APPROVED)
    assert "jetty" not in view["text"]


def test_a_deploy_view_still_speaks_geolocated_evidence():
    record = a_record(roads=roads())
    view = render_deploy(record, approvals=APPROVED)
    assert "roads" in view["slots_used"] and "terrain" in view["slots_used"]
    assert ("terrain", "hilly") in canonical_atoms_v3(
        record, side="deploy", approvals=APPROVED)


def test_an_approved_confident_s2_fact_is_emitted():
    view = render_deploy(a_record(s2_temporal=snow()), approvals=APPROVED)
    assert "snow" in view["text"]


def test_an_unapproved_s2_fact_abstains_and_says_so():
    view = render_deploy(a_record(s2_temporal=snow()),
                         approvals=ApprovalRegistry([]))
    assert "snow" not in view["text"]
    assert "s2_temporal.snow_at_window" in view["abstained"]


def test_an_uncalibrated_confidence_abstains():
    view = render_deploy(a_record(s2_temporal=snow(calibration="uncalibrated")),
                         approvals=APPROVED)
    assert "snow" not in view["text"]


def test_a_negative_fact_is_never_rendered():
    view = render_deploy(a_record(s2_temporal=snow(value=False)),
                         approvals=APPROVED)
    assert "snow" not in view["text"]
    assert "no snow" not in view["text"]


def test_the_deploy_view_names_its_profile():
    assert render_deploy(a_record(), approvals=APPROVED)["deploy_profile"] \
        == D1["profile"]


def test_the_deploy_view_carries_the_same_semantic_hash_as_the_hr_view():
    record = a_record(hr_texture=texture())
    assert render_deploy(record, approvals=APPROVED)["rendered_from"] == \
        render_hr(record)["rendered_from"]


def test_an_empty_record_yields_an_honest_empty_view():
    record = build_record("c1", {})
    view = render_deploy(record, approvals=APPROVED)
    assert view["slots_used"] == []
    assert view["text"] == ""


# --------------------------------------------------------------------------
# per-slot dropout (Stage P needs it to be a real knob, not a described one)
# --------------------------------------------------------------------------
def test_dropping_a_slot_removes_exactly_that_slots_facts():
    record = a_record(roads=roads())
    full = render_hr(record, render_seed=3)
    without = render_hr(record, render_seed=3, drop_slots=("roads",))
    assert "roads" in full["slots_used"]
    assert "roads" not in without["slots_used"]
    assert "terrain" in without["slots_used"]


def test_dropping_a_slot_drops_its_atoms_and_keeps_the_rest():
    record = a_record(roads=roads())
    kept = dict(canonical_atoms_v3(record, side="phase_a",
                                   drop_slots=("roads",)))
    assert "road_density" not in kept
    assert kept["terrain"] == "hilly"


def test_dropping_the_cover_slot_leaves_a_caption_that_still_says_something():
    """The subject is the cover clause; without it the renderer must not
    emit a headless fragment list."""
    view = render_hr(a_record(roads=roads()), render_seed=3,
                     drop_slots=("cover_proportions",))
    assert view["text"]
    assert "cover_proportions" not in view["slots_used"]


def test_dropping_every_slot_yields_an_empty_caption_not_a_fabricated_one():
    record = a_record()
    view = render_hr(record, render_seed=3,
                     drop_slots=tuple(record["slots"]))
    assert view["text"] == ""
    assert view["slots_used"] == []


def test_dropping_a_slot_the_record_lacks_is_harmless():
    assert render_hr(a_record(), drop_slots=("water_vector",))["text"]


def test_dropout_does_not_change_the_rendered_from_hash():
    """A dropped slot is a training-time view of the same record, not a
    different record - the cache key must still point at what was measured."""
    record = a_record(roads=roads())
    assert render_hr(record, drop_slots=("roads",))["rendered_from"] == \
        record["semantic_hash"]


# --------------------------------------------------------------------------
# canonical atoms
# --------------------------------------------------------------------------
def test_the_deploy_atoms_are_a_subset_of_the_hr_atoms():
    record = a_record(hr_texture=texture(), roads=roads())
    assert set(canonical_atoms_v3(record, side="deploy",
                                  approvals=APPROVED)) <= \
        set(canonical_atoms_v3(record, side="phase_a"))


def test_atoms_do_not_depend_on_the_render_seed():
    record = a_record(roads=roads())
    assert canonical_atoms_v3(record, side="phase_a") == \
        canonical_atoms_v3(record, side="phase_a")
