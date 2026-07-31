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
from data.aerial.corpus.parallel import ordered_map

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
    and neither is `png_path`. That was the assumption until the first live run
    disproved it: the ingest names a crop's PNG after its lattice cell only, so
    two NAIP vintages of one cell (2021 and 2023, same rating, same 0.6 m native
    GSD) share BOTH. Measured on that run, 15 such tie groups exist, and with a
    key that stopped at `png_path` the survivor between the two vintages fell
    out of input order - exactly the reproducibility failure this key exists to
    prevent.

    `geo_identity` closes it. It is the Phase 0 §7.3 identity of location AND
    acquisition window, so it differs whenever two rows are genuinely different
    deliveries, and two rows that still tie after it are the same delivery
    recorded twice - byte identical, so the choice between them is immaterial.

    Deliberately NOT the acquisition date: ordering on the date would make this
    key a silent vintage policy (oldest wins), and choosing a vintage is not
    this module's call. Everything after `native_gsd_m` is for determinism only.
    """
    rating = ratings.get((row.source_id, row.product_id), "unsuitable")
    return (RATING_ORDER.get(rating, len(RATING_ORDER)), row.native_gsd_m,
            row.crop_id, row.png_path, row.geo_identity)


def _member_key(row: CropCandidate) -> str:
    """Two rows can legitimately share a crop id (one cell re-ingested to a
    second path); `png_path` makes the union-find member unique without
    changing any semantics."""
    return f"{row.crop_id}|{row.png_path}"


def _members_by_group(rows: Sequence[CropCandidate]
                      ) -> dict[str, list[CropCandidate]]:
    """Every row bucketed by its stage-1 `dedup_group`.

    Factored out so `perceptual_dedup_with_report` and `dedup_with_report`'s
    hash precompute build the exact same buckets and cannot drift apart.
    """
    members: dict[str, list[CropCandidate]] = {}
    for row in rows:
        members.setdefault(row.dedup_group, []).append(row)
    return members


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
# Both thresholds below were first derived on synthetic rasters and then
# RECALIBRATED against real orthophoto crops (2026-07-30). The real
# recalibration is the authority; the synthetic populations are kept only
# because they are cheap to re-run in CI. Neither population separates on the
# cosine axis - see DEDUP_GAPS. The measurement lives in test_corpus_dedup.py,
# so moving either constant breaks a test rather than silently changing what
# the corpus calls a duplicate.
#
# The real sample: the 162 unique 1024 px crops of the first live smoke run
# (blocks naip / si_neighbours / eu_rest / southern). Ground truth is
# GEOMETRIC - every bbox reprojected into EPSG:6933, every pair labelled by
# footprint relation - not visual. It yielded 13,041 labelled NON-duplicate
# pairs (12,914 distinct, 71 overlapping, 56 adjacent) and NO observed
# duplicate at all, so the positive class had to be constructed by re-delivering
# each real crop through the degradations a second route applies.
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
# MEASURED ON REAL CROPS and UNCHANGED at 6 - the recalibration confirms it
# rather than moving it, and the reasoning is now the real numbers, not the
# synthetic 22-bit gap the previous derivation claimed.
#
#   negatives  13,041 labelled real pairs: min 16 bits, p01 22, median 32.
#              Per class the floor is 16 (distinct), 20 (overlapping),
#              22 (adjacent). NONE of the 13,041 is within 15 bits.
#   positives  1,620 real re-deliveries: median 0 bits, p95 4, p99 4 excluding
#              a 16 px re-cut, max 16.
#
# So 6 sits 10 bits (2.6x) below the real non-duplicate floor and admits none
# of them, and 1.5x above the real re-delivery p99, catching 98.6% of the class
# (99.9% excluding the 16 px re-cut, which changes the footprint and is pHash's
# declared blind spot). That is the SAME 1.5x-above-the-positive-tail relation
# the synthetic derivation used, which is why the constant does not move.
#
# What did NOT survive: the clean gap. The worst real re-delivery is 16 bits -
# JPEG q10 of a near-featureless crop - and the closest real distinct pair is
# also 16. The classes TOUCH at their extremes. 6 is defensible because it is
# far from both tails, not because the tails are separated; see DEDUP_GAPS.
PHASH_MAX_DISTANCE = 6
# RECALIBRATED 0.80 -> 0.30 on real crops, and this constant is still NOT a
# class separator. On real imagery the two classes do not merely overlap as the
# synthetic measurement suggested, they INVERT:
#
#   positives  1,620 real re-deliveries: floor 0.3496, p01 0.9327, median 0.9993
#   negatives  13,041 labelled real pairs: MEDIAN 0.9160, p99 0.9803, max 0.9952
#
# The median non-duplicate pair scores far above the duplicate floor. There is
# no cosine threshold that admits every duplicate and rejects every distinct
# pair, and no threshold that even orders the two classes.
#
# 0.80 is therefore not merely undiscriminating, it is HARMFUL, and that is what
# the real crops added to the picture. At 0.80 the gate vetoes two real
# duplicates that pHash caught at 0 bits - a +12 DN copy of a near-featureless
# crop (naip_pc__epsg26919__394_4726, luma sigma 2.6) at cosine 0.350 and a
# JPEG q10 copy at 0.777 - while admitting 85.5% of the 13,041 real
# non-duplicate pairs. A veto here undoes a merge pHash got right and costs
# exactly the split hygiene this stage exists to protect.
#
# So 0.30 is derived, as before, from ONE class only: it is placed 14.2% below
# the measured real duplicate floor of 0.3496. It is a bound against a GROSS
# embedding mismatch - two near-orthogonal descriptors, i.e. the loader handed
# back the wrong file - and nothing more. Its measured discriminating power
# against real distinct ground is nil (it still admits 97.9% of them); the
# discrimination is entirely pHash's. It is also not PROVABLY safe: see
# DEDUP_GAPS, the duplicate floor is content-dependent and not bounded away
# from zero. Raising it re-introduces the veto.
EMBED_COSINE_THRESHOLD = 0.30

EMBED_GRID = 3
EMBED_COLOUR_BINS = 8
EMBED_ORIENTATION_BINS = 8

DEDUP_GAPS = (
    "the sample the thresholds are calibrated on is SMALL and geographically "
    "CLUSTERED: the 162 unique crops of the first live smoke run, drawn from a "
    "handful of surveys in 8 CRSs. It is enough to bound the negative class - "
    "13,041 labelled pairs - but it is not a national or continental sample, and "
    "nothing here has been re-checked at pilot scale (tens of thousands of "
    "crops). Both constants should be re-measured on the pilot pool, where the "
    "negative population is roughly 4 orders of magnitude larger and its "
    "left tail will move down.",
    "the smoke sample contains NO OBSERVED DUPLICATE. Labelled geometrically, "
    "not one of its 13,041 pairs covers the same ground from two sources or two "
    "vintages with distinct pixels, so the positive class had to be CONSTRUCTED: "
    "1,620 pairs made by re-delivering each real crop through JPEG q75/q50/q30/ "
    "q10, +4 and +12 DN, 1/4/16 px lattice shift and a 2x resample round trip. "
    "That models a re-delivery, not a re-flight. The case stage 2 actually "
    "exists for - one aerial frame two programmes both flew, with different sun "
    "angle, different processing and a different season - is UNMEASURED on real "
    "data and will only appear once the pilot pool spans overlapping national "
    "programmes.",
    "the embedding does not separate the two classes; on real crops it INVERTS "
    "them. Measured over real orthophotos, re-deliveries floor at cosine 0.3496 "
    "while the MEDIAN labelled non-duplicate pair scores 0.9160 and the maximum "
    "reaches 0.9952. No cosine threshold admits every duplicate and rejects "
    "every distinct pair, and none even orders the classes. pHash does separate "
    "them - 16 bits or more on every one of the 13,041 real non-duplicate pairs "
    "- which is why it is the primary gate and the cosine test is only ever a "
    "second opinion behind it. The synthetic populations show the milder version "
    "of the same fault: duplicates floor at 0.865 while distinct near-uniform "
    "cover reaches 0.9999.",
    "behind the pHash pre-filter the negative population is EMPTY in "
    "measurement: none of the 13,041 real non-duplicate pairs survives a "
    "distance of 6 - the closest is 16 bits - so EMBED_COSINE_THRESHOLD has no "
    "measured false pairs to be calibrated against. Its measured discriminating "
    "power is nil: at 0.30 it still admits 97.9% of real non-duplicate pairs, "
    "and at the old 0.80 it admitted 85.5% of them while VETOING two real "
    "duplicates that pHash caught at 0 bits. It is a bound against a gross "
    "embedding mismatch, not a demonstrated discriminator.",
    "EMBED_COSINE_THRESHOLD is not PROVABLY safe even at 0.30. The default "
    "embedding's colour histogram migrates bins under a radiometric offset, so "
    "for near-uniform cover the cosine between a crop and its own re-delivery is "
    "not bounded away from zero: the measured floor of 0.3496 came from a single "
    "crop with luma sigma 2.6, and a flatter crop under a larger offset would go "
    "lower. Any threshold above 0 can therefore veto a real duplicate. The "
    "fix is a shift-robust descriptor, not a different number.",
    "the pHash classes TOUCH at their extremes on real data - there is no gap, "
    "only distance from both tails. The worst real re-delivery is 16 bits "
    "(JPEG q10 of a near-featureless crop) and the closest real non-duplicate "
    "pair is also 16 bits. PHASH_MAX_DISTANCE = 6 is defensible because it sits "
    "10 bits below the negative floor and 1.5x above the positive p99, NOT "
    "because a threshold exists that is simultaneously perfect on both classes. "
    "The 20-bit gap the synthetic derivation reported does not exist on real "
    "orthophotos.",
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


def _phash_one(args: tuple) -> tuple[str, int]:
    """One representative's decode + pHash. Module-level and pure so it can be
    pickled across the process pool `dedup_with_report` runs this through.

    Keyed on the PNG path rather than the crop id, matching `png_loader`: a
    crop id is unique per lattice cell, not per file - two vintages of one
    cell can share it (see `first_wins_key`) - so a crop-id key would silently
    collapse two representatives' hashes into one.
    """
    out_root, png_path = args
    with Image.open(Path(out_root) / png_path) as im:
        return png_path, phash_for(np.asarray(im.convert("RGB")))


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
                                 cosine_threshold: float = EMBED_COSINE_THRESHOLD,
                                 hashes: Mapping[str, int] | None = None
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

    `hashes`, keyed by group id, lets a caller (`dedup_with_report`) supply the
    representative pHashes computed elsewhere - in a process pool - instead of
    this function computing them inline via `image_loader`. When omitted,
    behaviour is unchanged.
    """
    rows = list(rows)
    members = _members_by_group(rows)
    was_survivor = {_member_key(row): row.dedup_survivor for row in rows}

    representatives = {gid: min(group, key=lambda r: first_wins_key(r, ratings))
                       for gid, group in members.items()}
    if hashes is None:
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
                      embed=default_embedding, out_root=None, workers=None
                      ) -> tuple[tuple[CropCandidate, ...], DedupReport]:
    """Both stages, in the order design D4 requires: geographic, then
    perceptual over the geographic survivors, with what each stage removed.

    When `out_root` is given, the unconditional per-representative decode +
    pHash - the only work every representative pays regardless of what stage 2
    finds - runs across a process pool (`ordered_map`) before the perceptual
    stage, rather than inline inside it. `out_root` is required for this
    because the worker must be a module-level, picklable function: `image_loader`
    is typically a closure from `png_loader(out_root)` and cannot cross a
    process boundary. Callers that pass only a loader (no `out_root`) keep the
    prior inline behaviour unchanged.
    """
    after_geo, geo_report = geographic_dedup_with_report(rows, ratings=ratings)

    hashes = None
    if out_root is not None:
        representatives = {gid: min(group, key=lambda r: first_wins_key(r, ratings))
                           for gid, group in _members_by_group(after_geo).items()}
        by_path = ordered_map(
            _phash_one,
            [(out_root, rep.png_path) for rep in representatives.values()],
            workers=workers)
        path_to_hash = dict(by_path)
        hashes = {gid: path_to_hash[rep.png_path]
                 for gid, rep in representatives.items()}

    out, perceptual_report = perceptual_dedup_with_report(
        after_geo, ratings=ratings, image_loader=image_loader, embed=embed,
        hashes=hashes)
    return out, DedupReport(geographic=geo_report, perceptual=perceptual_report)


def dedup(rows: Sequence[CropCandidate], *,
          ratings: Mapping[tuple[str, str], str], image_loader,
          embed=default_embedding) -> tuple[CropCandidate, ...]:
    """Both stages, without the report."""
    return dedup_with_report(rows, ratings=ratings, image_loader=image_loader,
                             embed=embed)[0]
