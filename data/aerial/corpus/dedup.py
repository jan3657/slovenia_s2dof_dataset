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
    # stage 2 only: what the pre-filter actually cost, so the complexity claim
    # is auditable on the real pool rather than argued
    pairs_compared: int | None = None
    embeddings_computed: int | None = None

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
        blob = {"stage": self.stage, "rows": self.rows, "groups": self.groups,
                "survivors": self.survivors, "removed_count": self.removed_count,
                "reason_counts": self.reason_counts,
                "removed": [r.as_dict() for r in self.removed]}
        for name in ("pairs_compared", "embeddings_computed"):
            if getattr(self, name) is not None:
                blob[name] = getattr(self, name)
        return blob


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
            reasons: Mapping[str, set[str]], *,
            was_survivor: Mapping[str, bool] | None = None,
            **metrics: int) -> StageReport:
    """Count what this stage did and name every row it folded away.

    A stage reports its OWN removals: a row stage 1 already folded away is not
    counted again by stage 2, or the two counts would not add up to the number
    of rows the corpus lost.
    """
    prior = was_survivor or {}
    removed = tuple(
        DedupRemoval(crop_id=row.crop_id, png_path=row.png_path,
                     dedup_group=row.dedup_group, stage=stage,
                     reason="+".join(sorted(reasons.get(_member_key(row), ())))
                            or "transitive")
        for row in rows
        if not row.dedup_survivor and prior.get(_member_key(row), True))
    return StageReport(stage=stage, rows=len(rows),
                       groups=len({r.dedup_group for r in rows}),
                       survivors=sum(1 for r in rows if r.dedup_survivor),
                       removed=removed, **metrics)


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


# ── stage 2: perceptual ───────────────────────────────────────────────────────
#
# Stage 1 cannot see a duplicate that stage 1's keys do not name: the same
# ground delivered on a lattice offset by less than the snap, or - the case
# that actually matters - one aerial frame that two programmes both flew and
# that lands on ground the two lattices place differently. Stage 2 compares
# PIXELS, over stage-1 survivors only.
#
# Both thresholds below were measured on two populations at the production
# crop size (1024 px), one of which the module cannot separate; see
# DEDUP_GAPS. The measurement lives in test_corpus_dedup.py, so moving either
# constant breaks a test rather than silently changing what the corpus calls a
# duplicate.
from pathlib import Path  # noqa: E402
from typing import Callable  # noqa: E402

import imagehash  # noqa: E402
from PIL import Image  # noqa: E402

PHASH_BITS = 64
# Multi-index hashing: two hashes within PHASH_MAX_DISTANCE of each other must
# agree exactly on at least one of PHASH_BANDS equal slices (pigeonhole), so
# bucketing on the slices finds every true near-pair without comparing all
# pairs. At 85,000 candidates the all-pairs alternative is 3.6e9 comparisons.
PHASH_BANDS = 4
# MEASURED (1024 px, 4 terrains x 8 deliveries vs 4 near-uniform-cover classes,
# 2026-07-30). Duplicates - JPEG q75/q50/q30/q10, +4 and +12 DN, 1 px and 4 px
# shift, a 2x resample round trip - moved at most 4 bits. The closest DISTINCT
# pair of any class, including dense canopy, calm water, bare field and fresh
# snow, was 26 bits. The threshold sits in a 22-bit gap: 1.5x above the worst
# duplicate and 4.3x below the closest distinct pair.
PHASH_MAX_DISTANCE = 6
# MEASURED, same populations, and the honest reading is that this constant is
# NOT a class separator: the two populations OVERLAP. Duplicates floor at 0.865
# (+12 DN, 1024 px) and 0.897 (JPEG q10, 256 px), while distinct ground reaches
# 0.891 (two different farmland crops) and ~1.0 (two different calm-water or
# dense-canopy crops). No threshold admits every duplicate and rejects every
# distinct pair. See DEDUP_GAPS.
#
# So 0.80 is derived from ONE class only - it is placed 7.5% below the measured
# duplicate floor so the gate never vetoes a merge the pHash stage got right.
# The discrimination is pHash's (22-bit measured gap); this is a backstop
# against a pHash collision, and its measured discriminating power is nil.
#
# NOT the 0.985 the plan proposed. Measured, 0.985 vetoes duplicates the pHash
# stage correctly caught: a JPEG q30 recompressed copy scores 0.979 and a
# +12 DN copy 0.865, so 0.985 would leave both unmerged and cost exactly the
# split hygiene this stage exists to protect.
EMBED_COSINE_THRESHOLD = 0.80

EMBED_GRID = 3
EMBED_COLOUR_BINS = 8
EMBED_ORIENTATION_BINS = 8

