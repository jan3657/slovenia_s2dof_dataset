"""Duplicate detection, before selection (design D4).

Dedup MUST precede selection: quotas are quotas on UNIQUE ground, so deduping
afterwards would silently under-fill every cell it touched, and the shortfall
would be invisible.

Stage 1, here, is geographic and uses two keys.

  * `geo_identity` (Phase 0, §7.3) - location AND acquisition window. It
    collapses a crop re-ingested through a second route, or cut on two
    lattices, into one identity.
  * `ground_key` - location only, normalised through ONE global equal-area
    metric CRS (EPSG:6933) and snapped. `geo_identity` is CRS-scoped by
    construction, so two providers over the same border karst, or two vintages
    of one country, have different `geo_identity` values but the same ground.
    A quota on unique ground must not count both.

Rows are never dropped. Every row keeps its reason and its metadata and is
annotated with `dedup_group` and `dedup_survivor`; selection reads the flag.
First-wins order is `training_suitability.rating`, then finer native GSD, then
crop id and PNG path - the last two purely so the survivor is deterministic.
The key must be TOTAL: two vintages of one cell share crop id, rating and
native GSD, so a key that stopped at the crop id would pick its survivor out
of dict insertion order and the corpus would stop being reproducible.

Every stage also emits a `StageReport` naming each removed row, its group and
which key removed it. A dedup that only reports survivors cannot be audited,
and the pilot's caps leave only ~20% slack in the two European blocks, so what
dedup takes is directly what the quotas lose.
"""
from __future__ import annotations

import dataclasses
import functools
import hashlib
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
from pyproj import Transformer

from data.aerial.corpus.candidate import CropCandidate

RATING_ORDER = {"preferred": 0, "good": 1, "fallback": 2, "unsuitable": 3}

# EPSG:6933 (WGS 84 / NSIDC EASE-Grid 2.0 Global) is metric, equal-area and
# global - no zones - so one snap distance means the same thing everywhere.
GROUND_KEY_CRS = "EPSG:6933"
# 64 m: coarse enough to absorb lattice offsets between two providers, fine
# enough that two genuinely adjacent 1024 m crops never collide. Shifts below
# this are stage 2's job (design D4).
GROUND_SNAP_M = 64.0
# Points per bbox edge when reprojecting. Same densification rasterio.warp
# .transform_bounds uses, because a projected box does not stay a box: the
# reprojected EDGE can bow outside the reprojected CORNERS.
GROUND_DENSIFY_PTS = 21


class UnionFind:
    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def add(self, item: str) -> None:
        self._parent.setdefault(item, item)

    def find(self, item: str) -> str:
        self.add(item)
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[item] != root:
            self._parent[item], item = root, self._parent[item]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # the smaller id always wins, so the forest - and therefore the
            # grouping - does not depend on the order the pairs arrived in
            self._parent[max(ra, rb)] = min(ra, rb)


# ── the audit trail ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DedupRemoval:
    """One row that a stage folded into another row's group."""
    crop_id: str
    png_path: str
    dedup_group: str
    stage: str
    reason: str

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class StageReport:
    stage: str
    rows: int
    groups: int
    survivors: int
    removed: tuple[DedupRemoval, ...]

    @property
    def removed_count(self) -> int:
        return len(self.removed)

    @property
    def reason_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.removed:
            counts[item.reason] = counts.get(item.reason, 0) + 1
        return dict(sorted(counts.items()))

    def as_dict(self) -> dict:
        return {"stage": self.stage, "rows": self.rows, "groups": self.groups,
                "survivors": self.survivors, "removed_count": self.removed_count,
                "reason_counts": self.reason_counts,
                "removed": [r.as_dict() for r in self.removed]}


@functools.lru_cache(maxsize=64)
def _transformer(crs: str) -> Transformer:
    """One transformer per source CRS, built once.

    `rasterio.warp.transform_bounds` rebuilds its transformer on every call and
    costs 15 ms; measured, that is 73 s for a 5,000 row pool and over 20
    minutes for the pilot's 85,000. Cached, the same reprojection costs 0.06 ms
    and agrees with the rasterio reference to 1e-8 m (asserted by test).
    """
    return Transformer.from_crs(crs, GROUND_KEY_CRS, always_xy=True)


def _ground_bounds(crs: str, bbox: tuple[float, float, float, float]
                   ) -> tuple[float, float, float, float]:
    xmin, ymin, xmax, ymax = bbox
    n = GROUND_DENSIFY_PTS
    xs = np.linspace(xmin, xmax, n)
    ys = np.linspace(ymin, ymax, n)
    px = np.concatenate([xs, xs, np.full(n, xmin), np.full(n, xmax)])
    py = np.concatenate([np.full(n, ymin), np.full(n, ymax), ys, ys])
    ox, oy = _transformer(crs).transform(px, py)
    return float(ox.min()), float(oy.min()), float(ox.max()), float(oy.max())


