"""The ccr_v3 `semantic_slots` record (spec_ccr_v3_semantic_slots.md, D-018).

    python -m pytest data/aerial/tests/test_ccr_v3.py -v

Three things this file exists to pin, because the specification promises them
in prose and prose does not fail a build:

  * the dual-hash contract - a re-binning changes `semantic_hash` and leaves
    `evidence_hash` alone, so a threshold change never invalidates a fetch;
  * G-FIREWALL - a consumer that declares itself deploy-side cannot read a
    slot whose evidence came from HR pixels or an HR VLM, proven against a
    real record rather than a hand-built stub;
  * the `rendered_from` invariant - a view carries the `semantic_hash` of the
    record it was rendered from, and a view built from a stale record is
    refused.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

import pytest

from data.aerial.corpus.ccr_v3 import (
    CCR_V3_SCHEMA, FIREWALLED_CLASSES, FIREWALL_MARKER, LABEL_CODE_VERSION,
    MISSING_NOT_SHIPPED_IN_V2, SLOT_REGISTRY, FirewallViolation,
    build_record, ccr_v3_from_v2, make_view, record_to_json, slot, slots_for,
)


# --------------------------------------------------------------------------
# builders used by the whole file: one measured external slot, one firewalled
# --------------------------------------------------------------------------
def _bands(proportions: dict) -> dict:
    """What a producer does: the interpretation is a function of the
    measurement, so a test that changes the evidence changes both."""
    return {name: ("mostly" if p >= 0.6 else "about half" if p >= 0.4
                   else "some")
            for name, p in sorted(proportions.items())}


def cover_slot(built_up: float = 0.42, grassland: float = 0.58) -> dict:
    proportions = {"built_up": built_up, "grassland": grassland}
    return slot(
        measurement={"proportions": proportions,
                     "covered_fraction": 1.0, "entropy_bits": 0.98},
        interpretation={"bands": _bands(proportions)},
        source={"product": "worldcover", "version": "v200-2021",
                "epoch": "2021", "snapshot": "mirror@2026-07-31"},
        method="label_cover@v2",
        evidence_class="external_map",
        deploy={"reproducible": "conditional", "requires": ["geolocation"]},
        epoch_lag={"crop_window": ["2018-01-01", "2021-12-31"],
                   "lag_class": "overlapping"},
    )


def texture_slot(edge_density: float = 0.11) -> dict:
    return slot(
        measurement={"edge_density": edge_density, "greenness": 0.3},
        interpretation={"phrases": ["finely detailed"]},
        source={"product": "hr_png", "version": "1", "epoch": "crop",
                "snapshot": "n/a"},
        method="texture_stats@v1",
        evidence_class="hr_pixels",
        deploy={"reproducible": False, "requires": []},
    )


def a_record(**slots) -> dict:
    base = {"cover_proportions": cover_slot(), "hr_texture": texture_slot()}
    base.update(slots)
    return build_record("crop_a", base)


# --------------------------------------------------------------------------
# slot structure
# --------------------------------------------------------------------------
def test_hr_evidence_slot_is_born_with_the_firewall_marker():
    assert texture_slot()["firewall"] == FIREWALL_MARKER


def test_external_evidence_slot_carries_no_firewall_key():
    assert "firewall" not in cover_slot()


def test_every_firewalled_class_is_marked():
    for evidence_class in FIREWALLED_CLASSES:
        made = slot(measurement={"x": 1.0}, interpretation={"y": "z"},
                    source={"product": "p", "version": "1", "epoch": "e",
                            "snapshot": "s"},
                    method="m@1", evidence_class=evidence_class,
                    deploy={"reproducible": False, "requires": []})
        assert made["firewall"] == FIREWALL_MARKER


def test_an_unknown_evidence_class_is_refused():
    with pytest.raises(ValueError, match="evidence_class"):
        slot(measurement={}, interpretation={},
             source={"product": "p", "version": "1", "epoch": "e",
                     "snapshot": "s"},
             method="m@1", evidence_class="vibes",
             deploy={"reproducible": True, "requires": []})


def test_an_unknown_deploy_requirement_is_refused():
    with pytest.raises(ValueError, match="requires"):
        slot(measurement={}, interpretation={},
             source={"product": "p", "version": "1", "epoch": "e",
                     "snapshot": "s"},
             method="m@1", evidence_class="s2_evidence",
             deploy={"reproducible": True, "requires": ["a_hunch"]})


def test_a_null_measurement_without_a_reason_is_refused():
    with pytest.raises(ValueError, match="missing_reason"):
        slot(measurement=None, interpretation=None,
             source={"product": "p", "version": "1", "epoch": "e",
                     "snapshot": "s"},
             method="m@1", evidence_class="external_map",
             deploy={"reproducible": True, "requires": ["geolocation"]})


def test_a_null_measurement_with_a_reason_is_an_honest_gap():
    made = slot(measurement=None, interpretation=None,
                source={"product": "p", "version": "1", "epoch": "e",
                        "snapshot": "s"},
                method="m@1", evidence_class="external_map",
                deploy={"reproducible": True, "requires": ["geolocation"]},
                missing_reason="pre_s2_epoch")
    assert made["measurement"] is None
    assert made["missing_reason"] == "pre_s2_epoch"


# --------------------------------------------------------------------------
# the registry pins what a slot name is allowed to mean
# --------------------------------------------------------------------------
def test_the_registry_pins_the_evidence_class_of_a_known_slot():
    with pytest.raises(ValueError, match="hr_texture"):
        build_record("crop_a", {"hr_texture": cover_slot()})


def test_an_observer_slot_matches_the_registry_by_prefix():
    observer = slot(
        measurement={"proposal": "a jetty extends into the lake"},
        interpretation={"objects": ["jetty"]},
        source={"product": "observer", "version": "v0", "epoch": "crop",
                "snapshot": "prompt@1"},
        method="observer@v0", evidence_class="hr_vlm",
        deploy={"reproducible": False, "requires": []})
    record = build_record("crop_a", {"hr_observer_objects": observer})
    assert record["slots"]["hr_observer_objects"]["firewall"] == FIREWALL_MARKER


def test_an_unregistered_slot_name_is_refused():
    with pytest.raises(ValueError, match="unknown slot"):
        build_record("crop_a", {"vibe_check": cover_slot()})


# --------------------------------------------------------------------------
# the dual-hash contract
# --------------------------------------------------------------------------
def test_a_rebinning_changes_the_semantic_hash_only():
    before = a_record()
    rebinned = cover_slot()
    rebinned["interpretation"] = {"phrases": ["mostly built-up"]}
    after = build_record("crop_a", {"cover_proportions": rebinned,
                                    "hr_texture": texture_slot()})
    assert after["evidence_hash"] == before["evidence_hash"]
    assert after["semantic_hash"] != before["semantic_hash"]


def test_new_evidence_changes_both_hashes():
    before = a_record()
    after = build_record("crop_a", {"cover_proportions": cover_slot(0.61, 0.39),
                                    "hr_texture": texture_slot()})
    assert after["evidence_hash"] != before["evidence_hash"]
    assert after["semantic_hash"] != before["semantic_hash"]


def test_a_recalibrated_confidence_is_a_semantic_change_not_an_evidence_one():
    before = a_record()
    recalibrated = cover_slot()
    recalibrated["confidence"] = {"value": 0.91,
                                  "calibration": "isotonic@ps2_2026-08"}
    after = build_record("crop_a", {"cover_proportions": recalibrated,
                                    "hr_texture": texture_slot()})
    assert after["evidence_hash"] == before["evidence_hash"]
    assert after["semantic_hash"] != before["semantic_hash"]


def test_hashes_do_not_depend_on_key_insertion_order():
    forward = build_record("crop_a", {"cover_proportions": cover_slot(),
                                      "hr_texture": texture_slot()})
    reverse = build_record("crop_a", {"hr_texture": texture_slot(),
                                      "cover_proportions": cover_slot()})
    assert forward["evidence_hash"] == reverse["evidence_hash"]
    assert forward["semantic_hash"] == reverse["semantic_hash"]


def test_a_tuple_and_a_list_measurement_hash_identically():
    tupled = cover_slot()
    tupled["measurement"]["keys"] = ("N30E015", "N30E018")
    listed = cover_slot()
    listed["measurement"]["keys"] = ["N30E015", "N30E018"]
    assert (build_record("c", {"cover_proportions": tupled})["evidence_hash"]
            == build_record("c", {"cover_proportions": listed})["evidence_hash"])


def test_an_integer_and_its_float_do_not_collide_by_accident():
    """1 and 1.0 are the same measurement; a record that says otherwise would
    re-fetch evidence every time a producer changed a literal."""
    as_int = cover_slot()
    as_int["measurement"]["count"] = 3
    as_float = cover_slot()
    as_float["measurement"]["count"] = 3.0
    assert (build_record("c", {"cover_proportions": as_int})["evidence_hash"]
            == build_record("c", {"cover_proportions": as_float})["evidence_hash"])


def test_the_crop_id_is_part_of_the_semantic_hash():
    assert (a_record()["semantic_hash"]
            != build_record("crop_b", {"cover_proportions": cover_slot(),
                                       "hr_texture": texture_slot()})["semantic_hash"])


def test_the_label_code_version_is_part_of_the_semantic_hash():
    other = build_record("crop_a", {"cover_proportions": cover_slot(),
                                    "hr_texture": texture_slot()},
                         label_code_version="ccr_v3_2099-01-01")
    assert other["semantic_hash"] != a_record()["semantic_hash"]


def test_a_missing_reason_is_evidence_not_semantics():
    """Two crops that can say nothing say the same nothing, whatever the
    reason - so the renderer's cache key does not fragment on it."""
    absent = slot(measurement=None, interpretation=None,
                  source={"product": "p", "version": "1", "epoch": "e",
                          "snapshot": "s"},
                  method="m@1", evidence_class="s2_evidence",
                  deploy={"reproducible": True, "requires": ["s2_stack"]},
                  missing_reason="pre_s2_epoch")
    clouded = dict(absent, missing_reason="all_frames_cloudy")
    a = build_record("c", {"s2_temporal": absent})
    b = build_record("c", {"s2_temporal": clouded})
    assert a["semantic_hash"] == b["semantic_hash"]
    assert a["evidence_hash"] != b["evidence_hash"]


