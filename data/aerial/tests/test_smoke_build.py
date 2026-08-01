"""Smoke build diagnostics and calibration tests.

    python -m pytest data/aerial/tests/test_smoke_build.py -v
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from PIL import Image

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.types import Provenance


def _prov(source_id="si_dof", product_id="dof050"):
    return Provenance(
        source_id=source_id,
        product_id=product_id,
        route_id="r",
        tile_id="t",
        native_window=(0, 0, 2048, 2048),
        level=None,
        transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0),
        crs="EPSG:3794",
        source_file_sha256=None,
        licence_ref="lic@2026-07-29",
        route_rendered=False,
        delivered_gsd_m=0.5,
    )


def _row(
    crop_id="dof050__epsg3794__450_98",
    bbox=(460_800.0, 100_352.0, 461_824.0, 101_376.0),
    crs="EPSG:3794",
    source_id="si_dof",
    product_id="dof050",
    native_gsd_m=0.5,
    start=date(2023, 5, 4),
    qc_status="pass",
    qc_reasons=(),
    png_path=None,
    survey_id="s",
):
    """Create a test CropCandidate."""
    return CropCandidate(
        crop_id=crop_id,
        source_id=source_id,
        product_id=product_id,
        route_id="r",
        tile_id="t",
        block="si_neighbours",
        provider="GURS",
        survey_id=survey_id,
        admin_region="SI-osrednjeslovenska",
        crs=crs,
        bbox=bbox,
        centroid_lonlat=(14.5, 46.05),
        spatial_cell_id="epsg3794_10000_46_10",
        split_block_id="epsg3794_20000_23_5",
        geo_identity=f"{crs}|{bbox}|{start}",
        canonical_crop_hash="c" * 64,
        native_gsd_m=native_gsd_m,
        delivered_gsd_m=native_gsd_m,
        acquired_start=start,
        acquired_end=start,
        acquired_precision="day",
        valid_fraction=1.0,
        qc_status=qc_status,
        qc_reasons=qc_reasons,
        quality_score=0.5 if qc_status == "pass" else 0.0,
        dedup_group="",
        dedup_survivor=False,
        png_path=png_path or f"crops/{crop_id}_{start.isoformat()}.png",
        provenance=_prov(source_id, product_id),
        licence_ref="lic@2026-07-29",
        route_rendered=False,
    )


def _tile(i):
    """Create a simple test RGB tile for image i."""
    import numpy as np

    # Create distinct tiles so pHash distinguishes them
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    # Vary by index to create different patterns
    arr[:, :, 0] = (i * 23) % 256
    arr[:, :, 1] = (i * 17) % 256
    arr[:, :, 2] = (i * 31) % 256
    return arr


def _passing_candidates(tmp_path: Path, n: int = 40):
    """Create n passing candidates with real PNG files on disk."""
    rows = []
    for i in range(n):
        col, r = 400 + i % 20, 100 + i // 20
        crop_id = f"dof050__epsg3794__{col}_{r}"
        bbox = (col * 1024.0, r * 1024.0, (col + 1) * 1024.0, (r + 1) * 1024.0)
        # Vary source_id so we get both same-source and cross-source pairs
        source_id = "si_dof" if i % 2 == 0 else "ch_swisstopo"
        row = _row(crop_id=crop_id, bbox=bbox, source_id=source_id)
        rows.append(row)
        # Write the PNG file
        path = tmp_path / row.png_path
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(_tile(i), mode="RGB").save(path)
    return rows


def test_calibration_pair_count_is_bounded_by_the_sample(tmp_path):
    """All-pairs is 31bn at 250k. The sample is what keeps it finite.

    Also asserts the seed reproduces the same sample, because a calibration
    number nobody can reproduce is not a measurement.
    """
    from scripts.smoke_build import dedup_measurements

    rows = _passing_candidates(tmp_path, n=40)

    a: dict = {}
    dedup_measurements(rows, tmp_path, a, sample=10, seed=7)
    b: dict = {}
    dedup_measurements(rows, tmp_path, b, sample=10, seed=7)

    assert a["dedup_measurement"]["crops_compared"] == 10
    assert a["dedup_measurement"]["phash_hamming"]["n"] == 10 * 9 // 2
    assert a["dedup_measurement"]["sample_seed"] == 7
    assert a["dedup_measurement"] == b["dedup_measurement"]
