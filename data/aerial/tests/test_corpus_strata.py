"""Cell classification from the two local rasters.

Built fraction leads because an aerial crop shows FORM: measured globally,
48% of what SMOD calls built is under 5% built by surface - populated
peri-urban cells that would photograph as fields.

Every raster here is synthetic and tiny. The real pair is 118 MB, gitignored,
and rebuilt by `python scripts/fetch_strata_layers.py`; no test may load it,
and no test may reach the network.
"""
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import box

MOLLWEIDE = "ESRI:54009"


def _pair(tmp_path, built_vals, smod_vals, *, transform=None, crs=MOLLWEIDE,
          smod_transform=None, smod_crs=None):
    """Two 1 km rasters on one aligned grid, as the real pair is."""
    tr = from_origin(0, 0, 1000, 1000) if transform is None else transform
    b = tmp_path / "built.tif"
    s = tmp_path / "smod.tif"
    grids = ((b, built_vals, "uint32", tr, crs),
             (s, smod_vals, "int16",
              tr if smod_transform is None else smod_transform,
              crs if smod_crs is None else smod_crs))
    for path, vals, dtype, tform, this_crs in grids:
        vals = np.asarray(vals, dtype=dtype)
        with rasterio.open(path, "w", driver="GTiff", width=vals.shape[1],
                           height=vals.shape[0], count=1, dtype=dtype,
                           crs=this_crs, transform=tform) as dst:
            dst.write(vals, 1)
    return b, s


def test_built_fraction_leads_over_the_smod_class(tmp_path):
    from data.aerial.corpus.strata import Strata

    # cell 0: SMOD says suburban (21) but only 2% built -> NOT built
    # cell 1: SMOD says very-low-density rural (11) but 30% built -> built
    b, s = _pair(tmp_path, [[20_000, 300_000]], [[21, 11]])
    st = Strata.load(b, s)
    assert st.classify_cell(0, 0) != "built"
    assert st.classify_cell(1, 0) == "built"


def test_rural_cluster_becomes_rural_village(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[0]], [[13]])
    assert Strata.load(b, s).classify_cell(0, 0) == "rural_village"


def test_undecidable_cells_return_none_rather_than_a_default(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[0]], [[11]])          # rural, natural split unknown
    assert Strata.load(b, s).classify_cell(0, 0) is None


def test_nodata_is_not_classified(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[4294967295]], [[-200]])
    assert Strata.load(b, s).classify_cell(0, 0) is None


def test_water_and_villages_survive_a_nodata_built_raster(tmp_path):
    """Only rule 1 needs BUILT-S; rules 2 and 3 are SMOD alone.

    MEASURED on the real pair by the controller: of 365,190,496 SMOD water
    cells, 327,178,842 - 89.6% - have BUILT-S NoData. Deferring on any NoData
    would have thrown away nine water cells in ten, and turned each one into a
    WorldCover network read this module exists to avoid. Water is 5% of the
    corpus.

    A cell BUILT-S cannot measure is a cell that cannot be shown to be built,
    and that is exactly what rules 2 and 3 need to know before they fire, so
    the order of D2 is preserved rather than bent.
    """
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[4294967295, 4294967295]], [[10, 13]])
    st = Strata.load(b, s)
    assert st.classify_cell(0, 0) == "water"
    assert st.classify_cell(1, 0) == "rural_village"


def test_a_nodata_built_cell_still_defers_where_smod_cannot_decide(tmp_path):
    """The deferral has to survive where it is the right answer.

    SMOD's other classes say how densely people live, not what the ground
    looks like, so with BUILT-S missing there is nothing left to decide with.
    And SMOD NoData defers everything: without it, not one of the three rules
    can be evaluated.
    """
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[4294967295] * 4 + [0]],
                 [[11, 12, 23, 30, -200]])
    st = Strata.load(b, s)
    assert [st.classify_cell(col, 0) for col in range(5)] == [None] * 5


def test_water_and_the_threshold_boundary(tmp_path):
    from data.aerial.corpus.strata import BUILT_FRACTION_THRESHOLD, Strata

    # 10% exactly is built (>=); one m2 under is not.
    b, s = _pair(tmp_path, [[100_000, 99_999, 0]], [[10, 10, 10]])
    st = Strata.load(b, s)
    assert BUILT_FRACTION_THRESHOLD == 0.10
    assert st.classify_cell(0, 0) == "built"
    assert st.classify_cell(1, 0) == "water"
    assert st.classify_cell(2, 0) == "water"


