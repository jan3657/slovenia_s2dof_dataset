"""Discovery driver tests. All parsing is exercised against fixture documents;
no network.

    python -m pytest data/aerial/tests/test_discovery.py -v
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers.discovery.ogc_caps import (
    parse_wms_capabilities, parse_wmts_capabilities,
)
from data.aerial.drivers.discovery.stac import stac_item_to_tile

WMTS_XML = """<?xml version="1.0"?>
<Capabilities xmlns="http://www.opengis.net/wmts/1.0"
              xmlns:ows="http://www.opengis.net/ows/1.1">
 <Contents>
  <Layer>
   <ows:Identifier>bmaporthofoto30cm</ows:Identifier>
   <Format>image/jpeg</Format>
   <TileMatrixSetLink><TileMatrixSet>google3857</TileMatrixSet></TileMatrixSetLink>
   <ResourceURL template="https://maps.wien.gv.at/basemap/bmaporthofoto30cm/{Style}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpeg"/>
  </Layer>
  <TileMatrixSet>
   <ows:Identifier>google3857</ows:Identifier>
   <TileMatrix><ows:Identifier>18</ows:Identifier><ScaleDenominator>2132.7</ScaleDenominator></TileMatrix>
   <TileMatrix><ows:Identifier>19</ows:Identifier><ScaleDenominator>1066.4</ScaleDenominator></TileMatrix>
   <TileMatrix><ows:Identifier>20</ows:Identifier><ScaleDenominator>533.2</ScaleDenominator></TileMatrix>
  </TileMatrixSet>
 </Contents>
</Capabilities>
"""

WMS_XML = """<?xml version="1.0"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms">
 <Capability><Layer>
   <Layer queryable="0">
     <Name>SI.GURS.ZPDZ:DOF050</Name><Title>Ortofoto DOF050</Title>
     <CRS>EPSG:3794</CRS>
   </Layer>
 </Layer></Capability>
</WMS_Capabilities>
"""

# A genuinely empty-but-valid capabilities document: correct namespaced root,
# no Layer elements at all.
WMTS_EMPTY_XML = """<?xml version="1.0"?>
<Capabilities xmlns="http://www.opengis.net/wmts/1.0"
              xmlns:ows="http://www.opengis.net/ows/1.1">
 <Contents>
 </Contents>
</Capabilities>
"""

WMS_EMPTY_XML = """<?xml version="1.0"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms">
 <Capability><Layer>
 </Layer></Capability>
</WMS_Capabilities>
"""

# A well-formed but *unrecognised* document (an OWS exception report, e.g.
# what a misconfigured GetCapabilities request returns). Must not be
# silently treated as "zero layers".
OWS_EXCEPTION_XML = """<?xml version="1.0"?>
<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1" version="1.1.0">
  <ows:Exception exceptionCode="InvalidParameterValue">
    <ows:ExceptionText>bad request</ows:ExceptionText>
  </ows:Exception>
