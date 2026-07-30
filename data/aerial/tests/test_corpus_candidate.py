"""CropCandidate: the ingest -> selection boundary record.

    python -m pytest data/aerial/tests/test_corpus_candidate.py -v
"""
from __future__ import annotations

import dataclasses
from datetime import date

import pyarrow.parquet as pq
import pytest

from data.aerial.corpus.candidate import (
    BLOCKS, CANDIDATE_SCHEMA, CandidateError, CropCandidate,
    MissingRefetchRecordError, read_parquet, to_table, write_parquet,
)
from data.aerial.types import Provenance


def _prov(**over):
    kw = dict(source_id="si_dof", product_id="dof050", route_id="gurs_wms",
              tile_id="D0510", native_window=(0, 0, 2048, 2048), level=None,
              transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0), crs="EPSG:3794",
              source_file_sha256="b" * 64, licence_ref="si_gurs_ccby40@2026-07-29",
              route_rendered=True, delivered_gsd_m=0.5)
    kw.update(over)
    return Provenance(**kw)


def _candidate(**over):
    kw = dict(
        crop_id="dof050__epsg3794__450_98", source_id="si_dof", product_id="dof050",
        route_id="gurs_wms", tile_id="D0510", block="si_neighbours",
        provider="GURS", survey_id="dof050:SI-osrednjeslovenska:2023",
        admin_region="SI-osrednjeslovenska",
        crs="EPSG:3794", bbox=(460_800.0, 100_352.0, 461_824.0, 101_376.0),
        centroid_lonlat=(14.5, 46.05), spatial_cell_id="epsg3794_10000_46_10",
        split_block_id="epsg3794_20000_23_5", geo_identity="a" * 64,
        canonical_crop_hash="c" * 64, native_gsd_m=0.5, delivered_gsd_m=0.5,
        acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
        acquired_precision="day", valid_fraction=1.0, qc_status="pass",
        qc_reasons=(), quality_score=0.82, dedup_group="g1", dedup_survivor=True,
        png_path="crops/si_neighbours/epsg3794_20000_23_5/dof050__epsg3794__450_98.png",
        provenance=_prov(), licence_ref="si_gurs_ccby40@2026-07-29", route_rendered=True)
    kw.update(over)
    return CropCandidate(**kw)


def test_the_field_list_is_exactly_the_agreed_boundary_interface():
    """The selection plan is written against this list. Any drift is a
    breaking change to a frozen interface, so it is pinned by name and order."""
    assert [f.name for f in dataclasses.fields(CropCandidate)] == [
        "crop_id", "source_id", "product_id", "route_id", "tile_id", "block",
        "provider", "survey_id", "admin_region", "crs", "bbox", "centroid_lonlat",
        "spatial_cell_id", "split_block_id", "geo_identity", "canonical_crop_hash",
        "native_gsd_m", "delivered_gsd_m", "acquired_start", "acquired_end",
        "acquired_precision", "valid_fraction", "qc_status", "qc_reasons",
        "quality_score", "dedup_group", "dedup_survivor", "png_path",
        "provenance", "licence_ref", "route_rendered",
    ]


def test_the_parquet_schema_covers_every_field():
    assert [f.name for f in CANDIDATE_SCHEMA] == [
        f.name for f in dataclasses.fields(CropCandidate)]


def test_a_valid_candidate_is_accepted():
    c = _candidate()
    assert c.qc_status == "pass" and c.block in BLOCKS


def test_bbox_must_agree_with_the_crop_id():
    """crop_id encodes the lattice cell; a bbox that disagrees means the row
    was assembled by hand and its footprint cannot be trusted."""
    with pytest.raises(CandidateError, match="bbox"):
        _candidate(bbox=(0.0, 0.0, 1024.0, 1024.0))


def test_crs_must_agree_with_the_crop_id():
    with pytest.raises(CandidateError, match="crs"):
        _candidate(crs="EPSG:25832")