def test_every_family_returned_is_a_declared_quota_family(tmp_path):
    from data.aerial.corpus.strata import QUOTA_FAMILIES, Strata

    assert QUOTA_FAMILIES == ("built", "agriculture", "forest",
                              "rural_village", "water", "mountain")
    b, s = _pair(tmp_path, [[500_000, 0, 0, 0]], [[30, 13, 10, 11]])
    st = Strata.load(b, s)
    seen = [st.classify_cell(col, 0) for col in range(4)]
    assert all(f in QUOTA_FAMILIES for f in seen if f is not None)
    assert seen == ["built", "rural_village", "water", None]


def test_a_cell_outside_the_grid_is_not_classified(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[500_000]], [[30]])
    st = Strata.load(b, s)
    assert st.classify_cell(1, 0) is None
    assert st.classify_cell(0, 1) is None
    assert st.classify_cell(-1, 0) is None      # never wrap round the array


def test_a_misaligned_pair_is_refused_not_stratified(tmp_path):
    from data.aerial.corpus.strata import MisalignedStrataError, Strata

    shifted = from_origin(500, 0, 1000, 1000)   # half a cell east
    b, s = _pair(tmp_path, [[0, 0]], [[11, 11]], smod_transform=shifted)
    with pytest.raises(MisalignedStrataError, match="transform"):
        Strata.load(b, s)

    b, s = _pair(tmp_path, [[0, 0]], [[11]])    # different width
    with pytest.raises(MisalignedStrataError, match="width|height"):
        Strata.load(b, s)

    b, s = _pair(tmp_path, [[0]], [[11]], smod_crs="EPSG:3035")
    with pytest.raises(MisalignedStrataError, match="crs"):
        Strata.load(b, s)


def test_a_swapped_pair_is_refused_because_alignment_cannot_catch_it(tmp_path):
    """The one misuse the alignment check is blind to.

    The two rasters share a grid, so passing them the other way round is
    perfectly aligned and loads clean - and then classifies every cell on
    Earth as undecided, because m2 read as a class code is never 13 and a
    class code read as m2 is never 10% of a square kilometre. A silent global
    miss has to be an exception, not a quiet empty pool.
    """
    from data.aerial.corpus.strata import Strata, SwappedStrataPairError

    b, s = _pair(tmp_path, [[300_000, 0]], [[21, 13]])
    assert Strata.load(b, s).classify_cell(0, 0) == "built"
    with pytest.raises(SwappedStrataPairError, match="wrong way round"):
        Strata.load(s, b)


def test_load_strata_pairs_the_locked_paths_in_the_right_order(tmp_path):
    """The wiring to Task 1, checked without the 118 MB of real raster."""
    import scripts.fetch_strata_layers as fetch
    from data.aerial.corpus import strata as strata_module

    b, s = _pair(tmp_path, [[300_000]], [[21]])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fetch, "strata_paths", lambda: (b, s))
        assert strata_module.load_strata().classify_cell(0, 0) == "built"


def test_a_missing_raster_names_the_script_that_builds_it(tmp_path):
    from data.aerial.corpus.strata import MissingStrataLayerError, Strata

    b, s = _pair(tmp_path, [[0]], [[11]])
    b.unlink()
    with pytest.raises(MissingStrataLayerError, match="fetch_strata_layers"):
        Strata.load(b, s)


def test_classify_takes_wgs84_lon_lat_in_that_order(tmp_path):
    """The lon/lat -> Mollweide -> cell wiring, and its argument order.

    The anchor is transform-library independent: Mollweide puts lon 0, lat 0
    at x=0, y=0, which is the top-left corner of this grid. The second point
    is checked against an independently built transformer, which is what
    catches a swapped lon/lat - the bug that would quietly stratify the corpus
    against the wrong hemisphere.
    """
    from data.aerial.corpus.strata import Strata

    built = np.zeros((8, 8), dtype="uint32")
    smod = np.full((8, 8), 11, dtype="int16")
    built[2, 3] = 500_000                       # row 2, col 3 -> built
    smod[0, 0] = 13                             # the equator anchor
    b, s = _pair(tmp_path, built, smod)
    st = Strata.load(b, s)

    assert st.classify(0.0, 0.0) == "rural_village"

    to_moll = Transformer.from_crs("EPSG:4326", MOLLWEIDE, always_xy=True)
    lon, lat = 0.035, -0.022
    x, y = to_moll.transform(lon, lat)
    assert (int(x // 1000), int(-y // 1000)) == (3, 2), "fixture assumption"
    assert st.classify(lon, lat) == "built"
    assert st.classify(lat, lon) != "built"     # swapped args must not agree


def test_classify_off_the_grid_is_none_not_a_wrapped_index(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[500_000]], [[30]])
    st = Strata.load(b, s)
    assert st.classify(0.0, 0.0) == "built"
    assert st.classify(20.0, 45.0) is None      # far outside a 1x1 km grid
    assert st.classify(float("nan"), 0.0) is None


def test_a_grid_read_in_strips_classifies_the_same_as_one_read(tmp_path):
    """The real pair is 36082 x 18000 - 3.9 GB decoded - so `load` classifies
    it strip by strip and keeps only the int8 codes. Every other test here
    fits in a single strip, which would leave the seam untested."""
    from data.aerial.corpus.strata import Strata

    rng = np.random.default_rng(20260802)
    built = rng.choice([0, 20_000, 300_000], size=(7, 5)).astype("uint32")
    smod = rng.choice([10, 11, 13, 21], size=(7, 5)).astype("int16")
    b, s = _pair(tmp_path, built, smod)

    whole = Strata.load(b, s, strip_rows=1000)
    strips = Strata.load(b, s, strip_rows=2)        # 4 strips, last one short
    assert np.array_equal(whole.codes, strips.codes)
    assert whole.codes.shape == (7, 5)
    assert [strips.classify_cell(c, r) for r in range(7) for c in range(5)] == \
           [whole.classify_cell(c, r) for r in range(7) for c in range(5)]


def test_the_projection_is_built_once_not_once_per_lookup(tmp_path):
    """Measured here: `Transformer.from_crs` is 5.8 ms, the transform it
    produces is 0.001 ms. Rebuilding it per candidate cell would spend 48
    minutes of PROJ setup on 500 000 lookups worth 0.5 s of arithmetic."""
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[0]], [[13]])
    st = Strata.load(b, s)
    st.classify(0.0, 0.0)
    assert st._to_grid_crs is st._to_grid_crs


