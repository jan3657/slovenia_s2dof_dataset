"""The scene-family table and the two-source agreement rule (design D5).

Parent §7: RemoteCLIP is NOT ground truth. Its argmax becomes the primary
family only where ESA WorldCover's measured proportions do not contradict it.
The predicates that do the contradicting are DATA, in `scene_families.yaml`,
so that they can be audited and changed without touching Python - the tests
below load them from the file and prove a changed file changes the table.

No test here touches the network, and none downloads a model: posteriors and
embeddings are synthesised, and the checkpoint-loading tests stub the
checkpoint. The one test that opens the real 600 MB RemoteCLIP weights is
guarded by `needs_real_checkpoint` and skips unless they are already in the
local HuggingFace cache.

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


# --- posterior and agreement -------------------------------------------
import numpy as np

from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import (
    REMOTECLIP_FILES, REMOTECLIP_REPO, SceneLabel, consistency_reasons,
    family_posterior, model_id, scene_label,
)

TABLE = load_family_table()


def _cover(props, *, usable=True, entropy=1.0):
    return CoverLabel(crop_id="c", proportions=tuple(sorted(props.items())),
                      entropy_bits=entropy, is_transition=entropy >= 1.0,
                      covered_fraction=1.0, worldcover_version="v200-2021",
                      worldcover_keys=("k",), usable=usable)


def _posterior(**probs):
    vec = np.zeros(len(TABLE.family_ids), dtype=np.float64)
    for name, p in probs.items():
        vec[TABLE.family_ids.index(name)] = p
    return vec


def test_posterior_peaks_on_the_nearest_prompt_embedding():
    text = np.eye(len(TABLE.family_ids), dtype=np.float64)
    image = text[TABLE.family_ids.index("forest")]
    probs = family_posterior(image, text, logit_scale=10.0)
    assert probs.argmax() == TABLE.family_ids.index("forest")
    assert probs.sum() == pytest.approx(1.0)


def test_posterior_is_flat_for_an_orthogonal_embedding():
    text = np.eye(len(TABLE.family_ids), dtype=np.float64)
    image = np.zeros(len(TABLE.family_ids), dtype=np.float64)
    probs = family_posterior(image, text, logit_scale=10.0)
    assert probs == pytest.approx(np.full(10, 0.1))


def test_agreeing_sources_give_a_primary_family():
    label = scene_label("c1", _posterior(forest=0.7, agriculture=0.2),
                        _cover({"tree_cover": 0.8, "grassland": 0.2}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.primary_family == "forest"
    assert label.disputed is False
    assert label.dispute_reason is None
    assert label.secondary_families == ("agriculture",)


def test_worldcover_vetoes_a_contradicted_argmax():
    """RemoteCLIP is confident about dense urban over a crop WorldCover
    measures as 95% tree cover. Parent §7 says RemoteCLIP is not ground
    truth, so the crop is disputed, not urban."""
    label = scene_label("c2", _posterior(dense_urban=0.9, forest=0.05),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.primary_family is None
    assert label.disputed is True
    assert label.dispute_reason.startswith("worldcover_inconsistent:")
    assert "built" in label.dispute_reason


def test_a_disputed_crop_keeps_its_secondary_labels():
    label = scene_label("c3", _posterior(dense_urban=0.6, forest=0.3),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert "forest" in label.secondary_families


def test_a_low_confidence_argmax_is_disputed():
    label = scene_label("c4", _posterior(forest=0.15, agriculture=0.14),
                        _cover({"tree_cover": 0.9}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason.startswith("low_confidence:")


def test_a_narrow_margin_is_disputed():
    label = scene_label("c5", _posterior(forest=0.40, agriculture=0.38),
                        _cover({"tree_cover": 0.9}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason.startswith("low_margin:")


def test_an_unusable_cover_label_disputes_the_crop():
    label = scene_label("c6", _posterior(forest=0.9),
                        _cover({"tree_cover": 0.9}, usable=False), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason == "cover_incomplete"


def test_consistency_reasons_report_the_measured_value():
    reasons = consistency_reasons(TABLE.spec("dense_urban"),
                                  _cover({"tree_cover": 0.95, "built_up": 0.05}),
                                  TABLE)
    assert len(reasons) == 1
    assert "built=0.050" in reasons[0]
    assert "min 0.5" in reasons[0]


def test_a_satisfied_predicate_produces_no_reason():
    assert consistency_reasons(TABLE.spec("dense_urban"),
                               _cover({"built_up": 0.7, "tree_cover": 0.3}),
                               TABLE) == ()


def test_an_upper_bound_predicate_can_veto():
    """agriculture allows at most 20% built-up."""
    reasons = consistency_reasons(TABLE.spec("agriculture"),
                                  _cover({"cropland": 0.5, "built_up": 0.5}),
                                  TABLE)
    assert any("> max 0.2" in r for r in reasons)


def test_scene_label_records_the_model_and_table_version():
    label = scene_label("c7", _posterior(forest=0.8),
                        _cover({"tree_cover": 0.9}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert isinstance(label, SceneLabel)
    assert label.model_id == "chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt"
    assert label.table_version == "scene_families_v1"


def test_the_checkpoint_names_are_the_ones_the_repository_publishes():
    """Verified against the HuggingFace API 2026-07-30: the repo is ungated
    and holds exactly these three files."""
    assert REMOTECLIP_REPO == "chendelong/RemoteCLIP"
    assert REMOTECLIP_FILES == {
        "RN50": "RemoteCLIP-RN50.pt",
        "ViT-B-32": "RemoteCLIP-ViT-B-32.pt",
        "ViT-L-14": "RemoteCLIP-ViT-L-14.pt",
    }


# --- the checkpoint must actually land ---------------------------------
# The 2026-07-31 end-to-end run printed
#
#     WARNING:root:No pretrained weights loaded for model 'ViT-B-32'.
#     Model initialized randomly.
#
# and carried on to record 189 scene labels under
# `model_id: chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt`. That warning
# comes from open_clip building the backbone BEFORE the checkpoint is
# applied, so it is emitted on every healthy load too - which is exactly the
# problem: nothing in the pipeline could tell a healthy load from a failed
# one. A randomly-initialised CLIP still returns a normalised, confident
# posterior, so no downstream check catches it; design D5's agreement rule
# only reduces the damage. These tests make the load prove itself.
import hashlib
from pathlib import Path

from data.aerial.corpus.label_scene import (
    REMOTECLIP_SHA256, LoadedRemoteCLIP, RemoteCLIPLoadError,
    checkpoint_identity, load_remoteclip, read_checkpoint_state,
    verify_state_landed,
)


def _arr(seed, n=4):
    rng = np.random.default_rng(seed)
    return rng.standard_normal(n).astype(np.float32)


def test_a_missing_checkpoint_raises_instead_of_a_random_model(tmp_path):
    """The whole point. `load_remoteclip` must never hand back a backbone it
    did not put the RemoteCLIP weights into."""
    with pytest.raises(RemoteCLIPLoadError, match="does not exist"):
        load_remoteclip(tmp_path / "nowhere" / "RemoteCLIP-ViT-B-32.pt")


def test_an_unreadable_checkpoint_raises(tmp_path):
    bad = tmp_path / "RemoteCLIP-ViT-B-32.pt"
    bad.write_bytes(b"not a torch archive, just bytes")
    with pytest.raises(RemoteCLIPLoadError):
        load_remoteclip(bad)


def test_a_checkpoint_holding_no_tensors_raises(tmp_path):
    """A structurally valid file with nothing to load is the silent-random
    case in its purest form."""
    import torch

    empty = tmp_path / "empty.pt"
    torch.save({}, empty)
    with pytest.raises(RemoteCLIPLoadError, match="no tensors"):
        read_checkpoint_state(empty)


def test_verification_refuses_a_state_dict_that_matched_zero_keys():
    with pytest.raises(RemoteCLIPLoadError, match="zero"):
        verify_state_landed({"visual.proj": _arr(0)}, {})


def test_verification_refuses_tensors_that_did_not_land():
    """load_state_dict said nothing, but the model's bytes are not the
    checkpoint's bytes. That is the failure this whole task exists for."""
    with pytest.raises(RemoteCLIPLoadError, match="differ"):
        verify_state_landed({"visual.proj": _arr(0)}, {"visual.proj": _arr(1)})


