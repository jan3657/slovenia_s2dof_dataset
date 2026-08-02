"""Candidate pool construction (design D3, §7.1, §7.2).

No network: tiles are supplied by the caller, exactly as `build_pool`'s
signature requires.

    python -m pytest data/aerial/tests/test_corpus_plan_pool.py -v
"""
from __future__ import annotations

from collections import Counter
from datetime import date

import pytest

from data.aerial.corpus.attribution import CentroidRegion
from data.aerial.corpus.lattice import CROP_SIZE_M, crop_cell_from_id
from data.aerial.corpus.plan_pool import (
    DEFAULT_POOL_CAPS, PILOT_BLOCK_SHARES, PILOT_CROPS, POOL_CAP_NAMES,
    POOL_OVERBUILD, DuplicateProductIdError, PoolCapLedger, PoolCaps,
    assert_unique_product_ids, build_pool, pool_targets,
)
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)
from data.aerial.types import SourceTile


def _rights(decision="allow"):
    r = {n: {"decision": decision, "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
         for n in RIGHTS}
    r["redistribute_model_outputs"] = {"decision": "unknown"}
    r["redistribute_weights"] = {"decision": "unknown"}
    return r


def _licence(lid="lic", decision="allow"):
    return Licence(id=lid, instrument="Test Licence", spdx=None,
                   snapshot_id=f"{lid}@2026-07-29", source_url="https://x",
                   text_sha256="a" * 64,
                   attribution={"required": True, "string": "(c) Test"},
                   rights=_rights(decision))


def _route(rid="cog", verification="verified_2026-07-29", delivered=0.5):
    return AccessRoute(id=rid, rendered=False, verification=verification,
                       delivered_gsd_m=delivered,
                       discovery={"driver": "stac", "endpoint": "https://x"},
                       transport={"driver": "https", "auth": "none"},
                       raster={"driver": "cog"})


def _product(pid, routes=None):
    return Product(id=pid, geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "deflate", "lossy": False},
                   licence="lic@2026-07-29",
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "stac_datetime"},
                   training_suitability={"rating": "preferred", "reasons": ["x"]},
                   access_routes=routes or [_route()])


def _registry(sources=None, decision="allow"):
    return Registry(licences={"lic": _licence(decision=decision)},
                    sources=sources or [
                        Source(id="si_dof", name="GURS DOF", block="si_neighbours",
                               countries=["SI"], products=[_product("dof050")])])


def _store(tmp_path, pairs=(("si_dof", "dof050", "cog"),)):
    store = ProbeStore(tmp_path)
    for source_id, product_id, route_id in pairs:
        store.write(ProbeRecord(
            run_id="run_1", source_id=source_id, product_id=product_id,
            route_id=route_id, started_utc="2026-07-29T00:00:00Z",
            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
            route_probed=True))
    return store


def _tiles(n, *, source_id="si_dof", product_id="dof050", crs="EPSG:3794",
           x0=400_000.0, y0=80_000.0, size_m=20_480.0, day=4):
    """`n` tiles laid out west to east, each an exact multiple of the crop
    lattice so every tile contributes whole crops."""
    out = []
    for i in range(n):
        xmin = x0 + i * size_m
        out.append(SourceTile(
            source_id=source_id, product_id=product_id, tile_id=f"t{i:03d}",
            bbox=(xmin, y0, xmin + size_m, y0 + size_m), tile_crs=crs,
            native_gsd_m=0.5, acquired_start=date(2023, 5, day),
            acquired_end=date(2023, 5, day), acquired_precision="day",
            href=f"https://example.invalid/{i}.tif"))
    return out


def _boundaries():
    """One toy polygon covering every test tile, so the cap arithmetic below
    is about the caps and not about how the toy layer is drawn. Task 3 already
    proves two centroids in different polygons yield different units."""
    return CentroidRegion({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "toy"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[-180.0, -85.0], [180.0, -85.0], [180.0, 85.0], [-180.0, 85.0],
              [-180.0, -85.0]]]}}]}, property_name="name")


def _tiny_boundaries():
    """A layer that covers no test tile, so the centroid lookup misses."""
    return CentroidRegion({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "elsewhere"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[100.0, 10.0], [101.0, 10.0], [101.0, 11.0], [100.0, 11.0],
              [100.0, 10.0]]]}}]}, property_name="name")


