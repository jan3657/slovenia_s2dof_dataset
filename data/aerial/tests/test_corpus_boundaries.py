"""The admin boundary layer: licence hygiene, dispatch logic, real units.

The two normalised GeoJSON layers are DERIVED data and are not committed;
`scripts/fetch_admin_boundaries.py` reproduces them. Tests that need them skip
when they are absent. Everything else - the dispatch logic, the registry
entries, the archived licences and the evidence quotes - runs offline and
always.

    python -m pytest data/aerial/tests/test_corpus_boundaries.py -v
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from data.aerial.corpus.attribution import REQUIRED_GRANULARITY, admin_region_for
from data.aerial.corpus.boundaries import (
    BOUNDARIES_ROOT, DE_KREISE_LAYER_FILENAME, NE_LAYER_FILENAME,
    NE_UNIT_PROPERTY_BY_COUNTRY, MissingBoundaryLayerError, WaveARegions,
    load_wave_a_boundaries,
)
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.sources.stores import EvidenceStore, LicenceStore
from data.aerial.types import SourceTile

LICENCE_ROOT = Path("data/aerial/sources/licences")
EVIDENCE_ROOT = Path("data/aerial/sources/evidence")

# One real centroid per Wave A country, and the unit that must come back.
# Values measured against ne_10m_admin_1_states_provinces v5.1.1 on 2026-07-30.
REAL_CENTROIDS = {
    "US": ((-93.20, 44.90), "Minnesota"),
    "CH": ((8.54, 47.37), "Zürich"),
    "AT": ((11.40, 47.27), "Tirol"),
    "IT": ((13.24, 45.97), "Udine"),
    "ES": ((-3.70, 40.42), "Madrid"),
    "NL": ((5.12, 52.09), "Utrecht"),
    "NZ": ((174.77, -36.85), "Auckland"),
    "SI": ((14.51, 46.06), "Osrednjeslovenska"),
}
DE_CENTROID = (9.73, 52.37)          # Hannover; must NOT come back as "Niedersachsen"


def _tile(source_id="si_dof", product_id="dof050"):
    return SourceTile(source_id=source_id, product_id=product_id, tile_id="t",
                      bbox=(0.0, 0.0, 1024.0, 1024.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="year", href="https://example.invalid/x")


def _layers_present():
    return ((BOUNDARIES_ROOT / NE_LAYER_FILENAME).exists()
            and (BOUNDARIES_ROOT / DE_KREISE_LAYER_FILENAME).exists())


needs_layers = pytest.mark.skipif(
    not _layers_present(),
    reason="run `python scripts/fetch_admin_boundaries.py` to build the layers")


# ── the property table, which is where SI and DE differ ───────────────────────
def test_slovenia_reads_the_region_attribute_not_the_name():
    """Natural Earth's SI `name` is a municipality; only `region` carries the
    12 NUTS-3 statistical regions."""
    assert NE_UNIT_PROPERTY_BY_COUNTRY["SI"] == "region"
    assert NE_UNIT_PROPERTY_BY_COUNTRY["US"] == "name"


def test_germany_is_not_served_by_natural_earth():
    """NE admin-1 gives DE the 16 Bundesländer; Niedersachsen would be one
    administrative region and the 20% cap would bind at 3,000 of eu_rest's
    15,000. Germany must come from the Kreise layer."""
    assert "DE" not in NE_UNIT_PROPERTY_BY_COUNTRY


def test_every_wave_a_country_is_covered_by_one_layer_or_the_other():
    countries = {"US", "SI", "CH", "AT", "IT", "ES", "NL", "NZ", "DE"}
    assert countries - set(NE_UNIT_PROPERTY_BY_COUNTRY) == {"DE"}


def test_every_registered_country_is_covered_by_one_layer_or_the_other():
    """The rule the test above encodes, taken from the REGISTRY instead of a
    hand-kept list.

    `--national` refuses a declared country with no polygons, so a source
    promoted without its country in one of the two layers fails loudly rather
    than drawing zero cells - but it fails at run time, on a national pass
    somebody has already waited for. This catches the same thing at test time.
    Germany remains the one exception and is named, not excused.
    """
    from pathlib import Path

    from data.aerial.sources.loader import load_registry

    registry = load_registry(Path("data/aerial/sources/registry.yaml"))
    declared = {iso for src in registry.sources for iso in src.countries}
    assert declared - set(NE_UNIT_PROPERTY_BY_COUNTRY) == {"DE"}


# ── dispatch logic, offline ───────────────────────────────────────────────────
def _synthetic():
    """Two NE-shaped features (one DE, one SI) and one DE Kreis inside the DE
    polygon, so the dispatch can be exercised without the real layers."""
    ne = {"type": "FeatureCollection", "features": [
        {"type": "Feature",
         "properties": {"unit": "Niedersachsen", "iso_a2": "DE"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[9.0, 52.0], [10.0, 52.0], [10.0, 53.0], [9.0, 53.0], [9.0, 52.0]]]}},
        {"type": "Feature",
         "properties": {"unit": "Osrednjeslovenska", "iso_a2": "SI"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[14.0, 45.8], [15.0, 45.8], [15.0, 46.5], [14.0, 46.5], [14.0, 45.8]]]}},
    ]}
    de = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"unit": "03241-Region Hannover"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[9.4, 52.2], [9.9, 52.2], [9.9, 52.6], [9.4, 52.6], [9.4, 52.2]]]}},
    ]}
    return WaveARegions(ne, de)


def test_a_non_german_point_returns_the_natural_earth_unit():
    assert _synthetic().region_for(_tile(), (14.5, 46.0)) == "Osrednjeslovenska"


def test_a_german_point_returns_the_kreis_not_the_bundesland():
    got = _synthetic().region_for(_tile(), (9.73, 52.37))
    assert got == "03241-Region Hannover"
    assert got != "Niedersachsen"


def test_a_german_point_outside_the_kreise_layer_returns_none():
    """Not a silent downgrade to the Bundesland: the caller counts a refusal."""
    assert _synthetic().region_for(_tile(), (9.1, 52.9)) is None


def test_a_point_outside_every_polygon_returns_none():
    """Natural Earth 1:10m is land-only, so an offshore crop resolves to
    nothing and becomes a counted refusal in plan_pool."""
    assert _synthetic().region_for(_tile(), (0.0, 0.0)) is None


def test_the_resolver_plugs_into_admin_region_for():
    got = admin_region_for("ch_swisstopo", _tile("ch_swisstopo", "swissimage"),
                           (14.5, 46.0), country="CH", boundaries=_synthetic())
    assert got == "CH-Osrednjeslovenska"     # synthetic polygons; the wiring is the point


def test_a_missing_layer_names_the_command_that_builds_it(tmp_path):
    with pytest.raises(MissingBoundaryLayerError, match="fetch_admin_boundaries"):
        load_wave_a_boundaries(tmp_path)


# ── licence hygiene, offline ──────────────────────────────────────────────────
def test_both_boundary_licences_resolve_and_verify():
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    store = LicenceStore(LICENCE_ROOT)
    for lid in ("natural_earth_pd", "de_bkg_dlde_by20"):
        assert lid in registry.licences
        assert store.verify(registry.licences[lid].snapshot_id) is True


def test_natural_earth_is_not_upgraded_to_a_creative_commons_licence():
    lic = load_registry(DEFAULT_REGISTRY_PATH).licences["natural_earth_pd"]
    assert lic.spdx is None
    assert "public domain" in lic.instrument.lower()


def test_both_layers_permit_commercial_use_and_redistribution():
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    for lid in ("natural_earth_pd", "de_bkg_dlde_by20"):
        rights = registry.licences[lid].rights
        for use in ("train_research", "train_commercial",
                    "redistribute_pixels_crops", "redistribute_examples"):
            assert rights[use].decision == "allow", (lid, use)


def test_every_boundary_evidence_quote_is_a_substring_of_its_archive():
    store = EvidenceStore(EVIDENCE_ROOT)
    for ev_id in ("ev_ne_pd_01", "ev_ne_commercial_01",
                  "ev_bkg_vg250_free_01", "ev_dlde_by20_commercial_01"):
        record = store.load(ev_id)
        assert record.archived_path, ev_id
        text = Path(record.archived_path).read_text(encoding="utf-8")
        assert record.quote in text, ev_id


def test_both_layers_are_registered_as_stratification_sources():
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    by_id = {s.id: s for s in registry.stratification_sources}
    assert "natural_earth_admin1" in by_id
    assert "de_bkg_vg250_kreise" in by_id
    assert by_id["natural_earth_admin1"].gsd_m is None      # a vector layer has none
    assert by_id["de_bkg_vg250_kreise"].licence == "de_bkg_dlde_by20@2026-07-30"
    assert "dl-de/by-2-0" in by_id["de_bkg_vg250_kreise"].attribution_string


def test_eurostat_nuts_is_recorded_as_excluded_and_why():
    """Verified 2026-07-30: GISCO's own terms say the data will not be used
    for commercial purposes. Recording the rejection stops it being
    reconsidered from memory later."""
    excluded = load_registry(DEFAULT_REGISTRY_PATH).excluded
    assert "eurostat_gisco_nuts" in excluded
    assert "commercial" in excluded["eurostat_gisco_nuts"].lower()


def test_gadm_is_recorded_as_excluded_and_why():
    """Same disqualification as GISCO, recorded so it is not reconsidered."""
    excluded = load_registry(DEFAULT_REGISTRY_PATH).excluded
    assert "gadm" in excluded
    assert "commercial" in excluded["gadm"].lower()


# ── the real layers ───────────────────────────────────────────────────────────
@needs_layers
def test_the_required_unit_resolves_for_one_real_centroid_per_country():
    regions = load_wave_a_boundaries()
    for country, (centroid, expected) in REAL_CENTROIDS.items():
        assert regions.region_for(_tile(), centroid) == expected, country


@needs_layers
def test_germany_resolves_to_a_kreis_and_never_to_the_bundesland():
    got = load_wave_a_boundaries().region_for(_tile(), DE_CENTROID)
    assert got is not None
    assert "Niedersachsen" not in got
    assert REQUIRED_GRANULARITY["de_niedersachsen"] == "landkreis"


@needs_layers
def test_the_lockfile_records_what_was_actually_downloaded():
    lock = json.loads((BOUNDARIES_ROOT / "SOURCES.lock.json").read_text())
    assert lock["natural_earth_admin1"]["sha256"] == (
        "efc59726337323058f9446210adc96673179cd344e053666ee3d28cb58ba2b05")
    assert lock["de_bkg_vg250_kreise"]["sha256"]