# --------------------------------------------------------------------------
# G-FIREWALL
# --------------------------------------------------------------------------
def test_phase_a_reads_every_slot():
    view = slots_for(a_record(), side="phase_a")
    assert set(view) == {"cover_proportions", "hr_texture"}


def test_deploy_side_iteration_never_yields_a_firewalled_slot():
    view = slots_for(a_record(), side="deploy")
    assert set(view) == {"cover_proportions"}


def test_deploy_side_access_to_a_firewalled_slot_raises():
    view = slots_for(a_record(), side="deploy")
    with pytest.raises(FirewallViolation, match="hr_texture"):
        view["hr_texture"]


def test_deploy_side_membership_test_does_not_leak_the_slot():
    assert "hr_texture" not in slots_for(a_record(), side="deploy")


def test_deploy_side_get_is_as_loud_as_indexing():
    """`.get` returning None would let a consumer silently treat a firewalled
    fact as absent, which is exactly the failure the firewall exists to stop."""
    view = slots_for(a_record(), side="deploy")
    with pytest.raises(FirewallViolation, match="hr_texture"):
        view.get("hr_texture")


def test_an_unknown_side_is_refused():
    with pytest.raises(ValueError, match="side"):
        slots_for(a_record(), side="whatever")


def test_the_firewall_holds_on_a_record_round_tripped_through_json():
    revived = json.loads(record_to_json(a_record()))
    assert set(slots_for(revived, side="deploy")) == {"cover_proportions"}
    with pytest.raises(FirewallViolation):
        slots_for(revived, side="deploy")["hr_texture"]