# ── targets ───────────────────────────────────────────────────────────────────
def test_pilot_constants_match_the_design():
    assert PILOT_CROPS == 50_000
    assert POOL_OVERBUILD == 1.7
    assert PILOT_BLOCK_SHARES == {"si_neighbours": 0.20, "eu_rest": 0.30,
                                  "naip": 0.35, "southern": 0.15}


def test_pool_targets_sum_exactly_to_the_overbuilt_total():
    t = pool_targets()
    assert sum(t.values()) == round(PILOT_CROPS * POOL_OVERBUILD) == 85_000


def test_pool_targets_follow_the_block_shares():
    t = pool_targets()
    assert t == {"si_neighbours": 17_000, "eu_rest": 25_500,
                 "naip": 29_750, "southern": 12_750}


def test_quota_shares_sum_to_exactly_one():
    """Spec D1: the five built families (suburban, dense_urban, industrial,
    transport, construction) merge into one quota unit. No cheap global layer
    distinguishes them - WorldCover has a single built class, and SMOD's
    gradient separates density, not function. The ten-family RemoteCLIP label
    is unaffected; only the quota unit changes."""
    from fractions import Fraction

    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES
    assert sum(QUOTA_FAMILY_SHARES.values()) == Fraction(1)
    assert set(QUOTA_FAMILY_SHARES) == {
        "built", "agriculture", "forest", "rural_village", "water", "mountain"}


def test_pool_targets_use_largest_remainder_so_nothing_is_lost():
    t = pool_targets(total_crops=7, shares={"si_neighbours": 0.2, "eu_rest": 0.3,
                                            "naip": 0.35, "southern": 0.15},
                     overbuild=1.0)
    assert sum(t.values()) == 7


# ── the gate is not optional ──────────────────────────────────────────────────
def test_a_product_that_is_not_release_ready_contributes_no_crops(tmp_path):
    reg = _registry(decision="deny")
    res = build_pool(registry=reg, probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 100}, seed=7, boundaries=_boundaries())
    assert res.entries == ()
    assert any(r.reason.startswith("not_release_ready") for r in res.refusals)


def test_an_unprobed_product_contributes_no_crops(tmp_path):
    res = build_pool(registry=_registry(), probe_store=ProbeStore(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 100}, seed=7, boundaries=_boundaries())
    assert res.entries == ()
    assert any("no probe record" in r.reason for r in res.refusals)


def test_duplicate_product_ids_across_sources_are_refused():
    reg = Registry(
        licences={"lic": _licence()},
        sources=[Source(id="si_dof", name="a", block="si_neighbours",
                        countries=["SI"], products=[_product("dof050")]),
                 Source(id="us_naip", name="b", block="naip",
                        countries=["US"], products=[_product("dof050")])])
    with pytest.raises(DuplicateProductIdError, match="dof050"):
        assert_unique_product_ids(reg)


# ── lattice and metadata ──────────────────────────────────────────────────────
def test_entries_sit_on_the_crop_lattice_in_the_tile_crs(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 20}, seed=7, boundaries=_boundaries())
    assert res.entries
    for e in res.entries:
        product, cell = crop_cell_from_id(e.crop_id)
        assert product == "dof050"
        assert cell.crs == "EPSG:3794" == e.crs
        assert e.bbox[2] - e.bbox[0] == CROP_SIZE_M
        assert e.bbox[0] % CROP_SIZE_M == 0.0 and e.bbox[1] % CROP_SIZE_M == 0.0


def test_entries_carry_provider_survey_region_and_licence(tmp_path):
    # The target must be large enough for the fraction caps to admit anything
    # at all: they are floors of a fraction of the block target, so at
    # target=4 the survey cap is floor(0.15 * 4) == 0 and the pool is empty
    # by arithmetic. The source-tile cap (4) is what bounds this one tile.
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 100}, seed=7, boundaries=_boundaries())
    e = res.entries[0]
    assert e.provider == "GURS"
    # attribution.admin_region_for upper-cases a unit of three characters or
    # fewer (so NAIP's "mn" reads "US-MN"); the toy polygon's name is exactly
    # three characters, so it comes back "TOY".
    assert e.admin_region == "SI-TOY"
    assert e.survey_id == "dof050:SI-TOY:2023"
    assert e.licence_ref == "lic@2026-07-29"
    assert e.route_id == "cog" and e.route_rendered is False
    assert e.native_gsd_m == 0.5 and e.delivered_gsd_m == 0.5
    assert e.geometry == "ortho" and e.declared_bands == ("R", "G", "B")


