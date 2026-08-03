"""The seeded quota-filling sampler.

Nothing here reaches the network and nothing here opens the real 3.9 GB strata
pair. `_fake_strata` builds a genuine `Strata` over a small synthetic code
array - genuine because `census()` reads the arrays directly, so a duck-typed
stub carrying only `classify_cell` could not be censused at all, and the census
is what the whole no-spin guard is computed from.

THE GEOMETRY THE HELPERS SET UP
-------------------------------
Every plan's footprint is the exact ground of `supply` crop cells laid in a row
in EPSG:2193, snapped to `lattice`'s own grid. That makes the drawable supply a
KNOWN integer rather than a measured one: a cell centre sits 512 m inside the
footprint, far outside any projection round-trip error, so `candidate_cells`
returns exactly `supply` cells and the tests can assert exact counts.

The synthetic strata grid is 256 m rather than the real pair's 1 km. The rule
does not depend on the cell size (`Strata` reads it from the transform), and
256 m puts every crop-cell centre unambiguously inside one coded region - at
1 km a crop cell straddling the built/undecided boundary could classify either
way and the counts below would be luck rather than arithmetic.
"""
from __future__ import annotations

import dataclasses
from datetime import date

import numpy as np
import pytest
from pyproj import Transformer
from rasterio.crs import CRS
from shapely.geometry import box
from shapely.ops import transform as shapely_transform

from affine import Affine

from data.aerial.corpus.lattice import CROP_SIZE_M, cell_for_point
from data.aerial.corpus.plan_pool import PoolCaps
from data.aerial.corpus.strata import QUOTA_FAMILIES, Strata

NZ_CRS = "EPSG:2193"
MOLLWEIDE = "ESRI:54009"
# Wellington. Chosen because `nz_linz` is the `southern` block's one
# release-ready source and `southern` is the block the census measured short.
ANCHOR_LON, ANCHOR_LAT = 174.77, -41.29

_STRATA_CELL_M = 256.0
_BUILT_CODE = QUOTA_FAMILIES.index("built")
_UNDECIDED_CODE = -1

# Caps put deliberately out of the way, for the tests about the CENSUS and the
# draw rather than about caps - the same device `test_corpus_allocate.LOOSE`
# uses, and for the same reason. The §7.2 share caps are fractions of the block
# target; these fixtures use targets of 5-40 crops drawn from ONE product in
# ONE admin region in ONE year, so under the real caps the survey cap binds at
# int(0.15 * 20) == 3 and there is no census behaviour left to observe. Every
# assertion in those tests is unchanged; only the caps they run under are now
# stated instead of absent.
#
# The DEFAULT is not this, and is not allowed to become this:
# `test_a_single_region_block_is_held_to_the_survey_cap_by_default` measures
# the default path, and the cap tests below all use it.
_LOOSE = PoolCaps(provider_fraction=10.0, survey_fraction=10.0,
                  admin_region_fraction=10.0, source_tile_max=999,
                  spatial_cell_max=999)


# ── the ground ───────────────────────────────────────────────────────────────
def _origin_cell():
    to_nz = Transformer.from_crs("EPSG:4326", NZ_CRS, always_xy=True)
    x, y = to_nz.transform(ANCHOR_LON, ANCHOR_LAT)
    return cell_for_point(NZ_CRS, x, y, CROP_SIZE_M)


def _row_rect(n_cells: int, offset_cells: int = 0
              ) -> tuple[float, float, float, float]:
    """`n_cells` crop cells in a row, in EPSG:2193, snapped to the lattice.

    `offset_cells` slides the row east along the same line, so two products can
    be given disjoint ground inside one block without either of them leaving
    the strip `_fake_strata` codes.
    """
    cell = _origin_cell()
    xmin, ymin = cell.ix * CROP_SIZE_M, cell.iy * CROP_SIZE_M
    xmin += offset_cells * CROP_SIZE_M
    return (xmin, ymin, xmin + n_cells * CROP_SIZE_M, ymin + CROP_SIZE_M)


def _footprint(n_cells: int, offset_cells: int = 0):
    """That row as a WGS84 polygon, densified before projecting so its edges
    follow the true curve rather than a chord across it."""
    rect = box(*_row_rect(n_cells, offset_cells)).segmentize(200.0)
    to_wgs = Transformer.from_crs(NZ_CRS, "EPSG:4326", always_xy=True)
    return shapely_transform(to_wgs.transform, rect)


class _Boundaries:
    """A stand-in admin layer. `attribution.admin_region_for` refuses to
    produce a country-level region, so without one every crop is refused - and
    a national run supplies a real layer for exactly the same reason."""

    def __init__(self, region: str = "wellington") -> None:
        self._region = region

    def region_for(self, tile, centroid_lonlat):
        return self._region


def _one_block_plan(supply: int, *, block: str = "southern",
                    source_id: str = "nz_linz",
                    product_id: str = "nz_linz_aerial",
                    region: str = "wellington"):
    from data.aerial.corpus.discover_pool import DiscoveryPlan

    return [DiscoveryPlan(
        source_id=source_id, product_id=product_id, route_id="cog",
        block=block, country="NZ", crs=NZ_CRS, footprint=_footprint(supply),
        licence_ref="CC-BY-4.0", geometry="orthophoto",
        declared_bands=("R", "G", "B"), native_gsd_m=0.3, delivered_gsd_m=0.3,
        route_rendered=False, href="https://example.invalid/nz.tif",
        acquired_start=date(2021, 1, 1), acquired_end=date(2021, 12, 31),
        acquired_precision="range", boundaries=_Boundaries(region))]


