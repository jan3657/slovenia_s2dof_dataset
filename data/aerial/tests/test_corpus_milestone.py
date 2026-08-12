"""What makes a packaged corpus a finished milestone.

Every invariant is exercised on both sides: a corpus that satisfies it, and one
that misses it by the smallest amount that should still fail. A validator whose
failing case is a wild violation proves only that it is not inert.

    python -m pytest data/aerial/tests/test_corpus_milestone.py -v
"""
from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from data.aerial.corpus.milestone import (
    MAX_SOURCE_SHARE, QUOTA_TOLERANCE, check_built_quota, check_crop_count,
    check_dedup, check_delivered_gsd, check_quota_units, check_rights_gate,
    check_shard_digests, check_source_share, check_split_buffer,
    complete_document, validate,
)
from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES
from data.aerial.corpus.splits import BUFFER_M

# The six units in their design proportions, as whole crops out of 100. This is
# the mix a passing corpus has; every failing case below is a perturbation of it.
_MIX = {"built": 36, "agriculture": 22, "forest": 18,
        "rural_village": 15, "water": 5, "mountain": 4}

# A representative scene family for each quota unit, taken from the ten
# QUOTA_UNIT_OF actually knows. Five of the six units share a name with a
# family; `built` is the one that does not, being the fold of dense_urban,
# suburban, industrial, transport and construction.
_FAMILY_OF = {"built": "dense_urban", "agriculture": "agriculture",
              "forest": "forest", "rural_village": "rural_village",
              "water": "water", "mountain": "mountain"}


def _rows(mix=None, *, source_id="us_naip", gsd=1.0):
    """One row per crop, in the given unit mix, all distinct ground."""
    mix = mix or _MIX
    rows, n = [], 0
    for unit, count in mix.items():
        for _ in range(count):
            rows.append({
                "crop_id": f"c{n:05d}", "source_id": source_id,
                # `family` is what packaging actually writes - one of parent
                # SS7's ten scene families, which QUOTA_UNIT_OF folds into the
                # six quota units. A fixture that wrote the unit directly would
                # pass while production scored every built crop as
                # unclassified, which is exactly what happened.
                "product_id": "p", "family": _FAMILY_OF[unit],
                "delivered_gsd_m": gsd,
                "geo_identity": f"geo{n:05d}",
                "canonical_crop_hash": f"hash{n:05d}",
                "png_path": f"crops/c{n:05d}.png",
                "licence_ref": "lic@2026-07-29",
            })
            n += 1
    return rows


# --- crop count ------------------------------------------------------------
def test_reaching_the_target_passes_and_falling_short_reports_the_gap():
    assert check_crop_count(_rows(), 100).ok
    short = check_crop_count(_rows(), 120)
    assert not short.ok
    assert short.metrics["shortfall"] == 20


# --- quota -----------------------------------------------------------------
def test_the_design_mix_satisfies_every_quota_unit():
    result = check_quota_units(_rows())
    assert result.ok, result.detail
    assert check_built_quota(_rows()).ok


def test_a_corpus_short_on_built_fails_even_when_it_hits_the_crop_count():
    """The failure mode a scale-up is most likely to produce: the right number
    of crops, reached by taking whatever was cheap to fetch."""
    starved = dict(_MIX, built=20, agriculture=38)
    assert sum(starved.values()) == 100
    result = check_built_quota(_rows(starved))
    assert not result.ok
    assert result.metrics["share"] == pytest.approx(0.20)
    assert not check_quota_units(_rows(starved)).ok


def test_a_unit_inside_tolerance_still_passes():
    """The allocator works in whole crops against fractional targets, so an
    exact hit is not achievable at any size and the tolerance is not slack.

    Scaled to 10,000 crops: at 100 the granularity of a single crop is 1%,
    which is coarser than the tolerance itself, so "just inside" cannot be
    expressed there at all.
    """
    scaled = {unit: count * 100 for unit, count in _MIX.items()}
    target = float(QUOTA_FAMILY_SHARES["built"])
    total = sum(scaled.values())
    inside = int((target - QUOTA_TOLERANCE / 2) * total)
    nudged = dict(scaled, built=inside,
                  agriculture=scaled["agriculture"] + (scaled["built"] - inside))
    result = check_built_quota(_rows(nudged))
    assert result.ok, result.detail
    assert result.metrics["share"] < target          # genuinely below target
    assert result.metrics["share"] > target - QUOTA_TOLERANCE


# --- source share ----------------------------------------------------------
def test_one_source_over_the_cap_fails_however_good_the_mix():
    rows = _rows()                      # every row is us_naip
    result = check_source_share(rows)
    assert not result.ok
    assert result.metrics["naip_share"] == 1.0


def test_a_source_exactly_at_the_cap_passes():
    rows = _rows()
    half = int(len(rows) * MAX_SOURCE_SHARE)
    for row in rows[half:]:
        row["source_id"] = "es_pnoa"
    assert check_source_share(rows).ok


def test_the_cap_is_not_hardcoded_to_naip():
    """A cap that only watches the source dominating today would not notice a
    different one dominating tomorrow."""
    rows = _rows(source_id="es_pnoa")
    result = check_source_share(rows)
    assert not result.ok
    assert "es_pnoa" in result.metrics["over"]


# --- split buffer ----------------------------------------------------------
def _splits(tmp_path, distance):
    (tmp_path / "splits.json").write_text(
        json.dumps({"min_inter_split_distance_m": distance}))
    return tmp_path


def test_splits_beyond_the_buffer_pass(tmp_path):
    assert check_split_buffer(_splits(tmp_path, BUFFER_M + 1)).ok


