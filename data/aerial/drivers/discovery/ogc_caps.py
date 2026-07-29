"""WMS and WMTS GetCapabilities parsing.

Both documents are namespaced (WMTS 1.0.0 uses the default namespace
http://www.opengis.net/wmts/1.0 plus ows:; WMS 1.3.0 uses the default
namespace http://www.opengis.net/wms). Every ElementTree lookup below goes
through the namespace maps WMTS_NS / WMS_NS - a bare ``find("Layer")`` would
silently return nothing against a real document even though it matches a
hand-simplified, unnamespaced fixture.

A parser that returns ``{"layers": {}}`` for a document it does not
understand is indistinguishable from a document that genuinely declares zero
layers. To keep those apart, both parsers first check the document's root
element against the expected namespaced root tag and raise ValueError if it
does not match (e.g. an OWS ExceptionReport, an HTML error page, or some
other unrelated XML) - only a document that *is* recognisably a capabilities
document, and simply has no <Layer> elements in it, is allowed to produce the
empty result.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

WMTS_NS = {"w": "http://www.opengis.net/wmts/1.0", "ows": "http://www.opengis.net/ows/1.1"}
WMS_NS = {"wms": "http://www.opengis.net/wms"}


def _text(el, path, ns):
    found = el.find(path, ns)
    return found.text if found is not None else None


def _require_root(root: ET.Element, ns_uri: str, local_name: str, kind_label: str) -> None:
    expected = f"{{{ns_uri}}}{local_name}"
    if root.tag != expected:
        raise ValueError(
            f"expected {kind_label} root element {expected!r}, got {root.tag!r}; "
            f"this does not look like a {kind_label} document (malformed or "
            f"unexpected response, e.g. an exception report)")


def parse_wmts_capabilities(xml: str) -> dict:
    root = ET.fromstring(xml)
    _require_root(root, WMTS_NS["w"], "Capabilities", "WMTS Capabilities")
    layers: dict[str, dict] = {}
    for layer in root.findall(".//w:Layer", WMTS_NS):
        ident = _text(layer, "ows:Identifier", WMTS_NS)
        if not ident:
            continue
        res = layer.find("w:ResourceURL", WMTS_NS)
        layers[ident] = {
            "formats": [f.text for f in layer.findall("w:Format", WMTS_NS)],
            "tile_matrix_sets": [_text(l, "w:TileMatrixSet", WMTS_NS)
                                 for l in layer.findall("w:TileMatrixSetLink", WMTS_NS)],
            "template": res.get("template") if res is not None else None,
        }
    tms: dict[str, dict] = {}
    for s in root.findall(".//w:TileMatrixSet", WMTS_NS):
        ident = _text(s, "ows:Identifier", WMTS_NS)
        # findall returns TileMatrix elements in document order, which is the
        # server's own level ordering; levels below preserve that order
        # (Task 12/16 select a level, e.g. z19, from this list by position).
        mats = s.findall("w:TileMatrix", WMTS_NS)
        if ident and mats:
            tms[ident] = {"levels": [_text(m, "ows:Identifier", WMTS_NS) for m in mats]}
    return {"layers": layers, "tile_matrix_sets": tms}


def parse_wms_capabilities(xml: str) -> dict:
    root = ET.fromstring(xml)
    _require_root(root, WMS_NS["wms"], "WMS_Capabilities", "WMS Capabilities")
    layers: dict[str, dict] = {}
    for layer in root.findall(".//wms:Layer", WMS_NS):
        name = _text(layer, "wms:Name", WMS_NS)
        if not name:
            continue
        layers[name] = {
            "title": _text(layer, "wms:Title", WMS_NS),
            "crs": [c.text for c in layer.findall("wms:CRS", WMS_NS)],
        }
    return {"layers": layers}


class OgcCapsDiscovery:
    name = "ogc_caps"

    def __init__(self, kind: str, endpoint: str = "", source_id: str = "",
                 product_id: str = "", transport=None) -> None:
        self.kind = kind
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.transport = transport
        self._caps: dict | None = None

    def _fetch(self) -> dict:
        if self._caps is None:
            url = self.endpoint
            if self.kind == "ogc_wms_caps" and "GetCapabilities" not in url:
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0"
            xml = self.transport.get(url).decode("utf-8", errors="replace")
            self._caps = (parse_wms_capabilities(xml) if self.kind == "ogc_wms_caps"
                          else parse_wmts_capabilities(xml))
        return self._caps

    def layers(self) -> dict[str, dict]:
        return self._fetch()["layers"]

    def tile_matrix_levels(self, tms_id: str) -> list[str]:
        return self._fetch()["tile_matrix_sets"][tms_id]["levels"]

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50):
        raise NotImplementedError(
            "OGC capabilities describe layers, not items; build tiles from the "
            "AOI and the layer's grid instead")
