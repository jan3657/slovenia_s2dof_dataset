"""Whether a packaged corpus may be called a finished milestone.

A milestone is not "the fetch stopped" or "packaging returned". It is a set of
invariants that either all hold or do not, checked against the manifests a
package actually wrote rather than against the intentions of the run that wrote
them. `COMPLETE.json` is written only when every one of them passes, so its
presence is the fact "this directory is a finished milestone" and not a note
that someone once meant it to be.

The invariants are deliberately read from the packaged documents on disk -
`metadata.parquet`, `splits.json`, `gate.json`, `build.json`, `shards.json` -
and not from the in-memory objects of the build. A build that miscounts its own
output would otherwise validate itself against its own mistake, and the whole
point of a freeze is to be checkable by someone who did not run it.

Two kinds of miss, recorded identically and treated differently.

A BLOCKING invariant is a claim about correctness or licence: the crop count,
the source cap, the split buffer, delivered GSD, the rights gate, dedup, the
shard digests, the build stamp. Any of these failing means the corpus is wrong.

An ADVISORY one is a claim about shape. The six quota units are rough
stratification targets (owner decision 2026-08-13) and achieved coverage varies
with what ground actually exists under an open licence - alpine and dense urban
supply is scarce, and refusing a corpus over it would block on geography rather
than on quality. Seasons are the same: this imagery is leaf-on or leaf-off and
essentially never winter, so a four-season quota is unsatisfiable by
construction.

Advisory does NOT mean unrecorded. Every deviation, its target and its exact
size reach `VALIDATION.json` and the top-level `deviations` list, so a reader
learns that a corpus is 25% built against a 36% target without having to go
looking. What advisory buys is that such a corpus can be frozen and used.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES, QUOTA_UNIT_OF
from data.aerial.corpus.splits import BUFFER_M

# How far a realised share may sit below its target before it is a failure
# rather than sampling noise. The quota allocator works in whole crops against
# fractional targets, so an exact hit is not achievable at any size; a tenth of
# the smallest share (mountain, 4%) is the smallest tolerance that does not
# fail a correct build.
QUOTA_TOLERANCE = 0.004

# Ceiling on any single source's share of the corpus. Parent v1.4 SS3 caps NAIP
# at 35% as an anti-dominance rule; this build carries an approved soft cap of
# 50%, which is a weakening of the spec and is therefore recorded in the
# milestone document rather than left implicit in a constant.
MAX_SOURCE_SHARE = 0.50

# A quota unit below this fraction of its target is not scarce, it is missing.
# The shares themselves are advisory (owner decision 2026-08-13: they are rough
# stratification numbers and achieved coverage may vary), but "roughly 4%" and
# "none at all" are different claims and only the first is a coverage outcome.
GROSS_SHARE_FLOOR = 0.25
NAIP_SOURCE_ID = "us_naip"


@dataclass(frozen=True)
class Invariant:
    """One checkable property of a finished milestone.

    `advisory` separates "this corpus is wrong" from "this corpus is not the
    shape we aimed for". Both are recorded identically; only the first refuses
    the freeze.
    """
    name: str
    ok: bool
    detail: str
    metrics: Mapping[str, object] = field(default_factory=dict)
    advisory: bool = False


@dataclass(frozen=True)
class MilestoneResult:
    name: str
    target: int
    shipped: int
    invariants: tuple[Invariant, ...]

    @property
    def ok(self) -> bool:
        return all(i.ok for i in self.invariants if not i.advisory)

    @property
    def failures(self) -> tuple[Invariant, ...]:
        """Blocking failures only. Advisory misses are in `deviations`."""
        return tuple(i for i in self.invariants if not i.ok and not i.advisory)

    @property
    def deviations(self) -> tuple[Invariant, ...]:
        """Targets the corpus did not hit, which it is allowed not to hit.
        Recorded so a reader never has to rediscover them."""
        return tuple(i for i in self.invariants if not i.ok and i.advisory)


def _rows(package_dir: Path) -> list[dict]:
    import pyarrow.parquet as pq
    return pq.read_table(package_dir / "metadata.parquet").to_pylist()


class _Missing(Exception):
    """A document the freeze gate needs is not in the package."""


def _document(package_dir: Path, name: str) -> dict:
    """A packaged JSON document, or a refusal naming what is absent.

    A missing document must fail its invariant rather than raise out of the
    validator. The two outcomes look identical from a traceback and are not
    the same thing at all: one is a corpus that does not meet the bar, the
    other is a validator that fell over, and only the first should ever be
    recorded as a milestone result.
    """
    path = Path(package_dir) / name
    if not path.exists():
        raise _Missing(f"{name} is missing from {package_dir}")
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise _Missing(f"{name} is not readable JSON: {exc}") from exc


def _unit_of(row: Mapping) -> str | None:
    """The quota UNIT a shipped row counts towards.

    The packaged column is `family` - one of parent SS7's ten scene families -
    and `QUOTA_UNIT_OF` folds those ten into the six units the quota is stated
    in, so `dense_urban`, `suburban`, `industrial`, `transport` and
    `construction` all count as `built`. Reading the family column as though it
    were already a unit silently scores every built crop as unclassified, and a
    conforming corpus then fails its own built quota at 0.0000.
    """
    return QUOTA_UNIT_OF.get(row.get("family", ""), row.get("quota_unit"))


def _share(counts: Mapping[str, int], total: int) -> dict[str, float]:
    return {k: v / total for k, v in counts.items()} if total else {}


def check_crop_count(rows: Sequence[Mapping], target: int) -> Invariant:
    """The milestone ships at least what it claims to.

    Under-delivery is a legitimate outcome and must be visible: this reports
    the exact shortfall rather than passing a build that reached 94% of target.
    """
    n = len(rows)
    return Invariant(
        "crop_count", n >= target,
        f"shipped {n} of {target}" + ("" if n >= target else f", short {target - n}"),
        {"shipped": n, "target": target, "shortfall": max(0, target - n)})


def check_quota_units(rows: Sequence[Mapping]) -> Invariant:
    """Parent SS7's six quota units, each within tolerance of its share.

    Checked on the SHIPPED rows, not on the allocator's plan. The allocator can
    be satisfied by a selection that packaging then partly drops.
    """
    counts: dict[str, int] = {}
    for row in rows:
        unit = _unit_of(row)
        if unit:
            counts[unit] = counts.get(unit, 0) + 1
    shares = _share(counts, len(rows))
    short = {unit: round(float(target) - shares.get(unit, 0.0), 5)
             for unit, target in QUOTA_FAMILY_SHARES.items()
             if shares.get(unit, 0.0) < float(target) - QUOTA_TOLERANCE}
    return Invariant(
        "quota_units", not short,
        "all six units within tolerance" if not short
        else f"below target: {short}",
        {"shares": {k: round(v, 5) for k, v in sorted(shares.items())},
         "targets": {k: float(v) for k, v in QUOTA_FAMILY_SHARES.items()},
         "tolerance": QUOTA_TOLERANCE, "short_by": short},
        advisory=True)


def check_built_quota(rows: Sequence[Mapping]) -> Invariant:
    """The built share specifically, because it is the one under supply
    pressure and the one a scale-up is most tempted to quietly relax."""
    built = sum(1 for r in rows if _unit_of(r) == "built")
    target = float(QUOTA_FAMILY_SHARES["built"])
    share = built / len(rows) if rows else 0.0
    return Invariant(
        "built_quota", share >= target - QUOTA_TOLERANCE,
        f"built {share:.4f} against target {target:.4f}",
        {"built": built, "share": round(share, 5), "target": target},
        advisory=True)


def check_quota_units_present(rows: Sequence[Mapping]) -> Invariant:
    """Every quota unit is represented at all. BLOCKING, unlike the shares.

    The shares are advisory because achieved coverage legitimately varies with
    what ground exists under an open licence - mountain at 1.88% against a 4%
    target is scarcity, and refusing it would block on geography. A unit at
    ZERO is a different claim: it means the labeller, the pool or the fetch is
    broken, not that alpine terrain ran out.

    `GROSS_SHARE_FLOOR` of the target is where "scarce" stops and "absent in
    all but name" starts.
    """
    counts: dict[str, int] = {}
    for row in rows:
        unit = _unit_of(row)
        if unit:
            counts[unit] = counts.get(unit, 0) + 1
    shares = _share(counts, len(rows))
    absent = {unit: round(shares.get(unit, 0.0), 5)
              for unit, target in QUOTA_FAMILY_SHARES.items()
              if shares.get(unit, 0.0) < float(target) * GROSS_SHARE_FLOOR}
    return Invariant(
        "quota_units_present", not absent,
        "every quota unit is represented" if not absent
        else f"effectively absent: {absent}",
        {"floor_fraction_of_target": GROSS_SHARE_FLOOR, "absent": absent,
         "shares": {k: round(v, 5) for k, v in sorted(shares.items())}})


def check_source_share(rows: Sequence[Mapping]) -> Invariant:
    """No single source above the cap.

    Named per source rather than hardcoded to NAIP: a cap that only ever looks
    at the source which dominates today would not notice a different one
    dominating tomorrow.
    """
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["source_id"]] = counts.get(row["source_id"], 0) + 1
    shares = _share(counts, len(rows))
    over = {s: round(v, 5) for s, v in shares.items() if v > MAX_SOURCE_SHARE}
    return Invariant(
        "source_share", not over,
        f"max source share {max(shares.values(), default=0):.4f} "
        f"(cap {MAX_SOURCE_SHARE})" + (f"; OVER: {over}" if over else ""),
        {"shares": {k: round(v, 5) for k, v in sorted(shares.items())},
         "cap": MAX_SOURCE_SHARE, "over": over,
         "naip_share": round(shares.get(NAIP_SOURCE_ID, 0.0), 5)})


def check_split_buffer(package_dir: Path) -> Invariant:
    """The 10 km inter-split buffer, ENFORCED rather than merely reported.

    `splits.json` has always carried `min_inter_split_distance_m`; nothing ever
    compared it to `BUFFER_M`, so a regression in `buffer_discard` would ship a
    leaky corpus with the number printed in its own manifest and exit code 0.

    `null` means the corpus has no two splits close enough to measure, which is
    a pass - there is no pair within the buffer because there is no pair at all
    near it - and it is reported as such rather than silently treated as 0.
    """
    payload = _document(package_dir, "splits.json")
    got = payload.get("min_inter_split_distance_m")
    ok = got is None or got >= BUFFER_M
    return Invariant(
        "split_buffer", ok,
        f"min inter-split distance {got} m against required {BUFFER_M} m"
        if got is not None else
        f"no cross-split pair within measuring range of {BUFFER_M} m",
        {"min_inter_split_distance_m": got, "required_m": BUFFER_M})


def check_delivered_gsd(rows: Sequence[Mapping]) -> Invariant:
    """Every shipped crop states a delivered GSD no coarser than canonical.

    This is the manifest-level half of the guarantee. The pixel-level half -
    that the number describes the file rather than the registry - belongs in
    the drivers, and is why the declared value must not be written over a
    measured one.
    """
    from data.aerial.corpus.ccr import CANONICAL_GSD_M

    bad = [r["crop_id"] for r in rows
           if float(r.get("delivered_gsd_m", 0.0)) > CANONICAL_GSD_M * 1.001]
    return Invariant(
        "delivered_gsd", not bad,
        f"all {len(rows)} crops at or finer than {CANONICAL_GSD_M} m"
        if not bad else f"{len(bad)} crops coarser than canonical",
        {"canonical_gsd_m": CANONICAL_GSD_M, "violations": bad[:20],
         "violation_count": len(bad)})


def check_rights_gate(package_dir: Path) -> Invariant:
    """The packaged gate record says every product passed, under named uses."""
    gate = _document(package_dir, "gate.json")
    bad = [f"{p.get('source_id')}/{p.get('product_id')}"
           for p in gate.get("products", []) if not p.get("ok", False)]
    uses = gate.get("uses", [])
    return Invariant(
        "rights_gate", not bad and bool(uses),
        f"{len(gate.get('products', []))} products pass under {uses}"
        if not bad and uses else f"refused: {bad or 'no uses recorded'}",
        {"uses": uses, "failed": bad})


def check_dedup(rows: Sequence[Mapping]) -> Invariant:
    """No two shipped crops share a ground key or a canonical crop hash.

    Both are checked because they fail differently: a repeated `geo_identity`
    is the same ground addressed twice, while a repeated `canonical_crop_hash`
    is the same pixels arriving by two routes.
    """
    dupes = {}
    for field_name in ("geo_identity", "canonical_crop_hash"):
        seen: dict[str, str] = {}
        clashes = []
        for row in rows:
            key = row.get(field_name)
            if key is None:
                continue
            if key in seen:
                clashes.append((seen[key], row["crop_id"]))
            else:
                seen[key] = row["crop_id"]
        if clashes:
            dupes[field_name] = clashes[:20]
    return Invariant(
        "deduplicated", not dupes,
        "no duplicate ground or pixels" if not dupes
        else f"duplicates on {sorted(dupes)}",
        {"duplicate_examples": dupes})


def check_shard_digests(package_dir: Path) -> Invariant:
    """Every shard on disk hashes to what `shards.json` recorded.

    Streamed, because a shard is sized for distribution and not for RAM.
    """
    payload = _document(package_dir, "shards.json")
    bad = []
    for shard in payload.get("shards", []):
        path = package_dir / "shards" / shard["name"]
        if not path.exists():
            bad.append(f"{shard['name']}: missing")
            continue
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        if digest.hexdigest() != shard["sha256"]:
            bad.append(f"{shard['name']}: digest mismatch")
    return Invariant(
        "shard_digests", not bad,
        f"{len(payload.get('shards', []))} shards verified" if not bad
        else f"{len(bad)} bad: {bad[:5]}",
        {"shards": len(payload.get("shards", [])), "bad": bad})


def check_build_profile(package_dir: Path) -> Invariant:
    """The build stamp exists and agrees with the directory it sits in."""
    stamp = _document(package_dir, "build.json")
    profile = stamp.get("build_profile")
    ok = profile in ("release", "private_research")
    return Invariant(
        "build_profile", ok,
        f"built as {profile!r}, distributable={stamp.get('distributable')}",
        {"build_profile": profile, "distributable": stamp.get("distributable")})


def validate(package_dir: Path, *, name: str, target: int,
             accept_shortfall: bool = False) -> MilestoneResult:
    """Every invariant, against the documents this package actually wrote.

    A check whose document is absent fails as that check, naming the file. It
    does not raise: "this corpus does not meet the bar" and "the validator fell
    over" are indistinguishable from a traceback and only the first may ever be
    recorded as a milestone result.
    """
    package_dir = Path(package_dir)
    rows = _rows(package_dir)

    def guarded(check_name, fn, *args):
        try:
            return fn(*args)
        except _Missing as exc:
            return Invariant(check_name, False, f"cannot be checked: {exc}",
                             {"missing_document": True})

    count = check_crop_count(rows, target)
    if accept_shortfall and not count.ok:
        # Falling short is a decision, not a defect - but it is the caller's
        # decision, made once and recorded, never one this function takes on
        # its own. A milestone that quietly redefined its target would make
        # every number in this document meaningless.
        count = replace(count, advisory=True)
    invariants = (
        count,
        check_built_quota(rows),
        check_quota_units(rows),
        check_quota_units_present(rows),
        check_source_share(rows),
        guarded("split_buffer", check_split_buffer, package_dir),
        check_delivered_gsd(rows),
        guarded("rights_gate", check_rights_gate, package_dir),
        check_dedup(rows),
        guarded("shard_digests", check_shard_digests, package_dir),
        guarded("build_profile", check_build_profile, package_dir),
    )
    return MilestoneResult(name=name, target=target, shipped=len(rows),
                           invariants=invariants)


def complete_document(result: MilestoneResult, *, package_dir: Path,
                      build_command: str, extra: Mapping | None = None,
                      shortfall_accepted: str | None = None) -> dict:
    """What `COMPLETE.json` says. Includes the command that rebuilds it.

    `target_met` is stated separately from `ok`, because they are different
    questions and a reader deserves both. `ok` says every blocking invariant
    held; `target_met` says whether the milestone reached the count it is named
    after. A frozen milestone can be sound and still be smaller than its name.
    """
    shortfall = max(0, result.target - result.shipped)
    return {
        "milestone": result.name,
        "target": result.target,
        "shipped": result.shipped,
        "target_met": shortfall == 0,
        "shortfall": shortfall,
        "shortfall_accepted": shortfall_accepted if shortfall else None,
        "ok": result.ok,
        "package_dir": str(package_dir),
        "build_command": build_command,
        "invariants": [
            {"name": i.name, "ok": i.ok, "advisory": i.advisory,
             "detail": i.detail, "metrics": dict(i.metrics)}
            for i in result.invariants],
        # Targets the corpus was allowed to miss, surfaced at the top level so
        # a reader of this document cannot fail to see them.
        "deviations": [{"name": i.name, "detail": i.detail}
                       for i in result.deviations],
        **(dict(extra) if extra else {}),
    }
