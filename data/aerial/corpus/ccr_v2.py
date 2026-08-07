"""The `ccr_v2` cleaned concept record (roadmap V2.3 §5.2).

`ccr_v1` was honest about what it measured but shipped three slots that were
not measurements at all - `terrain` (a cover restatement pending a DEM),
`snow` (constant false, permanent-ice class misread as weather) and
`material_adjectives` (constant empty) - and two more that were deterministic
restatements of the cover vector (`land_cover_nouns`, `vegetation_subtype`).
The red-team audit (reports/redteam_2026-08-07/04_conditioning_content.md)
measured the consequences: a renderer asserting "fallow fields" on 85/101
crops, and a record whose continuous proportions - the only real signal -
were only available in a sibling parquet column.

v2 keeps exactly the fields backed by a measurement and moves the measurement
into the record:

  * `cover_proportions` lives INSIDE the record as a canonical 11-key dict
    over `CANONICAL_COVER_CLASSES` with explicit zeros, so a consumer never
    re-derives key order and an absent class is a stated 0.0, not a gap.
  * `covered_fraction`, `usable` and `entropy_bits` ship with the record when
    the producer computed them; the v1 upgrade path records the first two as
    None with `missing_reason: "not_shipped_in_v1"` rather than recomputing
    what was never stored.
  * `phenology_state` becomes `season_calendar` with an explicit `precision`.
    It is a CALENDAR fact about the flight date and is never presented as
    phenology; the v1 leaf_on/leaf_off vocabulary is not migrated because
    mapping it onto anything else would fabricate a measurement.
  * `crop_cultivated` becomes `cropland_present`: true iff measured cropland
    >= `CULTIVATED_PROPORTION`. There is NO fallow concept anywhere - False
    means "not much cropland", and a renderer may only speak when it is True.
  * `scene_family` / `secondary_families` remain optional pass-through with
    `confidence` when scene labelling ran, and None with provenance
    `"not_run"` when it did not - the classifier is never a required input.

Per-field provenance keeps the v1 wrapper style; the record additionally
carries `worldcover_version` and `label_code_version` at record level so a
relabel shows up as a diff instead of silently.
"""
from __future__ import annotations

import json
import math
from typing import Mapping

from data.aerial.corpus.ccr import CANONICAL_GSD_M, CULTIVATED_PROPORTION, DENSITY_BINS
from data.aerial.corpus.label_cover import (
    DEFAULT_WORLDCOVER_VERSION, WORLDCOVER_CLASSES, WORLDCOVER_VERSIONS,
)

CCR_V2_SCHEMA = "ccr_v2"
LABEL_CODE_VERSION = "ccr_v2_2026-08-07"

# The full 11-class WorldCover map, sorted, frozen. This tuple IS the key
# order of every `cover_proportions` value this module emits, and the
# metadata-branch contract (roadmap §5.4) reads its dimensions off it.
CANONICAL_COVER_CLASSES: tuple[str, ...] = tuple(sorted(WORLDCOVER_CLASSES.values()))

SLOT_FIELDS_V2 = ("scene_family", "secondary_families", "settlement_density",
                  "season_calendar", "cropland_present", "cover_proportions",
                  "worldcover_keys", "covered_fraction", "usable",
                  "entropy_bits", "hr_texture")
# v1 slots that do not exist in v2. The first three were fake or constant;
# the last two are threshold restatements of `cover_proportions`, which now
# ships in full precision, so keeping them would be a second, coarser copy.
DROPPED_V1_SLOTS = ("terrain", "snow", "material_adjectives",
                    "land_cover_nouns", "vegetation_subtype")
METADATA_FIELDS_V2 = ("native_gsd_m", "delivered_gsd_m", "effective_gsd_m",
                      "season", "acquired_start", "acquired_end",
                      "acquired_precision", "style_provider", "region_block",
                      "admin_region")

SEASON_PRECISIONS = ("day", "month", "range", "year", "unknown")
MISSING_NOT_SHIPPED_IN_V1 = "not_shipped_in_v1"
MISSING_INPUT_OR_MALFORMED = "input_missing_or_malformed"


def _as_dict(x) -> Mapping:
    """Totality helper for the upgrade path: any slot, field or metadata
    subtree that is not a mapping reads as an empty one, so every `.get`
    downstream is safe on arbitrarily malformed input."""
    return x if isinstance(x, Mapping) else {}


def _field(value, provenance: str, confidence: float | None = None,
           **extra) -> dict:
    out = {"value": value, "provenance": provenance}
    if confidence is not None:
        out["confidence"] = round(float(confidence), 6)
    out.update(extra)
    return out


def _density(built: float) -> str:
    for name, upper in DENSITY_BINS:
        if built < upper:
            return name
    return DENSITY_BINS[-1][0]