DEDUP_GAPS = (
    "the embedding does not separate the two classes: they OVERLAP. Measured, "
    "duplicates floor at cosine 0.865 while DISTINCT ground reaches 0.891 (two "
    "different farmland crops, 256 px) and 0.9999 for near-uniform cover - two "
    "different dense-canopy, calm-water, bare-field or fresh-snow crops. No "
    "cosine threshold admits every duplicate and rejects every distinct pair. "
    "pHash does separate them (26 bits or more on every measured distinct pair), "
    "which is why it is the primary gate and the cosine test is only ever a "
    "second opinion behind it.",
    "behind the pHash pre-filter the negative population is EMPTY in measurement: "
    "no distinct pair of any measured class survives a distance of 6, so "
    "EMBED_COSINE_THRESHOLD has no measured false pairs to be calibrated "
    "against. It is placed below the measured duplicate floor so it never vetoes "
    "a pHash-confirmed duplicate, and it is a backstop against pHash collisions "
    "on real imagery rather than a demonstrated discriminator.",
    "pHash is a global low-frequency signature: it will not match a duplicate "
    "that has been rotated, mirrored or re-cropped to a different footprint. "
    "Wave A only ever compares crops cut to the same 1024 m footprint on a "
    "north-up lattice, so this is not a live failure mode, but it does mean this "
    "stage is not a general near-duplicate detector.",
    "the pre-filter degrades to all-pairs WITHIN one bucket. If thousands of "
    "crops share a 16-bit band value - a pathological pool of near-identical "
    "featureless frames - that bucket costs O(k^2) distance evaluations. "
    "Measured on 5,000 crops of distinct ground the whole stage compares well "
    "under 1% of all pairs, but the bound is a distribution property, not a "
    "guarantee.",
)


def phash_for(rgb: np.ndarray) -> int:
    return int(str(imagehash.phash(Image.fromarray(rgb, mode="RGB"))), 16)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def phash_buckets(hashes: Mapping[str, int]) -> dict:
    """member -> hash, inverted to (band index, band value) -> [members]."""
    width = PHASH_BITS // PHASH_BANDS
    mask = (1 << width) - 1
    out: dict = {}
    for member, h in hashes.items():
        for i in range(PHASH_BANDS):
            out.setdefault((i, (h >> (i * width)) & mask), []).append(member)
    return out


def default_embedding(rgb: np.ndarray) -> np.ndarray:
    """A deterministic, model-free crop descriptor: per-cell colour histograms
    plus a gradient-orientation histogram, on a 3x3 spatial grid, L2
    normalised.

    Model-free on purpose. Ingest must run offline and reproducibly, and the
    labelling plan owns RemoteCLIP; any embedding with this signature can be
    substituted through `dedup(..., embed=...)` without touching this module.
    """
    a = rgb.astype(np.float64)
    luma = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    gy, gx = np.gradient(luma)
    orientation = (np.arctan2(gy, gx) + np.pi) / (2 * np.pi)  # 0..1
    magnitude = np.hypot(gx, gy)

    h, w = luma.shape
    parts: list[np.ndarray] = []
    ys = np.linspace(0, h, EMBED_GRID + 1).astype(int)
    xs = np.linspace(0, w, EMBED_GRID + 1).astype(int)
    for iy in range(EMBED_GRID):
        for ix in range(EMBED_GRID):
            cell = a[ys[iy]:ys[iy + 1], xs[ix]:xs[ix + 1], :]
            for c in range(3):
                hist, _ = np.histogram(cell[..., c], bins=EMBED_COLOUR_BINS,
                                       range=(0.0, 256.0))
                parts.append(hist.astype(np.float64))
            o = orientation[ys[iy]:ys[iy + 1], xs[ix]:xs[ix + 1]]
            m = magnitude[ys[iy]:ys[iy + 1], xs[ix]:xs[ix + 1]]
            hist, _ = np.histogram(o, bins=EMBED_ORIENTATION_BINS, range=(0.0, 1.0),
                                   weights=m)
            parts.append(hist.astype(np.float64))

    vec = np.concatenate(parts)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0 else vec


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def png_loader(out_root) -> Callable[[CropCandidate], np.ndarray]:
    root = Path(out_root)

    def load(row: CropCandidate) -> np.ndarray:
        with Image.open(root / row.png_path) as im:
            return np.asarray(im.convert("RGB"))

    return load


