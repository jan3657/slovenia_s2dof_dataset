"""Deterministic caption rendering over `ccr_v2` records (roadmap §5.3).

Two tiers, both hallucination-proof by construction: every phrase traces to a
measured field of the record, and a slot without data is DROPPED, never
guessed. The audit's two renderer bugs are dead here by design:

  * no absence claims - `cropland_present=False` renders NOTHING (the v1
    renderer said "fallow fields" on 85/101 real crops), and the word
    "fallow" appears nowhere in this module's vocabulary;
  * continuous-proportion wording - cover phrases come from the shipped
    float vector through the banded wording below, not from 2-level bins.

Tier 0 is the repaired fixed template: one head frame, canonical nouns,
fixed slot order. Tier 1 adds the mix-structure phrase (from
`entropy_bits`), the `hr_texture` phrases, and the paraphrase machinery the
audit found missing (F-C4): six head frames, three or more syntactic frames
per slot, synonym pools for cover nouns and slot-order shuffling - all drawn
from `random.Random(seed)` where the default seed is a stable hash of
`crop_id`, so identical (record, seed) always yields the identical string.

A class below `PRESENT_PROPORTION` is never named; cropland is additionally
held to `CULTIVATED_PROPORTION`, aligned with the `cropland_present` slot,
so "cultivated" can only be said where a fifth of the ground measures as
cropland. `scene_family` is rendered only at or above
`SCENE_CONFIDENCE_T` - effectively off until per-block validation exists
(roadmap §4.4), because the classifier measured 53-57% accurate.

Determinism caveat: tier 1 draws through `random.Random.choice`/`shuffle`,
whose outputs are stable for a fixed seed within an interpreter but are NOT
guaranteed stable across Python versions by the stdlib (only the underlying
Mersenne Twister `random()` stream is). Identical (record, seed, interpreter)
always yields the identical string; an interpreter upgrade that changes any
rendered caption is a caption-policy change and requires a
`CAPTION_POLICY_VERSION` bump. The canary test in `test_captions_v2.py` pins
one full caption string so such a drift fails loudly instead of silently.

captions_v2.2: the shadow slot is dropped (never reworded) when the record's
own cover measures water+wetland at or above `SHADOW_WATER_GATE_T` - the dark
pixels there are open water, not sun geometry.

captions_v2.3: the orientation slot renders POSITIVE detections only
(`regular_grid`, `aligned`); the `organic_irregular` class is dropped from
captions and canonical atoms alike. The gold_labels_v1 study measured it
wrong 18% of the times it fired (17/92), always the same direction - real
street grids, orchard rows and strip fields captioned "organic, irregular
layout", because whole-crop orientation coherence cannot see block-scale
structure. Low coherence is absence of detected structure, not evidence of
irregularity: honest missingness, so the slot stays silent.
"""
from __future__ import annotations

import hashlib
import random
from typing import Mapping, Optional

from data.aerial.corpus.ccr import CULTIVATED_PROPORTION, PRESENT_PROPORTION
from data.aerial.corpus.ccr_v2 import CANONICAL_COVER_CLASSES

CAPTION_POLICY_VERSION = "captions_v2.3"

# --- continuous-proportion bands (descending; first match wins) -------------
MOSTLY_T = 0.60
ABOUT_HALF_T = 0.40
QUARTER_T = 0.20
SOME_T = 0.14
PATCHES_T = PRESENT_PROPORTION      # 0.10: the naming floor for every class
MAX_COVER_PHRASES = 5

SCENE_CONFIDENCE_T = 0.75
# The confidence gate alone does NOT keep the 53%-accurate scene head out of
# captions: measured on the 101 real smoke records, 61 carry a posterior at
# or above 0.75, because the posterior is renormalised over the admissible
# set. Scene phrasing therefore stays behind this explicit switch until the
# per-block validated accuracy of roadmap §4.4 exists; flipping it is a
# caption-policy change, not a tuning knob.
SCENE_RENDERING_ENABLED = False
ENTROPY_UNIFORM_T = 0.9             # at most a light 80/20 mix
ENTROPY_PATCHWORK_T = 1.8           # a genuine multi-class mosaic

# `shadow_fraction` counts dark pixels; open water is dark, so on a watery
# crop the statistic measures the water surface, not sun geometry
# (verification example: a crop 0.94 water carried shadow_fraction 0.90 and
# said "long shadows"). At or above this combined water+wetland proportion
# the shadow slot is DROPPED from rendering and from the canonical atoms -
# honest missingness, applied at render time from the record's own cover
# because `texture_stats` does not gate this category itself.
SHADOW_WATER_CLASSES = ("permanent_water", "herbaceous_wetland")
SHADOW_WATER_GATE_T = 0.30

