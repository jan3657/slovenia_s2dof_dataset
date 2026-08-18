import datetime
import pandas as pd
import pytest

from data.sidecars import contract


@pytest.fixture()
def crops_parquet(tmp_path):
    df = pd.DataFrame({
        "crop_id": ["a", "b", "c", "d"],
        "source_id": ["si_dof", "nz_linz", "us_naip", "es_pnoa"],
        "split": ["train", "train", "val", "train"],
        "crs": ["EPSG:3794", "EPSG:2193", "EPSG:26910", "EPSG:25830"],
        "bbox_west": [380928.0, 1749000.0, 500000.0, 400000.0],
        "bbox_south": [121856.0, 5426000.0, 4649776.0, 4400000.0],
        "bbox_east": [381952.0, 1750024.0, 501024.0, 401024.0],
        "bbox_north": [122880.0, 5427024.0, 4650800.0, 4401024.0],
        "lon": [13.46, 172.63, -123.0, -3.7],
        "lat": [46.23, -43.53, 42.0, 40.4],
        "acquired_start": ["2023-01-01", "2022-03-10", "2023-06-01", None],
        "acquired_end": ["2023-12-31", "2022-03-10", "2023-06-30", None],
        "acquired_precision": ["year", "day", "range", "range"],
        "cover_proportions": ['{"built_up": 0.4, "tree_cover": 0.6}', "{}",
                              '{"tree_cover": 1.0}', "{}"],
    })
    p = tmp_path / "metadata.parquet"
    df.to_parquet(p)
    return p


def test_load_crops_derived_columns(crops_parquet):
    df = contract.load_crops(crops_parquet)
    assert len(df) == 4
    # year precision -> midpoint of Jan 1..Dec 31 = Jul 2
    assert df.loc[df.crop_id == "a", "ref_date"].iloc[0] == datetime.date(2023, 7, 2)
    # day precision -> the day itself
    assert df.loc[df.crop_id == "b", "ref_date"].iloc[0] == datetime.date(2022, 3, 10)
    assert df.loc[df.crop_id == "b", "hemisphere"].iloc[0] == "S"
    assert df.loc[df.crop_id == "a", "hemisphere"].iloc[0] == "N"
    assert df.loc[df.crop_id == "a", "builtup_frac"].iloc[0] == pytest.approx(0.4)
    assert df.loc[df.crop_id == "b", "builtup_frac"].iloc[0] == 0.0
    # undated crop (missing acquired_start/end) -> fallback ref_date, flagged
    assert df.loc[df.crop_id == "d", "ref_date"].iloc[0] == datetime.date(2023, 7, 2)
    assert bool(df.loc[df.crop_id == "d", "ref_date_is_fallback"].iloc[0]) is True
    # dated rows are not flagged as fallback
    assert bool(df.loc[df.crop_id == "a", "ref_date_is_fallback"].iloc[0]) is False


def test_load_crops_ref_date_source_and_precision(crops_parquet):
    df = contract.load_crops(crops_parquet)
    by_id = df.set_index("crop_id")
    assert by_id.loc["a", "ref_date_source"] == "acquisition_metadata"
    assert by_id.loc["b", "ref_date_source"] == "acquisition_metadata"
    assert by_id.loc["d", "ref_date_source"] == "system_default"
    assert by_id.loc["a", "ref_date_precision"] == "year"
    assert by_id.loc["b", "ref_date_precision"] == "day"
    assert by_id.loc["c", "ref_date_precision"] == "range"
    # undated rows report 'absent' regardless of the column's nominal value
    assert by_id.loc["d", "ref_date_precision"] == "absent"


def test_load_crops_pre_s2_epoch(tmp_path, crops_parquet):
    df = pd.read_parquet(crops_parquet)
    df.loc[df.crop_id == "c", ["acquired_start", "acquired_end"]] = \
        ["2011-05-01", "2011-05-01"]
    p = tmp_path / "meta2.parquet"
    df.to_parquet(p)
    out = contract.load_crops(p).set_index("crop_id")
    assert bool(out.loc["c", "pre_s2_epoch"]) is True
    assert out.loc["c", "ref_date"] == datetime.date(2011, 5, 1)  # never shifted
    assert not out.loc[["a", "b", "d"], "pre_s2_epoch"].any()


def test_vega_paths():
    assert str(contract.EXPORT_ROOT) == "/ceph/hpc/data/s26t09-02-users/sd35_v1"
    assert str(contract.SIDECAR_ROOT) == "/ceph/hpc/data/s26t09-02-users/sidecars"
    assert (contract.EXPORT_ROOT / "metadata.parquet").exists()


def test_wgs84_bbox_contains_centre(crops_parquet):
    df = contract.load_crops(crops_parquet)
    row = df[df.crop_id == "a"].iloc[0]
    w, s, e, n = contract.wgs84_bbox(row)
    assert w < row.lon < e and s < row.lat < n
    assert (e - w) < 0.05 and (n - s) < 0.05  # ~1 km, not degrees-sized


def test_to_dualstack():
    href = ("https://sentinel-cogs.s3.us-west-2.amazonaws.com/"
            "sentinel-s2-l2a-cogs/33/T/VL/x/B04.tif")
    out = contract.to_dualstack(href)
    assert "sentinel-cogs.s3.dualstack.us-west-2.amazonaws.com" in out
    assert contract.to_dualstack(out) == out  # idempotent
