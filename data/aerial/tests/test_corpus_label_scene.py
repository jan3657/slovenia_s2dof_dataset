"""The scene-family table and the two-source agreement rule (design D5).

Parent §7: RemoteCLIP is NOT ground truth. Its argmax becomes the primary
family only where ESA WorldCover's measured proportions do not contradict it.
The predicates that do the contradicting are DATA, in `scene_families.yaml`,
so that they can be audited and changed without touching Python - the tests
below load them from the file and prove a changed file changes the table.

No test here touches the network or loads a model: posteriors and embeddings
are synthesised.

    python -m pytest data/aerial/tests/test_corpus_label_scene.py -v
"""
from __future__ import annotations

from fractions import Fraction

import pytest
import yaml

from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES
from data.aerial.corpus.label_scene import DEFAULT_FAMILY_TABLE, load_family_table

EXPECTED_FAMILIES = (
    "agriculture", "forest", "rural_village", "suburban", "dense_urban",
    "industrial", "transport", "water", "mountain", "construction",
)


def _edited(tmp_path, mutate):
    raw = yaml.safe_load(DEFAULT_FAMILY_TABLE.read_text())
    mutate(raw)
    bad = tmp_path / "edited.yaml"
    bad.write_text(yaml.safe_dump(raw))
    return bad


def test_the_table_declares_the_ten_parent_families_in_share_order():
    table = load_family_table()
    assert table.family_ids == EXPECTED_FAMILIES


def test_shares_match_parent_section_7_exactly():
    table = load_family_table()
    assert table.shares["agriculture"] == Fraction("0.22")
    assert table.shares["forest"] == Fraction("0.18")
    assert table.shares["rural_village"] == Fraction("0.15")
    assert table.shares["suburban"] == Fraction("0.12")
    assert table.shares["dense_urban"] == Fraction("0.08")
    assert table.shares["industrial"] == Fraction("0.07")
    assert table.shares["transport"] == Fraction("0.05")
    assert table.shares["water"] == Fraction("0.05")
    assert table.shares["mountain"] == Fraction("0.04")
    assert table.shares["construction"] == Fraction("0.04")
    assert sum(table.shares.values()) == Fraction(1)


def test_every_family_has_prompts_and_at_least_one_predicate():
    table = load_family_table()
    for spec in table.families:
        assert len(spec.prompts) >= 3, spec.id
        assert len(spec.requires) >= 1, spec.id


def test_every_group_member_is_a_real_worldcover_class():
    table = load_family_table()
    names = set(WORLDCOVER_CLASSES.values())
    for group, members in table.groups.items():
        assert set(members) <= names, group


def test_thresholds_are_present():
    table = load_family_table()
    assert 0.0 < table.min_top1_posterior < 1.0
    assert 0.0 <= table.min_top1_top2_margin < 1.0
    assert 0.0 < table.secondary_min_posterior < 1.0


def test_dense_urban_requires_a_built_up_majority():
    table = load_family_table()
    preds = {p.group: p for p in table.spec("dense_urban").requires}
    assert preds["built"].min == 0.50


def test_the_predicates_are_data_not_code(tmp_path):
    """Design D5's whole point: an auditor changes the YAML and the rule
    changes. If this needed a Python edit the table would not be auditable."""
    before = {p.group: p.min for p in load_family_table().spec("forest").requires}
    assert before["woody"] == 0.50

    def loosen(raw):
        for fam in raw["families"]:
            if fam["id"] == "forest":
                fam["requires"] = [{"group": "woody", "min": 0.10}]

    after = load_family_table(_edited(tmp_path, loosen)).spec("forest").requires
    assert [(p.group, p.min, p.max) for p in after] == [("woody", 0.10, None)]


def test_shares_that_do_not_sum_to_one_are_refused(tmp_path):
    def mutate(raw):
        raw["families"][0]["share"] = "0.99"

    with pytest.raises(ValueError, match="shares must sum to exactly 1"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_predicate_naming_an_unknown_group_is_refused(tmp_path):
    def mutate(raw):
        raw["families"][0]["requires"] = [{"group": "nonesuch", "min": 0.5}]

    with pytest.raises(ValueError, match="unknown group 'nonesuch'"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_group_naming_an_unknown_cover_class_is_refused(tmp_path):
    def mutate(raw):
        raw["groups"]["built"] = ["concrete"]

    with pytest.raises(ValueError, match="not a WorldCover class"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_family_with_no_prompts_is_refused(tmp_path):
    def mutate(raw):
        raw["families"][0]["prompts"] = []

    with pytest.raises(ValueError, match="at least one prompt"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_family_with_no_predicate_is_refused(tmp_path):
    """An unvetoable family would make RemoteCLIP ground truth for that
    family, which parent §7 forbids outright."""
    def mutate(raw):
        raw["families"][0]["requires"] = []

    with pytest.raises(ValueError, match="at least one predicate"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_predicate_with_min_above_max_is_refused(tmp_path):
    def mutate(raw):
        raw["families"][0]["requires"] = [{"group": "built", "min": 0.8, "max": 0.2}]

    with pytest.raises(ValueError, match="min 0.8 exceeds max 0.2"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_predicate_bound_outside_zero_one_is_refused(tmp_path):
    def mutate(raw):
        raw["families"][0]["requires"] = [{"group": "built", "min": 1.5}]

    with pytest.raises(ValueError, match="outside"):
        load_family_table(_edited(tmp_path, mutate))


def test_a_duplicate_family_id_is_refused(tmp_path):
    def mutate(raw):
        raw["families"][1]["id"] = raw["families"][0]["id"]

    with pytest.raises(ValueError, match="duplicate family id"):
        load_family_table(_edited(tmp_path, mutate))


def test_the_table_version_is_recorded_for_provenance():
    """Every SceneLabel records which table produced it, so a re-labelled
    corpus can be told from an original one."""
    assert load_family_table().version == "scene_families_v1"
