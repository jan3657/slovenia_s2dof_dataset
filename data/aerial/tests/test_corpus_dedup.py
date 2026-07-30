"""Dedup stage 1: geographic (design D4).

    python -m pytest data/aerial/tests/test_corpus_dedup.py -v
"""
from __future__ import annotations

import dataclasses
import time
from datetime import date

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.corpus.dedup import (
    GROUND_SNAP_M, RATING_ORDER, apply_geographic_dedup, first_wins_key,
    geographic_dedup_with_report, ground_key,
)
from data.aerial.types import Provenance

# The same ground, expressed in two projected CRSs (verified with
# rasterio.warp.transform_bounds, 2026-07-30).
BBOX_3794 = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
BBOX_32633 = (460_811.7611764525, 5_098_821.741494745,
              461_835.45394572103, 5_099_845.434264031)


def _prov(source_id="si_dof", product_id="dof050"):
    return Provenance(source_id=source_id, product_id=product_id, route_id="r",
                      tile_id="t", native_window=(0, 0, 2048, 2048), level=None,
                      transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0),
                      crs="EPSG:3794", source_file_sha256=None,
                      licence_ref="lic@2026-07-29", route_rendered=False,
                      delivered_gsd_m=0.5)


def _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794, crs="EPSG:3794",
         source_id="si_dof", product_id="dof050", native_gsd_m=0.5,
         start=date(2023, 5, 4), qc_status="pass", qc_reasons=()):
    return CropCandidate(
        crop_id=crop_id, source_id=source_id, product_id=product_id, route_id="r",
        tile_id="t", block="si_neighbours", provider="GURS",
        survey_id="s", admin_region="SI-osrednjeslovenska", crs=crs, bbox=bbox,
        centroid_lonlat=(14.5, 46.05), spatial_cell_id="epsg3794_10000_46_10",
        split_block_id="epsg3794_20000_23_5",
        geo_identity=f"{crs}|{bbox}|{start}", canonical_crop_hash="c" * 64,
        native_gsd_m=native_gsd_m, delivered_gsd_m=native_gsd_m,
        acquired_start=start, acquired_end=start, acquired_precision="day",
        valid_fraction=1.0, qc_status=qc_status, qc_reasons=qc_reasons,
        quality_score=0.5 if qc_status == "pass" else 0.0, dedup_group="",
        dedup_survivor=False,
        # the date is in the path so two vintages of one cell are two files,
        # which is also what makes the dedup output totally ordered
        png_path=f"crops/{crop_id}_{start.isoformat()}.png",
        provenance=_prov(source_id, product_id), licence_ref="lic@2026-07-29",
        route_rendered=False)


RATINGS = {("si_dof", "dof050"): "preferred",
           ("ch_swisstopo", "swissimage"): "good"}

POOL_SIZE = 5_000       # the pilot pool's order of magnitude


def _cell(i):
    """Distinct ground for row i, on the 1024 m crop lattice."""
    col, r = 400 + i % 200, 100 + i // 200
    return (f"dof050__epsg3794__{col}_{r}",
            (col * 1024.0, r * 1024.0, (col + 1) * 1024.0, (r + 1) * 1024.0))


def _pool(n=POOL_SIZE):
    return [_row(crop_id=cid, bbox=bbox) for cid, bbox in map(_cell, range(n))]


def test_rating_order_is_the_registry_order():
    assert RATING_ORDER["preferred"] < RATING_ORDER["good"] \
        < RATING_ORDER["fallback"] < RATING_ORDER["unsuitable"]


def test_ground_key_is_crs_agnostic_for_the_same_ground():
    """D4: geo_identity is metre-based but CRS-scoped; the ground key
    normalises through one global equal-area CRS so a Slovenian and an
    Italian tile over the same karst collapse."""
    assert ground_key("EPSG:3794", BBOX_3794) == ground_key("EPSG:32633", BBOX_32633)


