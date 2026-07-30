"""The boundary between the ingest half of the corpus pipeline and the
selection half. `CropCandidate` is frozen by the ingest plan; this module
pins its field set so that drift there fails here, loudly, instead of
silently mis-selecting crops.

    python -m pytest data/aerial/tests/test_corpus_contract.py -v
"""
from __future__ import annotations

import dataclasses

import pytest

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.corpus.lattice import CROP_SIZE_M, crop_bbox_from_id
from data.aerial.tests.corpus_factory import (
    EXPECTED_CANDIDATE_FIELDS, make_candidate, make_pool,
)


def test_candidate_has_exactly_the_agreed_fields():
    actual = tuple(f.name for f in dataclasses.fields(CropCandidate))
    assert actual == EXPECTED_CANDIDATE_FIELDS


def test_candidate_is_frozen():
    """A candidate that later stages can mutate is a candidate whose labels
    and QC verdict cannot be trusted at packaging time."""
    c = make_candidate()
    assert dataclasses.is_dataclass(c)
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.quality_score = 1.0


def test_factory_pool_is_deterministic_and_separated():
    a = make_pool(9)
    b = make_pool(9)
    assert [c.crop_id for c in a] == [c.crop_id for c in b]
    assert len({c.crop_id for c in a}) == 9
    # Default 3072 m step keeps the pool clear of the 2 km separation cap.
    lons = sorted(c.centroid_lonlat[0] for c in a)
    assert lons[1] - lons[0] > 0.0


def test_factory_candidates_survive_the_candidate_validator():
    """The factory is the ONE construction site for candidates in this half of
    the pipeline, so it must produce rows the ingest half's own validator
    accepts - a lattice-shaped crop id whose bbox agrees with it."""
    for c in make_pool(6, step=1_024.0):
        assert crop_bbox_from_id(c.crop_id) == c.bbox
        assert c.bbox[2] - c.bbox[0] == CROP_SIZE_M


def test_factory_step_is_snapped_to_whole_crop_cells():
    """Crops live on a 1024 m lattice, so a requested step is realised as a
    whole number of cells. A step below one cell would collide two crops onto
    one lattice square and silently shrink the pool."""
    pool = make_pool(3, step=3_000.0)
    xs = [c.bbox[0] for c in pool]
    assert xs[1] - xs[0] == 3 * CROP_SIZE_M
    tight = make_pool(3, step=500.0)
    txs = [c.bbox[0] for c in tight]
    assert txs[1] - txs[0] == CROP_SIZE_M
    assert len({c.crop_id for c in tight}) == 3