def test_verification_refuses_a_checkpoint_key_the_model_never_had():
    with pytest.raises(RemoteCLIPLoadError, match="absent"):
        verify_state_landed({"a": _arr(0)}, {"a": _arr(0), "b": _arr(2)})


def test_verification_counts_what_landed():
    a, b = _arr(0, 6), _arr(1, 10)
    state = {"a": a, "b": b}
    assert verify_state_landed(dict(state), state) == (2, 16)


def test_the_model_id_names_the_repository_only_for_a_matching_digest(tmp_path):
    """Requirement 3: the report must not name a checkpoint that was never
    used. A local file that is not byte-identical to the published one gets a
    `local:` identity, never `chendelong/RemoteCLIP:...`."""
    other = tmp_path / "my-finetune.pt"
    other.write_bytes(b"whatever")
    model_id_, digest = checkpoint_identity(other, "ViT-B-32")
    assert digest == hashlib.sha256(b"whatever").hexdigest()
    assert model_id_.startswith("local:")
    assert REMOTECLIP_REPO not in model_id_


def test_a_file_wearing_the_published_name_with_the_wrong_bytes_raises(tmp_path):
    """Corrupt or substituted download. Naming it after the published file is
    a claim; the digest is the evidence, and it loses."""
    impostor = tmp_path / REMOTECLIP_FILES["ViT-B-32"]
    impostor.write_bytes(b"not the published checkpoint")
    with pytest.raises(RemoteCLIPLoadError, match="digest"):
        checkpoint_identity(impostor, "ViT-B-32")


