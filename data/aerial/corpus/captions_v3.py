"""Rendering ccr_v3 slots into the two caption views (spec §5).

Captions are views, and a view may say nothing that is not traceable to a
slot. Two things make that structural rather than aspirational:

  * every fragment is produced from a slot's **interpretation**, never from a
    measurement and never from a free-form string, so a phrase that no slot
    licenses has nowhere to come from;
  * `render_deploy` reads the record through `slots_for(..., side="deploy")`.
    A HR-derived fact is not omitted by a rule that could be forgotten - it
    is unreachable, and reaching for it raises.

`caption_deploy` additionally runs every candidate fact through
`renderable_into_caption_deploy`, so an unapproved family, an uncalibrated
confidence or a negative value is silence, and the silence is recorded in
`abstained` where the audit can count it.

Paraphrase (arm E2) is the `render_seed`: identical facts, different wording.
`canonical_atoms_v3` is what the facts *are*, independent of seed, and it is
the thing 0B.7' entropy and the contradiction checks are computed over.
"""
from __future__ import annotations

import hashlib
import random
from typing import Mapping, Sequence

from data.aerial.corpus.ccr_v3 import make_view, slots_for
from data.aerial.corpus.deploy_profile import (
    D1, ApprovalRegistry, renderable_into_caption_deploy,
)

CAPTION_POLICY_VERSION = "captions_v3.0"
MAX_WORDS = 110

HEADS = ("Nadir aerial view of", "Aerial view of", "Overhead view of",
         "Vertical aerial view of")

COVER_NOUNS = {
    "built_up": ("built-up ground", "buildings and paving", "built surfaces"),
    "cropland": ("cropland", "cultivated fields", "farmland"),
    "grassland": ("grassland", "open grass", "meadow"),
    "tree_cover": ("tree cover", "woodland", "forest"),
    "shrubland": ("shrubland", "scrub", "low shrub cover"),
    "bare_sparse_vegetation": ("bare ground", "sparsely vegetated ground",
                               "exposed ground"),
    "permanent_water": ("open water", "water", "a water surface"),
    "herbaceous_wetland": ("wetland", "marshy ground", "herbaceous wetland"),
    "snow_and_ice": ("snow and ice", "permanent snow", "ice cover"),
    "mangroves": ("mangroves", "mangrove forest", "mangrove cover"),
    "moss_and_lichen": ("moss and lichen", "moss-covered ground",
                        "lichen cover"),
}
BAND_FRAMES = {
    "mostly": ("mostly {n}", "predominantly {n}", "largely {n}"),
    "about_half": ("about half {n}", "roughly half {n}", "some {n}"),
    "quarter": ("about a quarter {n}", "a quarter of it {n}", "part of it {n}"),
    "some": ("some {n}", "areas of {n}", "patches of {n}"),
    "patches": ("patches of {n}", "small areas of {n}", "a little {n}"),
}
TERRAIN_FRAMES = {
    "flat": ("on flat terrain", "over level ground", "across a flat surface"),
    "rolling": ("over gently rolling terrain", "across undulating ground",
                "on rolling ground"),
    "hilly": ("in hilly terrain", "across hilly ground", "over hill country"),
    "steep": ("on steep terrain", "across steep slopes",
              "over steeply sloping ground"),
}
SETTLEMENT_FRAMES = {
    "rural": ("with scattered rural buildings", "sparsely built",
              "with few buildings"),
    "low_density": ("with low-density housing", "lightly built up",
                    "with dispersed housing"),
    "dense": ("densely built", "heavily built up", "in a dense settlement"),
}
ROAD_DENSITY_FRAMES = {
    "sparse_roads": ("crossed by a few roads", "with a sparse road network"),
    "moderate_road_network": ("served by a network of roads",
                              "with a moderate road network"),
    "dense_road_network": ("with a dense road network",
                           "densely served by streets"),
}
ROAD_NOUN_PHRASES = {
    "motorway": "a motorway", "trunk": "a trunk road", "primary": "a main road",
    "secondary": "a secondary road", "tertiary": "a minor road",
    "residential": "residential streets", "service": "service roads",
    "track": "farm tracks", "path": "paths", "footway": "footpaths",
    "unclassified": "local roads", "living_street": "residential streets",
    "railway": "a railway",
}
WATER_NOUN_PHRASES = {
    "river": "a river", "stream": "a stream", "canal": "a canal",
    "ditch": "drainage ditches", "drain": "drainage channels",
    "lake": "a lake", "reservoir": "a reservoir", "pond": "a pond",
    "basin": "a water basin", "lagoon": "a lagoon", "water": "open water",
}
BUILDING_FRAMES = {
    "small_footprints": ("of small buildings", "of small structures"),
    "large_footprints": ("of large buildings", "of large structures"),
    "mixed": ("of buildings of mixed size", "of variously sized buildings"),
}
ORIENTATION_FRAMES = {
    "regular_grid": ("laid out on a regular grid", "with a rectilinear layout"),
    "aligned": ("with strongly aligned linear features",
                "with features sharing a single alignment"),
}
TEXTURE_FRAMES = {
    "low_detail": ("smooth and low in detail", "largely smooth in appearance"),
    "moderate_detail": ("moderately detailed", "showing moderate detail"),
    "high_detail": ("rich in fine detail", "finely detailed throughout"),
    "sparse_vegetation": ("with muted, low-green vegetation",),
    "moderate_vegetation": ("with moderate greenery",),
    "lush_vegetation": ("with lush green vegetation",),
    "long_shadows": ("with long shadows",),
}
SEASON_FRAMES = ("in {s}", "during {s}", "in the {s} season")
RENDERABLE_SEASONS = ("spring", "summer", "autumn", "winter")
SEASON_PRECISIONS = ("day", "month")
S2_FRAMES = {
    "snow_at_window": ("under snow cover", "with snow on the ground"),
    "leaf_off_at_window": ("with leaf-off vegetation",
                           "with the vegetation leaf-off"),
    "water_present": ("with open water present",),
    "vegetated_at_window": ("with vegetation in leaf",),
}
S2_FAMILIES = tuple(S2_FRAMES)