def test_centroid_is_wgs84_longitude_latitude(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 100}, seed=7, boundaries=_boundaries())
    lon, lat = res.entries[0].centroid_lonlat
    assert 13.0 < lon < 17.0 and 45.0 < lat < 47.0


def test_a_tile_in_a_geographic_crs_is_refused_not_reprojected(tmp_path):
    """D1: the lattice lives in a PROJECTED CRS. A degree-based bbox would
    make every metre-snapped id and every km² accounting wrong."""
    tiles = [SourceTile(source_id="si_dof", product_id="dof050", tile_id="geo",
                        bbox=(14.0, 46.0, 14.2, 46.2), tile_crs="EPSG:4326",
                        native_gsd_m=0.5, acquired_start=date(2023, 5, 4),
                        acquired_end=date(2023, 5, 4), acquired_precision="day",
                        href="https://example.invalid/geo.tif")]
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): tiles},
                     targets={"si_neighbours": 10}, seed=7, boundaries=_boundaries())
    assert res.entries == ()
    assert any(r.reason == "tile_crs_not_projected" for r in res.refusals)


def test_a_crop_whose_admin_region_cannot_be_resolved_is_refused_and_counted(tmp_path):
    """A country-level fallback would cap the whole block at 20% (design
    §7.2), so an unresolvable region is a counted refusal instead."""
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 10}, seed=7,
                     boundaries=_tiny_boundaries())
    assert res.entries == ()
    refusal = [r for r in res.refusals if r.reason.startswith("admin_region_unresolved")]
    assert refusal and "361" in refusal[0].reason


# ── caps ──────────────────────────────────────────────────────────────────────
def test_the_cap_ledger_declares_what_it_did_not_evaluate():
    """`PoolCapLedger` is shared with `discover_pool`, which cannot evaluate the
    source-tile cap because it draws from ground rather than from a tile index.
    A cap left out has to be VISIBLY out: absent from `binds`, named in
    `deferred`. A 0 in `binds` would read as 'enforced, never bound'."""
    ledger = PoolCapLedger(DEFAULT_POOL_CAPS, {"eu_rest": 1000},
                           enforced=[n for n in POOL_CAP_NAMES
                                     if n != "source_tile"])
    assert ledger.deferred == ("source_tile",)
    assert "source_tile" not in ledger.binds
    assert set(ledger.binds) | set(ledger.deferred) == set(POOL_CAP_NAMES)
    assert ledger.limit("provider", "eu_rest") == 500
    assert ledger.limit("survey", "eu_rest") == 150
    assert ledger.limit("admin_region", "eu_rest") == 200
    with pytest.raises(ValueError, match="unknown cap name"):
        PoolCapLedger(DEFAULT_POOL_CAPS, {}, enforced=["min_separation"])


def test_source_tile_cap_is_four(tmp_path):
    assert DEFAULT_POOL_CAPS.source_tile_max == 4
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(6)},
                     targets={"si_neighbours": 1000}, seed=7, boundaries=_boundaries())
    per_tile = Counter(t.tile_id for e in res.entries for t in e.tiles)
    assert max(per_tile.values()) <= 4
    # Six tiles at four crops each is 24 CROP-SLOTS, and all 24 are spent.
    # They buy 23 crops, not 24, because one accepted crop straddles the seam
    # between two abutting tiles - ground no single tile holds, so it was
    # unreachable before assembly and now costs both tiles' budgets.
    assert sum(per_tile.values()) == 24
    assert len(res.entries) == 23
    assert sum(1 for e in res.entries if len(e.tiles) > 1) == 1
    assert res.cap_binds["source_tile"] > 0