class _RegionPerCell:
    """A boundary layer that gives every crop cell its own admin region.

    It isolates the provider cap. With one region and therefore one survey per
    crop, the admin-region (20%) and survey (15%) caps can never bind, so a
    rejection counted against `provider` is unambiguously the provider cap and
    not the tighter cap next to it. The synthetic tile id is one per drawn cell
    (`discover_pool._synthetic_tile`), which is what makes it a usable key.
    """

    def region_for(self, tile, centroid_lonlat):
        return tile.tile_id.replace("#", "-")


def _two_provider_plans(block: str, *, per_plan: int = 60):
    """Two products of DIFFERENT providers, on disjoint ground, in one block.

    `at_basemap` sorts before `nl_pdok`, and `discover_pool` draws its plans in
    sorted order, so the first one is offered every cell it has before the
    second is reached. Uncapped that means one provider takes the whole block -
    which is the domination §7.2 exists to stop, and what these fixtures make
    visible.
    """
    from data.aerial.corpus.discover_pool import DiscoveryPlan

    common = dict(route_id="cog", block=block, country="XX", crs=NZ_CRS,
                  licence_ref="CC-BY-4.0", geometry="orthophoto",
                  declared_bands=("R", "G", "B"), native_gsd_m=0.3,
                  delivered_gsd_m=0.3, route_rendered=False,
                  href="https://example.invalid/x.tif",
                  acquired_start=date(2021, 1, 1),
                  acquired_end=date(2021, 12, 31),
                  acquired_precision="range", boundaries=_RegionPerCell())
    return [
        DiscoveryPlan(source_id="at_basemap", product_id="at_basemap_ortho",
                      footprint=_footprint(per_plan, 0), **common),
        DiscoveryPlan(source_id="nl_pdok", product_id="nl_pdok_ortho",
                      footprint=_footprint(per_plan, per_plan), **common),
    ]


def _fake_strata(built_cells: int = 0, undecided_cells: int = 0) -> Strata:
    """A `Strata` whose first `built_cells` crop-cell columns of the standard
    row are built and whose next `undecided_cells` columns are undecided.

    Built by asking, for every 256 m Mollweide cell, which crop-cell column of
    the row its centre falls in - so the coded regions are defined in the same
    frame the sampler draws in, and the two cannot drift apart.
    """
    columns = max(built_cells + undecided_cells, 1)
    xmin, ymin, xmax, ymax = _row_rect(columns)
    pad = 4_000.0
    nz_to_moll = Transformer.from_crs(NZ_CRS, MOLLWEIDE, always_xy=True)
    moll_to_nz = Transformer.from_crs(MOLLWEIDE, NZ_CRS, always_xy=True)

    corners_x, corners_y = nz_to_moll.transform(
        [xmin - pad, xmax + pad, xmin - pad, xmax + pad],
        [ymin - pad, ymin - pad, ymax + pad, ymax + pad])
    mx0 = np.floor(min(corners_x) / _STRATA_CELL_M) * _STRATA_CELL_M
    my1 = np.ceil(max(corners_y) / _STRATA_CELL_M) * _STRATA_CELL_M
    width = int(np.ceil((max(corners_x) - mx0) / _STRATA_CELL_M)) + 1
    height = int(np.ceil((my1 - min(corners_y)) / _STRATA_CELL_M)) + 1

    transform = Affine(_STRATA_CELL_M, 0.0, mx0, 0.0, -_STRATA_CELL_M, my1)
    cols, rows = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    mxs, mys = transform * (cols.ravel(), rows.ravel())
    nxs, nys = moll_to_nz.transform(mxs, mys)

    column = np.floor((nxs - xmin) / CROP_SIZE_M)
    in_row = (nys >= ymin) & (nys < ymax)
    codes = np.full(nxs.shape, _UNDECIDED_CODE, dtype=np.int8)
    codes[in_row & (column >= 0) & (column < built_cells)] = _BUILT_CODE
    return Strata(codes=codes.reshape(height, width), transform=transform,
                  crs=CRS.from_string(MOLLWEIDE))


def _record_draws(monkeypatch):
    """Every ask put to the enumerator, so a test can see how much ground the
    sampler went looking for - which is what the shortfall pre-check bounds."""
    from data.aerial.corpus import discover_pool as module

    real = module.candidate_cells
    calls: list[dict] = []

    def recording(footprint, crs, seed, limit, **kwargs):
        cells = real(footprint, crs, seed, limit, **kwargs)
        calls.append({"limit": limit, "returned": len(cells)})
        return cells

    monkeypatch.setattr(module, "candidate_cells", recording)
    return calls