def test_ground_key_matches_the_rasterio_reference_reprojection():
    """The key reprojects through a cached transformer rather than
    rasterio.warp.transform_bounds, which costs 15 ms a call. It must give the
    same answer as the reference it replaces."""
    from rasterio.warp import transform_bounds

    from data.aerial.corpus.dedup import GROUND_KEY_CRS, _ground_bounds
    for crs, bbox in (("EPSG:3794", BBOX_3794), ("EPSG:32633", BBOX_32633)):
        reference = transform_bounds(crs, GROUND_KEY_CRS, *bbox)
        assert max(abs(a - b) for a, b in
                   zip(_ground_bounds(crs, bbox), reference)) < 1e-6


def test_geographic_dedup_scales_to_a_pilot_sized_pool():
    """Stage 1 is O(n) in key construction, so a pool of thousands must not
    cost minutes. Measured: rasterio.warp.transform_bounds per row took 73 s
    for this pool; the cached transformer takes well under a second."""
    rows = _pool()
    started = time.perf_counter()
    out = apply_geographic_dedup(rows, ratings=RATINGS)
    elapsed = time.perf_counter() - started
    assert len(out) == POOL_SIZE
    assert len({r.dedup_group for r in out}) == POOL_SIZE   # all distinct ground
    assert elapsed < 10.0, f"stage 1 took {elapsed:.1f}s for {POOL_SIZE} rows"


def test_ground_key_separates_ground_a_kilometre_apart():
    shifted = (BBOX_3794[0] + 2000.0, BBOX_3794[1],
               BBOX_3794[2] + 2000.0, BBOX_3794[3])
    assert ground_key("EPSG:3794", BBOX_3794) != ground_key("EPSG:3794", shifted)


def test_ground_snap_is_the_declared_value():
    assert GROUND_SNAP_M == 64.0


def test_first_wins_orders_by_rating_then_finer_gsd_then_id():
    a = _row(crop_id="dof050__epsg3794__450_98", native_gsd_m=0.5)
    b = _row(crop_id="dof050__epsg3794__451_98", native_gsd_m=0.25,
             bbox=(461_824.0, 100_352.0, 462_848.0, 101_376.0))
    assert first_wins_key(b, RATINGS) < first_wins_key(a, RATINGS)


def test_first_wins_key_is_total_over_rows_that_share_a_crop_id():
    """Two vintages of one cell share crop_id, rating AND native GSD. If the
    key ties there the survivor falls out of input order and the corpus stops
    being reproducible."""
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    assert a.crop_id == b.crop_id and a.native_gsd_m == b.native_gsd_m
    assert first_wins_key(a, RATINGS) != first_wins_key(b, RATINGS)


def test_identical_geo_identity_collapses_to_one_survivor():
    a = _row()
    b = dataclasses.replace(a, crop_id="dof050__epsg3794__450_98",
                            png_path="crops/other.png")
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len(out) == 2
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1


def test_two_vintages_of_the_same_ground_collapse():
    """Different dates give different geo_identity but the same ground; a
    quota on UNIQUE ground must not count both."""
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1


def test_the_preferred_product_wins():
    good = _row(crop_id="swissimage__epsg3794__450_98", source_id="ch_swisstopo",
                product_id="swissimage", native_gsd_m=0.1)
    preferred = _row()
    out = apply_geographic_dedup([good, preferred], ratings=RATINGS)
    survivor = [r for r in out if r.dedup_survivor][0]
    assert survivor.source_id == "si_dof"


def test_a_finer_native_gsd_breaks_a_rating_tie():
    coarse = _row(crop_id="dof050__epsg3794__450_98", native_gsd_m=0.5)
    fine = _row(crop_id="dof050__epsg3794__450_98", native_gsd_m=0.25,
                start=date(2021, 4, 1))
    out = apply_geographic_dedup([coarse, fine], ratings=RATINGS)
    survivor = [r for r in out if r.dedup_survivor][0]
    assert survivor.native_gsd_m == 0.25


