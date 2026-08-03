"""Provider, survey and SUB-NATIONAL administrative region (design §7.2).

Three anti-dominance caps are computed over values registry.yaml does not
carry: provider <= 50% of the block target, survey <= 15%, administrative
region <= 20%. None may be invented.

    `admin_region` IS SUB-NATIONAL. A COUNTRY-LEVEL VALUE IS A BUG.

At country granularity the 20% region cap makes a single-country block
infeasible by construction: Slovenia would be capped at 2,000 crops against
si_neighbours' 10,000 target, and Niedersachsen at 3,000 against eu_rest's
15,000. The cap exists to force geographic spread INSIDE a country, so the
unit must be the first-level sub-national division - or the next level down
where the first level does not split the source at all:

    us_naip           state                 tile-id decode (`<st>_m_...`)
    si_dof            statistical region    centroid point-in-polygon (NUTS-3;
                                            "Slovenia" is NOT a valid answer)
    ch_swisstopo      canton                centroid point-in-polygon
    at_basemap        Bundesland            centroid point-in-polygon
    de_niedersachsen  Landkreis             centroid point-in-polygon (the Land
                                            is one unit for the whole source)
    es_pnoa           provincia             centroid point-in-polygon (NOT the
                                            comunidad autonoma)
    nl_pdok           provincie             centroid point-in-polygon
    it_fvg            provincia             centroid point-in-polygon (the
                                            region is one unit)
    nz_linz           region                survey-name decode, else centroid

The centroid path is therefore the primary mechanism, not a fallback. When
neither a per-source decode nor the boundary layer resolves a unit,
`admin_region_for` RAISES: the caller records a refusal, which is countable,
instead of pooling the crop under a country bucket that would poison the cap.

The boundary layer itself is caller-supplied data, not code: pass any GeoJSON
FeatureCollection of first-level admin polygons in WGS84 whose licence permits
this use, and name the property that carries the unit name. Nothing is
downloaded here.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping, Protocol

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from data.aerial.types import SourceTile


class UnknownProviderError(KeyError):
    pass


class AdminRegionUnresolvedError(ValueError):
    """No sub-national unit could be derived. Never downgraded to a country
    value: see the module docstring."""


# Organisation actually responsible for the imagery, as it must appear in the
# dataset card's attribution. Keyed by registry source id. Wave A ids not yet
# in registry.yaml are listed so adding the registry entry needs no edit here.
PROVIDER_BY_SOURCE: dict[str, str] = {
    "us_naip": "USDA FSA/APFO",
    "si_dof": "GURS",
    "at_basemap": "geoland.at",
    "ch_swisstopo": "swisstopo",
    "nz_linz": "Toitu Te Whenua LINZ",
    "de_niedersachsen": "LGLN Niedersachsen",
    "es_pnoa": "Instituto Geografico Nacional",
    "nl_pdok": "Kadaster / PDOK",
    "it_fvg": "Regione Autonoma Friuli Venezia Giulia",
    # National discovery Task 18. Named as the imagery's responsible
    # organisation, not as the portal that serves it - the provider cap
    # (design 7.2) is computed over this value.
    "au_qld": "Queensland Department of Natural Resources and Mines",
    "uy_ideuy": "IDEuy",
}

# The unit each source's admin_region must name. Machine-readable so a test
# can assert no source ever drops to country granularity.
REQUIRED_GRANULARITY: dict[str, str] = {
    "us_naip": "state",
    "si_dof": "statistical_region",
    "at_basemap": "bundesland",
    "ch_swisstopo": "canton",
    "nz_linz": "region",
    "de_niedersachsen": "landkreis",
    "es_pnoa": "provincia",
    "nl_pdok": "provincie",
    "it_fvg": "provincia",
    # Queensland is ONE Australian admin-1 unit, which is exactly why the
    # region cap holds au_qld to 20% of the southern block however much ground
    # it holds; Uruguay's 19 departamentos give uy_ideuy room for the cap to
    # constrain spread rather than supply.
    "au_qld": "state",
    "uy_ideuy": "departamento",
}


def provider_for(source_id: str) -> str:
    try:
        return PROVIDER_BY_SOURCE[source_id]
    except KeyError as exc:
        raise UnknownProviderError(
            f"source {source_id!r} has no provider entry; the provider cap "
            f"(design §7.2) is computed over this value and must not be "
            f"guessed - add the organisation to PROVIDER_BY_SOURCE") from exc


class AdminRegionResolver(Protocol):
    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None: ...


@dataclass(frozen=True)
class TileIdPatternRegion:
    """Sub-national unit carried by the tile id. The pattern must expose a
    named group `region`; NAIP item ids begin with the two-letter state code."""
    pattern: re.Pattern

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        m = self.pattern.search(tile.tile_id)
        return m.group("region") if m else None


@dataclass(frozen=True)
class StacPropertyRegion:
    """Sub-national unit carried as a STAC item property, copied onto the tile
    id by the discovery driver as `<region>|<id>`.

    `nz_linz` uses it: its collections declare `linz:region`, and that is the
    only place the region is stated - the survey slug is often a district.
    A tile id with no `|` answers None and falls through to the centroid
    boundary layer, which is what every other route's tiles do."""
    property_name: str

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        head, sep, _ = tile.tile_id.partition("|")
        return head if sep else None