# ── the brief's three ────────────────────────────────────────────────────────
def test_a_block_whose_supply_is_short_is_capped_not_spun_on(monkeypatch):
    """The failure this whole design exists to avoid: looping forever against
    a quota the ground cannot satisfy. southern measured 0.8x.

    The last two assertions are the ones the guard has to earn. Without the
    pre-check the first two still pass - ten cells is all there is either way -
    so a test that stopped there would be exactly the worthless guard-test this
    branch has already caught twice.
    """
    from data.aerial.corpus.discover_pool import CANDIDATES_PER_CROP, discover_pool

    calls = _record_draws(monkeypatch)
    result = discover_pool(plans=_one_block_plan(supply=10),
                           strata=_fake_strata(built_cells=10),
                           targets={"built": 100}, seed=1, caps=_LOOSE)
    assert result.shortfalls, "a short block must report, not silently succeed"
    assert len(result.entries) == 10

    assert calls, "the sampler must actually enumerate something"
    assert max(c["limit"] for c in calls) <= 10 * CANDIDATES_PER_CROP, (
        "the enumerator was asked for more ground than the census says exists; "
        "the shortfall pre-check did not reduce the target to the measured "
        "supply")
    assert len(calls) == 1, (
        "one bounded pass fills a target the census has already capped; more "
        "than one is the sampler retrying against a quota it was told up front "
        "it cannot reach")


def test_sampling_is_deterministic_under_seed():
    from data.aerial.corpus.discover_pool import discover_pool

    a = discover_pool(plans=_one_block_plan(supply=50), strata=_fake_strata(50),
                      targets={"built": 20}, seed=3, caps=_LOOSE)
    b = discover_pool(plans=_one_block_plan(supply=50), strata=_fake_strata(50),
                      targets={"built": 20}, seed=3, caps=_LOOSE)
    assert [e.crop_id for e in a.entries] == [e.crop_id for e in b.entries]
    assert len(a.entries) == 20

    c = discover_pool(plans=_one_block_plan(supply=50), strata=_fake_strata(50),
                      targets={"built": 20}, seed=4, caps=_LOOSE)
    assert [e.crop_id for e in c.entries] != [e.crop_id for e in a.entries], (
        "a different seed must draw different ground, or the seed is decorative")


def test_the_refiner_is_called_only_for_undecidable_cells():
    from data.aerial.corpus.discover_pool import discover_pool

    seen = []

    def refiner(cells):
        seen.extend(cells)
        return ["agriculture"] * len(cells)

    strata = _fake_strata(built_cells=5, undecided_cells=15)
    result = discover_pool(plans=_one_block_plan(supply=20), strata=strata,
                           targets={"built": 5, "agriculture": 5}, seed=1,
                           cover_refiner=refiner, caps=_LOOSE)
    assert 0 < len(seen) <= 15, "refiner must see undecidable cells only"
    for ref in seen:
        lon, lat = _centroid_lonlat(ref)
        assert strata.classify(lon, lat) is None, (
            f"the refiner was handed {ref}, which the strata already decided")
    assert not result.shortfalls, result.shortfalls
    assert len(result.entries) == 10


def test_a_refiner_that_cannot_decide_a_cell_drops_it_rather_than_guessing():
    """Requirement 3 at the pool boundary, and the fifth silent starvation this
    project does NOT have. The refiner returns None for the cells whose
    WorldCover read failed - one raised inside the refiner, one straddled a
    tile seam - and `discover_pool` must leave that ground UNUSED. A cell
    defaulted into a family is indistinguishable from a measured one once it
    is in the pool, and the pool is what the corpus mix is computed from."""
    from data.aerial.corpus.discover_pool import discover_pool

    handed = []

    def refiner(cells):
        # Every third cell is one the refiner could not decide.
        handed.extend(cells)
        return [None if i % 3 == 0 else "agriculture"
                for i in range(len(handed) - len(cells), len(handed))]

    strata = _fake_strata(built_cells=0, undecided_cells=30)
    result = discover_pool(plans=_one_block_plan(supply=30), strata=strata,
                           targets={"agriculture": 30}, seed=1,
                           cover_refiner=refiner, caps=_LOOSE)
    assert result.entries, "the decidable cells must still make a pool"
    assert len(result.entries) < len(handed), (
        "every cell handed to the refiner ended up in the pool, so the ones it "
        "returned None for were defaulted into agriculture rather than dropped")
    assert result.shortfalls, (
        "the undecided cells cost entries, and a shortfall is how the pool says "
        "so - filling silently is the starvation this asserts against")


def test_a_pool_is_reproducible_from_the_seed_and_the_same_refiner():
    """Determinism, with the refiner in the loop. Refinement is now
    thread-parallel, so this is the assertion that catches a pool whose
    contents depend on which read happened to come back first."""
    from data.aerial.corpus.discover_pool import discover_pool

    def build():
        calls = {"n": 0}

        def refiner(cells):
            out = []
            for _ in cells:
                calls["n"] += 1
                out.append(("agriculture", "forest", None)[calls["n"] % 3])
            return out

        return discover_pool(plans=_one_block_plan(supply=40),
                             strata=_fake_strata(built_cells=0,
                                                 undecided_cells=40),
                             targets={"agriculture": 12, "forest": 12}, seed=7,
                             cover_refiner=refiner, caps=_LOOSE)

    first, second = build(), build()
    assert [e.crop_id for e in first.entries] == [e.crop_id for e in second.entries]
    assert first.shortfalls == second.shortfalls


def _centroid_lonlat(ref):
    to_wgs = Transformer.from_crs(ref.crs, "EPSG:4326", always_xy=True)
    xmin, ymin, xmax, ymax = ref.bbox
    return to_wgs.transform((xmin + xmax) / 2.0, (ymin + ymax) / 2.0)


