"""Deploy profiles and `caption_deploy` eligibility (`deploy_profile_d1.md`,
`protocol_g_deploy.md`, D-018).

A deploy profile is the versioned declaration of what the production
inference path actually has. `caption_deploy` is defined only relative to a
named profile, so this module is the single place that answers "may this fact
be spoken to a model that will never see HR pixels?".

The normative rule has four conjuncts and this module keeps them separate,
because they fail for different reasons and a caller almost always wants to
know which:

    renderable_into_caption_deploy(fact, D1) :=
          fact.slot.deploy.requires ⊆ {k : D1.inputs[k] is truthy}
      ∧   fact.slot.evidence_class ∉ {hr_pixels, hr_vlm}
      ∧   G_DEPLOY_approved(fact.family, estimator, emission_policy)
      ∧   calibrated_confidence(fact) ≥ τ_family

The first two are structural (`profile_eligible`) and are decidable today.
The last two are the G-DEPLOY half and depend on calibration artifacts that
P-S2 produces; `ApprovalRegistry` is the shape those artifacts load into, and
an empty registry means *nothing renders*, which is the correct default for a
protocol whose principle is that uncertain facts disappear.

Two rules that look like details and are not:

  * an **uncalibrated** confidence never clears a threshold, whatever its
    value. G-DEPLOY approves an (estimator, emission-policy) pair over a
    *calibrated* confidence; an uncalibrated 1.0 is a model output, not a
    probability, and treating it as one is how a 0.95-precision promise turns
    into a 0.6-precision caption.
  * a **negative** interpretation never renders. Absence assertions are
    banned outright by the profile document, above and before any confidence
    test, so `snow_at_window: False` is silence and not "no snow".
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from data.aerial.corpus.ccr_v3 import FIREWALLED_CLASSES

APPROVAL_STATUSES = ("APPROVED", "UNDERPOWERED", "REJECTED")


class UnknownProfile(KeyError):
    """A profile that was never declared. Never defaulted: an unnamed
    profile silently resolving to D1 would let a causal deployment reuse a
    bidirectional calibration, which `spec_s2in_v1.md` §5 forbids."""


# The ratified D1 declaration, transcribed from `deploy_profile_d1.md`.
D1: dict = {
    "profile": "D1",
    "version": 1,
    "inputs": {
        "geolocation": True,
        "s_core": True,
        "s2_stack": "S2IN-v1",
        "s2_scene_dates": True,
        "target_reference_date": True,
        "dw_lookup": False,
        "hr_pixels": False,
    },
    "causality_mode": "bidirectional",
}

PROFILES: dict[str, dict] = {"D1": D1}


def profile(name: str) -> dict:
    """A deep copy: a profile is a versioned artifact and a caller that
    mutates one must not be able to change what every other caller sees."""
    try:
        return copy.deepcopy(PROFILES[name])
    except KeyError:
        raise UnknownProfile(
            f"no deploy profile named {name!r}; declared profiles are "
            f"{sorted(PROFILES)}. A new deployment is a new profile with its "
            f"own G-DEPLOY pass, never a reuse of this one.") from None


def satisfied_inputs(prof: Mapping) -> frozenset[str]:
    return frozenset(k for k, v in (prof.get("inputs") or {}).items() if v)


def profile_eligible(made: Mapping, prof: Mapping) -> bool:
    """The structural half: the profile supplies what the slot needs, and the
    slot is not firewalled."""
    if made.get("firewall") or made.get("evidence_class") in FIREWALLED_CLASSES:
        return False
    requires = frozenset((made.get("deploy") or {}).get("requires") or ())
    return requires <= satisfied_inputs(prof)


@dataclass(frozen=True)
class Approval:
    """One G-DEPLOY ruling: a (family, estimator, emission-policy) triple
    approved under one profile at one threshold.

    `abstain_strata` carries §4's stratum-scoped policy - a family whose
    precision only holds by collapsing coverage in some stratum is approved
    *with* that stratum abstaining, not approved globally. Each entry is a
    partial assignment of stratum keys; a fact whose strata match any entry
    abstains.
    """
    family: str
    profile: str
    estimator: str
    emission_policy: str
    tau: float
    status: str = "APPROVED"
    abstain_strata: tuple[Mapping[str, str], ...] = ()
    calibration: str | None = None
    support: int | None = None
    wilson_half_width: float | None = None

    def __post_init__(self) -> None:
        if self.status not in APPROVAL_STATUSES:
            raise ValueError(f"unknown approval status {self.status!r}; "
                             f"expected one of {APPROVAL_STATUSES}")

    def abstains_in(self, strata: Mapping[str, str] | None) -> bool:
        if not self.abstain_strata:
            return False
        strata = strata or {}
        return any(all(strata.get(k) == v for k, v in scoped.items())
                   for scoped in self.abstain_strata)


@dataclass
class ApprovalRegistry:
    """Every G-DEPLOY ruling in force, keyed by (family, profile).

    An empty registry emits nothing. That is the protocol's default, not a
    degenerate case: before P-S2 has measured a family, silence is the
    correct `caption_deploy` behaviour.
    """
    approvals: Iterable[Approval] = ()
    _index: dict[tuple[str, str], Approval] = field(init=False,
                                                    default_factory=dict)

    def __post_init__(self) -> None:
        self._index = {(a.family, a.profile): a for a in self.approvals}

    def get(self, family: str, profile_name: str) -> Approval | None:
        return self._index.get((family, profile_name))

    def families(self, profile_name: str) -> tuple[str, ...]:
        return tuple(sorted(f for f, p in self._index if p == profile_name))


def _fact_value(made: Mapping, family: str):
    """The interpretation entry a family names, e.g.
    `s2_temporal.snow_at_window` -> `interpretation["snow_at_window"]`."""
    interpretation = made.get("interpretation")
    if not isinstance(interpretation, Mapping):
        return None
    return interpretation.get(family.split(".")[-1])


def _calibrated_confidence(made: Mapping) -> float | None:
    confidence = made.get("confidence")
    if not isinstance(confidence, Mapping):
        return None
    calibration = confidence.get("calibration")
    if not calibration or calibration == "uncalibrated":
        return None
    value = confidence.get("value")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def renderable_into_caption_deploy(family: str, made: Mapping,
                                   prof: Mapping,
                                   approvals: ApprovalRegistry,
                                   strata: Mapping[str, str] | None = None
                                   ) -> bool:
    """The full normative rule. False means abstain, and the caller records
    the family in the view's `abstained` list."""
    if not profile_eligible(made, prof):
        return False
    if made.get("measurement") is None and made.get("interpretation") is None:
        return False
    value = _fact_value(made, family)
    if value is None or value is False:
        return False              # absence assertions are banned outright
    approval = approvals.get(family, prof.get("profile"))
    if approval is None or approval.status != "APPROVED":
        return False
    if approval.estimator != made.get("method"):
        return False
    if approval.abstains_in(strata):
        return False
    confidence = _calibrated_confidence(made)
    return confidence is not None and confidence >= approval.tau
