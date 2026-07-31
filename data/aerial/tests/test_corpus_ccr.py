"""The ccr_v1 structured concept record (parent §11).

    python -m pytest data/aerial/tests/test_corpus_ccr.py -v
"""
from __future__ import annotations

import json
from datetime import date

from data.aerial.corpus.ccr import (
    CCR_VERSION, METADATA_FIELDS, SLOT_FIELDS, build_ccr, ccr_gaps, ccr_to_json,
)
from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import SceneLabel
from data.aerial.tests.corpus_factory import make_candidate


def cover(props, version="v200-2021"):
    return CoverLabel(crop_id="c", proportions=tuple(sorted(props.items())),
                      entropy_bits=1.2, is_transition=True, covered_fraction=1.0,
                      worldcover_version=version, worldcover_keys=("k",),
                      usable=True)


def scene(primary="agriculture", disputed=False, secondary=("forest",)):
    return SceneLabel(crop_id="c", primary_family=None if disputed else primary,
                      disputed=disputed,
                      dispute_reason="low_margin:0.010" if disputed else None,
                      top1_family=primary, top1_posterior=0.71,
                      posterior=((primary, 0.71), ("forest", 0.19)),
                      secondary_families=tuple(secondary),
                      model_id="chendelong/RemoteCLIP:RemoteCLIP-ViT-L-14.pt",
                      table_version="scene_families_v2",
                      admissible_families=(primary,) + tuple(secondary),
                      encoder_top1_family=primary, encoder_top1_posterior=0.71)


def test_the_record_declares_its_version_and_both_sections():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7, "built_up": 0.1}),
                    scene(), "summer")
    assert rec["version"] == CCR_VERSION == "ccr_v1"
    assert set(rec["slots"]) == set(SLOT_FIELDS)
    assert set(rec["metadata"]) == set(METADATA_FIELDS)


def test_metadata_is_not_caption_content():
    """Parent §11's first bullet. The two sections share no field name."""
    assert set(SLOT_FIELDS) & set(METADATA_FIELDS) == set()


def test_no_metadata_value_leaks_into_a_slot():
    c = make_candidate(provider="swisstopo", block="si_neighbours",
                       native_gsd_m=0.1)
    rec = build_ccr(c, cover({"cropland": 0.7, "built_up": 0.1}), scene(), "summer")
    blob = json.dumps(rec["slots"])
    assert "swisstopo" not in blob
    assert "si_neighbours" not in blob
    assert "0.1" not in blob
    assert "summer" not in blob


def test_no_slot_carries_a_count():
    """Parent §11: no object counts. Every slot value is a string, a boolean,
    a tuple of strings, or None."""
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7, "built_up": 0.1}),
                    scene(), "summer")
    for name, field in rec["slots"].items():
        value = field["value"]
        assert value is None or isinstance(value, (str, bool, tuple, list)), name
        if isinstance(value, (tuple, list)):
            assert all(isinstance(v, str) for v in value), name


def test_every_field_carries_its_own_provenance():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7}), scene(), "summer")
    for section in ("slots", "metadata"):
        for name, field in rec[section].items():
            assert field["provenance"], f"{section}.{name}"


def test_the_family_provenance_names_both_sources_when_they_agree():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7}), scene(), "summer")
    assert rec["slots"]["scene_family"]["value"] == "agriculture"
    assert rec["slots"]["scene_family"]["provenance"] == \
        "remoteclip+worldcover_v200-2021"
    assert rec["slots"]["scene_family"]["confidence"] == 0.71


def test_a_disputed_crop_has_no_family_and_says_so():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7}),
                    scene(disputed=True), "summer")
    assert rec["slots"]["scene_family"]["value"] is None
    assert rec["slots"]["scene_family"]["provenance"] == "disputed"
    assert "confidence" not in rec["slots"]["scene_family"]


def test_settlement_density_is_binned_from_measured_built_up():
    for built, expected in ((0.02, "rural"), (0.20, "low_density"),
                            (0.70, "dense")):
        rec = build_ccr(make_candidate(),
                        cover({"built_up": built, "cropland": 1 - built}),
                        scene(), "summer")
        assert rec["slots"]["settlement_density"]["value"] == expected


def test_land_cover_nouns_are_coarse_and_uncounted():
    rec = build_ccr(make_candidate(),
                    cover({"tree_cover": 0.6, "grassland": 0.15,
                           "built_up": 0.05, "cropland": 0.2}),
                    scene(), "summer")
    assert rec["slots"]["land_cover_nouns"]["value"] == (
        "cropland:present", "grassland:present", "tree_cover:dominant")


def test_phenology_follows_the_season_and_stays_unknown_when_it_is():
    for season, expected in (("summer", "leaf_on"), ("winter", "leaf_off"),
                             ("spring", "transitional"), ("unknown", "unknown")):
        rec = build_ccr(make_candidate(), cover({"tree_cover": 0.9}), scene(),
                        season)
        assert rec["slots"]["phenology_state"]["value"] == expected
        assert rec["slots"]["phenology_state"]["provenance"] == "season_derived"


