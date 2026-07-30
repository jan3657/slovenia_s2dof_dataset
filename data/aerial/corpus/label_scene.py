"""Scene family per crop, from two independent sources that must agree
(design D5, parent §7).

Parent §7 is explicit that RemoteCLIP is not ground truth. The rule this
module implements is therefore:

    primary family = RemoteCLIP argmax, IF ESA WorldCover's measured
    proportions do not contradict it; otherwise `family_disputed`.

A disputed crop keeps its secondary labels and stays in the candidate table;
it is simply not counted towards any quota cell (decision S6).

Everything a reviewer needs to audit that rule - the families, their parent
§7 shares, the prompt bank and the WorldCover predicates - is data, in
`scene_families.yaml`, not code. This module only loads and validates it.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Mapping

import yaml

from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES

DEFAULT_FAMILY_TABLE = Path(__file__).with_name("scene_families.yaml")


@dataclass(frozen=True)
class Predicate:
    """One necessary condition on measured WorldCover proportions. `min` and
    `max` are inclusive bounds on the summed proportion of a named group."""
    group: str
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class FamilySpec:
    id: str
    share: Fraction
    prompts: tuple[str, ...]
    requires: tuple[Predicate, ...]


@dataclass(frozen=True)
class FamilyTable:
    version: str
    min_top1_posterior: float
    min_top1_top2_margin: float
    secondary_min_posterior: float
    groups: Mapping[str, tuple[str, ...]]
    families: tuple[FamilySpec, ...]

    @property
    def family_ids(self) -> tuple[str, ...]:
        return tuple(f.id for f in self.families)

    @property
    def shares(self) -> dict[str, Fraction]:
        return {f.id: f.share for f in self.families}

    def spec(self, family_id: str) -> FamilySpec:
        for f in self.families:
            if f.id == family_id:
                return f
        raise KeyError(family_id)

    def members(self, group: str) -> tuple[str, ...]:
        return self.groups[group]


def load_family_table(path: Path = DEFAULT_FAMILY_TABLE) -> FamilyTable:
    """Load and validate the scene-family table.

    Every check here exists because the failure it prevents is silent: a
    group naming a cover class that does not exist would make a veto
    unreachable; a family with no predicate would make RemoteCLIP ground
    truth; shares that do not sum to one would make the 40-cell quota table
    miss the pilot total.
    """
    raw = yaml.safe_load(Path(path).read_text())
    version = raw["version"]
    thresholds = raw["thresholds"]

    cover_names = set(WORLDCOVER_CLASSES.values())
    groups: dict[str, tuple[str, ...]] = {}
    for name, members in raw["groups"].items():
        for m in members:
            if m not in cover_names:
                raise ValueError(
                    f"group {name!r} member {m!r} is not a WorldCover class")
        groups[name] = tuple(members)

    families: list[FamilySpec] = []
    seen: set[str] = set()
    for spec in raw["families"]:
        fid = spec["id"]
        if fid in seen:
            raise ValueError(f"duplicate family id {fid!r}")
        seen.add(fid)
        prompts = tuple(spec.get("prompts") or ())
        if not prompts:
            raise ValueError(f"family {fid!r} needs at least one prompt")
        preds: list[Predicate] = []
        for p in spec.get("requires") or ():
            group = p["group"]
            if group not in groups:
                raise ValueError(f"family {fid!r} names unknown group {group!r}")
            lo, hi = p.get("min"), p.get("max")
            if lo is None and hi is None:
                raise ValueError(
                    f"family {fid!r} predicate on group {group!r} bounds nothing")
            for bound in (lo, hi):
                if bound is not None and not (0.0 <= float(bound) <= 1.0):
                    raise ValueError(
                        f"family {fid!r} predicate bound {bound} is outside [0, 1]")
            if lo is not None and hi is not None and float(lo) > float(hi):
                raise ValueError(
                    f"family {fid!r} predicate min {lo} exceeds max {hi}")
            preds.append(Predicate(group=group,
                                   min=None if lo is None else float(lo),
                                   max=None if hi is None else float(hi)))
        if not preds:
            raise ValueError(f"family {fid!r} needs at least one predicate: an "
                             f"unvetoable family would make RemoteCLIP ground truth")
        families.append(FamilySpec(id=fid, share=Fraction(str(spec["share"])),
                                   prompts=prompts, requires=tuple(preds)))

    if not families:
        raise ValueError("the family table declares no families")
    total = sum(f.share for f in families)
    if total != Fraction(1):
        raise ValueError(f"family shares must sum to exactly 1, got {total}")

    return FamilyTable(
        version=version,
        min_top1_posterior=float(thresholds["min_top1_posterior"]),
        min_top1_top2_margin=float(thresholds["min_top1_top2_margin"]),
        secondary_min_posterior=float(thresholds["secondary_min_posterior"]),
        groups=groups, families=tuple(families))
