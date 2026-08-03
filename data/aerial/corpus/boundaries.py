"""The admin boundary layers behind `attribution.admin_region_for`.

Six of the nine Wave A sources carry no administrative field of any kind, so
without these layers they pool zero crops (Task 3). Two layers, because one
does not do the job:

  * NATURAL EARTH 1:10m ADMIN 1 (v5.1.1) - public domain, commercial use
    explicit, no attribution required. Verified 2026-07-30. It resolves US
    states, CH cantons, AT Bundeslaender, IT and ES provinces, NL provincies,
    NZ regions, and - through its `region` attribute, NOT `name` - the 12
    Slovenian NUTS-3 statistical regions.
  * BKG VG250 KREISE - for GERMANY ONLY. Natural Earth gives Germany its 16
    Bundeslaender, which would make Niedersachsen a single administrative
    region capped at 20% of eu_rest's 15,000 = 3,000 crops against the 5,712
    capacity design §7.3 assigns it. VG250's ~400 Kreise split it properly
    (Niedersachsen alone becomes 55 units, measured 2026-07-30).
    `geldleistungsfrei` under dl-de/by-2-0, which permits commercial use,
    modification, derived datasets and redistribution with attribution.

Eurostat GISCO NUTS was checked and REJECTED: its download terms state "the
data will not be used for commercial purposes". GADM is likewise
non-commercial. Neither may be used; both are recorded in registry.excluded.

The layers themselves are derived data and are not committed. Build them with

    python scripts/fetch_admin_boundaries.py

which downloads, checksums, normalises to a single `unit` property, archives
both licence texts and writes SOURCES.lock.json.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from data.aerial.types import SourceTile

BOUNDARIES_ROOT = Path("data/aerial/corpus/boundaries")
NE_LAYER_FILENAME = "admin_ne10m.geojson"
DE_KREISE_LAYER_FILENAME = "admin_de_kreise.geojson"
LOCKFILE_NAME = "SOURCES.lock.json"

# Which Natural Earth attribute carries the unit each country needs. Slovenia
# is the exception that matters: its `name` is a municipality or a city
# (Ljubljana at the Osrednjeslovenska centroid, measured 2026-07-30), and only
# `region` holds the 12 NUTS-3 statistical regions. Germany is absent on
# purpose - NE only has its Bundeslaender.
NE_UNIT_PROPERTY_BY_COUNTRY: Mapping[str, str] = {
    "US": "name",     # state
    "CH": "name",     # canton
    "AT": "name",     # Bundesland
    "IT": "name",     # provincia
    "ES": "name",     # provincia
    "NL": "name",     # provincie
    "NZ": "name",     # region
    "SI": "region",   # statistical region (NUTS-3), 12 of them
    # Added by national discovery Task 18, which promoted the two southern
    # sources. Both read `name`, verified against v5.1.1 of the layer:
    "AU": "name",     # state/territory - Queensland is ONE of them, which is
                      # why design §7.2's 20% administrative-region cap holds
                      # au_qld to a fifth of the southern block however much
                      # ground it has.
    "UY": "name",     # departamento, 19 of them - so Uruguay's own 963 km2 of
                      # built ground is spread across enough units that the cap
                      # constrains spread rather than supply.
}


class MissingBoundaryLayerError(FileNotFoundError):
    pass


class _PointIndex:
    """Point-in-polygon over a GeoJSON FeatureCollection, returning the whole
    property dict of the covering feature."""

    def __init__(self, features: Mapping) -> None:
        feats = list(features["features"])
        self._props = [dict(f["properties"]) for f in feats]
        self._geoms = [shape(f["geometry"]) for f in feats]
        self._tree = STRtree(self._geoms) if self._geoms else None

    def lookup(self, lon: float, lat: float) -> dict | None:
        if self._tree is None:
            return None
        pt = Point(lon, lat)
        for idx in self._tree.query(pt):
            if self._geoms[int(idx)].covers(pt):
                return self._props[int(idx)]
        return None


class WaveARegions:
    """`attribution.AdminRegionResolver` over the two layers.

    Natural Earth answers first and wins outright for the eight countries it
    serves, so a crop metres from the German border on the Dutch side gets its
    provincie rather than whatever the 1:250 000 German outline happens to
    overlap.

    Everything else falls through to the Kreise layer: a point Natural Earth
    places in Germany (where it offers only the Bundesland, which is the exact
    coarseness this field exists to prevent), and a point it places nowhere at
    all. The built Natural Earth layer deliberately carries no German polygons
    - normalising the Bundeslaender into `unit` would leave a forbidden coarse
    value one `.get()` away from being returned - so the second branch is what
    makes Germany resolve at all. The Kreise layer is Germany-only by
    construction, so a non-German miss stays a miss.

    A German point no Kreis covers returns None, not the Bundesland: a miss is
    a counted refusal in plan_pool, and a coarser unit is never an answer.
    """

    def __init__(self, ne_features: Mapping, de_features: Mapping) -> None:
        self._ne = _PointIndex(ne_features)
        self._de = _PointIndex(de_features)

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        lon, lat = centroid_lonlat
        hit = self._ne.lookup(lon, lat)
        if hit is not None and hit.get("iso_a2") != "DE":
            return hit.get("unit") or None
        kreis = self._de.lookup(lon, lat)
        return (kreis.get("unit") or None) if kreis is not None else None


def load_wave_a_boundaries(root: Path = BOUNDARIES_ROOT) -> WaveARegions:
    root = Path(root)
    paths = [root / NE_LAYER_FILENAME, root / DE_KREISE_LAYER_FILENAME]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise MissingBoundaryLayerError(
            f"admin boundary layer(s) not built: {[str(p) for p in missing]}. "
            f"Run `python scripts/fetch_admin_boundaries.py` to download, verify "
            f"and normalise them. Without them, six of the nine Wave A sources "
            f"pool zero crops by design (design §7.2).")
    return WaveARegions(json.loads(paths[0].read_text(encoding="utf-8")),
                        json.loads(paths[1].read_text(encoding="utf-8")))
