"""Transport driver tests. Network calls are stubbed; host pinning and CA
bundle wiring are asserted directly (design §5.8).

    python -m pytest data/aerial/tests/test_transport.py -v
"""
from __future__ import annotations

import certifi
import pytest

from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.drivers.transport.s3 import S3Transport
from data.aerial.sources.schema import AUTH_MODES


class _FakeResponse:
    def __init__(self, content=b"xyz", status=206):
        self.content = content
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_https_uses_certifi_ca_bundle(monkeypatch):
    """This environment's default Python trust store fails where curl works."""
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        seen["url"] = url
        return _FakeResponse()

    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get", fake_get)
    HttpsTransport().get("https://example.org/a.tif")
    assert seen["verify"] == certifi.where()


def test_https_sends_a_range_header_when_asked(monkeypatch):
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        return _FakeResponse()

    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get", fake_get)
    HttpsTransport().get("https://example.org/a.tif", byte_range=(0, 1023))
    assert seen["headers"]["Range"] == "bytes=0-1023"


def test_https_host_pin_rewrites_the_netloc(monkeypatch):
    """maps2.wien.gv.at 503s through this proxy; maps.wien.gv.at does not."""
    seen = {}

    def fake_get(url, **kw):
        seen["url"] = url
        return _FakeResponse()

    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get", fake_get)
    t = HttpsTransport(host_pin="maps.wien.gv.at")
    t.get("https://maps3.wien.gv.at/basemap/x/19/1/2.jpeg")
    assert seen["url"] == "https://maps.wien.gv.at/basemap/x/19/1/2.jpeg"


def test_https_without_host_pin_leaves_the_url_alone(monkeypatch):
    seen = {}
    monkeypatch.setattr("data.aerial.drivers.transport.https.requests.get",
                        lambda url, **kw: (seen.update(url=url), _FakeResponse())[1])
    HttpsTransport().get("https://maps3.wien.gv.at/x.jpeg")
    assert seen["url"] == "https://maps3.wien.gv.at/x.jpeg"


def test_https_open_path_is_a_vsicurl_path():
    assert HttpsTransport().open_path("https://x/y.tif") == "/vsicurl/https://x/y.tif"


def test_https_open_path_applies_the_host_pin():
    t = HttpsTransport(host_pin="maps.wien.gv.at")
    assert t.open_path("https://maps4.wien.gv.at/y.tif") == \
        "/vsicurl/https://maps.wien.gv.at/y.tif"


def test_https_gdal_env_uses_the_certifi_ca_bundle():
    """GDAL's own HTTP stack (used for /vsicurl/ reads) does not go through
    ``requests``, so ``verify=certifi.where()`` alone does not cover it -
    this is the GDAL-side equivalent of test_https_uses_certifi_ca_bundle."""
    env = HttpsTransport().gdal_env()
    assert env["GDAL_HTTP_CAINFO"] == certifi.where()
    assert env["CURL_CA_BUNDLE"] == certifi.where()


def test_s3_open_path_is_a_vsis3_path():
    assert S3Transport().open_path("s3://naip-visualization/x/y.tif") == \
        "/vsis3/naip-visualization/x/y.tif"


def test_s3_requester_pays_sets_the_gdal_option():
    opts = S3Transport(auth="requester_pays").gdal_env()
    assert opts["AWS_REQUEST_PAYER"] == "requester"


def test_s3_anonymous_auth_sets_no_sign_request():
    opts = S3Transport(auth="none").gdal_env()
    assert opts["AWS_NO_SIGN_REQUEST"] == "YES"


def test_s3_rejects_an_unknown_auth_mode():
    with pytest.raises(ValueError, match="auth"):
        S3Transport(auth="magic")


# --- Known issue 1: S3Transport must validate against the single AUTH_MODES
# source of truth (data.aerial.sources.schema), not a private, silently
# narrower copy. "token" is a real schema enum value that S3Transport does
# not implement in Phase 0; that must fail loudly and distinctly from "not a
# real auth mode at all", not be silently swallowed by a smaller local tuple.

def test_s3_transport_validates_against_the_shared_auth_modes_enum():
    """'token' is schema-valid (see AUTH_MODES) but not schema-invalid like
    'magic' - a route declaring it must not be rejected as an unknown mode."""
    assert "token" in AUTH_MODES
    from data.aerial.drivers.transport.s3 import UnsupportedAuthModeError
    with pytest.raises(UnsupportedAuthModeError):
        S3Transport(auth="token")


def test_s3_rejects_a_known_but_unsupported_auth_mode_distinctly():
    """'token' must raise a distinct, more specific error than the plain
    ValueError used for a name that isn't a real auth mode at all - a
    schema-valid-but-unsupported mode is a different failure than a typo."""
    from data.aerial.drivers.transport.s3 import UnsupportedAuthModeError

    # A schema-valid-but-unsupported mode raises the specific subclass...
    with pytest.raises(UnsupportedAuthModeError, match="token"):
        S3Transport(auth="token")
    assert issubclass(UnsupportedAuthModeError, ValueError)

    # ...while an unknown mode is not classified as "unsupported" - it is
    # simply not a real auth mode, and must not raise the subclass.
    try:
        S3Transport(auth="magic")
    except ValueError as e:
        assert not isinstance(e, UnsupportedAuthModeError)
    else:
        raise AssertionError("expected ValueError for an unknown auth mode")