def test_spatial_cell_cap_is_thirty_for_si_neighbours(tmp_path):
    assert DEFAULT_POOL_CAPS.spatial_cell_max == 12
    assert DEFAULT_POOL_CAPS.spatial_cell_max_by_block["si_neighbours"] == 30
    caps = PoolCaps(source_tile_max=10_000)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 10_000}, caps=caps, seed=7, boundaries=_boundaries())
    per_cell = Counter(e.spatial_cell_id for e in res.entries)
    assert max(per_cell.values()) <= 30
    assert res.cap_binds["spatial_cell"] > 0


def test_spatial_cell_cap_is_twelve_outside_si_neighbours(tmp_path):
    reg = Registry(licences={"lic": _licence()},
                   sources=[Source(id="us_naip", name="NAIP", block="naip",
                                   countries=["US"],
                                   products=[_product("naip_visualization")])])
    tiles = _tiles(1, source_id="us_naip", product_id="naip_visualization",
                   crs="EPSG:26915", x0=400_000.0, y0=4_800_000.0)
    caps = PoolCaps(source_tile_max=10_000)
    res = build_pool(registry=reg,
                     probe_store=_store(tmp_path, [("us_naip", "naip_visualization",
                                                    "cog")]),
                     tiles_by_product={("us_naip", "naip_visualization"): tiles},
                     targets={"naip": 10_000}, caps=caps, seed=7, boundaries=_boundaries())
    per_cell = Counter(e.spatial_cell_id for e in res.entries)
    assert max(per_cell.values()) <= 12