# ── what the pre-check actually records ──────────────────────────────────────
def test_the_measured_supply_replaces_the_target_it_could_not_meet():
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=10),
                           strata=_fake_strata(built_cells=10),
                           targets={"built": 100}, seed=1, caps=_LOOSE)
    (block,) = result.blocks
    assert block.block == "southern"
    assert block.target["built"] == 100
    assert block.supply["built"] == 10
    assert block.capped["built"] == 10, (
        "the target must be REDUCED to the measured supply, not retried")
    assert result.shortfalls == {"southern/built": 90}
    assert "supply" in result.reasons["southern/built"]


def test_a_capped_blocks_deficit_moves_to_a_block_with_headroom():
    from data.aerial.corpus.discover_pool import discover_pool

    plans = (_one_block_plan(supply=4, block="southern")
             + _one_block_plan(supply=60, block="naip", source_id="us_naip",
                               product_id="us_naip_dop", region="california"))
    # PILOT_BLOCK_SHARES renormalised over the two blocks present is southern
    # 0.3 / naip 0.7, so 40 built splits 12 / 28. southern's ground holds 4, so
    # 8 crops are freed and naip - which has 60 - has to absorb them.
    result = discover_pool(plans=plans, strata=_fake_strata(60),
                           targets={"built": 40}, seed=5, caps=_LOOSE)
    by_block = {b.block: b for b in result.blocks}
    assert by_block["southern"].capped["built"] == 4
    assert by_block["southern"].final["built"] == 4
    moved = {r.unit: r for r in result.redistribution}
    assert "built" in moved
    assert moved["built"].moved.get("naip", 0) > 0
    assert by_block["naip"].final["built"] > by_block["naip"].capped["built"]
    assert len(result.entries) == 40, (
        "the whole target is still met - the deficit went somewhere with ground")


def test_undecided_ground_is_supply_only_for_the_units_the_rasters_cannot_decide():
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=20),
                           strata=_fake_strata(built_cells=0,
                                               undecided_cells=20),
                           targets={"built": 5, "forest": 5}, seed=1, caps=_LOOSE,
                           cover_refiner=lambda cells: ["forest"] * len(cells))
    (block,) = result.blocks
    assert block.supply["built"] == 0, (
        "undecided ground can never fill `built` - the rasters decide that one, "
        "and they said no")
    # Measured 20 on this host - the whole 20-cell footprint is undecided and
    # forest is one of the three units that ground can become. Asserted loosely
    # because the exact figure is a projection round-trip away from the census;
    # the point is that it is not zero.
    assert block.supply["forest"] >= 15
    assert result.shortfalls == {"southern/built": 5}
    assert len(result.entries) == 5


def test_without_a_refiner_the_refinable_units_are_reported_not_defaulted():
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=20),
                           strata=_fake_strata(built_cells=5,
                                               undecided_cells=15),
                           targets={"built": 5, "agriculture": 5}, seed=1,
                           caps=_LOOSE)
    assert result.entries and len(result.entries) == 5
    assert set(result.shortfalls) == {"southern/agriculture"}
    assert "refin" in result.reasons["southern/agriculture"]


def test_a_unit_that_is_rare_in_the_footprint_is_still_filled():
    """A fixed oversample passes on a dense test footprint and fails on a real one.

    Measured with the ask fixed at CANDIDATES_PER_CROP x the target: a 400-cell
    footprint holding 10 built cells filled 2 of 10 and reported 98 short, and
    the numbers get worse the more realistic they get - built is ~2% of NAIP's
    ground, so four draws per crop wanted finds almost none of it and the 36%
    built quota would come back all but empty with no error raised.

    The census already knows the mix. The ask has to be derived from it.
    """
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=400),
                           strata=_fake_strata(built_cells=10,
                                               undecided_cells=390),
                           targets={"built": 10}, seed=1, caps=_LOOSE)
    assert not result.shortfalls, result.reasons
    assert len(result.entries) == 10


def test_the_ask_is_bounded_however_rare_the_wanted_unit_is():
    """Deriving the ask from the mix must not turn a needle-in-a-haystack unit
    into an unbounded draw: one cell of built ground in a 400-cell footprint
    would otherwise ask for 400x the target."""
    from data.aerial.corpus.discover_pool import (
        MAX_CELLS_PER_PASS, discover_pool)
    import data.aerial.corpus.discover_pool as module

    asked = []
    real = module.candidate_cells
    try:
        module.candidate_cells = lambda f, c, seed, limit, **kw: (
            asked.append(limit) or real(f, c, seed, limit, **kw))
        discover_pool(plans=_one_block_plan(supply=400),
                      strata=_fake_strata(built_cells=1, undecided_cells=399),
                      targets={"built": 1}, seed=1,
                      max_rounds=1)
    finally:
        module.candidate_cells = real
    assert asked and max(asked) <= MAX_CELLS_PER_PASS


