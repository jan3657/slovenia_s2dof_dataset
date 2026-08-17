import datetime

import pandas as pd

from data.sidecars.s2_census_core import (predict_status, search_window,
                                          season_windows, stratified_sample)


def test_stratified_sample_covers_strata_and_size():
    crops = pd.DataFrame({
        "crop_id": [f"c{i}" for i in range(1000)],
        "source_id": ["us_naip"] * 800 + ["nz_linz"] * 100 + ["si_dof"] * 100,
        "acquired_precision": ["range"] * 800 + ["day"] * 100 + ["year"] * 100,
    })
    s = stratified_sample(crops, n=100, seed=0)
    assert len(s) == 100
    assert set(s.source_id) == {"us_naip", "nz_linz", "si_dof"}
    # deterministic
    s2 = stratified_sample(crops, n=100, seed=0)
    assert list(s.crop_id) == list(s2.crop_id)


def test_season_windows_hemisphere_aware():
    ref = datetime.date(2023, 7, 2)
    north = season_windows(ref, "N")
    south = season_windows(ref, "S")
    assert north["summer"][0].month == 6      # JJA
    assert south["summer"][0].month == 12     # DJF
    assert set(north) == {"winter", "spring", "summer", "autumn"}


def test_predict_status_thresholds():
    ref = datetime.date(2023, 7, 2)
    items = [{"datetime": f"2023-{m:02d}-15T10:00:00Z", "cloud": 2.0}
             for m in range(1, 13)]
    out = predict_status(items, ref, "N", cloud_max=20.0)
    assert out["status"] == "ok" and out["n_valid"] >= 6
    cloudy = [{**i, "cloud": 90.0} for i in items]
    assert predict_status(cloudy, ref, "N", cloud_max=20.0)["status"] == "rejected"


def test_search_window_pre_archive_date():
    # search_window is a pure +/-270d window around whatever anchor it is
    # given -- it doesn't know about the archive; the pre-archive date just
    # produces the same standard window shape as any other date.
    ref = datetime.date(2013, 5, 1)
    start, end = search_window(ref)
    assert start == ref - datetime.timedelta(days=270)
    assert end == ref + datetime.timedelta(days=270)