# The orientation slot may only claim structure it POSITIVELY detected. The
# `organic_irregular` category (low whole-crop coherence) measured 18% wrong
# on gold labels - block-scale grids read as incoherent at crop scale - so it
# renders nothing: absence of detected structure is not evidence of
# irregularity. Applied in `_texture_fragments` AND `canonical_atoms`, and
# the irregularity phrases are gone from `_TEXTURE_FRAMES` entirely.
ORIENTATION_RENDERED_CATEGORIES = ("regular_grid", "aligned")

MAX_WORDS = 70

# Probe-verified wrong-mode anchors plus the v1 falsehood; tests assert none
# of these can appear in any caption.
BANNED_SUBSTRINGS = ("satellite imagery", "terrain texture", "fallow")

# Factual synonym pools - nouns only, no style words. Tier 0 always uses the
# first entry. Chosen so that no pool string is a substring of any phrase a
# DIFFERENT class (or any non-cover slot) can emit; the zero-contradiction
# test depends on that property.
COVER_NOUNS: dict[str, tuple[str, ...]] = {
    "bare_sparse_vegetation": ("bare ground", "bare rock and soil",
                               "exposed ground"),
    "built_up": ("buildings and streets", "built-up area", "urban fabric"),
    "cropland": ("cropland", "farmland", "cultivated fields"),
    "grassland": ("grassland", "meadows", "open grass"),
    "herbaceous_wetland": ("wetland", "marshland"),
    "mangroves": ("mangroves",),
    "moss_and_lichen": ("moss and lichen", "mossy ground"),
    "permanent_water": ("water", "open water", "water surfaces"),
    "shrubland": ("shrubland", "scrub"),
    "snow_and_ice": ("snow and ice", "permanent snowfields"),
    "tree_cover": ("tree cover", "woodland", "forest"),
}
# Naming floor per class: presence for everything, the cultivated threshold
# for cropland so the noun and the `cropland_present` slot cannot disagree.
COVER_MENTION_FLOOR: dict[str, float] = {
    **{name: PATCHES_T for name in COVER_NOUNS},
    "cropland": CULTIVATED_PROPORTION,
}

HEAD_FRAMES = ("aerial photo of", "top-down aerial view of",
               "overhead view of", "nadir aerial photograph of",
               "aerial image of", "bird's-eye view of")
TIER0_HEAD = HEAD_FRAMES[0]

_BAND_FRAMES = (
    (MOSTLY_T, ("mostly {n}", "predominantly {n}", "largely {n}")),
    (ABOUT_HALF_T, ("about half {n}", "roughly half {n}", "around half {n}")),
    (QUARTER_T, ("about a quarter {n}", "roughly a quarter {n}",
                 "a quarter {n}")),
    (SOME_T, ("some {n}", "a share of {n}", "a fair amount of {n}")),
    (PATCHES_T, ("patches of {n}", "scattered patches of {n}",
                 "traces of {n}")),
)

_SUBJECT_FRAMES = {
    "uniform": ("a largely uniform landscape of {c}",
                "an unbroken expanse of {c}",
                "a uniform stretch of {c}"),
    "patchwork": ("a varied patchwork of {c}",
                  "a patchwork landscape of {c}",
                  "an intricate mosaic of {c}"),
    "plain": ("a landscape of {c}", "a scene of {c}", "an area of {c}"),
}
_EMPTY_SUBJECTS = ("a landscape", "a stretch of land", "open land")

_SETTLEMENT_FRAMES = {
    "rural": ("in a sparsely settled area", "with hardly any settlement",
              "in open countryside"),
    "low_density": ("with scattered buildings", "lightly settled",
                    "with a loose scatter of buildings"),
    "dense": ("densely built", "heavily built up", "in a dense settlement"),
}

_SEASON_FRAMES = ("in {s}", "during {s}", "in the {s} season")
_RENDERABLE_SEASONS = ("spring", "summer", "autumn", "winter")
_SEASON_RENDER_PRECISIONS = ("day", "month")