def canonical_cover_vector(proportions: Mapping[str, float] | None,
                           *, strict: bool = False) -> dict[str, float]:
    """The 11-key dict every v2 record carries: canonical order, explicit
    zeros. `strict` raises on a key outside the WorldCover map (the fresh
    build path wants the typo); the upgrade path drops it instead, because
    `ccr_v2_from_v1` may never raise on a real record."""
    proportions = proportions or {}
    if strict:
        unknown = set(proportions) - set(CANONICAL_COVER_CLASSES)
        if unknown:
            raise ValueError(f"not WorldCover classes: {sorted(unknown)}")
    out = {}
    for name in CANONICAL_COVER_CLASSES:
        try:
            value = float(proportions.get(name, 0.0))
        except (TypeError, ValueError):
            value = 0.0
        out[name] = value if math.isfinite(value) else 0.0
    return out


def _season_precision(precision) -> str:
    return precision if precision in SEASON_PRECISIONS else "unknown"


def _hr_texture_field(hr_texture: Mapping | None) -> dict:
    if hr_texture is None:
        return _field(None, "not_computed")
    stats = dict(hr_texture)
    provenance = stats.pop("provenance", "hr_texture_v1")
    return _field(stats, provenance)


def build_ccr_v2(crop_meta: Mapping, cover, season_info,
                 scene=None, hr_texture: Mapping | None = None) -> dict:
    """Fresh build. `crop_meta` is a crop JSON sidecar (or an equivalent
    mapping with the same keys), `cover` a `label_cover.CoverLabel` or
    equivalent, `season_info` either the season string or a mapping with
    `season`/`precision`, `scene` an optional `label_scene.SceneLabel`,
    `hr_texture` an optional `texture_stats.texture_stats()` result."""
    wc_version = getattr(cover, "worldcover_version", DEFAULT_WORLDCOVER_VERSION)
    if wc_version not in WORLDCOVER_VERSIONS:
        raise ValueError(f"unknown WorldCover version {wc_version!r}")
    wc_prov = "worldcover_" + wc_version
    vector = canonical_cover_vector(dict(cover.proportions), strict=True)

    if isinstance(season_info, Mapping):
        season = season_info.get("season", "unknown")
        precision = _season_precision(season_info.get("precision"))
    else:
        season = season_info if season_info else "unknown"
        precision = _season_precision(crop_meta.get("acquired_precision"))

    if scene is None:
        scene_family = _field(None, "not_run")
        secondary = _field(None, "not_run")
    elif scene.disputed:
        scene_family = _field(None, "disputed")
        secondary = _field(tuple(scene.secondary_families), "remoteclip")
    else:
        scene_family = _field(scene.primary_family, "remoteclip+" + wc_prov,
                              scene.top1_posterior)
        secondary = _field(tuple(scene.secondary_families), "remoteclip")

    slots = {
        "scene_family": scene_family,
        "secondary_families": secondary,
        "settlement_density": _field(_density(vector["built_up"]), wc_prov),
        "season_calendar": _field(season, "acquisition_calendar",
                                  precision=precision),
        "cropland_present": _field(
            vector["cropland"] >= CULTIVATED_PROPORTION, wc_prov),
        "cover_proportions": _field(vector, wc_prov),
        "worldcover_keys": _field(tuple(cover.worldcover_keys), wc_prov),
        "covered_fraction": _field(float(cover.covered_fraction), wc_prov),
        "usable": _field(bool(cover.usable), wc_prov),
        "entropy_bits": _field(float(cover.entropy_bits), wc_prov),
        "hr_texture": _hr_texture_field(hr_texture),
    }
    metadata = {
        "native_gsd_m": _field(crop_meta.get("native_gsd_m"), "registry"),
        "delivered_gsd_m": _field(crop_meta.get("delivered_gsd_m"), "route"),
        "effective_gsd_m": _field(CANONICAL_GSD_M, "canonical_grid"),
        "season": _field(season, "acquisition"),
        "acquired_start": _field(_iso(crop_meta.get("acquired_start")),
                                 "acquisition"),
        "acquired_end": _field(_iso(crop_meta.get("acquired_end")),
                               "acquisition"),
        "acquired_precision": _field(crop_meta.get("acquired_precision"),
                                     "acquisition"),
        "style_provider": _field(crop_meta.get("provider"), "registry"),
        "region_block": _field(crop_meta.get("block"), "registry"),
        "admin_region": _field(crop_meta.get("admin_region"), "registry"),
    }
    return {"schema": CCR_V2_SCHEMA, "crop_id": crop_meta.get("crop_id"),
            "worldcover_version": wc_version,
            "label_code_version": LABEL_CODE_VERSION,
            "slots": slots, "metadata": metadata}


def _iso(value) -> str | None:
    if value is None or isinstance(value, str):
        return value
    iso = getattr(value, "isoformat", None)
    return iso() if callable(iso) else str(value)


