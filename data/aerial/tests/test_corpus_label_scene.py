"""The scene-family table and the two-source agreement rule (design D5).

Parent §7: RemoteCLIP is NOT ground truth. MEASURED ESA WorldCover cover
decides WHICH families a crop may belong to; the encoder only chooses among
them. The predicates that draw that admissible set are DATA, in
`scene_families.yaml`, so that they can be audited and changed without touching
Python - the tests below load them from the file and prove a changed file
changes the table.

The ordering above is the 2026-07-31 correction. D5 originally took the
encoder's argmax and let WorldCover only VETO it, and a veto can refuse a wrong
label but can never produce the right one: measured against 100 hand-labelled
crops that rule scored 23.0% accuracy and assigned `agriculture` to 0 of 16
crops that are agriculture. See `test_corpus_scene_truth.py`.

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
    corpus can be told from an original one.

    v2 is the same numbers as v1 with a different ROLE: the predicates draw
    the admissible set rather than veto an argmax, so a label stamped v1 was
    produced by a rule that no longer exists.
    """
    assert load_family_table().version == "scene_families_v2"


# --- posterior and agreement -------------------------------------------
import numpy as np

from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import (
    REMOTECLIP_FILES, REMOTECLIP_REPO, SceneLabel, admissible_families,
    consistency_reasons, family_posterior, model_id, scene_label,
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
    assert label.encoder_top1_family == "forest"
    assert label.encoder_agrees is True


def test_admissible_families_are_exactly_those_no_predicate_contradicts():
    """The admissible set is a statement about MEASURED cover only. Nothing
    the encoder says can add a family to it or remove one from it."""
    cover = _cover({"tree_cover": 0.95, "built_up": 0.05})
    assert admissible_families(cover, TABLE) == ("forest", "rural_village")
    for fid in admissible_families(cover, TABLE):
        assert consistency_reasons(TABLE.spec(fid), cover, TABLE) == ()


def test_measured_cover_leads_and_the_encoder_only_refines():
    """RemoteCLIP is confident about dense urban over a crop WorldCover
    MEASURES as 95% tree cover. The old rule disputed the crop and shipped no
    label at all; measured cover admits forest and rural_village, the encoder
    prefers forest among those, so the crop is forest.

    This is the whole correction: a veto can refuse a wrong label, it can
    never produce the right one.
    """
    label = scene_label("c2", _posterior(dense_urban=0.9, forest=0.05),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.primary_family == "forest"
    assert label.disputed is False
    assert label.admissible_families == ("forest", "rural_village")


def test_the_encoder_argmax_is_recorded_even_when_cover_overrules_it():
    """The two-source agreement D5 asked for is still MEASURED - it just no
    longer destroys the label. Every crop carries what the encoder alone
    would have said, so the disagreement rate stays reportable."""
    label = scene_label("c2b", _posterior(dense_urban=0.9, forest=0.05),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.encoder_top1_family == "dense_urban"
    assert label.encoder_top1_posterior == pytest.approx(0.9)
    assert label.encoder_agrees is False
    # the unrestricted ten-family posterior is kept whole for audit
    assert dict(label.posterior)["dense_urban"] == pytest.approx(0.9)


def test_secondary_families_are_cover_admissible_too():
    """A secondary label WorldCover contradicts is not a weaker claim, it is
    a wrong one."""
    label = scene_label("c3", _posterior(dense_urban=0.6, forest=0.3,
                                         rural_village=0.1),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.primary_family == "forest"
    assert label.secondary_families == ("rural_village",)
    assert "dense_urban" not in label.secondary_families


def test_a_crop_cover_admits_only_one_family_is_labelled_from_cover_alone():
    """90% tree cover over bare ground admits forest and nothing else. There
    is no choice left for the encoder to be confident about, so its
    confidence is not consulted - a crop that is 90% forest is forest."""
    label = scene_label("c4", _posterior(forest=0.15, agriculture=0.14),
                        _cover({"tree_cover": 0.9, "bare_sparse_vegetation": 0.1}),
                        TABLE, model_id=model_id("ViT-B-32"))
    assert label.admissible_families == ("forest",)
    assert label.primary_family == "forest"
    assert label.disputed is False
    assert label.top1_posterior == pytest.approx(1.0)


def test_a_narrow_margin_within_the_admissible_set_is_disputed():
    """Where cover leaves a real choice, the encoder still has to make it
    decisively. `built=0.10` over 90% tree cover admits forest,
    rural_village and transport."""
    label = scene_label("c5", _posterior(forest=0.40, rural_village=0.38),
                        _cover({"tree_cover": 0.9, "built_up": 0.1}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.admissible_families == ("forest", "rural_village", "transport")
    assert label.disputed is True
    assert label.dispute_reason.startswith("low_margin:")


def test_a_low_confidence_choice_within_the_admissible_set_is_disputed():
    """The 0.20 floor is unchanged in value; it is now read on the posterior
    RENORMALISED over the admissible set, because that is the choice actually
    being made. Since the renormalised top-1 is at least 1/k, the floor can
    only bind where cover admits six or more families - as this half-built,
    half-barren, part-flooded crop does."""
    label = scene_label(
        "c5b",
        _posterior(suburban=0.16, dense_urban=0.15, industrial=0.14,
                   transport=0.14, water=0.14, mountain=0.14, construction=0.13),
        _cover({"built_up": 0.50, "bare_sparse_vegetation": 0.25,
                "permanent_water": 0.15, "grassland": 0.10}), TABLE,
        model_id=model_id("ViT-B-32"))
    assert len(label.admissible_families) == 7
    assert label.disputed is True
    assert label.dispute_reason.startswith("low_confidence:")


def test_a_cover_that_admits_no_family_disputes_the_crop():
    """Nothing measured supports any family. The old rule would have shipped
    the encoder's argmax wherever its single predicate happened to hold; this
    one refuses, and says which source refused."""
    label = scene_label("c5c", _posterior(forest=0.9),
                        _cover({"tree_cover": 0.40, "grassland": 0.42,
                                "permanent_water": 0.10,
                                "bare_sparse_vegetation": 0.04,
                                "built_up": 0.04}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.admissible_families == ()
    assert label.primary_family is None
    assert label.disputed is True
    assert label.dispute_reason == "cover_admits_nothing"
    assert label.encoder_top1_family == "forest"


def test_an_unusable_cover_label_disputes_the_crop():
    """Cover leads, so a crop whose cover window is incomplete has no leader
    at all. It is never labelled from the encoder alone."""
    label = scene_label("c6", _posterior(forest=0.9),
                        _cover({"tree_cover": 0.9}, usable=False), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason == "cover_incomplete"
    assert label.admissible_families == ()
    assert label.primary_family is None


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
    assert label.table_version == "scene_families_v2"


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
        load_remoteclip(tmp_path / "nowhere" / "RemoteCLIP-ViT-B-32.pt",
                        arch="ViT-B-32")


def test_an_unreadable_checkpoint_raises(tmp_path):
    bad = tmp_path / "RemoteCLIP-ViT-B-32.pt"
    bad.write_bytes(b"not a torch archive, just bytes")
    with pytest.raises(RemoteCLIPLoadError):
        load_remoteclip(bad, arch="ViT-B-32")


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
    """HuggingFace names an LFS blob after its sha256, so the pins below are
    HuggingFace's own statement about the files, not ours. Read off
    `models--chendelong--RemoteCLIP/blobs/` on 2026-07-31 and re-checked with
    `sha256sum` against the blob contents."""
    assert REMOTECLIP_SHA256["ViT-B-32"] == (
        "60014e395d930a3f2963d1d89c8522bf4ad56775571e4356e866864789af85c4")
    assert REMOTECLIP_SHA256["ViT-L-14"] == (
        "fcc2a7e21e171f4ffcb7a9c0206b8b74ac0c9eb83c67b576958b7a4ed6c8cecb")


def test_the_default_architecture_is_the_one_that_was_measured():
    """ViT-B/32 scored 23.0% against the hand labels and never assigned
    `agriculture`; ViT-L/14 scores 45.0% on the same argmax and 57.0% under
    the cover-led rule. The default must be the measured one, or the
    measurement describes a model the pipeline does not run."""
    from data.aerial.corpus.label_scene import DEFAULT_ARCH

    assert DEFAULT_ARCH == "ViT-L-14"
    assert model_id() == "chendelong/RemoteCLIP:RemoteCLIP-ViT-L-14.pt"


# --- integration: the real weights (no network; local cache only) ----------
def _cached_checkpoint(arch="ViT-B-32"):
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:                            # pragma: no cover
        return None
    hit = try_to_load_from_cache(REMOTECLIP_REPO, REMOTECLIP_FILES[arch])
    return Path(hit) if isinstance(hit, str) else None


needs_real_checkpoint = pytest.mark.skipif(
    _cached_checkpoint() is None,
    reason="run `python -m data.aerial.corpus.label_scene --download` first")

needs_default_checkpoint = pytest.mark.skipif(
    _cached_checkpoint("ViT-L-14") is None,
    reason="run `python -m data.aerial.corpus.label_scene --download "
           "--arch ViT-L-14` first")


@needs_real_checkpoint
def test_the_real_checkpoint_loads_and_proves_it():
    loaded = load_remoteclip(_cached_checkpoint(), arch="ViT-B-32")
    assert isinstance(loaded, LoadedRemoteCLIP)
    assert loaded.model_id == "chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt"
    assert loaded.checkpoint_sha256 == REMOTECLIP_SHA256["ViT-B-32"]
    assert loaded.tensors_loaded == 302
    assert loaded.parameters_loaded > 100_000_000


@needs_default_checkpoint
def test_the_default_checkpoint_loads_and_proves_it():
    """The arch the pipeline actually runs. 446 tensors and 428 M parameters
    against ViT-B/32's 302 and 151 M - measured, and the reason the 50k run's
    labelling stage costs about 2.5x what it did."""
    loaded = load_remoteclip(_cached_checkpoint("ViT-L-14"))
    assert loaded.model_id == "chendelong/RemoteCLIP:RemoteCLIP-ViT-L-14.pt"
    assert loaded.checkpoint_sha256 == REMOTECLIP_SHA256["ViT-L-14"]
    assert loaded.tensors_loaded == 446
    assert loaded.parameters_loaded > 400_000_000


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
    load_remoteclip(_cached_checkpoint(), arch="ViT-B-32")
    assert "transformers" not in sys.modules


# --- device selection ---------------------------------------------------
# Serial CPU inference is 0.65 s/crop, 45 h at 250 000 crops; this host has
# five idle A100-40GBs. select_device is the only place that decision is
# made, and it is deliberately indirected through `_cuda_is_available` so it
# is testable without a GPU: a contributor's laptop with no CUDA must not
# fail this suite, and CI without a GPU must not either.
def test_select_device_prefers_cuda_when_present_and_falls_back_when_not(
        monkeypatch):
    """No GPU on a contributor's laptop must not mean a failing suite."""
    from data.aerial.corpus import label_scene

    monkeypatch.setattr(label_scene, "_cuda_is_available", lambda: True)
    assert label_scene.select_device() == "cuda"

    monkeypatch.setattr(label_scene, "_cuda_is_available", lambda: False)
    assert label_scene.select_device() == "cpu"


def test_an_explicit_device_request_is_honoured_even_without_cuda(monkeypatch):
    """An explicit --device is an instruction, not a hint: it must not be
    silently downgraded, or a run that was meant to be reproducible on GPU
    would quietly produce CPU numbers instead."""
    from data.aerial.corpus import label_scene

    monkeypatch.setattr(label_scene, "_cuda_is_available", lambda: False)
    assert label_scene.select_device("cuda") == "cuda"
    assert label_scene.select_device("cpu") == "cpu"


# --- parallel decode must not reorder the embeddings ---------------------
# Measured 2026-07-31 on 235 real crops: decode+preprocess was 105.4 ms/crop
# (89% of wall time) against 12.6 ms/crop for `encode_image` on an idle A100 -
# a single Python thread feeding the card left it idle almost the whole run.
# `image_embeddings` now overlaps the NEXT batch's decode, on a thread pool,
# with the CURRENT batch's `encode_image`. The embeddings are consumed
# POSITIONALLY against `png_paths` downstream, so this must not change which
# embedding lands at which index - only when the decode work happens.
def test_image_embeddings_preserves_order_under_parallel_decode(tmp_path):
    """Rig each crop's decode to take LONGER the EARLIER it appears in
    `png_paths`, so a completion-ordered implementation (e.g.
    `as_completed`) would visibly reorder the output; a submission-ordered
    one (`concurrent.futures.Executor.map`, which this uses) must not."""
    import time

    import torch
    from PIL import Image

    from data.aerial.corpus.label_scene import image_embeddings

    n = 6
    paths = []
    for i in range(n):
        p = tmp_path / f"crop_{i}.png"
        Image.new("RGB", (4, 4), color=(i * 20, i * 20, i * 20)).save(p)
        paths.append(p)

    def preprocess(img):
        value = float(img.getpixel((0, 0))[0]) / 20.0    # recovers i exactly
        time.sleep((n - 1 - value) * 0.03)                # earlier i sleeps longest
        return torch.tensor([value, 1.0], dtype=torch.float32)

    class _IdentityModel:
        def encode_image(self, x):
            return x

    out = image_embeddings(_IdentityModel(), preprocess, paths,
                           device="cpu", batch_size=2, workers=n)

    expected = np.stack([np.array([i, 1.0]) / np.linalg.norm([i, 1.0])
                         for i in range(n)])
    assert out == pytest.approx(expected)


def test_image_embeddings_matches_the_serial_result(tmp_path):
    """Parity check between worker counts: both are pipelined (workers=1
    still decodes batch i+1 while encoding batch i), so results must agree.
    This is not a deterministic order guard - it only works because preprocess
    has no sleeps, so completion order coincides with submission order by luck.
    The order guard against batch reordering is the other test, which injects
    sleeps to make completion order diverge from submission order."""
    import torch
    from PIL import Image

    from data.aerial.corpus.label_scene import image_embeddings

    n = 5
    paths = []
    for i in range(n):
        p = tmp_path / f"crop_{i}.png"
        Image.new("RGB", (4, 4), color=(i * 30, i * 30, i * 30)).save(p)
        paths.append(p)

    def preprocess(img):
        value = float(img.getpixel((0, 0))[0]) / 30.0
        return torch.tensor([value, 2.0], dtype=torch.float32)

    class _IdentityModel:
        def encode_image(self, x):
            return x

    serial = image_embeddings(_IdentityModel(), preprocess, paths,
                              device="cpu", batch_size=2, workers=1)
    parallel = image_embeddings(_IdentityModel(), preprocess, paths,
                                device="cpu", batch_size=2, workers=4)
    assert parallel == pytest.approx(serial)


# --- the GPU has to have room, not merely exist --------------------------
def test_auto_selection_refuses_a_gpu_without_room_rather_than_dying_on_it(
        monkeypatch):
    """A full card killed three M1 builds with no traceback at all.

    `select_device` asked only whether CUDA was AVAILABLE. On 2026-08-15
    another job held 29.4 GB of the 47.7 GB card, leaving 16.3 GB against the
    22.6 GB this pass measured, and CUDA OOM inside a worker takes the process
    without a message - so a full GPU looked exactly like a build vanishing
    mid-labelling.

    Falling back to CPU silently would be worse than the crash, and the module
    says why: GPU and CPU kernels differ in the last decimals, so a crop with a
    small top1-top2 margin can change family between them, and the committed
    fixture is GPU-built. The honest answer is to refuse and say what is
    missing.
    """
    from data.aerial.corpus import label_scene as ls

    monkeypatch.setattr(ls, "_cuda_is_available", lambda: True)
    monkeypatch.setattr(ls, "_cuda_free_bytes", lambda: 16.3e9)
    with pytest.raises(ls.CudaTooFullError, match="22|GB"):
        ls.select_device()


def test_auto_selection_takes_a_gpu_that_does_have_room(monkeypatch):
    from data.aerial.corpus import label_scene as ls

    monkeypatch.setattr(ls, "_cuda_is_available", lambda: True)
    monkeypatch.setattr(ls, "_cuda_free_bytes", lambda: 40e9)
    assert ls.select_device() == "cuda"


def test_an_explicit_device_is_still_honoured_verbatim(monkeypatch):
    """The refusal is for AUTO-selection. An operator who asked for a device
    gets it - including `cpu` on a machine whose GPU is full, which is the
    documented way to proceed."""
    from data.aerial.corpus import label_scene as ls

    monkeypatch.setattr(ls, "_cuda_is_available", lambda: True)
    monkeypatch.setattr(ls, "_cuda_free_bytes", lambda: 1e9)
    assert ls.select_device("cpu") == "cpu"
    assert ls.select_device("cuda") == "cuda"


def test_no_gpu_at_all_still_selects_cpu(monkeypatch):
    from data.aerial.corpus import label_scene as ls

    monkeypatch.setattr(ls, "_cuda_is_available", lambda: False)
    assert ls.select_device() == "cpu"
