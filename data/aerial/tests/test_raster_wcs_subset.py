"""`wcs_subset`: GetCoverage at the OUTPUT grid, not the native one.

This class inverts the cost model every other route here has. A range-read COG
makes you read every native pixel under the crop and throw most of them away -
Niedersachsen at 0.2 m costs 26.2 Mpx to produce one 0.5 m crop. A WCS subset
is requested at the window you want, so you pay for the pixels you keep,
whatever the source GSD.

The cost does not vanish, it moves onto the publisher's CPU. These are
government services, so concurrency stays a politeness limit and this is never
the default route.

Two mechanical facts that look like defects and are not:

- these servers answer **200 and ignore `Range`**. `range_supported: false` is
  correct for the class.
- the subset window has to be built from the host's own `DescribeCoverage`
  envelope, so the URL is CONSTRUCTED rather than listed. Every such crop must
  record the template plus the window, not just a href, or the fetch is not
  reproducible.

Verified hosts (sibling survey, re-probed 2026-08-11 through the proxy):
HR DGU `orthophoto_2011__OrthoImagery` and FI HSY `Ortoilmakuva_2023`, both
returning 16,777,748-byte 2000x2000 RGB TIFFs.
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.drivers.raster.wcs_subset import WcsSubsetRaster, build_getcoverage_url


BASE = "https://geoportal.dgu.hr/services/inspire/orthophoto_2011/wcs"
COVERAGE = "orthophoto_2011__OrthoImagery"


def test_url_carries_both_axis_subsets_and_the_coverage_id():
    url = build_getcoverage_url(BASE, COVERAGE, (450000, 5000000, 451000, 5001000),
                                axis_labels=("E", "N"))
    assert "service=WCS" in url and "version=2.0.1" in url
    assert "request=GetCoverage" in url
    assert f"coverageId={COVERAGE}" in url
    assert "subset=E(450000,451000)" in url
    assert "subset=N(5000000,5001000)" in url


def test_axis_labels_are_declared_not_assumed():
    """WCS axis labels are per-coverage - E/N here, x/y or Long/Lat elsewhere.
    Guessing them yields a 400 that looks like a dead endpoint."""
    url = build_getcoverage_url(BASE, COVERAGE, (1, 2, 3, 4), axis_labels=("x", "y"))
    assert "subset=x(1,3)" in url and "subset=y(2,4)" in url


def test_existing_query_string_on_the_base_is_preserved():
    """HSY's endpoint is a GeoServer path that already carries parameters;
    clobbering them silently changes which service answers."""
    url = build_getcoverage_url("https://kartta.hsy.fi/geoserver/wcs?authkey=abc",
                                "cov", (0, 0, 1, 1), axis_labels=("E", "N"))
    assert "authkey=abc" in url and "request=GetCoverage" in url


def test_degenerate_window_is_refused():
    """A zero-width subset returns the whole coverage on some servers - a
    113 GB surprise rather than an error."""
    with pytest.raises(ValueError, match="degenerate"):
        build_getcoverage_url(BASE, COVERAGE, (450000, 5000000, 450000, 5001000),
                              axis_labels=("E", "N"))


class _FakeTransport:
    """Records what was asked for and returns a known raster."""

    def __init__(self, blob):
        self.blob, self.calls = blob, []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.calls.append((href, byte_range))
        return self.blob

    def gdal_env(self):
        return {}


def _tiff_bytes(w=64, h=64, bands=3, gsd=0.5, origin=(450000, 5001000)):
    import rasterio
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin
    prof = dict(driver="GTiff", width=w, height=h, count=bands, dtype="uint8",
                crs="EPSG:3765", transform=from_origin(origin[0], origin[1], gsd, gsd))
    with MemoryFile() as mem:
        with mem.open(**prof) as dst:
            for b in range(1, bands + 1):
                dst.write(np.full((h, w), b * 10, dtype="uint8"), b)
        return mem.read()


def test_read_native_never_sends_a_range_header():
    """Range is ignored by these servers; sending one and believing the 200
    was a partial response would silently truncate the raster."""
    t = _FakeTransport(_tiff_bytes())
    r = WcsSubsetRaster(endpoint=BASE, coverage_id=COVERAGE,
                        axis_labels=("E", "N"), band_order=("R", "G", "B"))
    from data.aerial.types import NativeRequest, SourceTile
    tile = SourceTile(source_id="hr_dgu", product_id="dof5", tile_id="w",
                      bbox=(450000, 5000000, 450032, 5001000), tile_crs="EPSG:3765",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="year", href=BASE)
    req = NativeRequest(tile=tile, bbox_native=(450000, 5000968, 450032, 5001000),
                        level=0, delivered_gsd_m=0.5)
    out = r.read_native(req, transport=t)
    assert t.calls and t.calls[0][1] is None, "a Range header was sent"
    assert out.pixels.shape[2] == 3


def test_the_constructed_url_is_recorded_for_refetch():
    """A constructed URL that is not recorded cannot be re-fetched, and the
    corpus contract requires the request be reproducible."""
    t = _FakeTransport(_tiff_bytes())
    r = WcsSubsetRaster(endpoint=BASE, coverage_id=COVERAGE,
                        axis_labels=("E", "N"), band_order=("R", "G", "B"))
    from data.aerial.types import NativeRequest, SourceTile
    tile = SourceTile(source_id="hr_dgu", product_id="dof5", tile_id="w",
                      bbox=(450000, 5000000, 450032, 5001000), tile_crs="EPSG:3765",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="year", href=BASE)
    req = NativeRequest(tile=tile, bbox_native=(450000, 5000968, 450032, 5001000),
                        level=0, delivered_gsd_m=0.5)
    out = r.read_native(req, transport=t)
    assert out.provenance.route_rendered is False
    assert "subset=E(" in r.last_fetch["href"]
    assert r.last_fetch["href"] == t.calls[0][0]