# --------------------------------------------------------------------------
# views
# --------------------------------------------------------------------------
def test_a_view_carries_the_semantic_hash_it_was_rendered_from():
    record = a_record()
    view = make_view(record, "caption_hr", text="about half built-up.",
                     caption_policy_version="captions_v3.0", render_seed=7,
                     slots_used=["cover_proportions"])
    assert view["rendered_from"] == record["semantic_hash"]


def test_a_deploy_view_may_not_be_rendered_from_a_firewalled_slot():
    with pytest.raises(FirewallViolation, match="hr_texture"):
        make_view(a_record(), "caption_deploy", text="finely detailed.",
                  caption_policy_version="captions_v3.0", render_seed=7,
                  slots_used=["cover_proportions", "hr_texture"])


def test_a_deploy_view_records_what_it_abstained_from():
    view = make_view(a_record(), "caption_deploy", text="about half built-up.",
                     caption_policy_version="captions_v3.0", render_seed=7,
                     slots_used=["cover_proportions"],
                     abstained=["s2_temporal.snow"])
    assert view["abstained"] == ["s2_temporal.snow"]
    assert view["deploy_profile"] == "D1"


def test_a_hr_view_may_use_a_firewalled_slot():
    view = make_view(a_record(), "caption_hr", text="finely detailed.",
                     caption_policy_version="captions_v3.0", render_seed=7,
                     slots_used=["hr_texture"])
    assert view["slots_used"] == ["hr_texture"]


