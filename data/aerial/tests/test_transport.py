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

    t = HttpsTransport()
    monkeypatch.setattr(t.session, "get", fake_get)
    t.get("https://example.org/a.tif")
    assert seen["verify"] == certifi.where()


def test_https_sends_a_range_header_when_asked(monkeypatch):
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        return _FakeResponse()

    t = HttpsTransport()
    monkeypatch.setattr(t.session, "get", fake_get)
    t.get("https://example.org/a.tif", byte_range=(0, 1023))
    assert seen["headers"]["Range"] == "bytes=0-1023"


def test_https_host_pin_rewrites_the_netloc(monkeypatch):
    """maps2.wien.gv.at 503s through this proxy; maps.wien.gv.at does not."""
    seen = {}

    def fake_get(url, **kw):
        seen["url"] = url
        return _FakeResponse()

    t = HttpsTransport(host_pin="maps.wien.gv.at")
    monkeypatch.setattr(t.session, "get", fake_get)
    t.get("https://maps3.wien.gv.at/basemap/x/19/1/2.jpeg")
    assert seen["url"] == "https://maps.wien.gv.at/basemap/x/19/1/2.jpeg"


def test_https_without_host_pin_leaves_the_url_alone(monkeypatch):
    seen = {}
    t = HttpsTransport()
    monkeypatch.setattr(t.session, "get",
                        lambda url, **kw: (seen.update(url=url), _FakeResponse())[1])
    t.get("https://maps3.wien.gv.at/x.jpeg")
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


# ── /vsicurl reads must be able to give up ───────────────────────────────────
def test_gdal_env_sets_http_timeouts():
    """GDAL's /vsicurl layer has NO default timeout, so a stalled read blocks
    its worker forever. Measured 2026-07-31: a live corpus run wedged after 83
    crops with 0% CPU, zero disk I/O and 83 sleeping threads, having last
    touched nz_linz - whose reads already averaged 43 s. The `requests` path
    carries a 60 s timeout; the GDAL path carried none, so only the GDAL path
    could hang."""
    env = HttpsTransport().gdal_env()
    assert int(env["GDAL_HTTP_TIMEOUT"]) > 0
    assert int(env["GDAL_HTTP_CONNECTTIMEOUT"]) > 0


def test_gdal_env_retries_a_stalled_read_rather_than_failing_the_crop():
    """A timeout that gives up on first stall would turn a slow public
    endpoint into a rejected crop. Bounded retry is the point: give up on a
    hang, not on the source."""
    env = HttpsTransport().gdal_env()
    assert int(env["GDAL_HTTP_MAX_RETRY"]) >= 1
    assert int(env["GDAL_HTTP_RETRY_DELAY"]) >= 1


def test_the_gdal_network_timeouts_have_exactly_one_home():
    """Measured 2026-07-31/08-01: the timeouts were added to HttpsTransport and
    the cover-label stage, which builds its own `rasterio.Env` for /vsis3, never
    received them - it wedged for 5 h 24 m. A copied constant is a constant that
    one call site will be missing, so every GDAL network env composes the same
    `gdal_net.gdal_network_env()`."""
    from data.aerial.drivers.transport.gdal_net import gdal_network_env

    shared = gdal_network_env()
    assert set(shared) == {"GDAL_HTTP_TIMEOUT", "GDAL_HTTP_CONNECTTIMEOUT",
                           "GDAL_HTTP_MAX_RETRY", "GDAL_HTTP_RETRY_DELAY",
                           "GDAL_DISABLE_READDIR_ON_OPEN"}
    for env in (HttpsTransport().gdal_env(), S3Transport(auth="none").gdal_env()):
        for key, value in shared.items():
            assert env[key] == value


def test_a_vsicurl_open_does_not_go_shopping_for_sidecars():
    """`GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR`, on the FETCH path.

    Without it GDAL probes the object's neighbours on every open - the
    directory listing, `.ovr`, `.aux.xml`, `.msk` - so one crop's one tile
    costs several requests instead of one. Every extra request is another
    chance to meet the fault that stopped a live acquisition dead at 50 crops
    on 2026-08-03: sixteen threads all parked in `rasterio.open`, zero fetch
    sockets, three left over in CLOSE-WAIT, and a second process reading
    happily through the same proxy at the same moment.

    This setting was already in the repo - in `corpus.label_cover`, added for
    the cover-label stage - and the busiest /vsicurl consumer in the pipeline
    did not have it. That is precisely the failure `gdal_net`'s own docstring
    warns about, so it now lives in the one home with the timeouts.
    """
    from data.aerial.corpus.label_cover import worldcover_gdal_env

    assert HttpsTransport().gdal_env()["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"
    assert S3Transport(auth="none").gdal_env()["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"
    # and the stage that had it keeps it, without restating it
    assert worldcover_gdal_env()["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"


def test_s3_reads_are_bounded_too():
    """/vsis3 is a GDAL network path exactly like /vsicurl, and GDAL's default
    timeout is NONE on both."""
    env = S3Transport(auth="requester_pays").gdal_env()
    assert int(env["GDAL_HTTP_TIMEOUT"]) > 0
    assert int(env["GDAL_HTTP_CONNECTTIMEOUT"]) > 0
    assert env["AWS_REQUEST_PAYER"] == "requester"


def test_gdal_env_still_pins_the_ca_bundle():
    """The timeouts must not displace the certifi pinning design §5.8
    requires."""
    env = HttpsTransport().gdal_env()
    assert env["GDAL_HTTP_CAINFO"].endswith("cacert.pem")
    assert env["CURL_CA_BUNDLE"] == env["GDAL_HTTP_CAINFO"]


# ── connection reuse: DNS is the thing that actually hangs ───────────────────
def test_transport_reuses_one_pooled_session_across_calls():
    """Measured 2026-07-31 by SIGUSR1 on a wedged live run: threads blocked in
    socket.getaddrinfo inside urllib3's _prepare_proxy. getaddrinfo is a
    blocking libc call that IGNORES Python socket timeouts, so `requests`'
    timeout= never covers it and no timeout setting can rescue a hung resolve.

    The cause was module-level `requests.get()`, which builds a new session,
    connection, DNS lookup and TLS handshake on EVERY call - thousands of
    resolutions across 8 workers. One pooled session collapses that to a
    handful, which is the actual fix; the timeout work only bounded the wrong
    path (/vsicurl)."""
    t = HttpsTransport()
    assert t.session is t.session
    adapter = t.session.get_adapter("https://example.invalid/")
    assert adapter._pool_maxsize >= 8, "pool must not serialise the workers"


def test_two_transports_do_not_share_a_session():
    """Sessions are not thread-safe across arbitrary reuse patterns; each
    transport owns its own so a host_pin cannot leak between routes."""
    assert HttpsTransport().session is not HttpsTransport().session