def test_provider_cap_does_not_apply_to_naip(tmp_path):
    """Parent §3 defines naip as a single programme; a provider cap there
    would make the block infeasible by construction (design §7.2).

    Survey and region are relaxed for the same reason as in the provider-cap
    test below: one source over 40 same-dated tiles is one survey and one
    region, so those tighter caps would bind at 15 long before the provider
    exemption could be observed."""
    assert DEFAULT_POOL_CAPS.provider_exempt_blocks == frozenset({"naip", "southern"})
    caps = PoolCaps(survey_fraction=1.0, admin_region_fraction=1.0)
    reg = Registry(licences={"lic": _licence()},
                   sources=[Source(id="us_naip", name="NAIP", block="naip",
                                   countries=["US"],
                                   products=[_product("naip_visualization")])])
    res = build_pool(registry=reg,
                     probe_store=_store(tmp_path, [("us_naip", "naip_visualization",
                                                    "cog")]),
                     tiles_by_product={("us_naip", "naip_visualization"):
                                       _tiles(40, source_id="us_naip",
                                              product_id="naip_visualization",
                                              crs="EPSG:26915", x0=400_000.0,
                                              y0=4_800_000.0)},
                     targets={"naip": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 100          # 100 > 50% of the target
    assert res.cap_binds.get("provider", 0) == 0


def test_provider_cap_binds_at_half_the_block_target(tmp_path):
    """Survey and region are relaxed so the provider cap is the one under
    test: with a single source, all 60 tiles share one survey and one region,
    and those tighter caps would otherwise bind first."""
    caps = PoolCaps(survey_fraction=1.0, admin_region_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 50           # one provider, capped at 50%
    assert res.cap_binds["provider"] > 0
    assert res.shortfalls["si_neighbours"] == 50


def test_survey_cap_binds_at_fifteen_percent(tmp_path):
    caps = PoolCaps(provider_fraction=1.0, admin_region_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 15
    assert res.cap_binds["survey"] > 0


def test_admin_region_cap_binds_at_twenty_percent(tmp_path):
    caps = PoolCaps(provider_fraction=1.0, survey_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 20
    assert res.cap_binds["admin_region"] > 0


def test_shortfall_names_every_underfilled_block(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 500, "naip": 200}, seed=7, boundaries=_boundaries())
    assert res.shortfalls["naip"] == 200
    assert res.shortfalls["si_neighbours"] > 0


# ── determinism ───────────────────────────────────────────────────────────────
def test_the_same_seed_gives_the_same_pool(tmp_path):
    kw = dict(registry=_registry(), probe_store=_store(tmp_path),
              tiles_by_product={("si_dof", "dof050"): _tiles(6)},
              targets={"si_neighbours": 20})
    a = build_pool(seed=11, boundaries=_boundaries(), **kw)
    b = build_pool(seed=11, boundaries=_boundaries(), **kw)
    assert [e.crop_id for e in a.entries] == [e.crop_id for e in b.entries]


def test_a_different_seed_gives_a_different_spread_under_the_same_caps(tmp_path):
    kw = dict(registry=_registry(), probe_store=_store(tmp_path),
              tiles_by_product={("si_dof", "dof050"): _tiles(6)},
              targets={"si_neighbours": 20})
    a = build_pool(seed=11, boundaries=_boundaries(), **kw)
    b = build_pool(seed=12, boundaries=_boundaries(), **kw)
    assert {e.crop_id for e in a.entries} != {e.crop_id for e in b.entries}
    assert len(a.entries) == len(b.entries)


def test_entries_are_unique(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(6)},
                     targets={"si_neighbours": 24}, seed=7, boundaries=_boundaries())
    ids = [e.crop_id for e in res.entries]
    assert len(ids) == len(set(ids))


# --- a tile too small for the crop lattice (smoke build, 2026-07-30) ---------
def test_a_product_whose_tiles_hold_no_whole_crop_cell_is_refused_with_a_reason(tmp_path):
    """ch_swisstopo publishes 1 km items against a 1024 m crop cell, so no
    cell is ever fully contained. Before this refusal existed the product
    simply never appeared in the pool: route selectable, tiles discovered,
    nothing recorded anywhere. An absent product must be explained."""
    small = [SourceTile(
        source_id="si_dof", product_id="dof050", tile_id=f"s{i}",
        bbox=(400_000.0 + i * 1000.0, 80_000.0,
              400_000.0 + i * 1000.0 + 1000.0, 81_000.0),
        tile_crs="EPSG:3794", native_gsd_m=0.5, acquired_start=date(2023, 5, 4),
        acquired_end=date(2023, 5, 4), acquired_precision="day",
        href=f"https://example.invalid/{i}.tif") for i in range(3)]
    result = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                        tiles_by_product={("si_dof", "dof050"): small},
                        targets={"si_neighbours": 100}, seed=7,
                        boundaries=_boundaries())
    assert result.entries == ()
    reasons = [r.reason for r in result.refusals]
    assert any(r.startswith("no_crop_cells: 3 of 3 projected tile(s)") for r in reasons), reasons


def test_tiles_that_do_hold_crop_cells_raise_no_no_crop_cells_refusal(tmp_path):
    result = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                        tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                        targets={"si_neighbours": 10}, seed=7,
                        boundaries=_boundaries())
    assert result.entries
    assert not any(r.reason.startswith("no_crop_cells") for r in result.refusals)


# --- cells assembled from several small tiles (smoke build, 2026-07-30) ------
# ch_swisstopo publishes 1 km items. No 1024 m cell fits inside one, so before
# this the product could contribute NOTHING - 5,000 of the si_neighbours
# block's 10,000 crops and 41,291 km2 of reachable ground, permanently out of
# reach. A cell is admissible when the tiles around it COVER it.
def _grid_tiles(nx, ny, *, size_m=1000.0, x0=460_300.0, y0=99_900.0,
                crs="EPSG:3794", days=None):
    """`nx` x `ny` abutting square tiles, west to east then south to north."""
    out = []
    for i in range(nx):
        for j in range(ny):
            n = len(out)
            day = 4 if days is None else days[n % len(days)]
            xmin, ymin = x0 + i * size_m, y0 + j * size_m
            out.append(SourceTile(
                source_id="si_dof", product_id="dof050", tile_id=f"m{i}_{j}",
                bbox=(xmin, ymin, xmin + size_m, ymin + size_m), tile_crs=crs,
                native_gsd_m=0.5, acquired_start=date(2023, 5, day),
                acquired_end=date(2023, 5, day), acquired_precision="day",
                href=f"https://example.invalid/m{i}_{j}.tif"))
    return out


def _pool_over(tiles, tmp_path, **kw):
    return build_pool(registry=_registry(), probe_store=_store(tmp_path),
                      tiles_by_product={("si_dof", "dof050"): tiles},
                      targets=kw.pop("targets", {"si_neighbours": 100}),
                      seed=kw.pop("seed", 7), boundaries=_boundaries(), **kw)


def test_a_crop_cell_is_assembled_from_a_two_by_two_block_of_one_km_tiles(tmp_path):
    res = _pool_over(_grid_tiles(2, 2), tmp_path)
    assert len(res.entries) == 1
    e = res.entries[0]
    assert e.crop_id == "dof050__epsg3794__450_98"
    assert e.bbox == (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    assert len(e.tiles) == 4
    assert {t.tile_id for t in e.tiles} == {"m0_0", "m0_1", "m1_0", "m1_1"}
    assert not any(r.reason.startswith("no_crop_cells") for r in res.refusals)


def test_the_primary_tile_is_the_one_supplying_most_of_the_crop(tmp_path):
    """`tile_id` is one column in the shipped table and cannot hold four
    values, so it names the tile the crop is mostly made of - and the full
    list travels with it."""
    res = _pool_over(_grid_tiles(2, 2), tmp_path)
    e = res.entries[0]
    assert e.tiles[0] is e.tile
    assert e.tile_id == e.tile.tile_id == "m1_0"      # the largest overlap
    assert e.href == e.tile.href


def test_tiles_that_cannot_be_assembled_into_any_cell_are_still_refused(tmp_path):
    """A 3 x 1 km strip is 1000 m tall against a 1024 m cell: assembling more
    tiles cannot help, and the product must still say so out loud."""
    res = _pool_over(_grid_tiles(3, 1), tmp_path)
    assert res.entries == ()
    assert any(r.reason.startswith("no_crop_cells: 3 of 3 projected tile(s)")
               for r in res.refusals), [r.reason for r in res.refusals]


def test_a_crop_needing_more_tiles_than_the_cap_is_refused_and_counted(tmp_path):
    """Silent truncation is forbidden. 350 m tiles need a 4 x 4 block for one
    cell, which is over the cap of 9."""
    res = _pool_over(_grid_tiles(4, 4, size_m=350.0, x0=460_750.0, y0=100_250.0),
                     tmp_path)
    assert res.entries == ()
    reason = [r.reason for r in res.refusals if r.reason.startswith("too_many_source_tiles")]
    assert reason, [r.reason for r in res.refusals]
    assert "16" in reason[0] and "9" in reason[0]


def test_a_mosaicked_crop_of_one_flight_keeps_its_day_precision(tmp_path):
    res = _pool_over(_grid_tiles(2, 2), tmp_path)
    e = res.entries[0]
    assert e.acquired_precision == "day"
    assert e.acquired_start == e.acquired_end == date(2023, 5, 4)


def test_a_mosaicked_crop_of_several_flights_widens_its_acquisition(tmp_path):
    """Adjacent tiles can come from different flights. Recording the first
    tile's day for the whole crop would be a fabricated precision (parent §9);
    the honest answer is the span, at `range`."""
    res = _pool_over(_grid_tiles(2, 2, days=[4, 9, 21, 4]), tmp_path)
    e = res.entries[0]
    assert e.acquired_precision == "range"
    assert e.acquired_start == date(2023, 5, 4)
    assert e.acquired_end == date(2023, 5, 21)
    assert e.survey_id == "dof050:SI-TOY:2023"


def test_the_source_tile_cap_charges_every_contributing_tile(tmp_path):
    """§7.2 caps how many crops one source tile may carry. A mosaicked crop is
    carried by all of its tiles, so all of them are charged - otherwise a tile
    could appear in unlimited crops as long as it was never the largest."""
    caps = PoolCaps(source_tile_max=1)
    res = _pool_over(_grid_tiles(4, 4), tmp_path, caps=caps)
    assert res.entries
    used = [t.tile_id for e in res.entries for t in e.tiles]
    assert len(used) == len(set(used)), Counter(used)
    assert res.cap_binds["source_tile"] > 0


def test_a_mosaicked_pool_is_deterministic(tmp_path):
    tiles = _grid_tiles(4, 4)
    a = _pool_over(tiles, tmp_path, seed=3)
    b = _pool_over(tiles, tmp_path, seed=3)
    assert [(e.crop_id, tuple(t.tile_id for t in e.tiles)) for e in a.entries] \
        == [(e.crop_id, tuple(t.tile_id for t in e.tiles)) for e in b.entries]