</ows:ExceptionReport>
"""


def test_wmts_capabilities_lists_layers_with_templates():
    caps = parse_wmts_capabilities(WMTS_XML)
    layer = caps["layers"]["bmaporthofoto30cm"]
    assert layer["formats"] == ["image/jpeg"]
    assert layer["tile_matrix_sets"] == ["google3857"]
    assert "{TileMatrix}" in layer["template"]


def test_wmts_capabilities_lists_tile_matrix_levels_in_order():
    caps = parse_wmts_capabilities(WMTS_XML)
    assert caps["tile_matrix_sets"]["google3857"]["levels"] == ["18", "19", "20"]


def test_wmts_capabilities_survives_a_layer_without_a_resource_url():
    xml = WMTS_XML.replace('<ResourceURL template="https://maps.wien.gv.at/basemap/'
                           'bmaporthofoto30cm/{Style}/{TileMatrixSet}/{TileMatrix}/'
                           '{TileRow}/{TileCol}.jpeg"/>', "")
    caps = parse_wmts_capabilities(xml)
    assert caps["layers"]["bmaporthofoto30cm"]["template"] is None


def test_wms_capabilities_lists_named_layers_and_crs():
    caps = parse_wms_capabilities(WMS_XML)
    assert "SI.GURS.ZPDZ:DOF050" in caps["layers"]
    assert "EPSG:3794" in caps["layers"]["SI.GURS.ZPDZ:DOF050"]["crs"]


def test_stac_item_with_single_datetime_yields_day_precision():
    item = {"id": "m_1234", "bbox": [-97.0, 35.0, -96.9, 35.1],
            "properties": {"datetime": "2023-06-12T00:00:00Z", "proj:epsg": 26914,
                           "gsd": 0.6},
            "assets": {"image": {"href": "s3://naip-visualization/x/y.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_start == date(2023, 6, 12)
    assert t.acquired_end == date(2023, 6, 12)
    assert t.acquired_precision == "day"


def test_stac_item_with_start_end_yields_range_precision():
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": None, "start_datetime": "2023-04-01T00:00:00Z",
                           "end_datetime": "2023-09-30T00:00:00Z", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_precision == "range"
    assert t.acquired_start == date(2023, 4, 1) and t.acquired_end == date(2023, 9, 30)


def test_stac_item_without_any_datetime_is_range_with_no_dates():
    """Design §9: absence is recorded, never invented."""
    item = {"id": "x", "bbox": [0, 0, 1, 1], "properties": {"gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_start is None and t.acquired_precision == "range"


def test_stac_item_missing_the_named_asset_raises():
    item = {"id": "x", "bbox": [0, 0, 1, 1], "properties": {"datetime": "2023-06-12T00:00:00Z"},
            "assets": {"other": {"href": "s3://b/k.tif"}}}
    with pytest.raises(KeyError, match="image"):
        stac_item_to_tile(item, "us_naip", "naip_visualization", "image")


def test_stac_item_without_gsd_raises_rather_than_guessing():
    """native_gsd_m drives admission (parent §4); a source that does not
    state its own gsd must not have one invented for it (design §9)."""
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": "2023-06-12T00:00:00Z"},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    with pytest.raises(KeyError, match="gsd"):
        stac_item_to_tile(item, "us_naip", "naip_visualization", "image")


def test_wmts_capabilities_on_empty_contents_is_a_genuine_empty_result():
    """A real capabilities document with zero layers is a valid, empty result."""
    caps = parse_wmts_capabilities(WMTS_EMPTY_XML)
    assert caps == {"layers": {}, "tile_matrix_sets": {}}


def test_wms_capabilities_on_empty_layer_is_a_genuine_empty_result():
    caps = parse_wms_capabilities(WMS_EMPTY_XML)
    assert caps == {"layers": {}}


def test_wmts_capabilities_on_unrecognised_document_raises_not_silently_empty():
    """A parser that returns {} for a document it does not understand would be
    indistinguishable from a document that truly has no layers. An exception
    report (or any other non-WMTS document) must raise instead."""
    with pytest.raises(ValueError, match="WMTS Capabilities"):
        parse_wmts_capabilities(OWS_EXCEPTION_XML)


def test_wms_capabilities_on_unrecognised_document_raises_not_silently_empty():
    with pytest.raises(ValueError, match="WMS Capabilities"):
        parse_wms_capabilities(OWS_EXCEPTION_XML)


def test_wms_capabilities_rejects_a_wmts_document_and_vice_versa():
    """Cross-feeding a WMTS doc into the WMS parser (or the reverse) is
    exactly the kind of 'looks like XML, isn't what we expect' input the
    root-tag check exists for."""
    with pytest.raises(ValueError, match="WMS Capabilities"):
        parse_wms_capabilities(WMTS_XML)
    with pytest.raises(ValueError, match="WMTS Capabilities"):
        parse_wmts_capabilities(WMS_XML)


# --- Task 11 review round 1 -------------------------------------------------
# IMPORTANT 1: bbox must agree with tile_crs, or identity.geo_identity's
# metre-scaled snap silently corrupts the cross-provider dedup / split-leak
# key (parent §10).

def test_stac_item_bbox_is_reprojected_to_match_tile_crs_when_epsg_present():
    item = {"id": "m_1234", "bbox": [-97.0, 35.0, -96.9, 35.1],
            "properties": {"datetime": "2023-06-12T00:00:00Z", "proj:epsg": 26914,
                           "gsd": 0.6},
            "assets": {"image": {"href": "s3://naip-visualization/x/y.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.tile_crs == "EPSG:26914"
    left, bottom, right, top = t.bbox
    # Plausible UTM metre range (not degrees) - proves this is a real
    # reprojection, not merely a relabeled CRS string.
    assert 100_000 < left < right < 900_000
    assert 0 < bottom < top < 10_000_000


def test_stac_item_bbox_stays_wgs84_when_no_epsg_declared():
    item = {"id": "x", "bbox": [0.0, 0.0, 1.0, 1.0],
            "properties": {"datetime": "2023-06-12T00:00:00Z", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.tile_crs == "EPSG:4326"
    assert t.bbox == (0.0, 0.0, 1.0, 1.0)


# IMPORTANT 2: a timezone offset must not silently shift the recorded day.

def test_stac_item_datetime_normalizes_to_utc_before_truncating_to_a_date():
    """2023-06-12T23:30:00-05:00 is 2023-06-13T04:30:00 UTC - the recorded
    date must be the UTC day, not the local day."""
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": "2023-06-12T23:30:00-05:00", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_start == date(2023, 6, 13)
    assert t.acquired_end == date(2023, 6, 13)
    assert t.acquired_precision == "day"


# IMPORTANT 3: coarse ISO strings must downgrade precision, not crash - and
# must never be guessed into a precision STAC does not actually express.

def test_stac_item_with_year_only_datetime_yields_year_precision():
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": "2019", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_precision == "year"
    assert t.acquired_start == date(2019, 1, 1)
    assert t.acquired_end == date(2019, 12, 31)


def test_stac_item_with_year_month_datetime_yields_month_precision():
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": "2019-04", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_precision == "month"
    assert t.acquired_start == date(2019, 4, 1)
    assert t.acquired_end == date(2019, 4, 30)


def test_stac_item_with_truncated_start_end_still_yields_range_using_span_edges():
    """A truncated start/end still contributes its true span edge, not a
    fabricated single day."""
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": None, "start_datetime": "2019",
                           "end_datetime": "2019-04", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    t = stac_item_to_tile(item, "us_naip", "naip_visualization", "image")
    assert t.acquired_precision == "range"
    assert t.acquired_start == date(2019, 1, 1)
    assert t.acquired_end == date(2019, 4, 30)


def test_stac_item_with_unparseable_datetime_raises_a_clear_error():
    """No STAC field expresses a 'season'; a value this driver cannot
    interpret must raise a clear, named error - not the stdlib's opaque
    'Invalid isoformat string', and never a guessed precision."""
    item = {"id": "x", "bbox": [0, 0, 1, 1],
            "properties": {"datetime": "sometime in spring", "gsd": 0.6},
            "assets": {"image": {"href": "s3://b/k.tif"}}}
    with pytest.raises(ValueError, match="not a recognised"):
        stac_item_to_tile(item, "us_naip", "naip_visualization", "image")


# ── sentinel acquisition dates (swisstopo) ───────────────────────────────────
def test_stac_sentinel_datetime_is_recorded_as_year_precision():
    """Measured live: every ch.swisstopo.swissimage-dop10 item reports
    YYYY-01-01T00:00:00Z. Recording that as day precision would put Swiss
    summer imagery in a January winter bucket."""
    from data.aerial.drivers.discovery.stac import stac_item_to_tile
    item = {
        "id": "swissimage-dop10_2017_2517-1139",
        "bbox": [7.0, 46.0, 7.01, 46.01],
        "properties": {"datetime": "2017-01-01T00:00:00Z", "gsd": 0.1},
        "assets": {"image": {"href": "https://example.invalid/x.tif"}},
    }
    tile = stac_item_to_tile(item, "ch_swisstopo", "swissimage_dop10", "image")
    assert tile.acquired_precision == "year"
    assert tile.acquired_start.isoformat() == "2017-01-01"
    assert tile.acquired_end.isoformat() == "2017-12-31"


def test_stac_real_flight_datetime_keeps_day_precision():
    from data.aerial.drivers.discovery.stac import stac_item_to_tile
    item = {
        "id": "ia_m_4109340_ne_15_030_20230830",
        "bbox": [-93.0, 41.5, -92.99, 41.51],
        "properties": {"datetime": "2023-08-30T16:00:00Z", "gsd": 0.3},
        "assets": {"image": {"href": "https://example.invalid/y.tif"}},
    }
    tile = stac_item_to_tile(item, "us_naip", "naip_pc", "image")
    assert tile.acquired_precision == "day"
    assert tile.acquired_start.isoformat() == "2023-08-30"


def test_stac_sentinel_in_start_end_cannot_fabricate_winter():
    """Measured hole: a sentinel arriving via start_datetime/end_datetime rather
    than datetime produced precision 'range' with both endpoints on 1 January,
    and season_for then reported 'winter' for what is year-precision data."""
    from data.aerial.acquisition import season_for
    from data.aerial.drivers.discovery.stac import stac_item_to_tile
    item = {
        "id": "sentinel-range",
        "bbox": [7.0, 46.0, 7.01, 46.01],
        "properties": {"datetime": None,
                       "start_datetime": "2019-01-01T00:00:00Z",
                       "end_datetime": "2019-01-01T00:00:00Z", "gsd": 0.1},
        "assets": {"image": {"href": "https://example.invalid/x.tif"}},
    }
    tile = stac_item_to_tile(item, "ch_swisstopo", "swissimage_dop10", "image")
    assert tile.acquired_precision == "year"
    assert season_for(tile.acquired_start, tile.acquired_end,
                      tile.acquired_precision, latitude=46.5) == "unknown"
