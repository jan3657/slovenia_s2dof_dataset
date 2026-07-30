"""Geographically blocked splits (design D2, parent §10).

Blocks of 20 km are assigned train/val/test by a deterministic hash weighted
90/5/5, so the split is reproducible from the block id with no stored table.

Three decisions this module records, all argued in the plan:

S1  val and test are capped at 600 crops each for the 50,000-crop pilot -
    the parent's 3,000 is 1.2% of 250,000, and 1.2% of 50,000 is 600. At
    50,000 a 3,000 cap could never bind (5% of 50,000 is 2,500), so the
    parent's "surplus goes to train" rule would silently stop meaning
    anything.
S2  the 10 km buffer is enforced between CROPS, by exact great-circle
    distance, not between block polygons. It needs no knowledge of the
    split-block id format, it is at least as strong wherever crops exist,
    and it yields an auditable measured minimum for the split manifest.
S3  eval-cap surplus is returned to train at WHOLE-BLOCK granularity. Moving
    individual crops would put train crops inside a val block and reintroduce
    exactly the leakage parent §10 forbids; crops dropped by the final
    balanced subsample are dropped, not moved, and counted.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping, Sequence

from data.aerial.corpus.allocate import largest_remainder
from data.aerial.corpus.proximity import SpatialIndex

SPLITS = ("train", "val", "test")
SPLIT_WEIGHTS: Mapping[str, int] = MappingProxyType({"train": 90, "val": 5, "test": 5})
EVAL_SPLITS = ("val", "test")
PILOT_EVAL_CAP = 600
BUFFER_M = 10_000.0
DEFAULT_SEED = "pilot-v1"
BALANCE_DIMENSIONS = ("block", "family", "season", "provider", "admin_region")
MAX_BALANCE_TV = 0.10
# Priority when two crops of different splits are within the buffer: keep the
# scarce evaluation crop, discard the abundant training one.
_KEEP_PRIORITY = {"test": 0, "val": 1, "train": 2}


def _hash_int(seed: str, key: str) -> int:
    return int.from_bytes(
        hashlib.blake2b(f"{seed}|{key}".encode(), digest_size=8).digest(), "big")


def assign_split_block(split_block_id: str, *, seed: str = DEFAULT_SEED) -> str:
    bucket = _hash_int(seed, split_block_id) % 100
    if bucket < SPLIT_WEIGHTS["train"]:
        return "train"
    if bucket < SPLIT_WEIGHTS["train"] + SPLIT_WEIGHTS["val"]:
        return "val"
    return "test"


def demote_blocks_to_cap(block_split, block_counts, *, cap, seed=DEFAULT_SEED):
    """Return (assignment, demoted). Whole blocks move to train, first-fit in a
    deterministic hash order, until the split fits under `cap`."""
    out = dict(block_split)
    demoted: dict[str, str] = {}
    for split in EVAL_SPLITS:
        blocks = sorted((b for b, s in block_split.items() if s == split),
                        key=lambda b: (_hash_int(seed, b), b))
        kept = 0
        for b in blocks:
            n = block_counts.get(b, 0)
            if kept + n <= cap:
                kept += n
            else:
                out[b] = "train"
                demoted[b] = split
    return out, demoted


def buffer_discard(rows, *, radius_m: float = BUFFER_M):
    """Discard any crop within `radius_m` of a kept crop in another split.

    Crops are considered test first, then val, then train, so the buffer is
    paid for out of the abundant split.
    """
    index = SpatialIndex(radius_m)
    kept: dict[str, str] = {}
    discarded: list[tuple[str, str]] = []
    ordered = sorted(rows, key=lambda r: (_KEEP_PRIORITY[r["split"]], r["crop_id"]))
    for r in ordered:
        lon, lat = r["lon"], r["lat"]
        clash = index.any_within(lon, lat, accept=lambda k: kept[k] != r["split"])
        if clash is not None:
            discarded.append((r["crop_id"],
                              f"buffer_10km:{kept[clash]}:{clash}"))
            continue
        index.add(r["crop_id"], lon, lat)
        kept[r["crop_id"]] = r["split"]
    return kept, tuple(sorted(discarded))


def min_inter_split_distance_m(rows, *, search_radius_m: float = 2 * BUFFER_M):
    """The smallest measured distance between two crops in different splits,
    or None when no such pair exists inside `search_radius_m`."""
    index = SpatialIndex(search_radius_m)
    split_of = {r["crop_id"]: r["split"] for r in rows}
    best = None
    for r in sorted(rows, key=lambda r: r["crop_id"]):
        for key, dist in index.neighbours(r["lon"], r["lat"]):
            if split_of[key] != r["split"] and (best is None or dist < best):
                best = dist
        index.add(r["crop_id"], r["lon"], r["lat"])
    return best


def marginal(rows, dim: str) -> dict[str, float]:
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r[dim]] += 1
    total = sum(counts.values())
    return {k: v / total for k, v in counts.items()} if total else {}


def tv_distance(p: Mapping[str, float], q: Mapping[str, float]) -> float:
    keys = set(p) | set(q)
    return 0.5 * sum(abs(p.get(k, 0.0) - q.get(k, 0.0)) for k in keys)


def balance_report(rows, reference) -> dict[str, float]:
    return {dim: tv_distance(marginal(rows, dim), marginal(reference, dim))
            for dim in BALANCE_DIMENSIONS}


def balanced_subsample(rows, *, cap: int, reference, seed: str = DEFAULT_SEED):
    """Pick at most `cap` crops whose block x family marginal matches the
    reference corpus, spreading provider, region and season inside each cell."""
    if len(rows) <= cap:
        return tuple(sorted(r["crop_id"] for r in rows))
    by_cell: dict[tuple[str, str], list] = defaultdict(list)
    for r in rows:
        by_cell[(r["block"], r["family"])].append(r)
    ref_counts: dict[str, int] = defaultdict(int)
    for r in reference:
        ref_counts[f"{r['block']}|{r['family']}"] += 1
    weights = {f"{b}|{f}": Fraction(max(ref_counts[f"{b}|{f}"], 0), 1)
               for (b, f) in by_cell}
    if sum(weights.values()) <= 0:
        weights = {k: Fraction(1) for k in weights}
    want = largest_remainder(cap, weights)

    picked: list[str] = []
    leftover: list[str] = []
    for (block, family), members in sorted(by_cell.items()):
        n = min(want[f"{block}|{family}"], len(members))
        groups: dict[tuple, list] = defaultdict(list)
        for r in members:
            groups[(r["provider"], r["admin_region"], r["season"])].append(r)
        ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        queues = [sorted(v, key=lambda r: (_hash_int(seed, r["crop_id"]),
                                           r["crop_id"]))
                  for _, v in ordered]
        cell_pick: list[str] = []
        while len(cell_pick) < n and any(queues):
            for q in queues:
                if not q or len(cell_pick) >= n:
                    continue
                cell_pick.append(q.pop(0)["crop_id"])
        picked.extend(cell_pick)
        leftover.extend(r["crop_id"] for q in queues for r in q)

    if len(picked) < cap:
        extra = sorted(leftover, key=lambda cid: (_hash_int(seed, cid), cid))
        picked.extend(extra[:cap - len(picked)])
    return tuple(sorted(picked))


@dataclass(frozen=True)
class SplitShortfall:
    kind: str
    split: str | None
    dimension: str | None
    target: int | float
    actual: int | float
    description: str


@dataclass(frozen=True)
class SplitResult:
    assignment: Mapping[str, str]
    discarded: tuple[tuple[str, str], ...]
    block_split: Mapping[str, str]
    demoted_blocks: Mapping[str, str]
    counts: Mapping[str, int]
    min_inter_split_distance_m: float | None
    balance: Mapping[str, Mapping[str, float]]
    shortfalls: tuple[SplitShortfall, ...]
    eval_cap: int
    seed: str


def make_splits(candidates: Sequence, *, families: Mapping[str, str],
                seasons: Mapping[str, str], cap: int = PILOT_EVAL_CAP,
                seed: str = DEFAULT_SEED) -> SplitResult:
    rows = []
    for c in candidates:
        lon, lat = c.centroid_lonlat
        rows.append({"crop_id": c.crop_id, "lon": lon, "lat": lat,
                     "block": c.block, "family": families[c.crop_id],
                     "season": seasons[c.crop_id], "provider": c.provider,
                     "admin_region": c.admin_region,
                     "split_block_id": c.split_block_id})

    block_split = {r["split_block_id"]: assign_split_block(r["split_block_id"],
                                                           seed=seed)
                   for r in rows}
    block_counts: dict[str, int] = defaultdict(int)
    for r in rows:
        block_counts[r["split_block_id"]] += 1
    block_split, demoted = demote_blocks_to_cap(block_split, block_counts,
                                                cap=cap, seed=seed)
    for r in rows:
        r["split"] = block_split[r["split_block_id"]]

    kept, discarded = buffer_discard(rows)
    rows = [r for r in rows if r["crop_id"] in kept]

    discarded = list(discarded)
    for split in EVAL_SPLITS:
        members = [r for r in rows if r["split"] == split]
        if len(members) <= cap:
            continue
        keep_ids = set(balanced_subsample(members, cap=cap, reference=rows, seed=seed))
        for r in members:
            if r["crop_id"] not in keep_ids:
                discarded.append((r["crop_id"], "eval_cap_drop"))
        rows = [r for r in rows
                if r["split"] != split or r["crop_id"] in keep_ids]

    assignment = {r["crop_id"]: r["split"] for r in rows}
    counts = {s: sum(1 for v in assignment.values() if v == s) for s in SPLITS}
    balance = {s: balance_report([r for r in rows if r["split"] == s], rows)
               for s in SPLITS if counts[s]}

    shortfalls: list[SplitShortfall] = []
    for split in EVAL_SPLITS:
        if counts[split] < cap:
            shortfalls.append(SplitShortfall(
                kind="eval_split_undersized", split=split, dimension=None,
                target=cap, actual=counts[split],
                description=(f"{split} holds {counts[split]} crops against the "
                             f"pilot cap of {cap}; the 90/5/5 block hash and the "
                             f"10 km buffer did not leave enough blocks")))
    for split, dims in balance.items():
        for dim, tv in dims.items():
            if tv > MAX_BALANCE_TV:
                shortfalls.append(SplitShortfall(
                    kind="split_balance", split=split, dimension=dim,
                    target=MAX_BALANCE_TV, actual=tv,
                    description=(f"{split} differs from the corpus by total "
                                 f"variation {tv:.3f} on {dim}; parent §10 asks "
                                 f"for region/scene/season/provider balance "
                                 f"within each split")))

    return SplitResult(
        assignment=assignment, discarded=tuple(sorted(discarded)),
        block_split=block_split, demoted_blocks=demoted, counts=counts,
        min_inter_split_distance_m=min_inter_split_distance_m(rows),
        balance=balance, shortfalls=tuple(shortfalls), eval_cap=cap, seed=seed)
