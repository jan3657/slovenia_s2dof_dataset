"""Tests for the shared sidecar index.parquet contract (spec v4 §1/§13/§15)."""
import hashlib

import pandas as pd
import pytest

from data.sidecars import contract


def _rows(**overrides):
    base = {
        "crop_id": ["a", "b", "c"],
        "status": ["usable", "rejected", "missing"],
        "reason": ["", "decode_error", "no_source_record"],
        "version": ["dem_v1.0"] * 3,
        "checksum": ["ab" * 32, "", ""],
        "build_config_hash": ["cd" * 32] * 3,
    }
    base.update(overrides)
    return pd.DataFrame(base)


def test_statuses_frozen():
    assert contract.STATUSES == ("usable", "rejected", "missing", "joined")


def test_sha256_helpers(tmp_path):
    payload = b"sidecar payload"
    expect = hashlib.sha256(payload).hexdigest()
    assert contract.sha256_bytes(payload) == expect
    p = tmp_path / "payload.bin"
    p.write_bytes(payload)
    assert contract.sha256_file(p) == expect


def test_build_config_hash_canonical():
    a = contract.build_config_hash({"x": 1, "y": [1, 2]})
    b = contract.build_config_hash({"y": [1, 2], "x": 1})  # key order irrelevant
    c = contract.build_config_hash({"x": 2, "y": [1, 2]})
    assert a == b
    assert a != c
    assert len(a) == 64 and int(a, 16) >= 0


def test_validate_index_accepts_valid():
    df = _rows()
    out = contract.validate_index(df)
    assert list(out.crop_id) == ["a", "b", "c"]


def test_validate_index_rejects_bad_status():
    with pytest.raises(ValueError, match="status"):
        contract.validate_index(_rows(status=["usable", "bogus", "missing"]))


def test_validate_index_rejects_missing_column():
    with pytest.raises(ValueError, match="checksum"):
        contract.validate_index(_rows().drop(columns=["checksum"]))


def test_validate_index_rejects_duplicate_crop_id():
    with pytest.raises(ValueError, match="duplicate"):
        contract.validate_index(_rows(crop_id=["a", "a", "c"]))


def test_validate_index_requires_reason_for_terminal_states():
    with pytest.raises(ValueError, match="reason"):
        contract.validate_index(_rows(reason=["", "", "no_source_record"]))


def test_validate_index_requires_checksum_for_usable():
    with pytest.raises(ValueError, match="checksum"):
        contract.validate_index(_rows(checksum=["", "", ""]))


def test_write_read_roundtrip(tmp_path):
    df = _rows()
    path = tmp_path / "dem_v1" / "index.parquet"
    contract.write_index(df, path)
    back = contract.read_index(path)
    assert list(back.columns[:6]) == contract.INDEX_REQUIRED_COLUMNS
    assert len(back) == 3


def test_census_flags_unaccounted_and_extraneous():
    crop_ids = ["a", "b", "c"]
    full = _rows()
    partial = pd.DataFrame({
        "crop_id": ["a", "b", "d"],  # c unaccounted, d extraneous
        "status": ["usable", "usable", "usable"],
        "reason": ["", "", ""],
        "version": ["screen_v1.0"] * 3,
        "checksum": ["ab" * 32] * 3,
        "build_config_hash": ["cd" * 32] * 3,
    })
    rep = contract.census(crop_ids, {"dem_v1": full, "screen_v1": partial})
    assert rep["n_crops"] == 3
    dem = rep["sidecars"]["dem_v1"]
    assert dem["n_unaccounted"] == 0 and dem["n_extraneous"] == 0
    assert dem["status_counts"] == {"usable": 1, "rejected": 1, "missing": 1}
    scr = rep["sidecars"]["screen_v1"]
    assert scr["n_unaccounted"] == 1 and scr["unaccounted_sample"] == ["c"]
    assert scr["n_extraneous"] == 1 and scr["extraneous_sample"] == ["d"]
    assert rep["all_accounted"] is False


def test_census_all_accounted():
    rep = contract.census(["a", "b", "c"], {"dem_v1": _rows()})
    assert rep["all_accounted"] is True