def ground_key(crs: str, bbox: tuple[float, float, float, float], *,
               snap_m: float = GROUND_SNAP_M) -> str:
    xmin, ymin, xmax, ymax = _ground_bounds(crs, bbox)
    snapped = tuple(int(round(v / snap_m)) for v in (xmin, ymin, xmax, ymax))
    return hashlib.sha256(f"{GROUND_KEY_CRS}|{snapped}".encode()).hexdigest()


def ratings_from_registry(registry) -> dict[tuple[str, str], str]:
    return {(s.id, p.id): p.training_suitability.rating
            for s in registry.sources for p in s.products}


def first_wins_key(row: CropCandidate,
                   ratings: Mapping[tuple[str, str], str]) -> tuple:
    """Total order over rows: rating, then finer native GSD, then a stable id.

    `crop_id` alone is NOT total - two vintages of one lattice cell share it -
    so `png_path` (which carries the acquisition date) closes the key."""
    rating = ratings.get((row.source_id, row.product_id), "unsuitable")
    return (RATING_ORDER.get(rating, len(RATING_ORDER)), row.native_gsd_m,
            row.crop_id, row.png_path)


def _member_key(row: CropCandidate) -> str:
    """Two rows can legitimately share a crop id (one cell re-ingested to a
    second path); `png_path` makes the union-find member unique without
    changing any semantics."""
    return f"{row.crop_id}|{row.png_path}"


def _annotate(rows: Sequence[CropCandidate], uf: UnionFind, member_key,
              ratings: Mapping[tuple[str, str], str]) -> tuple[CropCandidate, ...]:
    """Assign each row its group's survivor id and the survivor flag.

    `dedup_group` is the survivor's crop id, which is unique per group:
    `CropCandidate` validates that a crop id determines its CRS and bbox, so
    two rows sharing a crop id necessarily share a ground key and are in the
    same group already.
    """
    groups: dict[str, list[CropCandidate]] = {}
    for row in rows:
        groups.setdefault(uf.find(member_key(row)), []).append(row)

    out: list[CropCandidate] = []
    for members in groups.values():
        members.sort(key=lambda r: first_wins_key(r, ratings))
        winner = members[0]
        for row in members:
            out.append(dataclasses.replace(
                row, dedup_group=winner.crop_id,
                dedup_survivor=row is winner))
    out.sort(key=lambda r: (r.crop_id, r.png_path))
    return tuple(out)


def _report(stage: str, rows: Sequence[CropCandidate],
            reasons: Mapping[str, set[str]]) -> StageReport:
    """Count what this stage did and name every row it folded away."""
    removed = tuple(
        DedupRemoval(crop_id=row.crop_id, png_path=row.png_path,
                     dedup_group=row.dedup_group, stage=stage,
                     reason="+".join(sorted(reasons.get(_member_key(row), ())))
                            or "transitive")
        for row in rows if not row.dedup_survivor)
    return StageReport(stage=stage, rows=len(rows),
                       groups=len({r.dedup_group for r in rows}),
                       survivors=sum(1 for r in rows if r.dedup_survivor),
                       removed=removed)


def geographic_dedup_with_report(rows: Sequence[CropCandidate], *,
                                 ratings: Mapping[tuple[str, str], str]
                                 ) -> tuple[tuple[CropCandidate, ...], StageReport]:
    """Union rows that share either identity key, then flag one survivor per
    group. Deterministic and order-independent: the union is symmetric and the
    survivor is chosen by `first_wins_key`, not by arrival.

    O(n) key construction plus near-O(n) union-find; no pair is ever formed.
    """
    rows = list(rows)
    uf = UnionFind()
    by_geo: dict[str, str] = {}
    by_ground: dict[str, str] = {}
    reasons: dict[str, set[str]] = {}

    for row in rows:
        member = _member_key(row)
        uf.add(member)
        for book, name, key in ((by_geo, "geo_identity", row.geo_identity),
                                (by_ground, "ground_key",
                                 ground_key(row.crs, row.bbox))):
            if key in book:
                uf.union(book[key], member)
                reasons.setdefault(member, set()).add(name)
                reasons.setdefault(book[key], set()).add(name)
            else:
                book[key] = member

    out = _annotate(rows, uf, _member_key, ratings)
    return out, _report("geographic", out, reasons)


def apply_geographic_dedup(rows: Sequence[CropCandidate], *,
                           ratings: Mapping[tuple[str, str], str]
                           ) -> tuple[CropCandidate, ...]:
    """`geographic_dedup_with_report` without the report."""
    return geographic_dedup_with_report(rows, ratings=ratings)[0]