_TEXTURE_FRAMES = {
    "low_detail": ("smooth and low in detail", "with little fine detail",
                   "largely smooth in appearance"),
    "moderate_detail": ("moderately detailed",
                        "with a moderate level of detail",
                        "showing moderate detail"),
    "high_detail": ("rich in fine detail", "with dense fine-grained detail",
                    "finely detailed throughout"),
    "regular_grid": ("arranged in a regular grid",
                     "with a regular grid layout",
                     "laid out on a rectilinear grid"),
    "aligned": ("with strongly aligned linear features",
                "with linear features sharing a single alignment",
                "with strongly aligned edges"),
    # `organic_irregular` has NO entry: the negative orientation class is
    # dropped, not reworded (see ORIENTATION_RENDERED_CATEGORIES).
    # Color claims, not density claims: excess-green measures how green the
    # pixels are, not how much vegetation stands on the ground.
    "sparse_vegetation": ("with muted, low-green vegetation",
                          "with faded, low-green vegetation"),
    "moderate_vegetation": ("with moderate greenery", "moderately green",
                            "with moderate green cover"),
    "lush_vegetation": ("with lush green vegetation", "lush and green",
                        "densely green"),
    "long_shadows": ("with long shadows",
                     "with long shadows across the ground",
                     "under low sun casting long shadows"),
}

# Scene-family phrases, keyed by `scene_families.yaml` ids (the v1 table
# matched zero producer families - dead code the audit flagged). Worded to
# share no substring with any cover-noun pool, so a scene phrase can never
# trip the cover-contradiction check even if it fires.
_SCENE_PHRASES = {
    "agriculture": "an agricultural area",
    "forest": "a wooded landscape",
    "rural_village": "a rural village",
    "suburban": "a suburban area",
    "dense_urban": "a dense urban district",
    "industrial": "an industrial area",
    "transport": "transport infrastructure",
    "water": "a shoreline scene",
    "mountain": "a mountain landscape",
    "construction": "a construction site",
}
_SCENE_FRAMES = ("likely {p}", "appearing to be {p}", "consistent with {p}")


def caption_seed(crop_id: str) -> int:
    """Stable across processes and Python versions - NOT `hash()`, which is
    salted per interpreter and would break renderer determinism."""
    digest = hashlib.sha256(str(crop_id).encode("utf-8")).hexdigest()
    return int(digest[:16], 16)


def _slot_value(record: Mapping, name: str):
    slot = (record.get("slots") or {}).get(name)
    return slot.get("value") if isinstance(slot, Mapping) else None


def _cover_mentions(record: Mapping) -> list[tuple[str, float]]:
    vector = _slot_value(record, "cover_proportions") or {}
    mentions = []
    for name in CANONICAL_COVER_CLASSES:
        try:
            p = float(vector.get(name, 0.0))
        except (TypeError, ValueError):
            continue
        if p >= COVER_MENTION_FLOOR.get(name, PATCHES_T):
            mentions.append((name, p))
    mentions.sort(key=lambda item: (-item[1], item[0]))
    return mentions[:MAX_COVER_PHRASES]


def _band_frames(p: float) -> tuple[str, ...]:
    for threshold, frames in _BAND_FRAMES:
        if p >= threshold:
            return frames
    raise AssertionError(f"proportion {p} below the naming floor")