def _worldcover_version_of(slots: Mapping) -> str:
    """Recover the version from any v1 worldcover provenance string; a record
    that carries none gets the registry default rather than an error. Total:
    a non-mapping slot or a non-string provenance reads as absent."""
    for name in ("settlement_density", "land_cover_nouns", "crop_cultivated"):
        provenance = _as_dict(slots.get(name)).get("provenance")
        if isinstance(provenance, str) and provenance.startswith("worldcover_"):
            version = provenance[len("worldcover_"):]
            if version in WORLDCOVER_VERSIONS:
                return version
    return DEFAULT_WORLDCOVER_VERSION


def ccr_v2_from_v1(ccr_v1_json: str, cover_proportions, entropy_bits) -> dict:
    """Upgrade one shipped v1 record. This path may NEVER raise on a real
    record: every access is defaulted, `cover_proportions` may be the parquet
    column's JSON string or an already-parsed dict, and anything malformed
    degrades to an honest gap, not an exception.

    `covered_fraction` and `usable` were computed by the v1 producer but not
    shipped; they are recorded as None with `missing_reason` rather than
    recomputed, because the WorldCover window they came from is not part of
    the input.

    An ABSENT or unparseable `cover_proportions` input is not the same thing
    as a measured all-zero vector: the former ships `cover_proportions`,
    `settlement_density` and `cropland_present` as None with
    `missing_reason="input_missing_or_malformed"` and no worldcover
    provenance stamp, so a renderer stays silent instead of asserting a
    rural, crop-free landscape nobody measured."""
    try:
        v1 = json.loads(ccr_v1_json) if isinstance(ccr_v1_json, str) \
            else dict(ccr_v1_json or {})
    except (TypeError, ValueError):
        v1 = {}
    v1 = _as_dict(v1)
    slots_v1 = _as_dict(v1.get("slots"))
    metadata = _as_dict(v1.get("metadata"))

    if isinstance(cover_proportions, str):
        try:
            cover_proportions = json.loads(cover_proportions)
        except (TypeError, ValueError):
            cover_proportions = None
    proportions_measured = isinstance(cover_proportions, Mapping)

    wc_version = _worldcover_version_of(slots_v1)
    wc_prov = "worldcover_" + wc_version

    if proportions_measured:
        vector = canonical_cover_vector(cover_proportions)
        cover_field = _field(vector, wc_prov)
        settlement_field = _field(_density(vector["built_up"]), wc_prov)
        cropland_field = _field(
            vector["cropland"] >= CULTIVATED_PROPORTION, wc_prov)
    else:
        gap = dict(missing_reason=MISSING_INPUT_OR_MALFORMED)
        cover_field = _field(None, "not_available", **gap)
        settlement_field = _field(None, "not_available", **gap)
        cropland_field = _field(None, "not_available", **gap)

    def passthrough(name: str, default_value=None) -> dict:
        source = slots_v1.get(name)
        if not isinstance(source, Mapping):
            return _field(default_value, "not_run")
        try:
            confidence = float(source.get("confidence"))
            if not math.isfinite(confidence):
                confidence = None
        except (TypeError, ValueError):
            confidence = None
        provenance = source.get("provenance")
        return _field(source.get("value", default_value),
                      provenance if isinstance(provenance, str) and provenance
                      else "not_run",
                      confidence)

    season = _as_dict(metadata.get("season")).get("value") or "unknown"
    precision = _season_precision(
        _as_dict(metadata.get("acquired_precision")).get("value"))

    try:
        entropy = float(entropy_bits)
    except (TypeError, ValueError):
        entropy = float("nan")
    entropy_field = (
        _field(entropy, wc_prov) if math.isfinite(entropy)
        else _field(None, wc_prov, missing_reason=MISSING_NOT_SHIPPED_IN_V1))

    slots = {
        "scene_family": passthrough("scene_family"),
        "secondary_families": passthrough("secondary_families"),
        "settlement_density": settlement_field,
        "season_calendar": _field(season, "acquisition_calendar",
                                  precision=precision),
        "cropland_present": cropland_field,
        "cover_proportions": cover_field,
        "worldcover_keys": _field(None, wc_prov,
                                  missing_reason=MISSING_NOT_SHIPPED_IN_V1),
        "covered_fraction": _field(None, wc_prov,
                                   missing_reason=MISSING_NOT_SHIPPED_IN_V1),
        "usable": _field(None, wc_prov,
                         missing_reason=MISSING_NOT_SHIPPED_IN_V1),
        "entropy_bits": entropy_field,
        "hr_texture": _field(None, "not_computed"),
    }
    return {"schema": CCR_V2_SCHEMA, "crop_id": v1.get("crop_id"),
            "worldcover_version": wc_version,
            "label_code_version": LABEL_CODE_VERSION,
            "slots": slots, "metadata": metadata}


def ccr_v2_to_json(record: Mapping) -> str:
    def default(o):
        if isinstance(o, tuple):
            return list(o)
        raise TypeError(type(o))
    return json.dumps(record, sort_keys=True, default=default)