def test_the_pinned_digest_is_the_huggingface_lfs_blob_id():
    """HuggingFace names an LFS blob after its sha256, so the pin below is
    HuggingFace's own statement about the file, not ours. Read off
    `models--chendelong--RemoteCLIP/blobs/` on 2026-07-31."""
    assert REMOTECLIP_SHA256["ViT-B-32"] == (
        "60014e395d930a3f2963d1d89c8522bf4ad56775571e4356e866864789af85c4")


# --- integration: the real weights (no network; local cache only) ----------
def _cached_checkpoint():
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:                            # pragma: no cover
        return None
    hit = try_to_load_from_cache(REMOTECLIP_REPO, REMOTECLIP_FILES["ViT-B-32"])
    return Path(hit) if isinstance(hit, str) else None


needs_real_checkpoint = pytest.mark.skipif(
    _cached_checkpoint() is None,
    reason="run `python -m data.aerial.corpus.label_scene --download` first")


@needs_real_checkpoint
def test_the_real_checkpoint_loads_and_proves_it():
    loaded = load_remoteclip(_cached_checkpoint())
    assert isinstance(loaded, LoadedRemoteCLIP)
    assert loaded.model_id == "chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt"
    assert loaded.checkpoint_sha256 == REMOTECLIP_SHA256["ViT-B-32"]
    assert loaded.tensors_loaded == 302
    assert loaded.parameters_loaded > 100_000_000


@needs_real_checkpoint
def test_the_real_load_does_not_import_transformers():
    """Requirement 4: the 2026-07-31 run spent 522 s of 1 525 s inside
    `transformers.utils.import_utils.create_import_structure_from_path`,
    which reads all 2 214 .py files under site-packages/transformers/models
    off ceph. An original-CLIP backbone needs none of it."""
    import sys

    for name in [n for n in sys.modules
                 if n == "transformers" or n.startswith("transformers.")]:
        del sys.modules[name]
    for name in [n for n in sys.modules
                 if n == "open_clip" or n.startswith("open_clip.")]:
        del sys.modules[name]
    load_remoteclip(_cached_checkpoint())
    assert "transformers" not in sys.modules