def test_distinct_ground_stays_distinct():
    a = _row()
    b = _row(crop_id="dof050__epsg3794__460_98",
             bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len({r.dedup_group for r in out}) == 2
    assert all(r.dedup_survivor for r in out)


def test_rejected_rows_are_grouped_not_dropped():
    """Design §5 invariant 5: the rejection and its reason survive dedup."""
    a = _row()
    b = _row(crop_id="dof050__epsg3794__460_98",
             bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0),
             qc_status="reject", qc_reasons=("cloud",))
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len(out) == 2
    rejected = [r for r in out if r.qc_status == "reject"][0]
    assert rejected.qc_reasons == ("cloud",)
    assert rejected.dedup_group != ""


def test_dedup_is_independent_of_input_order():
    rows = [_row(start=date(2020, 6, 1)), _row(start=date(2023, 5, 4)),
            _row(crop_id="dof050__epsg3794__460_98",
                 bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))]
    forward = apply_geographic_dedup(rows, ratings=RATINGS)
    backward = apply_geographic_dedup(list(reversed(rows)), ratings=RATINGS)
    assert forward == backward


def test_every_row_gets_a_group():
    rows = [_row(), _row(crop_id="dof050__epsg3794__460_98",
                         bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))]
    out = apply_geographic_dedup(rows, ratings=RATINGS)
    assert all(r.dedup_group for r in out)


# ── the audit trail ───────────────────────────────────────────────────────────

def test_the_geographic_report_counts_rows_groups_and_survivors():
    """A dedup that only reports survivors cannot be audited: the shortfall a
    quota takes has to be readable off the report."""
    rows = [_row(start=date(2020, 6, 1)), _row(start=date(2023, 5, 4)),
            _row(crop_id="dof050__epsg3794__460_98",
                 bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))]
    out, report = geographic_dedup_with_report(rows, ratings=RATINGS)
    assert report.stage == "geographic"
    assert (report.rows, report.groups, report.survivors) == (3, 2, 2)
    assert report.removed_count == 1
    assert len(out) == 3


def test_the_geographic_report_names_every_removed_row_and_its_reason():
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    _, report = geographic_dedup_with_report([a, b], ratings=RATINGS)
    removed = report.removed[0]
    assert removed.crop_id == b.crop_id and removed.png_path == b.png_path
    assert removed.stage == "geographic"
    assert removed.reason == "ground_key"        # different date, same ground
    assert removed.dedup_group == a.crop_id


def test_the_geographic_report_distinguishes_the_two_keys():
    a = _row()
    b = dataclasses.replace(a, png_path="crops/other.png")
    _, report = geographic_dedup_with_report([a, b], ratings=RATINGS)
    # identical acquisition window as well as identical ground
    assert report.removed[0].reason == "geo_identity+ground_key"
    assert report.reason_counts == {"geo_identity+ground_key": 1}


def test_the_report_is_json_serialisable():
    import json
    rows = [_row(start=date(2020, 6, 1)), _row(start=date(2023, 5, 4))]
    _, report = geographic_dedup_with_report(rows, ratings=RATINGS)
    assert json.loads(json.dumps(report.as_dict()))["removed_count"] == 1


def test_a_report_with_nothing_removed_is_still_a_report():
    rows = [_row(), _row(crop_id="dof050__epsg3794__460_98",
                         bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))]
    _, report = geographic_dedup_with_report(rows, ratings=RATINGS)
    assert report.removed == () and report.removed_count == 0
    assert report.survivors == report.groups == 2


# ── stage 2: perceptual ───────────────────────────────────────────────────────
import io  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from data.aerial.corpus.dedup import (  # noqa: E402
    DEDUP_GAPS, EMBED_COSINE_THRESHOLD, PHASH_BANDS, PHASH_MAX_DISTANCE, cosine,
    dedup, dedup_with_report, default_embedding, hamming, phash_buckets,
    phash_for, png_loader,
)

M = 256


