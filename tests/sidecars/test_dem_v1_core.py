import math

import pytest

from data.sidecars import contract
from data.sidecars.dem_v1_core import record_to_row, terrain_class


@pytest.mark.parametrize("slope,expect", [
    (0.0, "flat"), (2.49, "flat"),
    (2.5, "rolling"), (7.99, "rolling"),
    (8.0, "hilly"), (14.49, "hilly"),
    (14.5, "steep"), (40.0, "steep"),
])
def test_terrain_class_spec_table(slope, expect):
    assert terrain_class(slope) == expect


def _record(**meas_overrides):
    meas = {"slope_p50_deg": 18.419, "relief_m": 555.31,
            "elevation_p50_m": 834.09, "valid_fraction": 1.0}
    meas.update(meas_overrides)
    return {"crop_id": "x", "slots": {"terrain": {
        "measurement": meas,
        "interpretation": {"terrain_bin": "steep"},
    }}}


def test_usable_row():
    row = record_to_row("x", _record(), checksum="ab" * 32, config_hash="cd" * 32)
    assert row["status"] == "usable" and row["reason"] == ""
    assert row["terrain_class"] == "steep"
    assert row["terrain_bin_source"] == "steep"
    assert row["elevation_m"] == pytest.approx(834.09)
    assert row["relief_m"] == pytest.approx(555.31)


def test_missing_source():
    row = record_to_row("x", None, checksum="", config_hash="cd" * 32)
    assert row["status"] == "missing" and row["reason"] == "no_source_record"
    assert row["checksum"] == ""


@pytest.mark.parametrize("record,reason", [
    ({"slots": {}}, "no_terrain_slot"),
    ({"slots": {"terrain": {"source": {"product": "copernicus_glo30"}}}},
     "no_measurement"),
    (_record(slope_p50_deg=None), "invalid_measurement"),
    (_record(relief_m=math.nan), "invalid_measurement"),
    (_record(valid_fraction=0.0), "no_valid_dem_samples"),
])
def test_rejected(record, reason):
    row = record_to_row("x", record, checksum="ab" * 32, config_hash="cd" * 32)
    assert row["status"] == "rejected" and row["reason"] == reason


def test_rows_validate_against_contract():
    import pandas as pd
    rows = [record_to_row("a", _record(), "ab" * 32, "cd" * 32),
            record_to_row("b", None, "", "cd" * 32),
            record_to_row("c", {"slots": {}}, "ab" * 32, "cd" * 32)]
    contract.validate_index(pd.DataFrame(rows))