def render_seed_for(crop_id: str) -> int:
    return int(hashlib.sha256(str(crop_id).encode()).hexdigest()[:8], 16)


def _pick(options: Sequence[str], rng) -> str:
    return options[0] if rng is None else rng.choice(list(options))


def _interp(slots: Mapping, name: str) -> Mapping:
    made = slots.get(name) if name in slots else None
    value = (made or {}).get("interpretation")
    return value if isinstance(value, Mapping) else {}


def _cover_subject(slots, rng) -> tuple[str | None, list]:
    bands = _interp(slots, "cover_proportions").get("bands") or {}
    order = ["mostly", "about_half", "quarter", "some", "patches"]
    ranked = sorted(bands.items(),
                    key=lambda kv: order.index(kv[1])
                    if kv[1] in order else 99)[:4]
    parts, atoms = [], []
    for name, band in ranked:
        nouns = COVER_NOUNS.get(name)
        frames = BAND_FRAMES.get(band)
        if not nouns or not frames:
            continue
        parts.append(_pick(frames, rng).format(n=_pick(nouns, rng)))
        atoms.append((f"cover:{name}", band))
    if not parts:
        return None, []
    if len(parts) == 1:
        return parts[0], atoms
    return ", ".join(parts[:-1]) + " and " + parts[-1], atoms


def _fragments(slots, rng, *, emitted_s2) -> tuple[list, list, list]:
    fragments, atoms, used = [], [], []

    def add(name, fragment, atom):
        fragments.append(fragment)
        atoms.append(atom)
        if name not in used:
            used.append(name)

    terrain = _interp(slots, "terrain").get("terrain_bin")
    if terrain in TERRAIN_FRAMES:
        add("terrain", _pick(TERRAIN_FRAMES[terrain], rng),
            ("terrain", terrain))

    density = _interp(slots, "settlement").get("density_bin")
    if density in SETTLEMENT_FRAMES:
        add("settlement", _pick(SETTLEMENT_FRAMES[density], rng),
            ("settlement", density))

    roads = _interp(slots, "roads")
    for noun in (roads.get("road_nouns") or [])[:2]:
        phrase = ROAD_NOUN_PHRASES.get(noun)
        if phrase:
            add("roads", f"with {phrase}", ("road", noun))
    if roads.get("density_bin") in ROAD_DENSITY_FRAMES:
        add("roads", _pick(ROAD_DENSITY_FRAMES[roads["density_bin"]], rng),
            ("road_density", roads["density_bin"]))

    buildings = _interp(slots, "buildings")
    if buildings.get("size_mix") in BUILDING_FRAMES:
        add("buildings", _pick(BUILDING_FRAMES[buildings["size_mix"]], rng),
            ("building_size", buildings["size_mix"]))
    if buildings.get("large_present"):
        add("buildings", "including a large building",
            ("building_large", "present"))

    for noun in (_interp(slots, "water_vector").get("water_nouns") or [])[:2]:
        phrase = WATER_NOUN_PHRASES.get(noun)
        if phrase:
            add("water_vector", f"with {phrase}", ("water", noun))

    structure = _interp(slots, "orientation_morphology").get("structure")
    if structure in ORIENTATION_FRAMES:
        add("orientation_morphology", _pick(ORIENTATION_FRAMES[structure], rng),
            ("orientation", structure))

    season = _interp(slots, "season_calendar")
    if season.get("precision") in SEASON_PRECISIONS and \
            season.get("season") in RENDERABLE_SEASONS:
        add("season_calendar", _pick(SEASON_FRAMES, rng).format(
            s=season["season"]), ("season", season["season"]))

    for family in emitted_s2:
        frames = S2_FRAMES.get(family)
        if frames:
            add("s2_temporal", _pick(frames, rng), ("s2", family))

    for category in (_interp(slots, "hr_texture").get("categories")
                     or {}).values():
        if category in TEXTURE_FRAMES:
            add("hr_texture", _pick(TEXTURE_FRAMES[category], rng),
                ("texture", category))

    for name in sorted(slots):
        if not name.startswith("hr_observer_"):
            continue
        for obj in (_interp(slots, name).get("objects") or [])[:3]:
            add(name, f"with {obj}", ("observer", str(obj)))

    return fragments, atoms, used