def _terrain(seed, size):
    """Aerial-like ground: fractal noise plus axis-aligned parcel edges.

    NOT the plan's smooth sinusoids. Measured: a pure sinusoid concentrates its
    DCT energy in a handful of coefficients, so JPEG q30 flips 26 of the 64
    pHash bits and the plan's own `test_phash_of_a_recompressed_copy_is_close`
    fails against its own implementation. Broad-spectrum content - which is
    what aerial imagery is - moves 0 to 4 bits under the same recompression.
    """
    rng = np.random.default_rng(seed)
    field = np.zeros((size, size))
    for octave in (4, 8, 16, 32, 64):
        coarse = rng.normal(0, 1, (octave, octave))
        field += np.asarray(Image.fromarray(coarse).resize((size, size),
                                                           Image.BILINEAR)) \
            * (64.0 / octave)
    field = 128 + 40 * (field - field.mean()) / (field.std() + 1e-9)
    for k in range(0, size, max(8, size // 12)):
        field[k:k + 2, :] += rng.uniform(-30, 30)
        field[:, k:k + 2] += rng.uniform(-30, 30)
    return np.clip(np.stack([field * 1.05, field, field * 0.92], axis=2),
                   0, 255).astype(np.uint8)


def _scene_a():
    return _terrain(1001, M)


def _scene_b():
    """Different ground AND different land cover - calm water against the
    parcelled farmland of `_scene_a`. Two crops of the SAME cover type are a
    much harder pair, and the population tests below measure that case."""
    return _near_uniform(2002, M, 2.5, (44, 58, 70))


def _jpeg(img, quality=30):
    buf = io.BytesIO()
    Image.fromarray(img, mode="RGB").save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    return np.asarray(Image.open(buf).convert("RGB"))


def _brighten(img, delta):
    return np.clip(img.astype(np.int16) + delta, 0, 255).astype(np.uint8)


def _resample_roundtrip(img):
    im = Image.fromarray(img, mode="RGB")
    half = im.resize((img.shape[1] // 2, img.shape[0] // 2), Image.BILINEAR)
    return np.asarray(half.resize(im.size, Image.BILINEAR))


def _deliveries(img):
    """The DUPLICATE class: one piece of ground delivered twice. Every one of
    these is the same crop and must merge."""
    return {"jpeg75": _jpeg(img, 75), "jpeg30": _jpeg(img, 30),
            "jpeg10": _jpeg(img, 10), "bright+4": _brighten(img, 4),
            "bright+12": _brighten(img, 12), "shift1px": np.roll(img, 1, axis=1),
            "shift4px": np.roll(img, 4, axis=1),
            "resample2x": _resample_roundtrip(img)}


def _near_uniform(seed, size, amp, base):
    """Near-featureless cover - dense canopy, calm water, bare field, snow -
    on DIFFERENT ground. The class most at risk of being over-merged."""
    rng = np.random.default_rng(seed)
    fine = rng.normal(0, 1, (size // 2, size // 2))
    fine = np.asarray(Image.fromarray(fine).resize((size, size), Image.BILINEAR))
    fine = amp * (fine - fine.mean()) / (fine.std() + 1e-9)
    return np.clip(np.stack([fine + base[0], fine + base[1], fine + base[2]],
                            axis=2), 0, 255).astype(np.uint8)


def test_hamming_counts_differing_bits():
    assert hamming(0b1011, 0b1001) == 1
    assert hamming(0, 0xFFFF_FFFF_FFFF_FFFF) == 64


def test_phash_of_a_recompressed_copy_is_close():
    assert hamming(phash_for(_scene_a()), phash_for(_jpeg(_scene_a()))) \
        <= PHASH_MAX_DISTANCE


def test_phash_of_a_different_scene_is_far():
    assert hamming(phash_for(_scene_a()), phash_for(_scene_b())) > PHASH_MAX_DISTANCE


def test_the_default_embedding_is_deterministic_and_unit_length():
    e1, e2 = default_embedding(_scene_a()), default_embedding(_scene_a())
    assert np.allclose(e1, e2)
    assert abs(float(np.linalg.norm(e1)) - 1.0) < 1e-9


def test_cosine_of_an_image_with_itself_is_one():
    e = default_embedding(_scene_a())
    assert abs(cosine(e, e) - 1.0) < 1e-9


def test_cosine_separates_two_different_scenes():
    assert cosine(default_embedding(_scene_a()),
                  default_embedding(_scene_b())) < EMBED_COSINE_THRESHOLD


def test_phash_buckets_put_every_hash_in_one_bucket_per_band():
    buckets = phash_buckets({"a": 0, "b": (1 << 63) | 5})
    assert sum(len(v) for v in buckets.values()) == 2 * PHASH_BANDS


# ── the thresholds, against both measured classes ─────────────────────────────

def test_phash_threshold_separates_duplicates_from_distinct_ground():
    """PHASH_MAX_DISTANCE must sit in the measured gap between one piece of
    ground delivered twice and two pieces of ground that merely look alike."""
    fields = [_terrain(3000 + i, M * 2) for i in range(4)]
    windows = [f[0:M, 0:M] for f in fields]
    neighbours = [f[M:2 * M, M:2 * M] for f in fields]

    duplicate = [hamming(phash_for(w), phash_for(d))
                 for w in windows for d in _deliveries(w).values()]
    distinct = [hamming(phash_for(a), phash_for(b))
                for a, b in zip(windows, neighbours)]
    distinct += [hamming(phash_for(windows[i]), phash_for(windows[j]))
                 for i in range(len(windows)) for j in range(i + 1, len(windows))]
    # the hard class: different ground, near-featureless cover
    for amp, base in ((6.0, (52, 74, 40)), (2.5, (44, 58, 70)),
                      (9.0, (146, 132, 108)), (3.0, (232, 234, 238))):
        cover = [_near_uniform(4000 + i, M, amp, base) for i in range(3)]
        distinct += [hamming(phash_for(cover[i]), phash_for(cover[j]))
                     for i in range(3) for j in range(i + 1, 3)]

    assert max(duplicate) <= PHASH_MAX_DISTANCE, f"worst duplicate {max(duplicate)}"
    assert min(distinct) > PHASH_MAX_DISTANCE, f"closest distinct {min(distinct)}"
    # the margin, in bits of 64, is what makes this threshold defensible
    assert min(distinct) - max(duplicate) >= 16


def _duplicate_cosines():
    fields = [_terrain(3000 + i, M * 2) for i in range(4)]
    windows = [f[0:M, 0:M] for f in fields]
    return [cosine(default_embedding(w), default_embedding(d))
            for w in windows for d in _deliveries(w).values()]


def _distinct_cosines():
    scenes = [_terrain(1000 + i, M) for i in range(8)]
    out = [cosine(default_embedding(scenes[i]), default_embedding(scenes[j]))
           for i in range(8) for j in range(i + 1, 8)]
    for amp, base in ((6.0, (52, 74, 40)), (2.5, (44, 58, 70))):
        cover = [_near_uniform(4000 + i, M, amp, base) for i in range(3)]
        out += [cosine(default_embedding(cover[i]), default_embedding(cover[j]))
                for i in range(3) for j in range(i + 1, 3)]
    return out


def test_the_cosine_gate_never_vetoes_a_phash_confirmed_duplicate():
    """What the threshold IS derived from: the measured duplicate floor. Every
    delivery of one piece of ground must clear it with margin, because a veto
    here undoes a merge pHash already got right."""
    duplicate = _duplicate_cosines()
    assert min(duplicate) > EMBED_COSINE_THRESHOLD, \
        f"worst duplicate cosine {min(duplicate):.4f} is below the threshold"
    margin = (min(duplicate) - EMBED_COSINE_THRESHOLD) / EMBED_COSINE_THRESHOLD
    assert margin > 0.05, f"only {margin:.1%} of margin under the duplicate floor"


def test_the_two_cosine_populations_overlap_and_that_is_declared():
    """The finding, reported as a measurement rather than hidden behind a
    threshold: DISTINCT ground scores ABOVE the duplicate class's floor, so no
    cosine threshold admits every duplicate and rejects every distinct pair.
    Worst measured case is near-uniform cover - two different calm-water or
    dense-canopy crops - at cosine ~1.0. pHash is what actually separates
    these, and the overlap is declared in DEDUP_GAPS."""
    duplicate, distinct = _duplicate_cosines(), _distinct_cosines()
    assert max(distinct) > min(duplicate), (
        f"distinct max {max(distinct):.4f} vs duplicate min {min(duplicate):.4f}")
    assert max(distinct) > EMBED_COSINE_THRESHOLD
    assert any("near-uniform" in gap.lower() for gap in DEDUP_GAPS)
    assert any("overlap" in gap.lower() for gap in DEDUP_GAPS)


def test_no_distinct_pair_reaches_the_cosine_gate_at_all():
    """Which is why the overlap above is survivable: the pHash pre-filter is
    the discriminator, and in measurement it admits no distinct pair."""
    scenes = [_terrain(1000 + i, M) for i in range(8)]
    pairs = [hamming(phash_for(scenes[i]), phash_for(scenes[j]))
             for i in range(8) for j in range(i + 1, 8)]
    for amp, base in ((6.0, (52, 74, 40)), (2.5, (44, 58, 70))):
        cover = [_near_uniform(4000 + i, M, amp, base) for i in range(3)]
        pairs += [hamming(phash_for(cover[i]), phash_for(cover[j]))
                  for i in range(3) for j in range(i + 1, 3)]
    assert min(pairs) > PHASH_MAX_DISTANCE, f"closest distinct pair {min(pairs)} bits"


def test_the_declared_gaps_are_not_empty():
    assert len(DEDUP_GAPS) >= 3
    assert all(isinstance(gap, str) and len(gap) > 40 for gap in DEDUP_GAPS)


# ── the stage, end to end ─────────────────────────────────────────────────────

def _pair_on_different_ground(img_a, img_b):
    """Two crops far enough apart that stage 1 cannot merge them, so only the
    perceptual stage can."""
    a = _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794)
    b = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    return [a, b], {a.png_path: img_a, b.png_path: img_b}


def test_a_recompressed_copy_of_distant_ground_is_a_perceptual_duplicate():
    rows, images = _pair_on_different_ground(_scene_a(), _jpeg(_scene_a()))
    out = dedup(rows, ratings=RATINGS, image_loader=lambda r: images[r.png_path])
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1


def test_two_different_scenes_stay_separate():
    rows, images = _pair_on_different_ground(_scene_a(), _scene_b())
    out = dedup(rows, ratings=RATINGS, image_loader=lambda r: images[r.png_path])
    assert len({r.dedup_group for r in out}) == 2
    assert all(r.dedup_survivor for r in out)


def test_perceptual_merging_keeps_the_better_rated_survivor():
    a = _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794)
    b = _row(crop_id="swissimage__epsg3794__700_98", source_id="ch_swisstopo",
             product_id="swissimage",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _jpeg(_scene_a())}
    out = dedup([b, a], ratings=RATINGS, image_loader=lambda r: images[r.png_path])
    survivor = [r for r in out if r.dedup_survivor][0]
    assert survivor.source_id == "si_dof"


def test_both_stages_run_and_every_row_survives_as_a_row():
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    c = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _scene_a(),
              c.png_path: _scene_b()}
    out = dedup([a, b, c], ratings=RATINGS,
                image_loader=lambda r: images[r.png_path])
    assert len(out) == 3
    assert sum(r.dedup_survivor for r in out) == 2   # one geographic pair + one
    assert all(r.dedup_group for r in out)


def test_perceptual_dedup_is_order_independent():
    a = _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794)
    b = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _jpeg(_scene_a())}
    loader = lambda r: images[r.png_path]      # noqa: E731
    assert dedup([a, b], ratings=RATINGS, image_loader=loader) == \
        dedup([b, a], ratings=RATINGS, image_loader=loader)


def test_a_non_survivor_of_stage_one_is_repointed_at_the_merged_survivor():
    """Stage 2 only ever compares stage-1 survivors, so a stage-1 non-survivor
    has to be carried across the merge rather than left pointing at a group
    that no longer wins."""
    a = _row(start=date(2020, 6, 1))                      # same ground as b
    b = _row(start=date(2023, 5, 4))
    c = _row(crop_id="swissimage__epsg3794__700_98", source_id="ch_swisstopo",
             product_id="swissimage",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _scene_a(),
              c.png_path: _jpeg(_scene_a())}
    out = dedup([a, b, c], ratings=RATINGS,
                image_loader=lambda r: images[r.png_path])
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1
    assert [r for r in out if r.dedup_survivor][0].source_id == "si_dof"


def test_png_loader_reads_a_crop_off_disk(tmp_path):
    row = _row()
    path = tmp_path / row.png_path
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(_scene_a(), mode="RGB").save(path)
    assert np.array_equal(png_loader(tmp_path)(row), _scene_a())


# ── the audit trail and the cost ──────────────────────────────────────────────

def test_the_perceptual_report_names_what_it_merged_and_why():
    rows, images = _pair_on_different_ground(_scene_a(), _jpeg(_scene_a()))
    out, report = dedup_with_report(rows, ratings=RATINGS,
                                    image_loader=lambda r: images[r.png_path])
    assert report.geographic.removed_count == 0
    assert report.perceptual.stage == "perceptual"
    assert report.perceptual.removed_count == 1
    assert report.perceptual.removed[0].reason == "phash+embedding"
    assert report.total_removed == 1
    assert len(out) == 2


def test_the_full_report_is_json_serialisable_and_counts_both_stages():
    import json
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    c = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _scene_a(),
              c.png_path: _jpeg(_scene_a())}
    _, report = dedup_with_report([a, b, c], ratings=RATINGS,
                                  image_loader=lambda r: images[r.png_path])
    blob = json.loads(json.dumps(report.as_dict()))
    assert blob["geographic"]["removed_count"] == 1
    assert blob["perceptual"]["removed_count"] == 1
    assert blob["total_removed"] == 2
    assert blob["perceptual"]["pairs_compared"] >= 1