def _join(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _cover_clause(record: Mapping, rng: Optional[random.Random]) -> str:
    parts = []
    for name, p in _cover_mentions(record):
        nouns = COVER_NOUNS[name]
        frames = _band_frames(p)
        if rng is None:
            noun, frame = nouns[0], frames[0]
        else:
            noun, frame = rng.choice(nouns), rng.choice(frames)
        parts.append(frame.format(n=noun))
    return _join(parts)


def _settlement_fragment(record: Mapping,
                         rng: Optional[random.Random]) -> str | None:
    density = _slot_value(record, "settlement_density")
    frames = _SETTLEMENT_FRAMES.get(density)
    if not frames:
        return None
    return frames[0] if rng is None else rng.choice(frames)


def _season_fragment(record: Mapping,
                     rng: Optional[random.Random]) -> str | None:
    slot = (record.get("slots") or {}).get("season_calendar")
    if not isinstance(slot, Mapping):
        return None
    if slot.get("precision") not in _SEASON_RENDER_PRECISIONS:
        return None
    season = slot.get("value")
    if season not in _RENDERABLE_SEASONS:
        return None
    frame = _SEASON_FRAMES[0] if rng is None else rng.choice(_SEASON_FRAMES)
    return frame.format(s=season)


def _scene_fragment(record: Mapping,
                    rng: Optional[random.Random]) -> str | None:
    if not SCENE_RENDERING_ENABLED:
        return None
    slot = (record.get("slots") or {}).get("scene_family")
    if not isinstance(slot, Mapping):
        return None
    confidence = slot.get("confidence")
    phrase = _SCENE_PHRASES.get(slot.get("value"))
    if phrase is None or confidence is None or confidence < SCENE_CONFIDENCE_T:
        return None
    frame = _SCENE_FRAMES[0] if rng is None else rng.choice(_SCENE_FRAMES)
    return frame.format(p=phrase)


def _mix_kind(record: Mapping) -> str:
    entropy = _slot_value(record, "entropy_bits")
    if not isinstance(entropy, (int, float)):
        return "plain"
    if entropy <= ENTROPY_UNIFORM_T:
        return "uniform"
    if entropy >= ENTROPY_PATCHWORK_T:
        return "patchwork"
    return "plain"


def _shadow_gated_by_water(record: Mapping) -> bool:
    """True when the record's own cover says the dark pixels are water: the
    shadow slot must then be dropped, in the caption AND its canonical
    atoms, so the two can never disagree about what was said."""
    vector = _slot_value(record, "cover_proportions")
    if not isinstance(vector, Mapping):
        return False
    water = 0.0
    for cls in SHADOW_WATER_CLASSES:
        try:
            water += float(vector.get(cls, 0.0))
        except (TypeError, ValueError):
            continue
    return water >= SHADOW_WATER_GATE_T


def _texture_fragments(record: Mapping, rng: random.Random) -> list[str]:
    stats = _slot_value(record, "hr_texture")
    if not isinstance(stats, Mapping):
        return []
    fragments = []
    for stat_name in ("edge_density", "orientation_coherence", "greenness",
                      "shadow_fraction"):
        if stat_name == "shadow_fraction" and _shadow_gated_by_water(record):
            continue
        stat = stats.get(stat_name)
        if not isinstance(stat, Mapping):
            continue
        category = stat.get("category")
        if (stat_name == "orientation_coherence"
                and category not in ORIENTATION_RENDERED_CATEGORIES):
            continue
        frames = _TEXTURE_FRAMES.get(category)
        if frames:
            fragments.append(rng.choice(frames))
    return fragments


def _finish(head: str, subject: str, fragments: list[str]) -> str:
    """Assemble, cap at MAX_WORDS by dropping trailing fragments, and
    sentence-case. The subject is never dropped: a caption must at least say
    what the picture is of."""
    def text(frags: list[str]) -> str:
        clause = ", ".join([subject] + frags)
        return f"{head} {clause}."
    kept = list(fragments)
    while kept and len(text(kept).split()) > MAX_WORDS:
        kept.pop()
    out = text(kept)
    return out[0].upper() + out[1:]


def _render_tier0(record: Mapping) -> str:
    covers = _cover_clause(record, None)
    subject = covers if covers else _EMPTY_SUBJECTS[0]
    fragments = []
    for fragment in (_settlement_fragment(record, None),
                     _season_fragment(record, None),
                     _scene_fragment(record, None)):
        if fragment:
            fragments.append(fragment)
    return _finish(TIER0_HEAD, subject, fragments)


def _render_tier1(record: Mapping, rng: random.Random) -> str:
    head = rng.choice(HEAD_FRAMES)
    covers = _cover_clause(record, rng)
    if covers:
        subject = rng.choice(_SUBJECT_FRAMES[_mix_kind(record)]).format(
            c=covers)
    else:
        subject = rng.choice(_EMPTY_SUBJECTS)
    fragments = [f for f in (_settlement_fragment(record, rng),
                             _season_fragment(record, rng),
                             _scene_fragment(record, rng))
                 if f]
    fragments.extend(_texture_fragments(record, rng))
    rng.shuffle(fragments)
    return _finish(head, subject, fragments)


# --- canonical semantic content and the zero-contradiction check ------------
# Shared by the test suite and `scripts/generate_captions.py`, so the checker
# that gates a production run is the same code the tests run - not a copy
# that can drift.

_BAND_NAMES = ("mostly", "about_half", "quarter", "some", "patches")


def band_name(p: float) -> str:
    """The canonical name of the proportion band `p` renders under."""
    for (threshold, _), name in zip(_BAND_FRAMES, _BAND_NAMES):
        if p >= threshold:
            return name
    raise AssertionError(f"proportion {p} below the naming floor")


def canonical_atoms(record: Mapping, tier: int) -> tuple[tuple[str, str], ...]:
    """The canonical semantic content of one caption: the sorted tuple of
    (slot, category) atoms the renderer commits to BEFORE any paraphrase,
    synonym or ordering draw. Two captions with the same tuple say the same
    thing in different words; surface entropy above canonical entropy is
    pure wording."""
    atoms: list[tuple[str, str]] = []
    for name, p in _cover_mentions(record):
        atoms.append((f"cover:{name}", band_name(p)))
    density = _slot_value(record, "settlement_density")
    if density in _SETTLEMENT_FRAMES:
        atoms.append(("settlement", density))
    if _slot_value(record, "cropland_present") is True:
        atoms.append(("cropland", "present"))
    season_slot = (record.get("slots") or {}).get("season_calendar") or {}
    if (season_slot.get("precision") in _SEASON_RENDER_PRECISIONS
            and season_slot.get("value") in _RENDERABLE_SEASONS):
        atoms.append(("season", season_slot["value"]))
    if _scene_fragment(record, None) is not None:
        atoms.append(("scene", str(_slot_value(record, "scene_family"))))
    if tier == 1:
        atoms.append(("mix", _mix_kind(record)))
        stats = _slot_value(record, "hr_texture") or {}
        for stat_name in ("edge_density", "orientation_coherence",
                          "greenness", "shadow_fraction"):
            if (stat_name == "shadow_fraction"
                    and _shadow_gated_by_water(record)):
                continue
            stat = stats.get(stat_name)
            category = stat.get("category") if isinstance(stat, Mapping) \
                else None
            if (stat_name == "orientation_coherence"
                    and category not in ORIENTATION_RENDERED_CATEGORIES):
                continue
            if category:
                atoms.append((f"texture:{stat_name}", category))
    return tuple(sorted(atoms))


def caption_contradictions(caption: str, record: Mapping) -> tuple[str, ...]:
    """Every claim in `caption` that `record`'s measurements do not back.

    Empty means faithful. The checks are exactly gate 0A.5's operational
    reading: no cover noun (nor any synonym) without its measured proportion
    clearing the naming floor, no "cultivated" below the cropland threshold,
    no banned substring, no digits. A record whose cover input is an honest
    gap (`value` None) backs NO cover claim at all."""
    low = caption.lower()
    slot = (record.get("slots") or {}).get("cover_proportions")
    vector = slot.get("value") if isinstance(slot, Mapping) else None
    if not isinstance(vector, Mapping):
        vector = {}
    out: list[str] = []

    def proportion(cls: str) -> float:
        try:
            return float(vector.get(cls, 0.0))
        except (TypeError, ValueError):
            return 0.0

    for cls, nouns in COVER_NOUNS.items():
        floor = COVER_MENTION_FLOOR[cls]
        for noun in nouns:
            if noun in low and proportion(cls) < floor:
                out.append(f"{noun!r} said with {cls}={vector.get(cls)!r} "
                           f"< {floor}")
    if "cultivated" in low and proportion("cropland") < CULTIVATED_PROPORTION:
        out.append(f"'cultivated' said with "
                   f"cropland={vector.get('cropland')!r} "
                   f"< {CULTIVATED_PROPORTION}")
    for banned in BANNED_SUBSTRINGS:
        if banned in low:
            out.append(f"banned substring {banned!r}")
    if any(ch.isdigit() for ch in caption):
        out.append("caption carries a digit")
    return tuple(out)


def render_caption(record_v2: Mapping, *, tier: int,
                   rng_seed: Optional[int] = None) -> str:
    """One caption for one `ccr_v2` record. Deterministic: the default seed
    is `caption_seed(crop_id)`, so re-rendering the corpus reproduces every
    string without storing any of them.

    Tier 1 therefore REFUSES a record without a `crop_id` unless an explicit
    `rng_seed` is given: silently seeding every such record with
    `str(None)` would make all of them share one surface form. Tier 0 uses
    no randomness at all, so it stays permissive on a missing `crop_id` -
    the caption is a pure function of the slots either way."""
    if tier not in (0, 1):
        raise ValueError(f"unknown caption tier {tier!r}")
    if tier == 0:
        return _render_tier0(record_v2)
    if rng_seed is None:
        crop_id = record_v2.get("crop_id")
        if crop_id is None:
            raise ValueError(
                "tier-1 rendering needs a crop_id to derive its seed "
                "(or an explicit rng_seed); refusing the shared str(None) "
                "seed")
        seed = caption_seed(crop_id)
    else:
        seed = rng_seed
    return _render_tier1(record_v2, random.Random(seed))