def test_the_point_a_cell_is_classified_at_is_the_centroid_it_records():
    """Two ways to put a cell on the globe, measured on this host:

        rasterio.warp.transform_bounds   202.2 us  ->  17.2 s per 85,000
        a cached pyproj point transform    1.2 us  ->   0.1 s per 85,000

    Every DRAWN cell has to be classified and most are discarded, so the draw
    cannot afford the first one; every ACCEPTED cell records a centroid, and
    that value has to mean the same thing it means in `plan_pool.build_pool`,
    which uses the bbox midpoint. So both live here - and they have to name the
    same ground, or the crop would be classified as one place and shipped as
    another.
    """
    from data.aerial.corpus.discover_pool import _centroid_lonlat, _draw_point
    from data.aerial.corpus.footprint_index import candidate_cells

    (ref,) = candidate_cells(_footprint(1), NZ_CRS, seed=1, limit=1)
    fast = _draw_point(NZ_CRS, ref)
    exact = _centroid_lonlat(NZ_CRS, ref.bbox)
    assert max(abs(a - b) for a, b in zip(fast, exact)) < 1e-5, (
        f"{fast} and {exact} are more than about a metre apart")


def test_a_target_naming_something_that_is_not_a_quota_unit_is_refused():
    from data.aerial.corpus.discover_pool import discover_pool
    from data.aerial.corpus.plan_pool import NotAQuotaUnitError

    with pytest.raises(NotAQuotaUnitError):
        discover_pool(plans=_one_block_plan(supply=4),
                      strata=_fake_strata(4), targets={"suburban": 2}, seed=1)


def test_crops_drawn_from_one_footprint_never_overlap():
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=50),
                           strata=_fake_strata(50), targets={"built": 30},
                           seed=11, caps=_LOOSE)
    boxes = [e.bbox for e in result.entries]
    assert len(set(boxes)) == len(boxes)
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (a[0] < b[2] and b[0] < a[2]
                        and a[1] < b[3] and b[1] < a[3]), "crops overlap"


# ── the §7.2 anti-dominance caps ─────────────────────────────────────────────
_PROVIDER_A = "geoland.at"        # at_basemap, drawn first
_PROVIDER_B = "Kadaster / PDOK"   # nl_pdok, drawn second


def test_a_block_dominated_by_one_provider_is_capped_and_the_cap_is_named():
    """The measured reason this task exists: NAIP has 25.4x the headroom of its
    quota, `southern` has 0.8x. A draw that takes whatever the first footprint
    offers ships one provider's imagery as the corpus.

    The fixture reproduces that at test scale - `at_basemap` is offered 60
    cells before `nl_pdok` is reached at all, against a target of 20 - so an
    uncapped run gives provider A all 20. Every assertion below is one the cap
    has to earn: with the cap application removed the mix is 20/0 and
    `cap_binds` is empty, and three of the four fail.
    """
    from collections import Counter

    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_two_provider_plans(block="eu_rest"),
                           strata=_fake_strata(built_cells=120),
                           targets={"built": 20}, seed=7)
    counts = Counter(e.provider for e in result.entries)
    assert len(result.entries) == 20, (
        "the cap redirects the draw to the other provider; it must not shrink "
        "a block whose ground is there")
    assert max(counts.values()) <= 10, (
        f"no provider may hold more than half a non-exempt block: {dict(counts)}")
    assert set(counts) == {_PROVIDER_A, _PROVIDER_B}, (
        f"both providers must reach the pool, not just the first drawn: "
        f"{dict(counts)}")
    assert result.cap_binds.get("provider", 0) > 0, (
        f"the cap that bound must be named and counted: {dict(result.cap_binds)}")


def test_the_capped_draw_is_still_deterministic_under_seed():
    """Same seed, same footprints, same strata, same caps -> same pool. The
    caps move which crops are taken, so this has to be re-earned: a cap
    evaluated against a dict iterated in insertion order would drift."""
    from data.aerial.corpus.discover_pool import discover_pool

    runs = [discover_pool(plans=_two_provider_plans(block="eu_rest"),
                          strata=_fake_strata(built_cells=120),
                          targets={"built": 20}, seed=7) for _ in range(2)]
    assert ([e.crop_id for e in runs[0].entries]
            == [e.crop_id for e in runs[1].entries])
    assert dict(runs[0].cap_binds) == dict(runs[1].cap_binds)
    assert runs[0].deferred_caps == runs[1].deferred_caps


def test_the_provider_cap_is_not_applied_to_the_exempt_blocks():
    """Parent §3 DEFINES `naip` and `southern` as single programmes, so a
    provider cap makes them infeasible by construction. Asserted on the
    behaviour of a run, not on the value of the frozenset: a cap applied to the
    wrong block list would leave that constant untouched.
    """
    from collections import Counter

    from data.aerial.corpus.discover_pool import discover_pool
    from data.aerial.corpus.plan_pool import DEFAULT_POOL_CAPS

    assert DEFAULT_POOL_CAPS.provider_exempt_blocks == frozenset(
        {"naip", "southern"})

    for block in ("naip", "southern"):
        result = discover_pool(plans=_two_provider_plans(block=block),
                               strata=_fake_strata(built_cells=120),
                               targets={"built": 20}, seed=7)
        counts = Counter(e.provider for e in result.entries)
        assert len(result.entries) == 20
        assert counts[_PROVIDER_A] == 20, (
            f"{block} is exempt from the provider cap, so the first product "
            f"drawn must be allowed the whole block: {dict(counts)}")
        assert result.cap_binds["provider"] == 0, (
            f"{block} must record no provider rejections: {dict(result.cap_binds)}")

    for block in ("eu_rest", "si_neighbours"):
        result = discover_pool(plans=_two_provider_plans(block=block),
                               strata=_fake_strata(built_cells=120),
                               targets={"built": 20}, seed=7)
        counts = Counter(e.provider for e in result.entries)
        assert counts[_PROVIDER_A] <= 10, (
            f"{block} is NOT exempt and must be held to half: {dict(counts)}")
        assert result.cap_binds["provider"] > 0