def test_material_adjectives_are_empty_and_marked_unavailable():
    rec = build_ccr(make_candidate(), cover({"tree_cover": 0.9}), scene(), "summer")
    assert rec["slots"]["material_adjectives"]["value"] == ()
    assert rec["slots"]["material_adjectives"]["provenance"] == "unavailable_v1"


def test_the_snow_flag_declares_that_it_is_not_a_per_date_observation():
    rec = build_ccr(make_candidate(),
                    cover({"snow_and_ice": 0.3, "bare_sparse_vegetation": 0.7}),
                    scene(), "summer")
    assert rec["slots"]["snow"]["value"] is True
    assert rec["slots"]["snow"]["provenance"] == "worldcover_permanent_snow_ice"


def test_terrain_comes_from_land_cover_only():
    rec = build_ccr(make_candidate(),
                    cover({"bare_sparse_vegetation": 0.6, "grassland": 0.4}),
                    scene(), "summer")
    assert rec["slots"]["terrain"]["value"] == "mountain_bare_rock"


def test_vegetation_subtype_is_the_coarsened_argmax():
    rec = build_ccr(make_candidate(),
                    cover({"cropland": 0.6, "tree_cover": 0.3}), scene(), "summer")
    assert rec["slots"]["vegetation_subtype"]["value"] == "cropland"
    assert rec["slots"]["crop_cultivated"]["value"] is True


def test_metadata_carries_the_gsd_triple_and_the_style_token():
    c = make_candidate(native_gsd_m=0.6, delivered_gsd_m=0.6, provider="usda",
                       block="naip", acquired_start=date(2022, 7, 14),
                       acquired_end=date(2022, 7, 14))
    rec = build_ccr(c, cover({"cropland": 0.9}), scene(), "summer")
    md = rec["metadata"]
    assert md["native_gsd_m"]["value"] == 0.6
    assert md["effective_gsd_m"]["value"] == 1.0
    assert md["style_provider"]["value"] == "usda"
    assert md["region_block"]["value"] == "naip"
    assert md["season"]["value"] == "summer"
    assert md["acquired_start"]["value"] == "2022-07-14"


def test_the_json_form_is_stable_and_sorted():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.9}), scene(), "summer")
    a, b = ccr_to_json(rec), ccr_to_json(rec)
    assert a == b
    assert json.loads(a)["version"] == "ccr_v1"


def test_the_unmeasurable_slots_are_reported_as_gaps():
    recs = [build_ccr(make_candidate(), cover({"cropland": 0.9}), scene(), "summer")]
    gaps = {g.field: g for g in ccr_gaps(recs)}
    assert set(gaps) == {"material_adjectives", "snow", "terrain"}
    assert gaps["snow"].reason == "scl_unavailable"
    assert gaps["material_adjectives"].count == 1
    assert "DEM" in gaps["terrain"].description


# --- the rules the plan states in prose, pinned by test --------------------
def test_no_vlm_is_imported_anywhere_in_the_record_builder():
    """Parent §11: no VLM anywhere. The record is built from measured label
    sources only, so nothing in this module may reach for a captioner."""
    import inspect

    from data.aerial.corpus import ccr as module

    source = inspect.getsource(module).lower()
    for banned in ("blip", "llava", "qwen-vl", "instructblip", "captioner"):
        assert banned not in source, banned


def test_the_record_is_keyed_by_crop_id_so_captions_can_be_rebuilt():
    """The record is stored per crop REGARDLESS OF RENDERER, so a caption
    change never means re-ingestion."""
    c = make_candidate()
    rec = build_ccr(c, cover({"cropland": 0.9}), scene(), "summer")
    assert rec["crop_id"] == c.crop_id


def test_a_gsd_that_is_not_the_canonical_grid_still_reports_the_canonical_one():
    """The three GSDs are distinct facts: what the source holds, what the
    route delivered, and what the pixels on disk are."""
    c = make_candidate(native_gsd_m=0.1, delivered_gsd_m=0.1)
    md = build_ccr(c, cover({"cropland": 0.9}), scene(), "summer")["metadata"]
    assert (md["native_gsd_m"]["value"], md["delivered_gsd_m"]["value"],
            md["effective_gsd_m"]["value"]) == (0.1, 0.1, 1.0)


def test_an_undated_crop_keeps_null_dates_rather_than_a_sentinel():
    c = make_candidate(acquired_start=None, acquired_end=None,
                       acquired_precision="year")
    md = build_ccr(c, cover({"cropland": 0.9}), scene(), "unknown")["metadata"]
    assert md["acquired_start"]["value"] is None
    assert md["acquired_end"]["value"] is None
    assert md["season"]["value"] == "unknown"


def test_the_json_form_serialises_tuple_slots_as_lists():
    rec = build_ccr(make_candidate(),
                    cover({"tree_cover": 0.6, "cropland": 0.4}), scene(),
                    "summer")
    loaded = json.loads(ccr_to_json(rec))
    assert isinstance(loaded["slots"]["land_cover_nouns"]["value"], list)
    assert loaded["slots"]["secondary_families"]["value"] == ["forest"]
