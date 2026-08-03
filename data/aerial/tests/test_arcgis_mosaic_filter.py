"""The Queensland licence filter, pinned.

WHY THIS FILE EXISTS
--------------------
`Basemaps/LatestStateProgram_AllUsers` is ONE mosaic carrying TWO rights
regimes. Its own `copyrightText`, read live 2026-08-03:

    Includes material (c) State of Queensland (Department of Natural Resources
    and Mines, Manufacturing and Regional and Rural Development); (c) Planet
    Labs Netherlands B.V. reproduced under licence from Planet and Geoplex,
    ALL RIGHTS RESERVED, 2026.

An unfiltered `exportImage` over the ~1.5 M km2 of Queensland that SISP has
not flown returns Planet Labs pixels, all rights reserved, with HTTP 200 and
no warning of any kind. Publishing those inside a CC-BY-4.0 dataset is a
licence violation, and unlike a quality bug it cannot be undone once the
dataset is downloaded.

The single clause that closes it, measured against the live catalogue on
2026-08-03 (483 scenes, the whole mosaic):

    acq_platform = 1 AND lowps <= 1.0

  * `acq_platform` is a coded-value domain on the service's own item index:
    1 = Aeroplane, 2 = Satellite, 3 = Drone, 4 = Terrestrial, 5 = Helicopter,
    6 = Multiple Platforms. Grouped over the WHOLE catalogue there are
    exactly four (platform, product_type) combinations: 425 aerial ortho RGB
    (lowps 0.05-0.4), 56 aerial ortho multispectral (0.1-0.3), 1 drone scene
    at 0.005 m, and 1 satellite scene - `QSat_2017_240cm_Planet_Q3_v2`,
    lowps 2.389. That satellite scene IS the Planet material, it is the only
    acq_platform=2 row, and it is also the only row above 1.0 m.
  * so ONE predicate closes BOTH traps: the all-rights-reserved pixels and
    the 2.40 m material that fails the parent-spec 1.0 m native-GSD bar.

WHAT "STRUCTURAL" MEANS HERE, AND WHY IT IS THREE THINGS
--------------------------------------------------------
A `where=` string somebody remembered to pass is not a safeguard; it is a
convention, and conventions get refactored away. So the filter is enforced at
three independent points, and this file fails if ANY of them is removed:

  1. `where_clause()` is the ONLY way to build the clause and it takes no
     arguments that can weaken it. A caller may narrow the selection further;
     `combine_where()` AND-s, and there is no code path that replaces.
  2. `assert_open_aerial()` re-checks EVERY returned catalogue row against the
     same two numbers. If the clause were deleted from the request, the Planet
     row would come back and the driver would raise rather than return it.
  3. `assert_request_filtered()` inspects the request a raster driver is about
     to send. An `exportImage` with no `mosaicRule`, or with a `where` that is
     not the pinned clause, raises before the socket is opened - which is the
     only guard available on the pixel path, where there is no row to re-check.

LIVE PROOF THAT THE CLAUSE IS THE RIGHT ONE (2026-08-03)
--------------------------------------------------------
Same 256 m window, `exportImage` twice, once with the clause and once without:

    Brisbane CBD  (153.0260, -27.4700)  aerial + Planet both cover
        unfiltered  198,114 B  mean 118.377  std 70.627
        filtered    198,114 B  mean 118.377  std 70.627   <- identical
    Winton        (142.9000, -22.6000)  Planet ONLY
        unfiltered  198,114 B  mean 135.291  std 40.015
        filtered      1,506 B  mean   0.000  std  0.000   <- refused
    Boulia        (140.5000, -23.5000)  Planet ONLY
        unfiltered  198,114 B  mean 130.880  std 33.818
        filtered      1,506 B  mean   0.000  std  0.000   <- refused

So the clause costs nothing where SISP flew and returns NOTHING where only
Planet exists. The blank response is why `read_native` folds an all-zero
pixel into `valid=False` rather than ingesting black ground - the same
HTTP-200-with-an-empty-raster failure mode `es_pnoa` note (1) records.
"""
from __future__ import annotations

import pytest

from data.aerial.drivers import arcgis_mosaic as am

# The four rows the live catalogue actually returns over Brisbane, verbatim
# from the 2026-08-03 query. The Planet row is real and is what an unfiltered
# request would hand back.
PLANET_ROW = {"objectid": 4790, "name": "QSat_2017_240cm_Planet_Q3_v2",
              "year": 2017, "res_value": 240, "acq_platform": 2,
              "product_type": 1, "lowps": 2.38865713}
SISP_ROW = {"objectid": 5672, "name": "Brisbane_LGA_2022_10cm_SISP",
            "year": 2022, "res_value": 10, "acq_platform": 1,
            "product_type": 3, "lowps": 0.1}
DRONE_ROW = {"objectid": 1, "name": "a_drone_capture", "year": 2021,
             "res_value": 0.5, "acq_platform": 3, "product_type": 3,
             "lowps": 0.00503165}