def test_the_source_tile_cap_is_declared_deferred_not_silently_skipped():
    """The one §7.2 cap this stage cannot evaluate, and the proof of why.

    Discovery draws from ground, not from a tile index, so the tile on each
    entry is the crop's own cell. The last assertion MEASURES that - every
    entry carries a tile id no other entry shares - because that is what makes
    a 4-crops-per-tile cap unable to bind. If it ever stopped being true the
    deferral would be hiding a guarantee that could have been made, and this
    test would say so instead of the deferral quietly outliving its reason.
    """
    from data.aerial.corpus.discover_pool import (
        DEFERRED_CAP_REASONS, DISCOVERY_DEFERRED_CAPS, DISCOVERY_ENFORCED_CAPS,
        discover_pool)
    from data.aerial.corpus.plan_pool import DEFAULT_POOL_CAPS, POOL_CAP_NAMES

    result = discover_pool(plans=_two_provider_plans(block="eu_rest"),
                           strata=_fake_strata(built_cells=120),
                           targets={"built": 20}, seed=7)

    assert result.deferred_caps == DISCOVERY_DEFERRED_CAPS == ("source_tile",)
    assert "source_tile" not in result.cap_binds, (
        "a deferred cap must be ABSENT from cap_binds; a 0 there reads as "
        "'enforced, never bound', which is the silence this is meant to break")
    assert set(result.cap_binds) == set(DISCOVERY_ENFORCED_CAPS)
    assert set(result.cap_binds) | set(result.deferred_caps) == set(POOL_CAP_NAMES), (
        "every pool-stage §7.2 cap must be accounted for as either enforced "
        "or declared deferred - never merely missing")
    assert "source_tile" in DEFERRED_CAP_REASONS, "the deferral needs a reason"

    tile_ids = [e.tile_id for e in result.entries]
    assert len(tile_ids) > DEFAULT_POOL_CAPS.source_tile_max
    assert len(set(tile_ids)) == len(tile_ids), (
        "the deferral rests on one synthetic tile per crop; if crops shared "
        "tiles the cap COULD bind and deferring it would hide a real guarantee")


def test_a_single_region_block_by_default_is_held_to_the_survey_cap():
    """The default caps are the design caps, measured on a run rather than read
    off the dataclass. One product, one region, one year is exactly what the
    survey cap (product x region x year, 15%) is written for, so a block of 20
    stops at 3 - and reports the other 17 rather than shipping them.
    """
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=50),
                           strata=_fake_strata(built_cells=50),
                           targets={"built": 20}, seed=3)
    assert len(result.entries) == 3, (
        f"int(0.15 * 20) == 3 is the whole survey a single-region block has; "
        f"got {len(result.entries)} - the default caps are not the design caps")
    assert result.cap_binds["survey"] > 0
    assert result.shortfalls == {"southern/built": 17}, (
        "the crops the cap refused are REPORTED short, never quietly dropped")


def test_a_unit_held_short_by_a_cap_says_which_cap_in_its_reason():
    """A cap-held unit must not be reported as an unlucky draw: `_reason`'s
    draw branch tells the reader to raise the pass budget, which would spend a
    national footprint's worth of draws against a limit that will not move."""
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=50),
                           strata=_fake_strata(built_cells=50),
                           targets={"built": 20}, seed=3)
    reason = result.reasons["southern/built"]
    assert "survey" in reason and "§7.2" in reason, reason
    assert reason.startswith("caps:"), reason
    assert "raise `candidates_per_crop`" not in reason, (
        f"the draw-budget advice must not survive next to a cap that will not "
        f"move for it: {reason}")


def test_a_crop_with_no_resolvable_admin_region_is_refused_and_counted():
    from data.aerial.corpus.discover_pool import discover_pool

    plan = _one_block_plan(supply=10)[0]
    blind = dataclasses.replace(plan, boundaries=None)
    result = discover_pool(plans=[blind], strata=_fake_strata(10),
                           targets={"built": 5}, seed=1)
    assert not result.entries
    assert any("admin_region_unresolved" in r.reason for r in result.refusals)


# ── resolution: from drawn ground to a real asset href ───────────────────────
#
# A cell drawn from a footprint has no asset href, and on an item-index route
# (STAC, WFS) there is nothing to fetch without one - measured live by Task 8,
# 0 of 36. These fixtures stand in for a route's own index: a FIXED item list,
# handed to the real matcher, so no test reaches the network and the matching
# under test is the matching production runs.
def _tile_for_cell(ix: int, iy: int, *, crs: str = NZ_CRS,
                   source_id: str = "nz_linz",
                   product_id: str = "nz_linz_aerial",
                   tile_id: str | None = None, href: str | None = None,
                   native_gsd_m: float = 0.3):
    """One catalogue item covering exactly one crop cell."""
    from data.aerial.corpus.lattice import Cell, cell_bbox
    from data.aerial.types import SourceTile

    cell = Cell(crs=crs, size_m=CROP_SIZE_M, ix=ix, iy=iy)
    tid = tile_id if tile_id is not None else f"item_{ix}_{iy}"
    return SourceTile(
        source_id=source_id, product_id=product_id, tile_id=tid,
        bbox=cell_bbox(cell), tile_crs=crs, native_gsd_m=native_gsd_m,
        acquired_start=date(2022, 3, 4), acquired_end=date(2022, 3, 4),
        acquired_precision="day",
        href=href if href is not None else f"https://items.invalid/{tid}.tif")