def perceptual_dedup_with_report(rows: Sequence[CropCandidate], *,
                                 ratings: Mapping[tuple[str, str], str],
                                 image_loader,
                                 embed=default_embedding,
                                 phash_max_distance: int = PHASH_MAX_DISTANCE,
                                 cosine_threshold: float = EMBED_COSINE_THRESHOLD
                                 ) -> tuple[tuple[CropCandidate, ...], StageReport]:
    """Merge stage-1 groups whose SURVIVORS are perceptually the same crop.

    Only survivors are hashed and embedded: a stage-1 non-survivor is already
    accounted for, and re-comparing it would cost more work for no new
    information. When two groups merge, every member of both is re-pointed at
    the merged group's single survivor.

    Cost, for g stage-1 groups: g pHash computations, g * PHASH_BANDS bucket
    insertions, and one distance evaluation per pair that shares a band value.
    Under a uniform hash that is about g^2 * PHASH_BANDS / 2^(PHASH_BITS /
    PHASH_BANDS) / 2 pairs - measured, 763 of 12,497,500 all-pairs at g = 5,000
    - and an embedding only for the pairs that then pass the distance test.
    """
    rows = list(rows)
    members: dict[str, list[CropCandidate]] = {}
    for row in rows:
        members.setdefault(row.dedup_group, []).append(row)
    was_survivor = {_member_key(row): row.dedup_survivor for row in rows}

    representatives = {gid: min(group, key=lambda r: first_wins_key(r, ratings))
                       for gid, group in members.items()}
    hashes = {gid: phash_for(image_loader(rep))
              for gid, rep in representatives.items()}

    uf = UnionFind()
    for gid in members:
        uf.add(gid)
    embeddings: dict[str, np.ndarray] = {}
    reasons: dict[str, set[str]] = {}
    pairs_compared = 0

    for bucket in phash_buckets(hashes).values():
        ordered = sorted(bucket)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                if uf.find(a) == uf.find(b):
                    continue          # already one group; nothing to learn
                pairs_compared += 1
                if hamming(hashes[a], hashes[b]) > phash_max_distance:
                    continue
                for gid in (a, b):
                    if gid not in embeddings:
                        embeddings[gid] = embed(image_loader(representatives[gid]))
                if cosine(embeddings[a], embeddings[b]) >= cosine_threshold:
                    uf.union(a, b)
                    for gid in (a, b):
                        for row in members[gid]:
                            reasons.setdefault(_member_key(row),
                                               set()).add("phash+embedding")

    out = _annotate(rows, uf, lambda r: r.dedup_group, ratings)
    return out, _report("perceptual", out, reasons, was_survivor=was_survivor,
                        pairs_compared=pairs_compared,
                        embeddings_computed=len(embeddings))


def apply_perceptual_dedup(rows: Sequence[CropCandidate], *,
                           ratings: Mapping[tuple[str, str], str],
                           image_loader,
                           embed=default_embedding,
                           phash_max_distance: int = PHASH_MAX_DISTANCE,
                           cosine_threshold: float = EMBED_COSINE_THRESHOLD
                           ) -> tuple[CropCandidate, ...]:
    """`perceptual_dedup_with_report` without the report."""
    return perceptual_dedup_with_report(
        rows, ratings=ratings, image_loader=image_loader, embed=embed,
        phash_max_distance=phash_max_distance,
        cosine_threshold=cosine_threshold)[0]


@dataclass(frozen=True)
class DedupReport:
    geographic: StageReport
    perceptual: StageReport

    @property
    def total_removed(self) -> int:
        return self.geographic.removed_count + self.perceptual.removed_count

    def as_dict(self) -> dict:
        return {"geographic": self.geographic.as_dict(),
                "perceptual": self.perceptual.as_dict(),
                "total_removed": self.total_removed,
                "survivors": self.perceptual.survivors}


def dedup_with_report(rows: Sequence[CropCandidate], *,
                      ratings: Mapping[tuple[str, str], str], image_loader,
                      embed=default_embedding
                      ) -> tuple[tuple[CropCandidate, ...], DedupReport]:
    """Both stages, in the order design D4 requires: geographic, then
    perceptual over the geographic survivors, with what each stage removed."""
    after_geo, geo_report = geographic_dedup_with_report(rows, ratings=ratings)
    out, perceptual_report = perceptual_dedup_with_report(
        after_geo, ratings=ratings, image_loader=image_loader, embed=embed)
    return out, DedupReport(geographic=geo_report, perceptual=perceptual_report)


def dedup(rows: Sequence[CropCandidate], *,
          ratings: Mapping[tuple[str, str], str], image_loader,
          embed=default_embedding) -> tuple[CropCandidate, ...]:
    """Both stages, without the report."""
    return dedup_with_report(rows, ratings=ratings, image_loader=image_loader,
                             embed=embed)[0]