def _tile(seed, size=64):
    """A cheap, jpeg-robust, distinct-per-seed crop for the scaling pool."""
    rng = np.random.default_rng(seed)
    coarse = rng.normal(128, 40, (16, 16))
    up = np.asarray(Image.fromarray(coarse).resize((size, size), Image.BILINEAR))
    return np.clip(np.stack([up * 1.05, up, up * 0.92], axis=2),
                   0, 255).astype(np.uint8)


def test_perceptual_dedup_is_tractable_on_a_pilot_sized_pool():
    """The complexity claim, measured. All-pairs embedding at this size is
    12.5 M comparisons; multi-index pHash bucketing must compare a tiny
    fraction of that and still find every planted duplicate."""
    rows = _pool()
    images = {r.png_path: _tile(i) for i, r in enumerate(rows)}
    planted = 50
    for i in range(planted):                       # plant known duplicates
        images[rows[i].png_path] = _jpeg(_tile(POOL_SIZE // 2 + i), 30)

    embed_calls = []

    def counting_embed(rgb):
        embed_calls.append(1)
        return default_embedding(rgb)

    started = time.perf_counter()
    out, report = dedup_with_report(rows, ratings=RATINGS,
                                    image_loader=lambda r: images[r.png_path],
                                    embed=counting_embed)
    elapsed = time.perf_counter() - started

    all_pairs = POOL_SIZE * (POOL_SIZE - 1) // 2
    assert report.perceptual.pairs_compared < all_pairs / 100, (
        f"compared {report.perceptual.pairs_compared} of {all_pairs} pairs")
    assert report.perceptual.removed_count == planted, (
        f"planted {planted}, merged {report.perceptual.removed_count}")
    assert len(out) == POOL_SIZE
    assert len(embed_calls) == report.perceptual.embeddings_computed
    assert elapsed < 60.0, f"both stages took {elapsed:.1f}s"
    print(f"\n{POOL_SIZE} crops: pairs_compared="
          f"{report.perceptual.pairs_compared} of {all_pairs} all-pairs "
          f"({100 * report.perceptual.pairs_compared / all_pairs:.4f}%), "
          f"embeddings={report.perceptual.embeddings_computed}, "
          f"{elapsed:.1f}s")