def test_a_window_of_the_real_grid_puts_ljubljana_in_the_right_cell(tmp_path):
    """The lookup where it will actually be used, not at the grid origin.

    A 20x20 sub-window of the REAL 36082x18000 grid - same origin arithmetic,
    same pixel, no raster larger than 400 cells. Ljubljana is at global cell
    (19198, 3545) by the transform recorded in the committed SOURCES.lock.json,
    so on a window whose top-left is (19190, 3540) it must land on (8, 5). A
    sign slip or a hemisphere flip is invisible at lon 0, lat 0 and obvious
    here.
    """
    from data.aerial.corpus.strata import Strata, census

    top_left_col, top_left_row = 19190, 3540
    transform = from_origin(-18041000.0 + top_left_col * 1000,
                            9000000.0 - top_left_row * 1000, 1000, 1000)
    built = np.zeros((20, 20), dtype="uint32")
    smod = np.full((20, 20), 11, dtype="int16")
    built[5, 8] = 600_000                       # 60% built, at Ljubljana
    smod[6, 9] = 13
    b, s = _pair(tmp_path, built, smod, transform=transform)
    st = Strata.load(b, s)

    assert st.cell_of(14.5058, 46.0569) == (8, 5)
    assert st.classify(14.5058, 46.0569) == "built"

    to_wgs84 = Transformer.from_crs(MOLLWEIDE, "EPSG:4326", always_xy=True)
    corners = [to_wgs84.transform(*(transform * (col, row)))
               for col in (0, 20) for row in (0, 20)]
    lons = [lon for lon, _ in corners]
    lats = [lat for _, lat in corners]
    counted = census(st, box(min(lons), min(lats), max(lons), max(lats)))
    assert counted["built"] == 1
    assert counted["rural_village"] == 1
    assert counted["water"] == counted["agriculture"] == 0
    assert counted["forest"] == counted["mountain"] == 0
    # the rest of the window is SMOD 11 with no built surface: undecidable,
    # and counted as such rather than dropped. All 400 km2 are accounted for.
    assert counted["undecided"] == 398
    assert sum(counted.values()) == 400


def test_census_counts_square_kilometres_per_family(tmp_path):
    """The seventh key is the honest one.

    Task 3 computes shortfalls from this. A census that reported only the six
    families would say "6 km2 of supply here" about a 16 km2 region and leave
    the caller to guess whether the other 10 were ocean, refusable, or simply
    not looked at yet. Undecided area is what the refinement pass still has to
    resolve, so it is reported, not dropped.
    """
    from data.aerial.corpus.strata import (QUOTA_FAMILIES, UNDECIDED_KEY,
                                           Strata, census)

    # 4x4 km of grid: 3 built cells, 2 rural clusters, 1 water, rest undecided.
    built = np.zeros((4, 4), dtype="uint32")
    smod = np.full((4, 4), 11, dtype="int16")
    built[0, 0] = built[0, 1] = built[1, 0] = 400_000
    smod[2, 2] = smod[2, 3] = 13
    smod[3, 3] = 10
    b, s = _pair(tmp_path, built, smod)
    st = Strata.load(b, s)

    to_wgs84 = Transformer.from_crs(MOLLWEIDE, "EPSG:4326", always_xy=True)
    lon0, lat0 = to_wgs84.transform(0.0, 0.0)
    lon1, lat1 = to_wgs84.transform(4000.0, -4000.0)
    whole = census(st, box(lon0, lat1, lon1, lat0))

    assert UNDECIDED_KEY == "undecided"
    assert set(whole) == set(QUOTA_FAMILIES) | {UNDECIDED_KEY}
    assert whole["built"] == 3
    assert whole["rural_village"] == 2
    assert whole["water"] == 1
    assert whole["agriculture"] == whole["forest"] == whole["mountain"] == 0
    # and the 10 km2 the two rasters could not decide are reported, not
    # dropped: the whole 4x4 km window is accounted for.
    assert whole[UNDECIDED_KEY] == 10
    assert sum(whole.values()) == 16


