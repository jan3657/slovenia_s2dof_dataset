"""The `ccr_v1` structured concept record (parent §11).

Parent §11, first bullet, is the rule this module exists to enforce:

    METADATA IS NOT CAPTION CONTENT.

GSD, season/date, style/provider and region block move OUT of the caption and
into this record's `metadata` section, which the numeric metadata MLP reads.
The `slots` section is caption content and nothing else. The two sections
share no field name, and a test asserts no metadata value leaks into a slot.

Also per parent §11: no VLM anywhere, and no object counts - every slot value
is a string, a boolean, or a tuple of strings, never a number.

The record is stored per crop REGARDLESS OF RENDERER so captions can be
changed without re-ingestion, and every field carries its own provenance so a
later, better label source can supersede exactly the fields it improves.

Three slots the pilot cannot measure are recorded as gaps, not guessed
(design §7.5: a statistic the pilot cannot produce is a shortfall):

  * `material_adjectives` - no material labels exist in V1.
  * `snow` - parent §11 wants it from Sentinel-2 SCL, and parent §13 excludes
    S2 from this corpus. WorldCover's class 70 is PERMANENT snow and ice on an
    annual composite, not snow on the day of the flight, so it is recorded
    under its own provenance and never presented as a per-date snow flag.
  * `terrain` relief - there is no DEM in the pilot, so terrain is derived
    from land cover only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Mapping, Sequence

CCR_VERSION = "ccr_v1"
CANONICAL_GSD_M = 1.0

SLOT_FIELDS = ("scene_family", "secondary_families", "settlement_density",
               "terrain", "land_cover_nouns", "material_adjectives",
               "phenology_state", "vegetation_subtype", "crop_cultivated",
               "snow")
METADATA_FIELDS = ("native_gsd_m", "delivered_gsd_m", "effective_gsd_m",
                   "season", "acquired_start", "acquired_end",
                   "acquired_precision", "style_provider", "region_block",
                   "admin_region")

# Settlement density, 3 bins on measured built-up proportion (parent §11).
DENSITY_BINS = (("rural", 0.10), ("low_density", 0.35), ("dense", 1.01))
DOMINANT_PROPORTION = 0.35
PRESENT_PROPORTION = 0.10
CULTIVATED_PROPORTION = 0.20
SNOW_PROPORTION = 0.05
BARREN = ("bare_sparse_vegetation", "snow_and_ice", "moss_and_lichen")
WATERY = ("permanent_water", "herbaceous_wetland", "mangroves")
VEGETATED = ("tree_cover", "shrubland", "grassland", "cropland")
_PHENOLOGY = {"summer": "leaf_on", "winter": "leaf_off",
              "spring": "transitional", "autumn": "transitional",
              "unknown": "unknown"}


@dataclass(frozen=True)
class CcrField:
    value: object
    provenance: str
    confidence: float | None = None

    def as_dict(self) -> dict:
        out = {"value": self.value, "provenance": self.provenance}
        if self.confidence is not None:
            out["confidence"] = round(float(self.confidence), 6)
        return out


def _density(built: float) -> str:
    for name, upper in DENSITY_BINS:
        if built < upper:
            return name
    return DENSITY_BINS[-1][0]


def _terrain(cover) -> str:
    if cover.group_proportion(BARREN) >= 0.25:
        return "mountain_bare_rock"
    if cover.group_proportion(WATERY) >= 0.30:
        return "water_dominated"
    if cover.group_proportion(VEGETATED) >= 0.50:
        return "vegetated"
    return "mixed"


def _nouns(cover) -> tuple[str, ...]:
    out = []
    for name, p in cover.proportions:
        if p >= DOMINANT_PROPORTION:
            out.append(f"{name}:dominant")
        elif p >= PRESENT_PROPORTION:
            out.append(f"{name}:present")
    return tuple(sorted(out))


def _vegetation_subtype(cover) -> str:
    options = {"forest": cover.group_proportion(("tree_cover", "shrubland")),
               "grassland": cover.proportion("grassland"),
               "cropland": cover.proportion("cropland")}
    best = max(sorted(options), key=lambda k: (options[k], k))
    return best if options[best] >= PRESENT_PROPORTION else "none"


def build_ccr(candidate, cover, scene, season: str) -> dict:
    built = cover.proportion("built_up")
    scene_prov = ("remoteclip+worldcover_" + cover.worldcover_version
                  if not scene.disputed else "disputed")
    slots = {
        "scene_family": CcrField(scene.primary_family, scene_prov,
                                 None if scene.disputed else scene.top1_posterior),
        "secondary_families": CcrField(tuple(scene.secondary_families),
                                       "remoteclip"),
        "settlement_density": CcrField(_density(built),
                                       "worldcover_" + cover.worldcover_version),
        "terrain": CcrField(_terrain(cover),
                            "worldcover_" + cover.worldcover_version),
        "land_cover_nouns": CcrField(_nouns(cover),
                                     "worldcover_" + cover.worldcover_version),
        "material_adjectives": CcrField((), "unavailable_v1"),
        "phenology_state": CcrField(_PHENOLOGY[season], "season_derived"),
        "vegetation_subtype": CcrField(_vegetation_subtype(cover),
                                       "worldcover_" + cover.worldcover_version),
        "crop_cultivated": CcrField(
            cover.proportion("cropland") >= CULTIVATED_PROPORTION,
            "worldcover_" + cover.worldcover_version),
        "snow": CcrField(cover.proportion("snow_and_ice") >= SNOW_PROPORTION,
                         "worldcover_permanent_snow_ice"),
    }
    metadata = {
        "native_gsd_m": CcrField(candidate.native_gsd_m, "registry"),
        "delivered_gsd_m": CcrField(candidate.delivered_gsd_m, "route"),
        "effective_gsd_m": CcrField(CANONICAL_GSD_M, "canonical_grid"),
        "season": CcrField(season, "acquisition"),
        "acquired_start": CcrField(
            candidate.acquired_start.isoformat() if candidate.acquired_start else None,
            "acquisition"),
        "acquired_end": CcrField(
            candidate.acquired_end.isoformat() if candidate.acquired_end else None,
            "acquisition"),
        "acquired_precision": CcrField(candidate.acquired_precision, "acquisition"),
        "style_provider": CcrField(candidate.provider, "registry"),
        "region_block": CcrField(candidate.block, "registry"),
        "admin_region": CcrField(candidate.admin_region, "registry"),
    }
    return {"version": CCR_VERSION, "crop_id": candidate.crop_id,
            "slots": {k: v.as_dict() for k, v in slots.items()},
            "metadata": {k: v.as_dict() for k, v in metadata.items()}}


def ccr_to_json(record: Mapping) -> str:
    def default(o):
        if isinstance(o, tuple):
            return list(o)
        raise TypeError(type(o))
    return json.dumps(record, sort_keys=True, default=default)


@dataclass(frozen=True)
class CcrGap:
    field: str
    reason: str
    count: int
    description: str


def ccr_gaps(records: Sequence[Mapping]) -> tuple[CcrGap, ...]:
    n = len(records)
    return (
        CcrGap("material_adjectives", "no_label_source", n,
               "Parent §11 admits material adjectives only where labels support "
               "them. No material label source exists in V1, so the slot is "
               "empty for every crop rather than invented."),
        CcrGap("snow", "scl_unavailable", n,
               "Parent §11 derives the snow flag from Sentinel-2 SCL; parent §13 "
               "excludes S2 from this corpus. The recorded flag comes from "
               "WorldCover's PERMANENT snow-and-ice class on an annual "
               "composite, and is not a per-date snow observation."),
        CcrGap("terrain", "no_dem", n,
               "Terrain is derived from land cover only. No DEM is ingested in "
               "the pilot, so relief (slope, ruggedness) is not represented."),
    )