def test_a_view_over_a_slot_the_record_does_not_have_is_refused():
    with pytest.raises(ValueError, match="terrain"):
        make_view(a_record(), "caption_hr", text="hilly.",
                  caption_policy_version="captions_v3.0", render_seed=7,
                  slots_used=["terrain"])


# --------------------------------------------------------------------------
# migration from ccr_v2
# --------------------------------------------------------------------------
V2_RECORD = {
    "schema": "ccr_v2", "crop_id": "crop_v2",
    "worldcover_version": "v200-2021",
    "label_code_version": "ccr_v2_2026-08-07",
    "slots": {
        "cover_proportions": {"value": {"built_up": 0.4, "grassland": 0.6},
                              "provenance": "worldcover_v200-2021"},
        "settlement_density": {"value": "suburban",
                               "provenance": "worldcover_v200-2021"},
        "cropland_present": {"value": False,
                             "provenance": "worldcover_v200-2021"},
        "season_calendar": {"value": "summer",
                            "provenance": "acquisition_calendar",
                            "precision": "range"},
        "covered_fraction": {"value": None, "provenance": "worldcover_v200-2021",
                             "missing_reason": "not_shipped_in_v1"},
        "entropy_bits": {"value": 0.97, "provenance": "worldcover_v200-2021"},
        "usable": {"value": True, "provenance": "worldcover_v200-2021"},
        "worldcover_keys": {"value": ["N45E013"],
                            "provenance": "worldcover_v200-2021"},
        "hr_texture": {"value": {
            "edge_density": {"value": 0.2, "category": "finely detailed"},
            "greenness": {"value": 0.5, "category": None}},
            "provenance": "hr_texture_v1"},
        "scene_family": {"value": None, "provenance": "not_run"},
        "secondary_families": {"value": None, "provenance": "not_run"},
    },
    "metadata": {
        "acquired_start": {"value": "2018-01-01", "provenance": "acquisition"},
        "acquired_end": {"value": "2021-12-31", "provenance": "acquisition"},
        "acquired_precision": {"value": "range", "provenance": "acquisition"},
    },
}


def test_migration_produces_a_v3_record():
    record = ccr_v3_from_v2(V2_RECORD)
    assert record["schema"] == CCR_V3_SCHEMA
    assert record["crop_id"] == "crop_v2"
    assert record["label_code_version"] == LABEL_CODE_VERSION


def test_migration_keeps_the_cover_measurement_it_was_given():
    record = ccr_v3_from_v2(V2_RECORD)
    cover = record["slots"]["cover_proportions"]
    assert cover["measurement"]["proportions"]["built_up"] == 0.4
    assert cover["source"]["version"] == "v200-2021"


