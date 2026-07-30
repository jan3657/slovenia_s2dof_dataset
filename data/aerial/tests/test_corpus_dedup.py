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