def _row_items(n_cells: int, offset_cells: int = 0, **kw):
    """The catalogue's answer for `_footprint(n_cells, offset_cells)`."""
    cell = _origin_cell()
    return [_tile_for_cell(cell.ix + offset_cells + i, cell.iy, **kw)
            for i in range(n_cells)]


def _fixed_index(tiles, calls: list | None = None):
    """A `tile_resolver` over a fixed item list.

    Stands in for `smoke_build.driver_tile_resolver` with the driver's answer
    already in hand: the matching is the real one, only the query is faked,
    which is the same device `cover_refiner` uses for WorldCover.
    """
    from data.aerial.corpus.discover_pool import match_cells_to_tiles

    def resolve(plan, refs):
        if calls is not None:
            calls.append(tuple(f"{r.col}:{r.row}" for r in refs))
        return match_cells_to_tiles(plan.crs, refs, tiles)

    return resolve


def _resolution_of(result, key: str = "nz_linz/nz_linz_aerial"):
    return next(r for r in result.resolution if r.key == key)


def test_a_cell_inside_an_items_footprint_resolves_to_that_items_href():
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=8),
                           strata=_fake_strata(built_cells=8),
                           targets={"built": 8}, seed=1, caps=_LOOSE,
                           tile_resolver=_fixed_index(_row_items(8)))
    assert len(result.entries) == 8
    hrefs = {t.href: t for t in _row_items(8)}
    for entry in result.entries:
        assert entry.href in hrefs, (
            f"{entry.crop_id} carries {entry.href!r}, which is not an asset "
            f"href from the route's own index")
        assert entry.tile.href == entry.href
        assert entry.tile_id == hrefs[entry.href].tile_id
        # The item's own date, not the plan's declared window: the index is
        # the only place a per-tile date exists on these routes.
        assert entry.acquired_precision == "day"
    assert _resolution_of(result).resolved == 8
    assert _resolution_of(result).dropped == 0
    assert result.fetchable == 8


def test_a_cell_no_item_covers_is_dropped_and_the_drop_is_counted():
    """Half the ground is in the index and half is not. The half that is not
    must leave the pool WITH A COUNTED REASON - this plan has already closed
    three silent-starvation bugs and an uncounted drop would be the fourth."""
    from data.aerial.corpus.discover_pool import discover_pool

    covered = _row_items(4)                      # cells 0-3 of an 8-cell row
    result = discover_pool(plans=_one_block_plan(supply=8),
                           strata=_fake_strata(built_cells=8),
                           targets={"built": 8}, seed=1, caps=_LOOSE,
                           tile_resolver=_fixed_index(covered))
    assert len(result.entries) == 4
    res = _resolution_of(result)
    assert res.resolved == 4
    assert res.dropped == 4, res
    assert res.dropped_by_reason.get("no_covering_item") == 4, res
    assert result.fetchable == 4
    assert any("no_covering_item" in r.reason for r in result.refusals), (
        "a dropped cell must be reported, not merely absent from the pool")
    assert "southern/built" in result.shortfalls
    assert "no_covering_item" in result.reasons["southern/built"], (
        result.reasons["southern/built"])


def test_resolution_is_batched_not_one_query_per_cell():
    """39,209 cells at one query each is tens of thousands of requests against
    public national catalogues. This fails the moment somebody resolves per
    cell: the resolver is called once per (plan, pass), never once per cell."""
    from data.aerial.corpus.discover_pool import MAX_DRAW_ROUNDS, discover_pool

    calls: list = []
    result = discover_pool(plans=_one_block_plan(supply=60),
                           strata=_fake_strata(built_cells=60),
                           targets={"built": 40}, seed=1, caps=_LOOSE,
                           tile_resolver=_fixed_index(_row_items(60), calls))
    assert len(result.entries) == 40
    assert calls, "the resolver was never called at all"
    assert len(calls) <= MAX_DRAW_ROUNDS, (
        f"one plan drawn over at most {MAX_DRAW_ROUNDS} passes must not cost "
        f"{len(calls)} resolver calls; that is per-cell querying")
    assert max(len(c) for c in calls) > 1, (
        "every call carried one cell, which is per-cell querying wearing a "
        "batch interface")


def test_the_resolved_pool_is_deterministic_under_seed():
    from data.aerial.corpus.discover_pool import discover_pool

    def run(seed):
        return discover_pool(plans=_one_block_plan(supply=50),
                             strata=_fake_strata(built_cells=50),
                             targets={"built": 20}, seed=seed, caps=_LOOSE,
                             tile_resolver=_fixed_index(_row_items(50)))

    a, b = run(3), run(3)
    assert [(e.crop_id, e.href) for e in a.entries] == \
           [(e.crop_id, e.href) for e in b.entries]
    assert len(a.entries) == 20
    assert [e.crop_id for e in run(4).entries] != [e.crop_id for e in a.entries]