class CentroidRegion:
    """Point-in-polygon of the CROP CENTROID against first-level admin
    polygons in WGS84. This is how six of the nine Wave A sources get a
    sub-national unit at all, so it is the primary path, not a fallback."""

    def __init__(self, features: Mapping, property_name: str) -> None:
        feats = list(features["features"])
        self._names = [f["properties"][property_name] for f in feats]
        self._geoms = [shape(f["geometry"]) for f in feats]
        self._tree = STRtree(self._geoms)

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        pt = Point(centroid_lonlat[0], centroid_lonlat[1])
        for idx in self._tree.query(pt):
            if self._geoms[int(idx)].covers(pt):
                return self._names[int(idx)]
        return None


def load_admin_boundaries(path, property_name: str) -> CentroidRegion:
    """Read a GeoJSON FeatureCollection of admin polygons from disk. The
    layer's own licence and provenance are the caller's responsibility and
    belong in the licence manifest alongside the imagery sources."""
    return CentroidRegion(json.loads(Path(path).read_text()), property_name)


# Per-source decodes, where the unit is genuinely carried by the tile itself.
# Everything else resolves through the centroid boundary layer.
ADMIN_DECODERS: dict[str, AdminRegionResolver] = {
    "us_naip": TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_")),
    # LINZ's region is the collection's own `linz:region`, carried onto the
    # tile id as `<region>|<id>` by the catalogue-index discovery path. It is
    # NOT the survey name: `waimakariri_2024_0.25m` is a district inside
    # canterbury, and 34 of the 110 rural surveys are named for a district or
    # a city rather than for the region they belong to, so decoding the name
    # would split one region's §7.2 survey cap across several keys and let
    # each of them fill 15% of the block.
    "nz_linz": StacPropertyRegion(property_name="linz:region"),
}


def admin_region_for(source_id: str, tile: SourceTile,
                     centroid_lonlat: tuple[float, float], *, country: str,
                     boundaries: AdminRegionResolver | None = None) -> str:
    """`<country>-<sub-national unit>`.

    Tries the source's own decode first, then the centroid boundary layer.
    Raises if neither answers - a country-level value is never produced.
    """
    decoder = ADMIN_DECODERS.get(source_id)
    region = decoder.region_for(tile, centroid_lonlat) if decoder is not None else None
    if not region and boundaries is not None:
        region = boundaries.region_for(tile, centroid_lonlat)
        if not region:
            raise AdminRegionUnresolvedError(
                f"crop centroid {centroid_lonlat} for source {source_id!r} falls "
                f"outside every polygon in the admin boundary layer; "
                f"admin_region must be a {REQUIRED_GRANULARITY.get(source_id, 'sub-national')} "
                f"unit and is never downgraded to the country")
    if not region:
        raise AdminRegionUnresolvedError(
            f"no {REQUIRED_GRANULARITY.get(source_id, 'sub-national')} unit for "
            f"source {source_id!r} tile {tile.tile_id!r}: no tile-id decode matched "
            f"and no admin boundary layer was supplied. A country-level value would "
            f"cap this whole block at 20% (design §7.2), so this is refused")
    return f"{country}-{region.upper() if len(region) <= 3 else region}"


def survey_id_for(product_id: str, admin_region: str,
                  acquired_start: date | None) -> str:
    """Programme x region x year (design §7.2). An undated tile joins one
    'undated' survey per region rather than being spread across guessed
    years, which makes the 15% survey cap bind harder."""
    year = str(acquired_start.year) if acquired_start is not None else "undated"
    return f"{product_id}:{admin_region}:{year}"
