"""The ccr_v2 cleaned concept record (roadmap V2.3 §5.2).

    python -m pytest data/aerial/tests/test_ccr_v2.py -v

Half of this file is the test category the v1 suite lacked entirely: the
upgrade path is exercised against EVERY real ccr_v1 record in the smoke
release parquet, not against a fixture vocabulary the producer never emits.
The parquet is a build artifact (gitignored under corpus_smoke/release/), so
those tests skip - loudly, with the rebuild pointer - where it is absent.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import pytest

from data.aerial.corpus.ccr_v2 import (
    CANONICAL_COVER_CLASSES, CCR_V2_SCHEMA, DROPPED_V1_SLOTS,
    LABEL_CODE_VERSION, MISSING_INPUT_OR_MALFORMED,
    MISSING_NOT_SHIPPED_IN_V1, SEASON_PRECISIONS, SLOT_FIELDS_V2,
    build_ccr_v2, canonical_cover_vector, ccr_v2_from_v1, ccr_v2_to_json,
)
from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES, CoverLabel
from data.aerial.tests.corpus_factory import make_candidate

RELEASE_PARQUET = (Path(__file__).resolve().parents[1]
                   / "corpus_smoke" / "release" / "metadata.parquet")
needs_release = pytest.mark.skipif(
    not RELEASE_PARQUET.exists(),
    reason=f"real smoke release parquet not present at {RELEASE_PARQUET}; "
           f"it is a build artifact of the smoke packaging run")


@lru_cache(maxsize=1)
def release_rows() -> tuple[dict, ...]:
    import pandas as pd

    df = pd.read_parquet(RELEASE_PARQUET)
    return tuple(df.to_dict(orient="records"))


def upgraded(row: dict) -> dict:
    return ccr_v2_from_v1(row["ccr_v1"], row["cover_proportions"],
                          row["entropy_bits"])


def cover(props, version="v200-2021", covered=1.0, usable=True,
          entropy=1.2):
    return CoverLabel(crop_id="c", proportions=tuple(sorted(props.items())),
                      entropy_bits=entropy, is_transition=True,
                      covered_fraction=covered, worldcover_version=version,
                      worldcover_keys=("k",), usable=usable)


def crop_meta(**overrides) -> dict:
    c = make_candidate(**overrides)
    return {"crop_id": c.crop_id, "block": c.block, "provider": c.provider,
            "admin_region": c.admin_region, "native_gsd_m": c.native_gsd_m,
            "delivered_gsd_m": c.delivered_gsd_m,
            "acquired_start": c.acquired_start, "acquired_end": c.acquired_end,
            "acquired_precision": c.acquired_precision}


# --- the canonical cover vector --------------------------------------------
def test_the_canonical_class_order_is_the_full_worldcover_map_sorted():
    assert CANONICAL_COVER_CLASSES == tuple(sorted(WORLDCOVER_CLASSES.values()))
    assert len(CANONICAL_COVER_CLASSES) == 11


def test_the_vector_carries_explicit_zeros_in_canonical_order():
    vec = canonical_cover_vector({"cropland": 0.7, "built_up": 0.3})
    assert tuple(vec) == CANONICAL_COVER_CLASSES
    assert vec["cropland"] == 0.7
    assert vec["mangroves"] == 0.0
    assert all(isinstance(v, float) for v in vec.values())


def test_the_fresh_path_rejects_a_typo_class_and_the_v1_path_drops_it():
    with pytest.raises(ValueError):
        canonical_cover_vector({"treecover": 1.0}, strict=True)
    vec = canonical_cover_vector({"treecover": 1.0})
    assert "treecover" not in vec
    assert sum(vec.values()) == 0.0


# --- fresh build ------------------------------------------------------------
def test_a_fresh_record_declares_schema_versions_and_the_slot_set():
    rec = build_ccr_v2(crop_meta(), cover({"cropland": 0.7, "built_up": 0.1}),
                       "summer")
    assert rec["schema"] == CCR_V2_SCHEMA == "ccr_v2"
    assert rec["worldcover_version"] == "v200-2021"
    assert rec["label_code_version"] == LABEL_CODE_VERSION
    assert set(rec["slots"]) == set(SLOT_FIELDS_V2)


def test_no_dropped_v1_slot_exists_in_a_fresh_record():
    rec = build_ccr_v2(crop_meta(), cover({"snow_and_ice": 0.3,
                                           "bare_sparse_vegetation": 0.7}),
                       "summer")
    for name in DROPPED_V1_SLOTS:
        assert name not in rec["slots"], name


def test_cover_measurements_ship_inside_a_fresh_record():
    rec = build_ccr_v2(crop_meta(),
                       cover({"tree_cover": 0.6, "grassland": 0.4},
                             covered=0.99, entropy=0.971), "summer")
    slots = rec["slots"]
    assert tuple(slots["cover_proportions"]["value"]) == CANONICAL_COVER_CLASSES
    assert slots["covered_fraction"]["value"] == 0.99
    assert slots["usable"]["value"] is True
    assert slots["entropy_bits"]["value"] == 0.971


def test_cropland_present_is_the_020_threshold():
    below = build_ccr_v2(crop_meta(), cover({"cropland": 0.19,
                                             "grassland": 0.81}), "summer")
    at = build_ccr_v2(crop_meta(), cover({"cropland": 0.20,
                                          "grassland": 0.80}), "summer")
    assert below["slots"]["cropland_present"]["value"] is False
    assert at["slots"]["cropland_present"]["value"] is True


def test_season_calendar_carries_an_explicit_precision():
    meta = crop_meta(acquired_precision="day")
    rec = build_ccr_v2(meta, cover({"cropland": 0.9}), "summer")
    slot = rec["slots"]["season_calendar"]
    assert slot["value"] == "summer"
    assert slot["precision"] == "day"
    assert slot["provenance"] == "acquisition_calendar"


def test_an_unrecognised_precision_degrades_to_unknown_not_an_error():
    rec = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}),
                       {"season": "unknown", "precision": "fortnight"})
    assert rec["slots"]["season_calendar"]["precision"] == "unknown"
    assert set(SEASON_PRECISIONS) >= {"day", "month", "range", "year",
                                      "unknown"}


def test_scene_labelling_not_run_is_stated_not_guessed():
    rec = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}), "summer",
                       scene=None)
    assert rec["slots"]["scene_family"]["value"] is None
    assert rec["slots"]["scene_family"]["provenance"] == "not_run"
    assert "confidence" not in rec["slots"]["scene_family"]
    assert rec["slots"]["secondary_families"]["provenance"] == "not_run"


def test_hr_texture_is_a_marked_slot_with_its_own_provenance():
    stats = {"provenance": "hr_texture_v1",
             "edge_density": {"value": 0.3, "category": "high_detail"}}
    with_it = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}), "summer",
                           hr_texture=stats)
    without = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}), "summer")
    assert with_it["slots"]["hr_texture"]["provenance"] == "hr_texture_v1"
    assert with_it["slots"]["hr_texture"]["value"]["edge_density"][
        "category"] == "high_detail"
    assert without["slots"]["hr_texture"]["value"] is None
    assert without["slots"]["hr_texture"]["provenance"] == "not_computed"


def test_every_field_carries_its_own_provenance():
    rec = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}), "summer")
    for section in ("slots", "metadata"):
        for name, field in rec[section].items():
            assert field["provenance"], f"{section}.{name}"


def test_the_json_form_is_stable_and_sorted():
    rec = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}), "summer")
    a, b = ccr_v2_to_json(rec), ccr_v2_to_json(rec)
    assert a == b
    assert json.loads(a)["schema"] == "ccr_v2"


# --- the upgrade path, on every real shipped record -------------------------
@needs_release
def test_all_real_smoke_records_upgrade_without_an_exception():
    rows = release_rows()
    assert len(rows) == 101
    for row in rows:
        rec = upgraded(row)
        assert rec["schema"] == "ccr_v2"
        assert rec["crop_id"] == row["crop_id"]
        assert rec["worldcover_version"] == "v200-2021"


@needs_release
def test_every_upgraded_record_has_the_canonical_11_key_vector():
    for row in release_rows():
        vec = upgraded(row)["slots"]["cover_proportions"]["value"]
        assert tuple(vec) == CANONICAL_COVER_CLASSES
        assert all(isinstance(v, float) and 0.0 <= v <= 1.0
                   for v in vec.values())
        assert sum(vec.values()) <= 1.0 + 1e-9


@needs_release
def test_no_dropped_slot_leaks_through_the_upgrade():
    for row in release_rows():
        slots = upgraded(row)["slots"]
        assert set(slots) == set(SLOT_FIELDS_V2)
        for name in DROPPED_V1_SLOTS:
            assert name not in slots, name


@needs_release
def test_the_upgrade_never_relabels_phenology_as_a_season():
    """v1's leaf_on/leaf_off vocabulary must not be migrated: the calendar
    season comes from the v1 METADATA section, and the phenology words are
    gone from the record entirely."""
    for row in release_rows():
        rec = upgraded(row)
        slot = rec["slots"]["season_calendar"]
        v1 = json.loads(row["ccr_v1"])
        assert slot["value"] == v1["metadata"]["season"]["value"]
        assert slot["precision"] in SEASON_PRECISIONS
        blob = json.dumps(rec["slots"])
        for phenology_word in ("leaf_on", "leaf_off", "transitional",
                               "phenology"):
            assert phenology_word not in blob


@needs_release
def test_unshipped_v1_measurements_are_gaps_with_a_reason():
    for row in release_rows():
        slots = upgraded(row)["slots"]
        for name in ("covered_fraction", "usable", "worldcover_keys"):
            assert slots[name]["value"] is None
            assert slots[name]["missing_reason"] == MISSING_NOT_SHIPPED_IN_V1
        assert isinstance(slots["entropy_bits"]["value"], float)
        assert math.isclose(slots["entropy_bits"]["value"],
                            float(row["entropy_bits"]))


@needs_release
def test_cropland_present_matches_the_shipped_vector_and_v1_agrees():
    for row in release_rows():
        rec = upgraded(row)
        vec = rec["slots"]["cover_proportions"]["value"]
        expected = vec["cropland"] >= 0.20
        assert rec["slots"]["cropland_present"]["value"] is expected
        v1 = json.loads(row["ccr_v1"])
        assert expected == v1["slots"]["crop_cultivated"]["value"]


@needs_release
def test_scene_family_passes_through_with_its_confidence():
    saw_confident = 0
    for row in release_rows():
        rec = upgraded(row)
        v1 = json.loads(row["ccr_v1"])["slots"]["scene_family"]
        assert rec["slots"]["scene_family"]["value"] == v1["value"]
        if "confidence" in v1:
            assert rec["slots"]["scene_family"]["confidence"] == \
                v1["confidence"]
            saw_confident += 1
    assert saw_confident > 0


@needs_release
def test_the_v1_metadata_section_passes_through_unchanged():
    for row in release_rows():
        assert upgraded(row)["metadata"] == \
            json.loads(row["ccr_v1"])["metadata"]


@needs_release
def test_upgraded_records_serialise_and_carry_no_fallow_concept():
    for row in release_rows():
        blob = ccr_v2_to_json(upgraded(row))
        assert "fallow" not in blob
        assert '"terrain"' not in blob
        assert '"snow"' not in blob


# --- the upgrade path may never raise, even on garbage ----------------------
def test_the_upgrade_survives_garbage_without_raising():
    adversarial = (
        "", "not json", "[]", "{}", None,
        json.dumps({"slots": None, "metadata": None}),
        # a truthy non-dict slot value
        json.dumps({"slots": {"settlement_density": "x"}}),
        # a non-string provenance
        json.dumps({"slots": {"settlement_density": {"provenance": 7}}}),
        # non-dict metadata.season / metadata.acquired_precision
        json.dumps({"metadata": {"season": "summer"}}),
        json.dumps({"metadata": {"acquired_precision": "day"}}),
        # truthy non-dict slots / metadata subtrees
        json.dumps({"slots": "x"}),
        json.dumps({"metadata": "x"}),
    )
    for junk in adversarial:
        rec = ccr_v2_from_v1(junk, None, None)
        assert rec["schema"] == "ccr_v2", junk
        assert set(rec["slots"]) == set(SLOT_FIELDS_V2), junk
        ccr_v2_to_json(rec)
    rec = ccr_v2_from_v1("{}", '{"cropland": "oops"}', "not a float")
    assert rec["slots"]["cover_proportions"]["value"]["cropland"] == 0.0
    assert rec["slots"]["entropy_bits"]["value"] is None


def test_an_absent_or_malformed_proportions_input_is_an_honest_gap():
    """"Gave nothing / unparseable" is not "measured zeros": the cover-backed
    slots ship as None with a reason and carry NO worldcover provenance
    stamp, so nothing downstream can claim a rural, crop-free landscape
    nobody measured."""
    for bad in (None, "", "not json", "[]", 3):
        rec = ccr_v2_from_v1("{}", bad, 1.0)
        for name in ("cover_proportions", "settlement_density",
                     "cropland_present"):
            slot = rec["slots"][name]
            assert slot["value"] is None, (bad, name)
            assert slot["missing_reason"] == MISSING_INPUT_OR_MALFORMED
            assert not slot["provenance"].startswith("worldcover_")


def test_measured_zero_proportions_keep_the_canonical_vector():
    for zeros in ({}, "{}", {"cropland": 0.0}):
        rec = ccr_v2_from_v1("{}", zeros, 0.0)
        vec = rec["slots"]["cover_proportions"]["value"]
        assert tuple(vec) == CANONICAL_COVER_CLASSES
        assert sum(vec.values()) == 0.0
        assert rec["slots"]["settlement_density"]["value"] == "rural"
        assert rec["slots"]["cropland_present"]["value"] is False
        assert rec["slots"]["cover_proportions"]["provenance"].startswith(
            "worldcover_")


# --- worldcover_keys ---------------------------------------------------------
def test_worldcover_keys_ship_on_the_fresh_path():
    rec = build_ccr_v2(crop_meta(), cover({"cropland": 0.9}), "summer")
    slot = rec["slots"]["worldcover_keys"]
    assert slot["value"] == ("k",)
    assert slot["provenance"] == "worldcover_v200-2021"
    assert "worldcover_keys" in SLOT_FIELDS_V2


def test_worldcover_keys_are_an_honest_gap_on_the_upgrade_path():
    rec = ccr_v2_from_v1("{}", {}, 0.0)
    slot = rec["slots"]["worldcover_keys"]
    assert slot["value"] is None
    assert slot["missing_reason"] == MISSING_NOT_SHIPPED_IN_V1