def test_when_the_index_answers_nothing_the_fetchable_count_collapses():
    """THE LOAD-BEARING PROOF. Break the resolution - an index that returns no
    items - and the pool's fetchable count must go to zero with the reason
    named. A guard whose test passes with the guard removed has happened three
    times on this branch; this one cannot."""
    from data.aerial.corpus.discover_pool import discover_pool

    common = dict(plans=_one_block_plan(supply=8),
                  strata=_fake_strata(built_cells=8),
                  targets={"built": 8}, seed=1, caps=_LOOSE)
    working = discover_pool(tile_resolver=_fixed_index(_row_items(8)), **common)
    broken = discover_pool(tile_resolver=_fixed_index([]), **common)

    assert working.fetchable == 8
    assert broken.fetchable == 0, (
        "an index that answers nothing must leave nothing fetchable")
    assert not broken.entries
    assert _resolution_of(broken).dropped == 8
    assert _resolution_of(broken).dropped_by_reason == {"no_covering_item": 8}
    assert any("no_covering_item" in r.reason for r in broken.refusals)


def test_an_item_in_another_crs_than_the_crop_lattice_is_dropped_not_paired():
    """`fetch` windows a crop out of its tile by raw bbox arithmetic, so a tile
    whose CRS is not the crop's cannot be read at all. Pairing them would ship
    a pool that fetches nothing and blames the raster driver."""
    from data.aerial.corpus.discover_pool import discover_pool

    elsewhere = [dataclasses.replace(t, tile_crs="EPSG:32760")
                 for t in _row_items(8)]
    result = discover_pool(plans=_one_block_plan(supply=8),
                           strata=_fake_strata(built_cells=8),
                           targets={"built": 8}, seed=1, caps=_LOOSE,
                           tile_resolver=_fixed_index(elsewhere))
    assert not result.entries
    assert _resolution_of(result).dropped_by_reason == {"tile_crs_mismatch": 8}


def test_a_rendered_route_needs_no_index_and_is_counted_fetchable():
    """WMS/WMTS have no item index and never needed one: the request is built
    from the bbox. They must not be dropped for failing to resolve."""
    from data.aerial.corpus.discover_pool import discover_pool

    plan = dataclasses.replace(_one_block_plan(supply=8)[0],
                               route_rendered=True,
                               href="https://wms.invalid/service")
    result = discover_pool(plans=[plan], strata=_fake_strata(built_cells=8),
                           targets={"built": 8}, seed=1, caps=_LOOSE,
                           tile_resolver=_fixed_index([]))
    assert len(result.entries) == 8
    assert result.fetchable == 8
    assert all(e.href == "https://wms.invalid/service" for e in result.entries)
    assert _resolution_of(result).route_rendered


def test_a_bucket_holds_its_cells_whole_so_a_bbox_query_cannot_miss_an_item():
    """The property the whole batching argument rests on.

    One query per bucket is only sound because every crop cell lies INSIDE one
    bucket: an item covering any part of such a cell must intersect the
    bucket's bbox, so a bbox query for the bucket returns it. A bucket size
    that was not a whole number of crop cells would put cells on a boundary and
    a cell's covering item could sit outside the box that was asked about -
    silently, as a `no_covering_item` drop.
    """
    from data.aerial.corpus.discover_pool import (
        RESOLUTION_BUCKET_M, resolution_buckets,
    )
    from data.aerial.corpus.lattice import CROP_SIZE_M

    assert RESOLUTION_BUCKET_M % CROP_SIZE_M == 0, (
        f"{RESOLUTION_BUCKET_M} m is not a whole number of {CROP_SIZE_M} m "
        f"crop cells, so a crop cell can straddle two buckets")

    cell = _origin_cell()
    refs = tuple(_row_refs(cell, n=64))
    buckets = resolution_buckets(refs)
    assert 1 < len(buckets) < len(refs), (
        f"64 cells in a row must share buckets and span more than one; got "
        f"{len(buckets)}")
    placed = 0
    for (bx0, by0, bx1, by1), indices in buckets:
        for i in indices:
            x0, y0, x1, y1 = refs[i].bbox
            assert bx0 <= x0 and x1 <= bx1 and by0 <= y0 and y1 <= by1, (
                f"cell {refs[i]} is not wholly inside its own bucket")
            placed += 1
    assert placed == len(refs), "every cell must be in exactly one bucket"


def _row_refs(cell, n: int):
    from data.aerial.corpus.footprint_index import CellRef
    from data.aerial.corpus.lattice import Cell, cell_bbox

    for i in range(n):
        c = Cell(crs=NZ_CRS, size_m=CROP_SIZE_M, ix=cell.ix + i, iy=cell.iy)
        yield CellRef(crs=NZ_CRS, col=c.ix, row=c.iy, bbox=cell_bbox(c))


def test_without_a_resolver_an_item_index_route_is_reported_unfetchable():
    """The pre-Task-11 behaviour, kept for the offline tests that rely on it -
    but no longer silent. A synthetic tile on an item-index route is a crop
    with nothing to fetch, and the result says so as a NUMBER."""
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=8),
                           strata=_fake_strata(built_cells=8),
                           targets={"built": 8}, seed=1, caps=_LOOSE)
    assert len(result.entries) == 8
    assert result.fetchable == 0
    res = _resolution_of(result)
    assert res.kept_unfetchable == 8
    assert "no_tile_resolver" in res.reason