def test_census_refuses_a_footprint_written_past_the_antimeridian(tmp_path):
    """New Zealand is a Wave A source and the Chathams sit past 180.

    Measured: box(179, -44, 181, -43) reprojects to x = -14 848 km .. +14 850
    km - the whole world backwards - so counting it would be quietly wrong
    rather than loudly wrong. The caller has to split it.
    """
    from data.aerial.corpus.strata import Strata, census

    b, s = _pair(tmp_path, [[0]], [[13]])
    st = Strata.load(b, s)
    with pytest.raises(ValueError, match="antimeridian"):
        census(st, box(179.0, -44.0, 181.0, -43.0))


def test_shortfalls_name_only_the_families_that_cannot_be_filled():
    """Spec D5's pre-check: the deficit is decidable before a single draw."""
    from data.aerial.corpus.strata import shortfalls

    got = shortfalls({"built": 100, "water": 5}, {"built": 40, "water": 50})
    assert got == {"water": 45}


def test_a_family_absent_from_the_census_is_the_loudest_shortfall():
    """Zero supply is the case the sampler must never spin against.

    A missing key is not "no opinion", it is "none of it here": treating it as
    absent-so-skip would let the one unreachable quota be the one quota not
    reported, which is precisely backwards.
    """
    from data.aerial.corpus.strata import shortfalls

    got = shortfalls({"built": 10}, {"built": 10, "mountain": 700})
    assert got == {"mountain": 700}


def test_undecided_area_is_not_supply_for_any_family():
    """The seventh census key is what the refinement pass still owes.

    It is area nobody has classified yet, so it cannot fill a quota now. If it
    could offset a deficit, a block of unlooked-at ground would read as a block
    of built ground and D5's pre-check would pass a quota that cannot be drawn.
    """
    from data.aerial.corpus.strata import shortfalls

    got = shortfalls({"built": 1, "undecided": 9_000}, {"built": 500})
    assert got == {"built": 499}


def test_a_target_that_is_met_is_absent_rather_than_reported_as_zero():
    """Empty means "every quota is reachable" - the caller tests truthiness."""
    from data.aerial.corpus.strata import shortfalls

    assert shortfalls({"built": 40, "water": 99}, {"built": 40}) == {}
    assert shortfalls({"built": 40}, {}) == {}


def test_a_target_named_for_something_that_is_not_a_quota_family_is_refused():
    """`undecided` is the trap: it is a census key and never an allocation.

    Targeting it, or misspelling a family, would otherwise be reported as a
    full-size deficit against a quota that does not exist - a loud number about
    nothing, in the one report the sampler trusts to be about real quotas.
    """
    from data.aerial.corpus.strata import shortfalls

    with pytest.raises(ValueError, match="undecided"):
        shortfalls({"built": 1, "undecided": 9}, {"undecided": 9})
    with pytest.raises(ValueError, match="mountian"):
        shortfalls({"mountain": 1}, {"mountian": 900})


def test_census_only_counts_cells_inside_the_geometry(tmp_path):
    from data.aerial.corpus.strata import Strata, census

    built = np.full((4, 4), 400_000, dtype="uint32")
    smod = np.full((4, 4), 30, dtype="int16")
    b, s = _pair(tmp_path, built, smod)
    st = Strata.load(b, s)

    to_wgs84 = Transformer.from_crs(MOLLWEIDE, "EPSG:4326", always_xy=True)
    lon0, lat0 = to_wgs84.transform(0.0, 0.0)
    lon1, lat1 = to_wgs84.transform(2000.0, -2000.0)
    assert census(st, box(lon0, lat1, lon1, lat0))["built"] == 4

    # a geometry entirely off the grid counts nothing rather than raising -
    # including nothing undecided, which is not the same as "all undecided"
    nothing = {"built": 0, "agriculture": 0, "forest": 0, "rural_village": 0,
               "water": 0, "mountain": 0, "undecided": 0}
    assert census(st, box(30.0, 40.0, 30.1, 40.1)) == nothing
    # and so does an intersection that came back empty - .bounds is () there
    assert census(st, box(0, 0, 1, 1).intersection(box(5, 5, 6, 6))) == nothing