def test_reject_requires_at_least_one_reason():
    with pytest.raises(CandidateError, match="qc_reasons"):
        _candidate(qc_status="reject", qc_reasons=())


def test_pass_forbids_reasons():
    with pytest.raises(CandidateError, match="qc_reasons"):
        _candidate(qc_status="pass", qc_reasons=("cloud",))


def test_unknown_qc_status_is_refused():
    with pytest.raises(CandidateError, match="qc_status"):
        _candidate(qc_status="maybe", qc_reasons=())


def test_unknown_block_is_refused():
    with pytest.raises(CandidateError, match="block"):
        _candidate(block="antarctica")


def test_valid_fraction_below_the_resample_minimum_is_refused():
    """Design §5 invariant 3: such a crop is rejected during fetch and never
    becomes a candidate at all — a row carrying one is a pipeline bug."""
    with pytest.raises(CandidateError, match="valid_fraction"):
        _candidate(valid_fraction=0.4, qc_status="reject", qc_reasons=("missing_pixels",))


def test_native_gsd_coarser_than_one_metre_is_refused():
    with pytest.raises(CandidateError, match="native_gsd_m"):
        _candidate(native_gsd_m=2.0)


def test_upsampling_is_refused():
    """delivered finer than native is only permitted when native is itself
    finer than the 1.0 m admission floor (parent §4)."""
    with pytest.raises(CandidateError, match="upsampl"):
        _candidate(native_gsd_m=1.0, delivered_gsd_m=0.5)


def test_delivered_finer_than_native_is_allowed_below_the_floor():
    c = _candidate(native_gsd_m=0.5, delivered_gsd_m=0.3)
    assert c.delivered_gsd_m == 0.3


def test_a_candidate_without_a_refetch_record_is_a_bug():
    with pytest.raises(MissingRefetchRecordError, match="tile_id"):
        _candidate(provenance=_prov(tile_id=""))
    with pytest.raises(MissingRefetchRecordError, match="licence_ref"):
        _candidate(provenance=_prov(licence_ref=""))
    with pytest.raises(MissingRefetchRecordError, match="native_window"):
        _candidate(provenance=_prov(native_window=(0, 0)))
    with pytest.raises(MissingRefetchRecordError, match="transform"):
        _candidate(provenance=_prov(transform=(1.0, 0.0, 0.0)))


def test_licence_ref_must_be_snapshot_pinned():
    with pytest.raises(CandidateError, match="licence_ref"):
        _candidate(licence_ref="si_gurs_ccby40")


def test_quality_score_must_be_a_unit_interval():
    with pytest.raises(CandidateError, match="quality_score"):
        _candidate(quality_score=1.5)


def test_acquired_precision_must_be_known():
    with pytest.raises(CandidateError, match="acquired_precision"):
        _candidate(acquired_precision="fortnight")


def test_parquet_round_trip_preserves_every_field(tmp_path):
    rows = (_candidate(),
            _candidate(crop_id="dof050__epsg3794__451_98",
                       bbox=(461_824.0, 100_352.0, 462_848.0, 101_376.0),
                       qc_status="reject", qc_reasons=("cloud", "haze"),
                       quality_score=0.0, dedup_survivor=False,
                       acquired_start=None, acquired_end=None,
                       acquired_precision="year",
                       png_path="crops/si_neighbours/epsg3794_20000_23_5/"
                                "dof050__epsg3794__451_98.png"))
    path = write_parquet(rows, tmp_path / "candidates.parquet")
    assert read_parquet(path) == rows


def test_the_written_table_uses_the_declared_schema(tmp_path):
    path = write_parquet((_candidate(),), tmp_path / "c.parquet")
    assert pq.read_table(path).schema.equals(CANDIDATE_SCHEMA)


def test_to_table_row_count_matches_input():
    table = to_table((_candidate(), _candidate(crop_id="dof050__epsg3794__451_98",
                                               bbox=(461_824.0, 100_352.0,
                                                     462_848.0, 101_376.0))))
    assert table.num_rows == 2
