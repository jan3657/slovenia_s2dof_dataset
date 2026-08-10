"""The `ccr_v3` semantic-slot record (spec_ccr_v3_semantic_slots.md, D-018).

`ccr_v2` shipped a record whose fields were measurements and whose captions
were the deliverable. v3 inverts that: **the slots are the canonical
artifact and captions are rendered views of them**, and each slot separates
what was *measured* from what the measurement is *interpreted* to mean.

Two invariants are enforced here rather than promised in prose.

**The dual hash.** `evidence_hash` covers every slot's measurement, source,
extractor and epoch relation. `semantic_hash` covers every slot's
interpretation, confidence, evidence class and deploy conditions, plus the
crop id and label-code version. So:

  * re-binning a threshold or changing a rendering policy moves
    `semantic_hash` and leaves `evidence_hash` alone - nothing is re-fetched
    and nothing is recomputed upstream;
  * a relabel or a new evidence source moves both.

Text-embedding caches key on `(semantic_hash, caption_policy_version,
render_seed)`; that is only sound because `semantic_hash` moves on exactly
the changes that can change a caption. `confidence` therefore lives on the
semantic side: a recalibration changes which facts clear a G-DEPLOY
threshold, so it changes what may be said, while the underlying measurement
is untouched. `missing_reason` lives on the evidence side for the mirror
reason: two crops that can say nothing say the same nothing, and fragmenting
the render cache over *why* would buy nothing.

**G-FIREWALL.** A slot whose `evidence_class` is `hr_pixels` or `hr_vlm` is
born carrying `firewall: "phase_a_only"`, and `slots_for(record,
side="deploy")` cannot see it: it is absent from iteration and from
membership tests, and an explicit read - by index or by `.get` - raises
`FirewallViolation`. `.get` is deliberately as loud as indexing, because a
silent `None` would let a deploy-side consumer treat a firewalled fact as an
absent one, which is precisely the confusion the firewall exists to prevent.

The slot *name* is not free-form: `SLOT_REGISTRY` pins which evidence
classes each name may carry, so a HR-derived statistic cannot be smuggled
onto the deploy side by relabelling it as a map lookup.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Iterator, Mapping

from data.aerial.corpus.captions_v2 import band_name
from data.aerial.corpus.ccr import PRESENT_PROPORTION

CCR_V3_SCHEMA = "ccr_v3"
LABEL_CODE_VERSION = "ccr_v3_2026-08-10"

EVIDENCE_CLASSES = ("external_map", "external_vector", "s2_evidence",
                    "metadata", "hr_pixels", "hr_vlm")
FIREWALLED_CLASSES = frozenset({"hr_pixels", "hr_vlm"})
FIREWALL_MARKER = "phase_a_only"

# Every deploy condition a slot may declare. A name outside this tuple is a
# typo or an unratified profile input; either way the record refuses it, so
# `deploy.requires` can never be silently satisfied by a profile that does
# not know the key (`deploy_profile_d1.md` eligibility is a subset test).
DEPLOY_REQUIREMENTS = ("geolocation", "s_core", "s2_stack", "s2_scene_dates",
                       "target_reference_date", "dw_lookup", "hr_pixels")

SIDES = ("phase_a", "deploy")

MISSING_NOT_SHIPPED_IN_V2 = "not_shipped_in_v2"

# name -> the evidence classes that name is allowed to carry. `settlement`
# takes two because the density bin comes from footprints where they exist
# and from the WorldCover built-up proportion where they do not; the slot's
# own `source` records which produced it.
SLOT_REGISTRY: dict[str, frozenset[str]] = {
    "cover_proportions": frozenset({"external_map"}),
    "settlement": frozenset({"external_vector", "external_map"}),
    "roads": frozenset({"external_vector"}),
    "buildings": frozenset({"external_vector"}),
    "water_vector": frozenset({"external_vector"}),
    "terrain": frozenset({"external_map"}),
    "orientation_morphology": frozenset({"external_vector"}),
    "s2_temporal": frozenset({"s2_evidence"}),
    "season_calendar": frozenset({"metadata"}),
    "hr_texture": frozenset({"hr_pixels"}),
    "scene_family": frozenset({"hr_pixels"}),
}
OBSERVER_SLOT_PREFIX = "hr_observer_"
OBSERVER_CLASSES = frozenset({"hr_vlm"})

VIEW_KINDS = ("caption_hr", "caption_deploy")
DEFAULT_DEPLOY_PROFILE = "D1"


class FirewallViolation(RuntimeError):
    """A deploy-side consumer reached for Phase-A-only evidence.

    Deliberately not a `KeyError`: `Mapping.get` swallows those, and a
    firewall that degrades to `None` is not a firewall.
    """


def allowed_classes(name: str) -> frozenset[str] | None:
    if name.startswith(OBSERVER_SLOT_PREFIX):
        return OBSERVER_CLASSES
    return SLOT_REGISTRY.get(name)


# ---------------------------------------------------------------------------
# canonical form for hashing
# ---------------------------------------------------------------------------
def _canonical(value):
    """A JSON-serialisable form whose bytes depend on the value and nothing
    else - not on dict insertion order, not on whether a producer wrote a
    tuple or a list, not on whether a count arrived as `3` or `3.0`, and not
    on the platform's float repr.

    Numbers become strings so that an integral float and its integer share a
    preimage; non-integral floats are formatted to 12 significant digits,
    which is far beyond any measurement here and well inside the range where
    the formatting is exact and stable.
    """
    if isinstance(value, bool):           # before int: bool IS an int
        return "b:true" if value else "b:false"
    if isinstance(value, int):
        return f"n:{value}"
    if isinstance(value, float):
        if math.isnan(value):
            return "n:nan"
        if math.isinf(value):
            return "n:inf" if value > 0 else "n:-inf"
        if value == int(value) and abs(value) < 2 ** 53:
            return f"n:{int(value)}"
        return "n:" + format(value, ".12g")
    if isinstance(value, str):
        return "s:" + value
    if value is None:
        return None
    if isinstance(value, Mapping):
        return {str(k): _canonical(value[k]) for k in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return "s:" + str(value)


def _digest(payload) -> str:
    blob = json.dumps(_canonical(payload), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


EVIDENCE_KEYS = ("measurement", "source", "method", "epoch_lag",
                 "missing_reason")
SEMANTIC_KEYS = ("interpretation", "confidence", "evidence_class", "deploy",
                 "firewall")


def evidence_hash(slots: Mapping[str, Mapping]) -> str:
    return _digest({name: {k: made.get(k) for k in EVIDENCE_KEYS}
                    for name, made in slots.items()})


def semantic_hash(crop_id, slots: Mapping[str, Mapping],
                  label_code_version: str) -> str:
    return _digest({
        "crop_id": crop_id,
        "label_code_version": label_code_version,
        "slots": {name: {k: made.get(k) for k in SEMANTIC_KEYS}
                  for name, made in slots.items()},
    })


# ---------------------------------------------------------------------------
# slots
# ---------------------------------------------------------------------------
def slot(*, measurement, interpretation, source: Mapping, method: str,
         evidence_class: str, deploy: Mapping,
         confidence: Mapping | None = None,
         epoch_lag: Mapping | None = None,
         missing_reason: str | None = None) -> dict:
    """One slot, validated. A null measurement without a `missing_reason` is
    refused: the ccr_v2 honest-missingness rule says an absent measurement is
    a stated gap, never an unexplained blank."""
    if evidence_class not in EVIDENCE_CLASSES:
        raise ValueError(f"unknown evidence_class {evidence_class!r}; "
                         f"expected one of {EVIDENCE_CLASSES}")
    requires = tuple(deploy.get("requires") or ())
    unknown = [r for r in requires if r not in DEPLOY_REQUIREMENTS]
    if unknown:
        raise ValueError(f"unknown deploy.requires entries {unknown}; "
                         f"expected a subset of {DEPLOY_REQUIREMENTS}")
    if measurement is None and not missing_reason:
        raise ValueError("a null measurement needs a missing_reason")

    made = {
        "measurement": measurement,
        "interpretation": interpretation,
        "source": dict(source),
        "method": method,
        "confidence": dict(confidence) if confidence is not None
        else {"value": None, "calibration": "uncalibrated"},
        "epoch_lag": dict(epoch_lag) if epoch_lag is not None
        else {"crop_window": None, "lag_class": "unknown"},
        "deploy": {"reproducible": deploy.get("reproducible"),
                   "requires": list(requires)},
        "evidence_class": evidence_class,
    }
    if missing_reason:
        made["missing_reason"] = missing_reason
    if evidence_class in FIREWALLED_CLASSES:
        made["firewall"] = FIREWALL_MARKER
    return made


def build_record(crop_id, slots: Mapping[str, Mapping],
                 label_code_version: str = LABEL_CODE_VERSION) -> dict:
    """Assemble and hash. Every slot name is checked against the registry, so
    the firewall cannot be dodged by naming a HR statistic after a map."""
    for name, made in slots.items():
        permitted = allowed_classes(name)
        if permitted is None:
            raise ValueError(f"unknown slot {name!r}: add it to SLOT_REGISTRY "
                             f"before a record may carry it")
        got = made.get("evidence_class")
        if got not in permitted:
            raise ValueError(
                f"slot {name!r} may only carry evidence_class in "
                f"{sorted(permitted)}, got {got!r}")
    ordered = {name: slots[name] for name in sorted(slots)}
    return {
        "schema": CCR_V3_SCHEMA,
        "crop_id": crop_id,
        "label_code_version": label_code_version,
        "evidence_hash": evidence_hash(ordered),
        "semantic_hash": semantic_hash(crop_id, ordered, label_code_version),
        "slots": ordered,
    }


def record_to_json(record: Mapping) -> str:
    def default(o):
        if isinstance(o, (tuple, set, frozenset)):
            return sorted(o) if isinstance(o, (set, frozenset)) else list(o)
        raise TypeError(type(o))
    return json.dumps(record, sort_keys=True, default=default)


# ---------------------------------------------------------------------------
# G-FIREWALL
# ---------------------------------------------------------------------------
class _DeploySlots(Mapping):
    """The slot map as a deploy-side consumer sees it: firewalled slots are
    invisible to iteration and to `in`, and loud on any explicit read."""

    def __init__(self, slots: Mapping[str, Mapping]):
        self._slots = slots
        self._blocked = frozenset(
            name for name, made in slots.items()
            if made.get("firewall")
            or made.get("evidence_class") in FIREWALLED_CLASSES)
        self._visible = tuple(sorted(set(slots) - self._blocked))

    def _check(self, name) -> None:
        if name in self._blocked:
            raise FirewallViolation(
                f"slot {name!r} is {FIREWALL_MARKER} "
                f"(evidence_class="
                f"{self._slots[name].get('evidence_class')!r}); a deploy-side "
                f"consumer has no HR pixels at inference and may not read it")

    def __getitem__(self, name):
        self._check(name)
        return self._slots[name]

    def get(self, name, default=None):
        self._check(name)
        return self._slots.get(name, default)

    def __contains__(self, name) -> bool:
        return name in self._visible

    def __iter__(self) -> Iterator[str]:
        return iter(self._visible)

    def __len__(self) -> int:
        return len(self._visible)


def slots_for(record: Mapping, *, side: str) -> Mapping[str, Mapping]:
    if side not in SIDES:
        raise ValueError(f"unknown side {side!r}; expected one of {SIDES}")
    slots = record.get("slots") or {}
    if side == "phase_a":
        return dict(slots)
    return _DeploySlots(slots)


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------
def make_view(record: Mapping, kind: str, *, text: str,
              caption_policy_version: str, render_seed: int,
              slots_used, abstained=None,
              deploy_profile: str = DEFAULT_DEPLOY_PROFILE) -> dict:
    """One rendered view of `record`. `rendered_from` is the record's
    `semantic_hash` by construction, so the spec's universal invariant cannot
    be violated by forgetting to set it."""
    if kind not in VIEW_KINDS:
        raise ValueError(f"unknown view kind {kind!r}; expected {VIEW_KINDS}")
    used = list(slots_used)
    available = slots_for(record, side="phase_a")
    for name in used:
        if name not in available:
            raise ValueError(f"view claims slot {name!r}, which this record "
                             f"does not carry")
    if kind == "caption_deploy":
        deploy_side = slots_for(record, side="deploy")
        for name in used:
            deploy_side[name]          # raises FirewallViolation if blocked
    view = {
        "text": text,
        "caption_policy_version": caption_policy_version,
        "rendered_from": record["semantic_hash"],
        "render_seed": render_seed,
        "slots_used": used,
    }
    if kind == "caption_deploy":
        view["deploy_profile"] = deploy_profile
        view["abstained"] = list(abstained or ())
    return view


# ---------------------------------------------------------------------------
# migration from ccr_v2
# ---------------------------------------------------------------------------
def _as_dict(x) -> Mapping:
    return x if isinstance(x, Mapping) else {}


def _v2_value(slots: Mapping, name: str, default=None):
    return _as_dict(slots.get(name)).get("value", default)


def _worldcover_source(version: str) -> dict:
    return {"product": "worldcover", "version": version,
            "epoch": (version.split("-")[-1] if "-" in version else "unknown"),
            "snapshot": "ccr_v2_migration"}


def ccr_v3_from_v2(ccr_v2_record) -> dict:
    """Upgrade one `ccr_v2` record. Total on malformed input and lossless on
    a real one, with one rule: a raw measurement v2 never shipped is recorded
    as `missing_reason: "not_shipped_in_v2"`, never recomputed from a
    downstream bin. `settlement_density` is the case that matters - the bin
    survives as an interpretation, the footprint statistics behind it are
    honestly absent until the vector slot build fills them in.
    """
    try:
        v2 = json.loads(ccr_v2_record) if isinstance(ccr_v2_record, str) \
            else dict(ccr_v2_record or {})
    except (TypeError, ValueError):
        v2 = {}
    v2 = _as_dict(v2)
    slots_v2 = _as_dict(v2.get("slots"))
    metadata = _as_dict(v2.get("metadata"))
    version = v2.get("worldcover_version") or "unknown"
    if not isinstance(version, str):
        version = "unknown"
    source = _worldcover_source(version)
    window = [_v2_value(metadata, "acquired_start"),
              _v2_value(metadata, "acquired_end")]
    lag = {"crop_window": window,
           "lag_class": "unknown" if None in window else "stale"}

    out: dict[str, dict] = {}

    proportions = _v2_value(slots_v2, "cover_proportions")
    if isinstance(proportions, Mapping):
        clean = {}
        for key, value in proportions.items():
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                clean[str(key)] = number
        out["cover_proportions"] = slot(
            measurement={"proportions": clean,
                         "covered_fraction": _v2_value(slots_v2,
                                                       "covered_fraction"),
                         "entropy_bits": _v2_value(slots_v2, "entropy_bits"),
                         "worldcover_keys": _v2_value(slots_v2,
                                                      "worldcover_keys"),
                         "usable": _v2_value(slots_v2, "usable")},
            interpretation={
                "bands": _cover_bands(clean),
                "cropland_present": _v2_value(slots_v2, "cropland_present")},
            source=source, method="label_cover@ccr_v2",
            evidence_class="external_map",
            deploy={"reproducible": "conditional",
                    "requires": ["geolocation"]},
            epoch_lag=lag)

    density = _v2_value(slots_v2, "settlement_density")
    if isinstance(density, str) and density:
        out["settlement"] = slot(
            measurement=None,
            interpretation={"density_bin": density},
            source=source, method="label_cover@ccr_v2",
            evidence_class="external_map",
            deploy={"reproducible": "conditional",
                    "requires": ["geolocation"]},
            epoch_lag=lag, missing_reason=MISSING_NOT_SHIPPED_IN_V2)

    season_slot = _as_dict(slots_v2.get("season_calendar"))
    season = season_slot.get("value")
    if isinstance(season, str) and season:
        out["season_calendar"] = slot(
            measurement={"acquired_start": window[0],
                         "acquired_end": window[1],
                         "precision": season_slot.get("precision")},
            interpretation={"season": season,
                            "precision": season_slot.get("precision")},
            source={"product": "acquisition_metadata", "version": "1",
                    "epoch": str(window[0]), "snapshot": "crop_sidecar"},
            method="season@ccr_v2", evidence_class="metadata",
            deploy={"reproducible": "conditional",
                    "requires": ["target_reference_date"]},
            epoch_lag=lag)

    texture = _v2_value(slots_v2, "hr_texture")
    if isinstance(texture, Mapping) and texture:
        values, categories = {}, {}
        for name, stat in texture.items():
            if name == "provenance":
                continue
            if isinstance(stat, Mapping):
                values[name] = stat.get("value")
                categories[name] = stat.get("category")
            else:
                # early v2 records stored a bare float; the measurement is
                # real and keeps its slot, the category is honestly absent
                values[name] = stat
                categories[name] = None
        if values:
            out["hr_texture"] = slot(
                measurement=values, interpretation={"categories": categories},
                source={"product": "hr_png", "version": "1024px_1m",
                        "epoch": str(window[0]), "snapshot": "crop_png"},
                method="texture_stats@v1", evidence_class="hr_pixels",
                deploy={"reproducible": False, "requires": []},
                epoch_lag={"crop_window": window, "lag_class": "overlapping"})

    family = _as_dict(slots_v2.get("scene_family"))
    if isinstance(family.get("value"), str) and family.get("value"):
        confidence = family.get("confidence")
        out["scene_family"] = slot(
            measurement={"top1_posterior": confidence},
            interpretation={"family": family["value"],
                            "secondary": _v2_value(slots_v2,
                                                   "secondary_families")},
            source={"product": "remoteclip", "version": "ViT-L-14",
                    "epoch": "n/a", "snapshot": "ccr_v2_migration"},
            method="label_scene@ccr_v2", evidence_class="hr_pixels",
            confidence={"value": confidence, "calibration": "uncalibrated"},
            deploy={"reproducible": False, "requires": []},
            epoch_lag={"crop_window": window, "lag_class": "overlapping"})

    return build_record(v2.get("crop_id"), out)


def _cover_bands(proportions: Mapping[str, float]) -> dict[str, str]:
    """The canonical band of every class at or above the naming floor. This
    is an interpretation of the shipped floats, not a second measurement -
    it moves with the thresholds and therefore only with `semantic_hash`."""
    return {name: band_name(value)
            for name, value in sorted(proportions.items())
            if value >= PRESENT_PROPORTION}