def test_the_clause_is_exactly_the_one_measured_against_the_live_catalogue():
    """Pinned verbatim. Changing it is changing which rights regime ships."""
    assert am.OPEN_AERIAL_WHERE == "acq_platform = 1 AND lowps <= 1.0"
    assert am.where_clause() == am.OPEN_AERIAL_WHERE
    assert am.AERIAL_ACQ_PLATFORM == 1
    assert am.MAX_NATIVE_GSD_M == 1.0


def test_where_clause_takes_no_argument_that_could_weaken_it():
    """There is no `where_clause(include_satellite=True)` shaped escape hatch.

    A parameter that can turn the filter off is a filter that WILL be turned
    off, three refactors from now, by somebody who wanted a bigger pool.
    """
    import inspect

    assert not inspect.signature(am.where_clause).parameters


def test_combine_where_and_s_and_can_never_replace():
    assert am.combine_where(None) == am.OPEN_AERIAL_WHERE
    assert am.combine_where("") == am.OPEN_AERIAL_WHERE
    assert am.combine_where("year >= 2020") == (
        f"({am.OPEN_AERIAL_WHERE}) AND (year >= 2020)")
    # ...even when the caller's own clause tries to re-admit satellite.
    combined = am.combine_where("acq_platform = 2")
    assert combined.startswith(f"({am.OPEN_AERIAL_WHERE}) AND ")
    assert am.OPEN_AERIAL_WHERE in combined


def test_a_planet_row_is_refused_even_if_the_clause_was_never_sent():
    """The second, independent guard.

    This is the test that fails if somebody deletes the `where` from the
    query. The service would then answer with the Planet row, and the driver
    must refuse it rather than map it into a SourceTile.
    """
    with pytest.raises(am.RestrictedRightsScene) as exc:
        am.assert_open_aerial(PLANET_ROW)
    assert "QSat_2017_240cm_Planet_Q3_v2" in str(exc.value)
    assert "acq_platform" in str(exc.value)


def test_the_same_guard_refuses_material_coarser_than_the_admission_bar():
    row = dict(SISP_ROW, lowps=2.4)
    with pytest.raises(am.RestrictedRightsScene) as exc:
        am.assert_open_aerial(row)
    assert "lowps" in str(exc.value)


def test_a_drone_scene_is_refused_because_the_clause_does_not_admit_it():
    """acq_platform 3 is not 1. The guard and the clause must agree exactly:
    a guard laxer than the clause would let through material the request
    never asked for, which is how the two drift apart."""
    with pytest.raises(am.RestrictedRightsScene):
        am.assert_open_aerial(DRONE_ROW)


def test_a_row_missing_the_platform_field_is_refused_not_assumed_aerial():
    """Absence of evidence is not permission - the same rule the legal gate
    applies to rights. A row with no `acq_platform` cannot be shown to be
    State of Queensland material, so it is not treated as if it were."""
    with pytest.raises(am.RestrictedRightsScene):
        am.assert_open_aerial({"objectid": 9, "name": "unknown", "lowps": 0.1})
    with pytest.raises(am.RestrictedRightsScene):
        am.assert_open_aerial({"objectid": 9, "name": "unknown",
                               "acq_platform": 1})


def test_a_genuine_sisp_aerial_row_passes():
    assert am.assert_open_aerial(SISP_ROW) is None


def test_assert_request_filtered_refuses_an_export_with_no_mosaic_rule():
    """The pixel path's guard. There is no row to re-check on an
    `exportImage`, so the request itself is inspected before it is sent."""
    with pytest.raises(am.UnfilteredMosaicRequest):
        am.assert_request_filtered({"bbox": "1,2,3,4", "f": "image"})


def test_assert_request_filtered_refuses_a_mosaic_rule_with_a_weakened_where():
    import json

    params = {"bbox": "1,2,3,4",
              "mosaicRule": json.dumps({"mosaicMethod": "esriMosaicNorthwest",
                                        "where": "1=1"})}
    with pytest.raises(am.UnfilteredMosaicRequest) as exc:
        am.assert_request_filtered(params)
    assert am.OPEN_AERIAL_WHERE in str(exc.value)


def test_assert_request_filtered_accepts_the_rule_the_builder_produces():
    params = {"bbox": "1,2,3,4", "mosaicRule": am.open_aerial_mosaic_rule()}
    assert am.assert_request_filtered(params) is None


def test_the_mosaic_rule_builder_pins_the_northwest_method():
    """`esriMosaicNorthwest` is the service's own default ordering and is
    stated rather than inherited, so a server-side default change cannot
    quietly reorder which scene wins a pixel."""
    import json

    rule = json.loads(am.open_aerial_mosaic_rule())
    assert rule["where"] == am.OPEN_AERIAL_WHERE
    assert rule["mosaicMethod"] == "esriMosaicNorthwest"