def test_migration_never_recomputes_a_measurement_v2_did_not_ship():
    """`settlement_density` was a bin over a number v2 kept elsewhere; the
    interpretation migrates, the raw footprint statistics do not appear from
    nowhere."""
    settlement = ccr_v3_from_v2(V2_RECORD)["slots"]["settlement"]
    assert settlement["interpretation"]["density_bin"] == "suburban"
    assert settlement["measurement"] is None
    assert settlement["missing_reason"] == MISSING_NOT_SHIPPED_IN_V2


def test_migration_carries_the_firewall_onto_hr_texture():
    record = ccr_v3_from_v2(V2_RECORD)
    assert record["slots"]["hr_texture"]["firewall"] == FIREWALL_MARKER
    assert "hr_texture" not in slots_for(record, side="deploy")


def test_migration_keeps_a_flat_texture_statistic_rather_than_dropping_it():
    """Early ccr_v2 records stored the statistic as a bare float instead of
    a {value, category} pair. Dropping the slot would lose a real HR
    measurement silently, which is the one thing the migration may not do."""
    flat = json.loads(json.dumps(V2_RECORD))
    flat["slots"]["hr_texture"]["value"] = {"edge_density": 0.2}
    texture = ccr_v3_from_v2(flat)["slots"]["hr_texture"]
    assert texture["measurement"]["edge_density"] == 0.2
    assert texture["interpretation"]["categories"]["edge_density"] is None


def test_migration_drops_a_slot_v2_never_ran():
    assert "scene_family" not in ccr_v3_from_v2(V2_RECORD)["slots"]


def test_migration_is_total_on_malformed_input():
    for junk in (None, "", "not json", 17, [], {"slots": "nope"},
                 {"slots": {"cover_proportions": 3}}):
        record = ccr_v3_from_v2(junk)
        assert record["schema"] == CCR_V3_SCHEMA
        assert isinstance(record["slots"], dict)


def test_migration_accepts_the_json_string_form():
    assert (ccr_v3_from_v2(json.dumps(V2_RECORD))["evidence_hash"]
            == ccr_v3_from_v2(V2_RECORD)["evidence_hash"])


# --------------------------------------------------------------------------
# G-FIREWALL against a real shipped record
# --------------------------------------------------------------------------
# The release parquet is a gitignored build artifact, so a worktree does not
# carry one; `AERIAL_RELEASE_PARQUET` points at the checkout that does, the
# way `AERIAL_WORLDCOVER_DIR` already does for the tile mirror.
RELEASE_PARQUET = Path(os.environ.get(
    "AERIAL_RELEASE_PARQUET",
    Path(__file__).resolve().parents[1]
    / "corpus_smoke" / "release" / "metadata.parquet"))
needs_release = pytest.mark.skipif(
    not RELEASE_PARQUET.exists(),
    reason=f"real smoke release parquet not present at {RELEASE_PARQUET}; "
           f"it is a build artifact of the smoke packaging run")


@lru_cache(maxsize=1)
def migrated_release_records() -> tuple[dict, ...]:
    import pandas as pd

    from data.aerial.corpus.ccr_v2 import ccr_v2_from_v1

    rows = pd.read_parquet(RELEASE_PARQUET).to_dict(orient="records")
    return tuple(ccr_v3_from_v2(ccr_v2_from_v1(
        row["ccr_v1"], row["cover_proportions"], row["entropy_bits"]))
        for row in rows)


@needs_release
def test_g_firewall_holds_on_every_real_shipped_record():
    """The specification's firewall promise, executed against the records the
    producer actually emits rather than a fixture that flatters it."""
    records = migrated_release_records()
    assert records, "the release parquet is empty"
    for record in records:
        deploy = slots_for(record, side="deploy")
        for name, made in record["slots"].items():
            if made.get("firewall"):
                assert name not in deploy
                with pytest.raises(FirewallViolation):
                    deploy[name]
            else:
                assert deploy[name] is made


@needs_release
def test_the_registry_covers_every_slot_a_real_record_produces():
    for record in migrated_release_records():
        assert set(record["slots"]) <= set(SLOT_REGISTRY)