def _assemble(subject, fragments, rng) -> str:
    if subject is None and not fragments:
        return ""

    head = _pick(HEADS, rng)
    body = subject or "the ground surface"
    kept = list(fragments)
    if rng is not None:
        rng.shuffle(kept)

    def text(frags):
        return f"{head} {', '.join([body] + frags)}."
    while kept and len(text(kept).split()) > MAX_WORDS:
        kept.pop()
    out = text(kept)
    return out[0].upper() + out[1:]


def _emitted_s2_families(slots, approvals, strata):
    made = slots.get("s2_temporal") if "s2_temporal" in slots else None
    if not made:
        return [], []
    emitted, abstained = [], []
    for family in S2_FAMILIES:
        key = f"s2_temporal.{family}"
        if renderable_into_caption_deploy(key, made, D1, approvals, strata):
            emitted.append(family)
        elif (made.get("interpretation") or {}).get(family) is not None:
            abstained.append(key)
    return emitted, abstained


def render_hr(record: Mapping, *, render_seed: int | None = None,
              drop_slots: Sequence[str] = ()) -> dict:
    """The Phase-A view. Reads every slot, including firewalled ones.

    `drop_slots` is Stage P's per-slot dropout: the named slots are withheld
    from this rendering, so the caption says less about the same record. It
    is a *view* of the record and not a different record, so `rendered_from`
    still carries the record's `semantic_hash` - the training-time subset must
    not look like new evidence.
    """
    seed = render_seed if render_seed is not None \
        else render_seed_for(record.get("crop_id"))
    rng = random.Random(seed)
    slots = {name: made for name, made
             in slots_for(record, side="phase_a").items()
             if name not in set(drop_slots)}
    subject, cover_atoms = _cover_subject(slots, rng)
    emitted = [f for f in S2_FAMILIES
               if (_interp(slots, "s2_temporal").get(f) is True)]
    fragments, atoms, used = _fragments(slots, rng, emitted_s2=emitted)
    if cover_atoms:
        used.insert(0, "cover_proportions")
    return make_view(record, "caption_hr",
                     text=_assemble(subject, fragments, rng),
                     caption_policy_version=CAPTION_POLICY_VERSION,
                     render_seed=seed, slots_used=used)


def render_deploy(record: Mapping, *, approvals: ApprovalRegistry,
                  render_seed: int | None = None,
                  strata: Mapping | None = None,
                  profile: Mapping = D1) -> dict:
    """The deploy-profile view. The record is read through the firewalled
    side, so a Phase-A-only slot is unreachable rather than merely skipped."""
    seed = render_seed if render_seed is not None \
        else render_seed_for(record.get("crop_id"))
    rng = random.Random(seed)
    slots = slots_for(record, side="deploy")
    visible = {name: slots[name] for name in slots}
    subject, cover_atoms = _cover_subject(visible, rng)
    emitted, abstained = _emitted_s2_families(visible, approvals, strata)
    fragments, atoms, used = _fragments(visible, rng, emitted_s2=emitted)
    if cover_atoms:
        used.insert(0, "cover_proportions")
    return make_view(record, "caption_deploy",
                     text=_assemble(subject, fragments, rng),
                     caption_policy_version=CAPTION_POLICY_VERSION,
                     render_seed=seed, slots_used=used, abstained=abstained,
                     deploy_profile=profile["profile"])


def canonical_atoms_v3(record: Mapping, *, side: str = "phase_a",
                       approvals: ApprovalRegistry | None = None,
                       strata: Mapping | None = None,
                       drop_slots: Sequence[str] = ()) -> tuple:
    """What the view asserts, before any wording. Seed-independent by
    construction: the atoms are read from interpretations, and the seed only
    ever chooses between synonyms of the same atom."""
    slots = slots_for(record, side=side)
    withheld = set(drop_slots)
    visible = {name: slots[name] for name in slots if name not in withheld}
    _, cover_atoms = _cover_subject(visible, None)
    if side == "deploy":
        emitted, _ = _emitted_s2_families(
            visible, approvals or ApprovalRegistry([]), strata)
    else:
        emitted = [f for f in S2_FAMILIES
                   if (_interp(visible, "s2_temporal").get(f) is True)]
    _, atoms, _ = _fragments(visible, None, emitted_s2=emitted)
    return tuple(sorted(set(cover_atoms) | set(atoms)))
