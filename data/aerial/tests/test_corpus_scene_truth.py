"""The scene labeller, scored against hand ground truth.

Nothing else in this package could have caught the defect this file exists for.
The 2026-07-31 smoke run labelled 189 crops, assigned `agriculture` to zero of
them, and every unit test passed: the rule was self-consistent and wrong. The
only way to know a labeller is wrong is to compare it with labels it did not
produce.

    `data/aerial/corpus/scene_validation.json` - 100 crops of the smoke corpus
    hand-labelled at ~3.4 m/px. Part A (60) is uniform-random over the 189
    labellable crops and is the ONLY part that may be read as "what the corpus
    contains". Part B (40) is targeted at WorldCover corners so that rare
    families appear at all, and may be used for per-family recall only.

    `data/aerial/tests/scene_validation_fixture.npz` - for each of those 100
    crops, the RemoteCLIP ViT-L/14 image embedding and the eleven MEASURED ESA
    WorldCover class proportions. That is every input the assignment rule
    takes, so these tests need no model, no crops and no network. The fixture
    names the checkpoint it came from and the test below refuses a fixture
    built from any other one.

Rebuild the fixture (integration, needs the crops and the checkpoint):

    python scripts/build_scene_validation_fixture.py --crops data/aerial/corpus_smoke

Measured 2026-07-31 over all 100 crops, argmax only (no dispute gate):

    rule                                accuracy  balanced recall  agriculture
    ViT-B/32, encoder-argmax + veto        23.0%            29.6%        0/16
    ViT-B/32, cover-led                    41.0%            43.7%        6/16
    ViT-L/14, encoder-argmax               45.0%            54.1%        1/16
    ViT-L/14, cover-led  (shipped)         57.0%            62.1%        7/16

The two rows the tests below can reproduce offline are the two that share the
fixture's ViT-L/14 embeddings, and they include the dispute gate, which trades
4 correct labels for 5 explicit `low_margin` refusals:

    ViT-L/14, encoder-argmax + veto        37.0%            48.8%        1/16
    ViT-L/14, cover-led  (shipped)         53.0%            59.7%        7/16

    python -m pytest data/aerial/tests/test_corpus_scene_truth.py -v
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES, CoverLabel
from data.aerial.corpus.label_scene import (
    REMOTECLIP_FILES, REMOTECLIP_REPO, family_posterior, load_family_table,
    model_id, scene_label,
)

TRUTH_PATH = (Path(__file__).resolve().parents[1]
              / "corpus" / "scene_validation.json")
FIXTURE_PATH = Path(__file__).with_name("scene_validation_fixture.npz")

TABLE = load_family_table()
TRUTH = json.loads(TRUTH_PATH.read_text())
CROPS = TRUTH["crops"]


# --- the truth file itself --------------------------------------------------
def test_the_truth_set_only_uses_families_the_table_declares():
    """A hand label outside the table would be silently unscoreable."""
    for row in CROPS:
        assert row["family"] in TABLE.family_ids, row["crop_id"]


def test_the_truth_set_is_the_documented_sample():
    assert TRUTH["version"] == "scene_validation_v1"
    parts = Counter(r["part"] for r in CROPS)
    assert parts == {"A": 60, "B": 40}
    assert len({r["crop_id"] for r in CROPS}) == 100


def test_every_hand_label_carries_a_confidence():
    """42 of 100 frames were mixed - a second family was defensible. The
    number is pinned because it caps how finely any accuracy figure below may
    be read: a 4-point difference between two rules is inside it."""
    conf = Counter(r["confidence"] for r in CROPS)
    assert set(conf) == {"H", "M"}
    assert conf["M"] == 42


def test_only_part_a_is_labelled_as_a_distribution_estimate():
    """Part B is cover-targeted by construction. If it were ever pooled into a
    corpus-mix figure it would over-report the rare families it was chosen to
    contain."""
    assert "part A" in TRUTH["method"]
    assert "Only part A" in TRUTH["method"]


# --- the fixture ------------------------------------------------------------
def _fixture():
    z = np.load(FIXTURE_PATH, allow_pickle=False)
    return {k: z[k] for k in z.files}


FIX = _fixture()


def test_the_fixture_was_built_from_the_pinned_default_checkpoint():
    """Embeddings from any other backbone would make every number below
    describe a model the pipeline does not run."""
    from data.aerial.corpus.label_scene import DEFAULT_ARCH, REMOTECLIP_SHA256

    assert str(FIX["model_id"]) == model_id(DEFAULT_ARCH)
    assert str(FIX["checkpoint_sha256"]) == REMOTECLIP_SHA256[DEFAULT_ARCH]
    assert str(FIX["worldcover_version"]) == "v200-2021"


def test_the_fixture_covers_exactly_the_hand_labelled_crops():
    assert list(FIX["crop_ids"]) == [r["crop_id"] for r in CROPS]
    assert FIX["image_embedding"].shape[0] == 100
    assert list(FIX["cover_classes"]) == [
        WORLDCOVER_CLASSES[k] for k in sorted(WORLDCOVER_CLASSES)]


def test_the_fixture_text_embeddings_are_one_per_family_in_table_order():
    """The prompt bank is data; the fixture pins the embeddings the SHIPPED
    bank produced. Rewording a prompt changes these, and rebuilding the
    fixture is the step that forces the change to be re-measured."""
    text = FIX["family_text_embedding"]
    assert text.shape == (len(TABLE.family_ids), FIX["image_embedding"].shape[1])
    assert np.linalg.norm(text, axis=1) == pytest.approx(1.0)
    assert list(FIX["family_ids"]) == list(TABLE.family_ids)


def test_the_fixture_cover_proportions_are_measured_proportions():
    props = FIX["cover_proportions"]
    assert props.shape == (100, len(WORLDCOVER_CLASSES))
    assert (props >= 0.0).all()
    assert props.sum(axis=1) == pytest.approx(1.0, abs=1e-6)


# --- scoring ----------------------------------------------------------------
def _cover_labels():
    names = list(FIX["cover_classes"])
    out = {}
    for cid, row in zip(FIX["crop_ids"], FIX["cover_proportions"]):
        props = {n: float(v) for n, v in zip(names, row) if v > 0.0}
        out[str(cid)] = CoverLabel(
            crop_id=str(cid), proportions=tuple(sorted(props.items())),
            entropy_bits=0.0, is_transition=False, covered_fraction=1.0,
            worldcover_version="v200-2021", worldcover_keys=("fixture",),
            usable=True)
    return out


def _labels(*, cover_led: bool):
    """Every crop's SceneLabel under the shipped rule, or under the pre-2026-
    07-31 rule for comparison."""
    from data.aerial.corpus.label_scene import consistency_reasons

    covers = _cover_labels()
    sims = FIX["image_embedding"].astype(np.float64) @ _family_text().T
    out = {}
    for cid, row in zip(FIX["crop_ids"], sims):
        cid = str(cid)
        probs = _softmax(row)
        if cover_led:
            out[cid] = scene_label(cid, probs, covers[cid], TABLE,
                                   model_id=model_id())
        else:
            order = np.argsort(-probs)
            top1 = TABLE.family_ids[int(order[0])]
            bad = consistency_reasons(TABLE.spec(top1), covers[cid], TABLE)
            out[cid] = None if bad else top1
    return out


def _softmax(x, scale=100.0):
    z = scale * np.asarray(x, dtype=np.float64)
    z -= z.max()
    e = np.exp(z)
    return e / e.sum()


_TEXT_CACHE: list = []


def _family_text():
    """Per-family text embeddings for the pinned checkpoint, carried in the
    fixture so no model is needed."""
    if not _TEXT_CACHE:
        _TEXT_CACHE.append(FIX["family_text_embedding"].astype(np.float64))
    return _TEXT_CACHE[0]


def _score(assigned):
    """(accuracy, balanced recall, per-family (hits, n)) over all 100."""
    per: dict[str, list[int]] = {}
    hit = 0
    for row in CROPS:
        want = row["family"]
        got = assigned.get(row["crop_id"])
        d = per.setdefault(want, [0, 0])
        d[1] += 1
        if got == want:
            d[0] += 1
            hit += 1
    balanced = float(np.mean([h / n for h, n in per.values()]))
    return hit / len(CROPS), balanced, per


def _shipped():
    return {cid: lab.primary_family for cid, lab in _labels(cover_led=True).items()}


def test_the_ordering_change_alone_is_worth_16_points():
    """Both sides here run the SAME encoder and the same prompt bank, so this
    isolates the ordering: argmax-then-veto against cover-leads. Measured
    2026-07-31, 37.0% -> 53.0% accuracy and 48.8% -> 59.7% balanced recall.

    The floors are the measured numbers rounded down, not targets. They exist
    so a future prompt, threshold or backbone change cannot quietly give back
    what this one bought. The backbone half of the fix (ViT-B/32 -> ViT-L/14,
    23.0% -> 45.0% on the argmax rule) cannot be scored here: the fixture
    holds ViT-L/14 embeddings only, and the pin in
    `test_the_fixture_was_built_from_the_pinned_default_checkpoint` is what
    keeps it that way.
    """
    old_acc, old_bal, _ = _score(_labels(cover_led=False))
    new_acc, new_bal, _ = _score(_shipped())
    assert old_acc == pytest.approx(0.37, abs=0.02)
    assert new_acc >= 0.50
    assert new_bal >= 0.55
    assert new_acc > old_acc + 0.10


def test_agriculture_is_assigned_at_all():
    """The defect in one assertion. `agriculture` is 13.3% of part A; the
    replaced rule found 0 of 16 on ViT-B/32 and 1 of 16 on ViT-L/14, because
    a veto cannot turn a wrong label into the right one."""
    _, _, old = _score(_labels(cover_led=False))
    _, _, new = _score(_shipped())
    assert old["agriculture"][1] == 16
    assert old["agriculture"][0] <= 1
    assert new["agriculture"][0] >= 5


def test_every_family_is_assignable():
    """Not "is assigned correctly" - "can be assigned at all". A family the
    labeller never emits is a quota cell the allocator can never fill, which
    is what blocked the pilot: `agriculture` (22% of §7) and `suburban` (12%)
    were between them 34% of the corpus and unreachable."""
    assigned = set(_shipped().values()) - {None}
    assert assigned == set(TABLE.family_ids)


def test_suburban_is_assignable_but_still_weak():
    """Honest shortfall, recorded rather than papered over. WorldCover has one
    built-up class, so `built=0.55` admits suburban, dense_urban, industrial
    and transport together and only the encoder can separate them - which is
    the thing that was shown to be unreliable. Suburban is emitted, and it is
    right about a third of the time."""
    _, _, per = _score(_shipped())
    assert per["suburban"][1] == 16
    assert per["suburban"][0] >= 3
    assert per["suburban"][0] / per["suburban"][1] < 0.5


def test_the_rule_labels_most_crops_rather_than_disputing_them():
    """A labeller that disputes everything is consistent and useless. The
    replaced rule disputed 86 of 189 smoke crops, 74 of them because its own
    argmax contradicted the measured cover. That reason cannot occur now: the
    label is drawn FROM the measured cover, so it cannot contradict it."""
    labels = _labels(cover_led=True)
    disputed = [v for v in labels.values() if v.disputed]
    assert len(disputed) / len(labels) <= 0.10
    assert not any(v.dispute_reason.startswith("worldcover_inconsistent")
                   for v in disputed)
    for v in labels.values():
        if v.primary_family is not None:
            assert v.primary_family in v.admissible_families


def test_the_encoder_disagreement_rate_is_still_measured():
    """D5 asked for two independent sources. They are still both there and
    still compared - the comparison just no longer destroys the label. On
    these 100 crops the encoder's own argmax differs from the cover-led choice
    often enough that a run reporting 0% disagreement would be broken."""
    labels = _labels(cover_led=True)
    disagree = sum(1 for v in labels.values() if not v.encoder_agrees)
    assert 0 < disagree < len(labels)


def test_the_download_helper_names_the_checkpoint_the_fixture_used():
    assert REMOTECLIP_FILES["ViT-L-14"] == "RemoteCLIP-ViT-L-14.pt"
    assert REMOTECLIP_REPO == "chendelong/RemoteCLIP"


def test_family_posterior_matches_the_fixture_scoring_path():
    """The fixture is scored with a plain softmax over cosine similarity;
    `family_posterior` is what production calls. They must be the same
    function or these numbers describe nothing.

    Not bit-identical: the fixture stores embeddings as float32, so their norms
    are 1.0 only to about 1e-7 and `family_posterior` re-normalises where the
    bare dot product does not. 1e-5 relative is four orders of magnitude
    tighter than any posterior gap the rule acts on.
    """
    for emb in FIX["image_embedding"].astype(np.float64):
        text = _family_text()
        assert family_posterior(emb, text) == pytest.approx(
            _softmax(emb @ text.T), rel=1e-5)