def test_splits_inside_the_buffer_fail(tmp_path):
    """The check that did not exist: the number was measured into the manifest
    and never compared to anything."""
    result = check_split_buffer(_splits(tmp_path, BUFFER_M - 1))
    assert not result.ok
    assert result.metrics["required_m"] == BUFFER_M


def test_an_unmeasurable_distance_is_a_pass_and_says_so(tmp_path):
    """`null` means no cross-split pair came near the buffer at all, which is
    the strongest possible result - not a missing measurement to treat as 0."""
    result = check_split_buffer(_splits(tmp_path, None))
    assert result.ok
    assert result.metrics["min_inter_split_distance_m"] is None


# --- GSD -------------------------------------------------------------------
def test_a_crop_coarser_than_canonical_fails():
    assert check_delivered_gsd(_rows(gsd=1.0)).ok
    result = check_delivered_gsd(_rows(gsd=2.0))
    assert not result.ok
    assert result.metrics["violation_count"] == 100


# --- rights ----------------------------------------------------------------
def test_a_refused_product_fails_the_rights_invariant(tmp_path):
    (tmp_path / "gate.json").write_text(json.dumps(
        {"uses": ["train_research"],
         "products": [{"source_id": "a", "product_id": "b", "ok": True}]}))
    assert check_rights_gate(tmp_path).ok
    (tmp_path / "gate.json").write_text(json.dumps(
        {"uses": ["train_research"],
         "products": [{"source_id": "a", "product_id": "b", "ok": False}]}))
    assert not check_rights_gate(tmp_path).ok


def test_a_gate_naming_no_uses_fails(tmp_path):
    """An empty `uses` means nothing was actually demanded of the licences."""
    (tmp_path / "gate.json").write_text(json.dumps({"uses": [], "products": []}))
    assert not check_rights_gate(tmp_path).ok


# --- dedup -----------------------------------------------------------------
def test_repeated_ground_and_repeated_pixels_both_fail():
    assert check_dedup(_rows()).ok

    same_ground = _rows()
    same_ground[1]["geo_identity"] = same_ground[0]["geo_identity"]
    assert not check_dedup(same_ground).ok

    same_pixels = _rows()
    same_pixels[1]["canonical_crop_hash"] = same_pixels[0]["canonical_crop_hash"]
    result = check_dedup(same_pixels)
    assert not result.ok
    assert "canonical_crop_hash" in result.metrics["duplicate_examples"]


# --- shards ----------------------------------------------------------------
def _shard(tmp_path, payload=b"shard-bytes", corrupt=False):
    shards = tmp_path / "shards"
    shards.mkdir(exist_ok=True)
    (shards / "crops-00000.tar").write_bytes(payload)
    digest = hashlib.sha256(b"different" if corrupt else payload).hexdigest()
    (tmp_path / "shards.json").write_text(json.dumps(
        {"shard_size": 1, "shards": [{"name": "crops-00000.tar",
                                      "sha256": digest,
                                      "bytes": len(payload), "crops": 1}]}))
    return tmp_path


def test_shard_digests_are_verified_against_the_bytes_on_disk(tmp_path):
    assert check_shard_digests(_shard(tmp_path)).ok
    assert not check_shard_digests(_shard(tmp_path, corrupt=True)).ok


def test_a_missing_shard_is_a_failure_not_an_empty_pass(tmp_path):
    _shard(tmp_path)
    (tmp_path / "shards" / "crops-00000.tar").unlink()
    result = check_shard_digests(tmp_path)
    assert not result.ok
    assert "missing" in result.metrics["bad"][0]


# --- the whole thing -------------------------------------------------------
def _package(tmp_path, rows):
    """A package directory with every document `validate` reads."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), tmp_path / "metadata.parquet")
    (tmp_path / "splits.json").write_text(
        json.dumps({"min_inter_split_distance_m": BUFFER_M + 500}))
    (tmp_path / "gate.json").write_text(json.dumps(
        {"uses": ["train_research"],
         "products": [{"source_id": "us_naip", "product_id": "p", "ok": True}]}))
    (tmp_path / "build.json").write_text(json.dumps(
        {"build_profile": "private_research", "distributable": False}))
    _shard(tmp_path)
    return tmp_path


def _balanced(n=100):
    rows = _rows()
    half = int(len(rows) * MAX_SOURCE_SHARE)
    for row in rows[half:]:
        row["source_id"] = "es_pnoa"
    return rows


def test_a_conforming_package_validates_and_records_its_build_command(tmp_path):
    package = _package(tmp_path / "pkg", _balanced())
    result = validate(package, name="50k", target=100)
    assert result.ok, [i.detail for i in result.failures]

    doc = complete_document(result, package_dir=package,
                            build_command="python scripts/smoke_build.py --x")
    assert doc["ok"] and doc["shipped"] == 100
    assert doc["build_command"].startswith("python ")
    assert {i["name"] for i in doc["invariants"]} >= {
        "crop_count", "built_quota", "source_share", "split_buffer",
        "delivered_gsd", "rights_gate", "deduplicated", "shard_digests"}


def test_one_bad_invariant_fails_the_whole_milestone(tmp_path):
    """Milestones do not partially pass: the document is the claim that every
    invariant held."""
    rows = _balanced()
    rows[0]["delivered_gsd_m"] = 4.0
    package = _package(tmp_path / "pkg", rows)
    result = validate(package, name="50k", target=100)
    assert not result.ok
    assert [i.name for i in result.failures] == ["delivered_gsd"]
