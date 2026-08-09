"""Caption rendering over ccr_v2 records, and the HR texture statistics.

    python -m pytest data/aerial/tests/test_captions_v2.py -v

The load-bearing property is ZERO CONTRADICTION on real data: over all 101
shipped smoke records, both tiers, no cover noun (nor any of its synonyms)
may appear unless the measured proportion clears its naming floor, and the
v1 falsehoods ("fallow fields", the wrong-mode anchors) may appear in no
caption at all. This operationalizes gate 0A.5's "unsupported-claim rate 0",
which the audit found untestable against v1.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import numpy as np
import pytest

from data.aerial.corpus.captions_v2 import (
    BANNED_SUBSTRINGS, COVER_NOUNS, HEAD_FRAMES, MAX_WORDS,
    SCENE_CONFIDENCE_T, canonical_atoms, caption_contradictions,
    caption_seed, render_caption,
)
from data.aerial.corpus.ccr_v2 import ccr_v2_from_v1
from data.aerial.corpus.texture_stats import (
    COHERENCE_AXIS_T, COHERENCE_GRID_T, EDGE_HIGH_T, EDGE_LOW_T,
    GREEN_LUSH_T, HR_TEXTURE_PROVENANCE, SHADOW_PHRASE_T, texture_stats,
)
from data.aerial.tests.test_ccr_v2 import (
    needs_release, release_rows, upgraded,
)


def upgraded_records() -> list[dict]:
    return [upgraded(row) for row in release_rows()]


def render_all(tier: int) -> list[tuple[dict, str]]:
    return [(rec, render_caption(rec, tier=tier))
            for rec in upgraded_records()]


def assert_faithful(caption: str, record: dict) -> None:
    """Every claim in `caption` is backed by `record`'s measurements.

    Delegates to `caption_contradictions`, the SAME checker
    `scripts/generate_captions.py` sweeps every production caption with, so
    the test property and the production gate cannot drift apart."""
    found = caption_contradictions(caption, record)
    assert not found, f"{caption!r}: {found}"


# --- zero contradiction on all real records, both tiers ---------------------
@needs_release
@pytest.mark.parametrize("tier", (0, 1))
def test_no_caption_contradicts_its_cover_vector(tier):
    rendered = render_all(tier)
    assert len(rendered) == 101
    for record, caption in rendered:
        assert_faithful(caption, record)


@needs_release
@pytest.mark.parametrize("tier", (0, 1))
def test_every_caption_is_a_bounded_nonempty_sentence(tier):
    for record, caption in render_all(tier):
        words = caption.split()
        assert 4 <= len(words) <= MAX_WORDS, caption
        assert caption.endswith(".")
        assert caption[0].isupper()


@needs_release
def test_the_scene_family_head_stays_out_of_captions_until_validated():
    """53%-accurate labels stay out of captions until per-block validation
    exists. Measured here so the gate design stays honest: a 0.75 confidence
    threshold ALONE would let the scene head into most captions (61/101 real
    records clear it, because the posterior is renormalised over the
    admissible set), which is why rendering sits behind an explicit switch
    and not just the threshold."""
    from data.aerial.corpus.captions_v2 import SCENE_RENDERING_ENABLED

    from data.aerial.corpus import captions_v2 as module

    assert SCENE_RENDERING_ENABLED is False
    confident = [rec for rec in upgraded_records()
                 if (rec["slots"]["scene_family"].get("confidence") or 0.0)
                 >= SCENE_CONFIDENCE_T]
    assert len(confident) == 61
    frame_stems = [frame.split("{")[0].strip()
                   for frame in module._SCENE_FRAMES]
    assert all(frame_stems)
    for tier in (0, 1):
        for _, caption in render_all(tier):
            low = caption.lower()
            for stem in frame_stems:
                assert stem not in low, caption
            for phrase in module._SCENE_PHRASES.values():
                assert phrase not in low, caption


# --- determinism ------------------------------------------------------------
@needs_release
@pytest.mark.parametrize("tier", (0, 1))
def test_rendering_twice_yields_the_identical_string(tier):
    for rec in upgraded_records():
        assert render_caption(rec, tier=tier) == \
            render_caption(rec, tier=tier)


@needs_release
def test_an_explicit_seed_is_reproducible_and_changes_the_surface_form():
    rec = upgraded_records()[0]
    a = render_caption(rec, tier=1, rng_seed=7)
    b = render_caption(rec, tier=1, rng_seed=7)
    assert a == b
    variants = {render_caption(rec, tier=1, rng_seed=s) for s in range(12)}
    assert len(variants) > 1


def test_the_default_seed_is_a_stable_hash_of_the_crop_id():
    assert caption_seed("x") == caption_seed("x")
    assert caption_seed("x") != caption_seed("y")


def test_the_seed_value_itself_is_pinned():
    """int(sha256("x").hexdigest()[:16], 16), hard-coded: the seed is part
    of the caption policy and may not drift with a refactor."""
    assert caption_seed("x") == 3274422879871479876


def canary_record() -> dict:
    return ccr_v2_from_v1(json.dumps({
        "crop_id": "canary-0001", "slots": {},
        "metadata": {"season": {"value": "summer"},
                     "acquired_precision": {"value": "day"}}}),
        {"cropland": 0.55, "grassland": 0.25, "built_up": 0.12}, 1.3)


def test_the_canary_caption_is_pinned_word_for_word():
    """Random.choice/shuffle stability across interpreter versions is not
    stdlib-guaranteed (see the module docstring). If either of these strings
    changes - an interpreter upgrade, a vocabulary edit, a frame reorder -
    that is a caption-policy change and CAPTION_POLICY_VERSION must be
    bumped, not just this test updated."""
    assert render_caption(canary_record(), tier=0) == (
        "Aerial photo of about half cropland, about a quarter grassland "
        "and patches of buildings and streets, with scattered buildings, "
        "in summer.")
    assert render_caption(canary_record(), tier=1) == (
        "Aerial photo of an area of about half cultivated fields, about a "
        "quarter open grass and traces of built-up area, with a loose "
        "scatter of buildings, in the summer season.")


@needs_release
def test_tier1_heads_vary_across_crops():
    heads = set()
    for _, caption in render_all(1):
        for frame in HEAD_FRAMES:
            if caption.lower().startswith(frame):
                heads.add(frame)
    assert len(heads) >= 3, heads


@needs_release
def test_tier1_is_richer_than_tier0():
    """The paraphrase machinery must buy surface diversity: strictly more
    distinct strings than the fixed template over the same 101 records."""
    tier0 = {caption for _, caption in render_all(0)}
    tier1 = {caption for _, caption in render_all(1)}
    assert len(tier1) > len(tier0)


# --- honest missingness -----------------------------------------------------
def empty_record() -> dict:
    """A MEASURED all-zero cover vector: the label ran and found nothing."""
    return ccr_v2_from_v1(json.dumps({"crop_id": "empty", "slots": {},
                                      "metadata": {}}), {}, 0.0)


def gap_record() -> dict:
    """No cover input at all: the honest-gap upgrade path."""
    return ccr_v2_from_v1(json.dumps({"crop_id": "gap", "slots": {},
                                      "metadata": {}}), None, 0.0)


@pytest.mark.parametrize("tier", (0, 1))
def test_a_measured_zero_cover_record_renders_a_valid_minimal_caption(tier):
    caption = render_caption(empty_record(), tier=tier)
    assert caption.endswith(".")
    assert 3 <= len(caption.split()) <= MAX_WORDS
    low = caption.lower()
    for nouns in COVER_NOUNS.values():
        for noun in nouns:
            assert noun not in low, caption


@pytest.mark.parametrize("tier", (0, 1))
def test_an_absent_cover_input_yields_no_cover_settlement_or_crop_claim(tier):
    """The gap record measured NOTHING, so unlike the measured-zeros record
    it may not even claim sparseness: the caption carries no cover noun, no
    settlement frame (the whole `_SETTLEMENT_FRAMES` vocabulary, not just
    the nouns) and no cropland wording."""
    from data.aerial.corpus import captions_v2 as module

    caption = render_caption(gap_record(), tier=tier)
    assert caption.endswith(".")
    assert 3 <= len(caption.split()) <= MAX_WORDS
    low = caption.lower()
    for nouns in COVER_NOUNS.values():
        for noun in nouns:
            assert noun not in low, caption
    for frames in module._SETTLEMENT_FRAMES.values():
        for frame in frames:
            assert frame not in low, caption
    for word in ("cultivated", "cropland", "farm", "settle", "built"):
        assert word not in low, caption


def test_season_is_silent_below_day_or_month_precision():
    rec = empty_record()
    rec["slots"]["season_calendar"] = {"value": "summer",
                                       "precision": "range",
                                       "provenance": "acquisition_calendar"}
    assert "summer" not in render_caption(rec, tier=1)
    rec["slots"]["season_calendar"]["precision"] = "day"
    assert "summer" in render_caption(rec, tier=1)


def test_an_unknown_tier_is_refused_in_words():
    with pytest.raises(ValueError):
        render_caption(empty_record(), tier=2)


def test_tier1_refuses_a_missing_crop_id_rather_than_sharing_a_seed():
    """Every crop_id-less record would otherwise seed from str(None) and
    share one surface form. An explicit rng_seed sidesteps the default-seed
    derivation, and tier 0 uses no randomness, so both stay permissive."""
    anonymous = ccr_v2_from_v1("{}", {}, 0.0)
    assert anonymous["crop_id"] is None
    with pytest.raises(ValueError):
        render_caption(anonymous, tier=1)
    assert render_caption(anonymous, tier=1, rng_seed=3).endswith(".")
    assert render_caption(anonymous, tier=0).endswith(".")


# --- texture statistics on synthetic images ---------------------------------
def checkerboard(size=256, cell=8) -> np.ndarray:
    yy, xx = np.indices((size, size))
    board = (((yy // cell) + (xx // cell)) % 2).astype(np.float64)
    return np.stack([board, board, board], axis=2)


def stripes(size=256, cell=8) -> np.ndarray:
    yy = np.indices((size, size))[0]
    band = ((yy // cell) % 2).astype(np.float64)
    return np.stack([band, band, band], axis=2)


def test_a_checkerboard_is_high_detail_on_a_regular_grid():
    """Two perpendicular axes: high mod-90 coherence, low mod-180 - the only
    combination that may claim a grid."""
    stats = texture_stats(checkerboard())
    assert stats["provenance"] == HR_TEXTURE_PROVENANCE
    assert stats["edge_density"]["value"] > EDGE_HIGH_T
    assert stats["edge_density"]["category"] == "high_detail"
    assert stats["orientation_coherence"]["value"] >= COHERENCE_GRID_T
    assert stats["orientation_coherence"]["mod180_value"] < COHERENCE_AXIS_T
    assert stats["orientation_coherence"]["category"] == "regular_grid"


def test_stripes_are_aligned_not_a_grid():
    """One orientation only: mod-90 AND mod-180 both high, so the honest
    claim is alignment, never a two-axis grid."""
    stats = texture_stats(stripes())
    assert stats["orientation_coherence"]["value"] >= COHERENCE_GRID_T
    assert stats["orientation_coherence"]["mod180_value"] >= COHERENCE_AXIS_T
    assert stats["orientation_coherence"]["category"] == "aligned"


def test_a_flat_image_is_low_detail_with_no_orientation_claim():
    flat = np.full((64, 64, 3), 0.5)
    stats = texture_stats(flat)
    assert stats["edge_density"]["value"] < EDGE_LOW_T
    assert stats["edge_density"]["category"] == "low_detail"
    assert stats["orientation_coherence"]["category"] is None


def test_a_green_image_over_vegetated_cover_reads_lush():
    green = np.zeros((64, 64, 3))
    green[:, :, 1] = 0.8
    stats = texture_stats(green, {"grassland": 1.0})
    assert stats["greenness"]["value"] > GREEN_LUSH_T
    assert stats["greenness"]["category"] == "lush_vegetation"


def test_greenness_is_never_phrased_without_vegetated_cover():
    green = np.zeros((64, 64, 3))
    green[:, :, 1] = 0.8
    assert texture_stats(green, {"built_up": 1.0})["greenness"][
        "category"] is None
    assert texture_stats(green)["greenness"]["category"] is None


def test_a_dark_image_earns_the_long_shadow_class_and_a_bright_one_does_not():
    dark = np.full((64, 64, 3), 0.05)
    bright = np.full((64, 64, 3), 0.8)
    assert texture_stats(dark)["shadow_fraction"]["value"] > SHADOW_PHRASE_T
    assert texture_stats(dark)["shadow_fraction"]["category"] == \
        "long_shadows"
    assert texture_stats(bright)["shadow_fraction"]["category"] is None


def test_texture_phrases_flow_into_tier1_captions():
    rec = empty_record()
    rec["slots"]["hr_texture"] = {
        "value": texture_stats(checkerboard()),
        "provenance": HR_TEXTURE_PROVENANCE}
    caption = render_caption(rec, tier=1)
    assert "grid" in caption.lower()
    assert_faithful(caption, rec)


def test_aligned_phrasing_makes_no_grid_claim():
    rec = empty_record()
    rec["slots"]["hr_texture"] = {
        "value": texture_stats(stripes()),
        "provenance": HR_TEXTURE_PROVENANCE}
    caption = render_caption(rec, tier=1)
    assert "align" in caption.lower()
    assert "grid" not in caption.lower()
    assert_faithful(caption, rec)


# --- the shadow-on-water gate -----------------------------------------------
def _dark_texture(cover: dict | None) -> dict:
    """hr_texture measured on an almost-black image: shadow_fraction ~1.0,
    category `long_shadows` - the raw statistic never knows about water."""
    dark = np.full((64, 64, 3), 0.05)
    stats = texture_stats(dark, cover)
    assert stats["shadow_fraction"]["category"] == "long_shadows"
    return stats


def shadowed_record(cover: dict, crop_id: str = "shadowy") -> dict:
    rec = ccr_v2_from_v1(json.dumps({"crop_id": crop_id, "slots": {},
                                     "metadata": {}}), cover, 0.5)
    rec["slots"]["hr_texture"] = {"value": _dark_texture(cover),
                                  "provenance": HR_TEXTURE_PROVENANCE}
    return rec


SHADOW_STEMS = ("shadow", "low sun")


@pytest.mark.parametrize("tier", (0, 1))
@pytest.mark.parametrize("cover", (
    {"permanent_water": 0.95},
    {"permanent_water": 0.60, "herbaceous_wetland": 0.34},
    {"permanent_water": 0.16, "herbaceous_wetland": 0.14},  # sums to gate
))
def test_no_shadow_phrase_over_water_or_wetland(tier, cover):
    """Dark pixels on a watery crop are open water, not sun geometry: at or
    above SHADOW_WATER_GATE_T combined water+wetland cover the shadow SLOT is
    dropped (honest missingness), never reworded."""
    from data.aerial.corpus.captions_v2 import SHADOW_WATER_GATE_T

    assert sum(cover.values()) >= SHADOW_WATER_GATE_T - 1e-9
    rec = shadowed_record(cover)
    caption = render_caption(rec, tier=tier).lower()
    for stem in SHADOW_STEMS:
        assert stem not in caption, caption
    for slot, _ in canonical_atoms(rec, tier):
        assert slot != "texture:shadow_fraction"


def test_a_dry_crop_keeps_its_shadow_phrase():
    rec = shadowed_record({"built_up": 0.7, "grassland": 0.29})
    assert "long shadows" in render_caption(rec, tier=1).lower()
    assert ("texture:shadow_fraction", "long_shadows") in \
        canonical_atoms(rec, 1)


def test_the_water_gate_is_inclusive_at_its_threshold():
    from data.aerial.corpus.captions_v2 import SHADOW_WATER_GATE_T

    just_below = shadowed_record(
        {"permanent_water": SHADOW_WATER_GATE_T - 0.01, "built_up": 0.6})
    assert "long shadows" in render_caption(just_below, tier=1).lower()
    at_gate = shadowed_record(
        {"permanent_water": SHADOW_WATER_GATE_T, "built_up": 0.6})
    assert "shadow" not in render_caption(at_gate, tier=1).lower()


# --- the orientation positive-only gate -------------------------------------
# The gold_labels_v1 study measured the orientation atom wrong 18% of the
# times it fired (17/92), always the same direction: real street grids,
# orchard rows and strip fields captioned "organic, irregular layout",
# because whole-crop orientation coherence cannot see block-scale structure.
# Low coherence is therefore absence of DETECTED structure, not evidence of
# irregularity: the negative claim class is dropped from captions and atoms.

IRREGULARITY_STEMS = ("organic", "irregular", "no regular alignment")


def organic_record(crop_id: str = "organic") -> dict:
    """A record whose measured orientation category is `organic_irregular`:
    white noise has strong edges with no shared bearing."""
    rng = np.random.default_rng(7)
    stats = texture_stats(rng.random((256, 256, 3)))
    assert stats["orientation_coherence"]["category"] == "organic_irregular"
    rec = ccr_v2_from_v1(json.dumps({"crop_id": crop_id, "slots": {},
                                     "metadata": {}}),
                         {"grassland": 0.9}, 0.4)
    rec["slots"]["hr_texture"] = {"value": stats,
                                  "provenance": HR_TEXTURE_PROVENANCE}
    return rec


@pytest.mark.parametrize("tier", (0, 1))
def test_an_organic_irregular_record_makes_no_irregularity_claim(tier):
    """`organic_irregular` renders NOTHING - no irregularity wording in the
    caption and no orientation atom, in either tier."""
    rec = organic_record()
    caption = render_caption(rec, tier=tier).lower()
    for stem in IRREGULARITY_STEMS:
        assert stem not in caption, caption
    for slot, _ in canonical_atoms(rec, tier):
        assert slot != "texture:orientation_coherence"


def test_grid_and_aligned_records_keep_their_orientation_atoms():
    """The positive detections are untouched by the gate: phrase AND atom."""
    grid = empty_record()
    grid["crop_id"] = "grid"
    grid["slots"]["hr_texture"] = {"value": texture_stats(checkerboard()),
                                   "provenance": HR_TEXTURE_PROVENANCE}
    assert "grid" in render_caption(grid, tier=1).lower()
    assert ("texture:orientation_coherence", "regular_grid") in \
        canonical_atoms(grid, 1)
    lined = empty_record()
    lined["crop_id"] = "lined"
    lined["slots"]["hr_texture"] = {"value": texture_stats(stripes()),
                                    "provenance": HR_TEXTURE_PROVENANCE}
    assert "align" in render_caption(lined, tier=1).lower()
    assert ("texture:orientation_coherence", "aligned") in \
        canonical_atoms(lined, 1)


def test_the_irregularity_vocabulary_is_gone():
    """Not merely gated: the phrases no longer exist in the module, so no
    code path can ever emit an orientation-irregularity claim."""
    from data.aerial.corpus import captions_v2 as module

    assert set(module.ORIENTATION_RENDERED_CATEGORIES) == \
        {"regular_grid", "aligned"}
    assert "organic_irregular" not in module._TEXTURE_FRAMES
    for frames in module._TEXTURE_FRAMES.values():
        for frame in frames:
            for stem in IRREGULARITY_STEMS:
                assert stem not in frame.lower(), frame


def test_the_entropy_backed_uniform_wording_stays():
    """"largely uniform landscape"/"unbroken expanse" are `_SUBJECT_FRAMES`
    driven by the measured `entropy_bits` mix slot, NOT by orientation
    coherence - the gate must not touch them."""
    from data.aerial.corpus import captions_v2 as module

    assert "uniform" in module._SUBJECT_FRAMES
    rec = ccr_v2_from_v1(json.dumps({"crop_id": "flatland", "slots": {},
                                     "metadata": {}}),
                         {"grassland": 0.95}, 0.2)
    assert ("mix", "uniform") in canonical_atoms(rec, 1)


RUN_1K_DIR = Path(__file__).resolve().parents[3] / "reports/captions_run_1k"


@pytest.mark.skipif(not list(RUN_1K_DIR.glob("captions-*.parquet"))
                    if RUN_1K_DIR.exists() else True,
                    reason="1k caption run parquet not present")
def test_the_real_watery_crops_of_the_1k_run_render_shadow_free():
    """The two crops the adversarial verification caught (pnoa_ma 190_4174,
    190_4175: water+wetland 0.94/0.73, shadow_fraction 0.90/0.54) plus every
    other gated record in the run: re-rendered from their shipped ccr_v2
    JSON, no shadow wording survives in either tier."""
    import pandas as pd

    from data.aerial.corpus.captions_v2 import (
        SHADOW_WATER_CLASSES, SHADOW_WATER_GATE_T,
    )

    frame = pd.concat([pd.read_parquet(p) for p in
                       sorted(RUN_1K_DIR.glob("captions-*.parquet"))],
                      ignore_index=True)
    gated_ids = []
    for _, row in frame.iterrows():
        rec = json.loads(row["ccr_v2"])
        cover = (rec["slots"].get("cover_proportions") or {}).get("value") \
            or {}
        water = sum(float(cover.get(c, 0.0)) for c in SHADOW_WATER_CLASSES)
        texture = (rec["slots"].get("hr_texture") or {}).get("value") or {}
        category = (texture.get("shadow_fraction") or {}).get("category")
        if category != "long_shadows" or water < SHADOW_WATER_GATE_T:
            continue
        gated_ids.append(row["crop_id"])
        for tier in (0, 1):
            caption = render_caption(rec, tier=tier).lower()
            for stem in SHADOW_STEMS:
                assert stem not in caption, (row["crop_id"], caption)
    for known in ("pnoa_ma__epsg25830__190_4174",
                  "pnoa_ma__epsg25830__190_4175"):
        if known in set(frame["crop_id"]):
            assert known in gated_ids


@pytest.mark.skipif(not list(RUN_1K_DIR.glob("captions-*.parquet"))
                    if RUN_1K_DIR.exists() else True,
                    reason="1k caption run parquet not present")
def test_the_real_organic_irregular_crops_of_the_1k_run_render_clean():
    """Every record of the 1k run whose measured orientation category is
    `organic_irregular`, re-rendered from its shipped ccr_v2 JSON: no
    irregularity wording in either tier, no orientation atom - the 18%-wrong
    negative class is silent on the real data it used to fire on."""
    import pandas as pd

    frame = pd.concat([pd.read_parquet(p) for p in
                       sorted(RUN_1K_DIR.glob("captions-*.parquet"))],
                      ignore_index=True)
    organic = 0
    for _, row in frame.iterrows():
        rec = json.loads(row["ccr_v2"])
        texture = (rec["slots"].get("hr_texture") or {}).get("value") or {}
        category = (texture.get("orientation_coherence") or {}) \
            .get("category")
        if category != "organic_irregular":
            continue
        organic += 1
        for tier in (0, 1):
            low = render_caption(rec, tier=tier).lower()
            for stem in IRREGULARITY_STEMS:
                assert stem not in low, (row["crop_id"], low)
            for slot, _ in canonical_atoms(rec, tier):
                assert slot != "texture:orientation_coherence", \
                    row["crop_id"]
    assert organic > 0, "the 1k run should carry organic_irregular records"


# --- the shared checker and the canonical atoms -----------------------------
def test_the_checker_flags_an_unbacked_cover_noun_and_a_banned_substring():
    rec = canary_record()   # cropland 0.55, grassland 0.25, built_up 0.12
    assert caption_contradictions(
        "Aerial photo of mostly water.", rec)
    assert caption_contradictions(
        "Satellite imagery of fallow fields.", rec)
    assert caption_contradictions("A scene of 3 fields.", rec)
    assert not caption_contradictions(
        render_caption(rec, tier=1), rec)


def test_a_gap_record_backs_no_cover_claim_at_all():
    assert caption_contradictions("Aerial photo of open water.",
                                  gap_record())


def test_canonical_atoms_name_what_the_renderer_commits_to():
    atoms0 = canonical_atoms(canary_record(), 0)
    assert ("cover:cropland", "about_half") in atoms0
    assert ("cover:grassland", "quarter") in atoms0
    assert ("cropland", "present") in atoms0
    assert ("season", "summer") in atoms0
    atoms1 = canonical_atoms(canary_record(), 1)
    assert set(atoms0) < set(atoms1)
    assert ("mix", "plain") in atoms1
    assert atoms1 == tuple(sorted(atoms1))


# --- the vocabulary itself is clean -----------------------------------------
def test_no_pool_string_carries_a_digit_or_a_banned_substring():
    from data.aerial.corpus import captions_v2 as module

    pools = [n for nouns in COVER_NOUNS.values() for n in nouns]
    pools += list(HEAD_FRAMES)
    pools += [f for frames in module._SETTLEMENT_FRAMES.values()
              for f in frames]
    pools += [f for frames in module._TEXTURE_FRAMES.values() for f in frames]
    pools += [p for p in module._SCENE_PHRASES.values()]
    for text in pools:
        assert not any(ch.isdigit() for ch in text), text
        for banned in BANNED_SUBSTRINGS:
            assert banned not in text.lower(), text


def test_low_greenness_frames_claim_color_not_density():
    """Excess-green measures how green the pixels are, not how much
    vegetation stands there; the frames may say muted/low-green, never
    sparse/thin."""
    from data.aerial.corpus import captions_v2 as module

    for frame in module._TEXTURE_FRAMES["sparse_vegetation"]:
        assert "low-green" in frame, frame
        for density_word in ("sparse", "thin", "dense"):
            assert density_word not in frame, frame


def test_cover_synonyms_do_not_collide_across_classes():
    """The zero-contradiction check tests substring presence, so no pool
    string may be a substring of another CLASS's pool string."""
    for cls_a, nouns_a in COVER_NOUNS.items():
        for cls_b, nouns_b in COVER_NOUNS.items():
            if cls_a == cls_b:
                continue
            for a in nouns_a:
                for b in nouns_b:
                    assert a not in b, (a, b)
