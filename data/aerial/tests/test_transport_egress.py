"""Egress routing: the proxy is a property of the (node, host) PAIR.

Measured 2026-08-11 from nsc-vfp004 with ranged GETs judged on raster magic
bytes: direct egress FAILS (curl 28) for 14 of 17 shortlist hosts, while the
proxy carries 17/17. `scripts/fetch_on_login_node.sh` unsets every proxy
variable, which is right for a login node and wrong for a compute node - and
the 2026-08-10 run executed it on vfp004, where every foreign host then timed
out and tripped `consecutive_timeouts`.

These tests pin the decision so it cannot silently invert again.
"""
from __future__ import annotations

import os

import pytest

from data.aerial.drivers.transport import egress


def test_compute_node_routes_through_proxy():
    assert egress.mode_for_node("nsc-vfp004.ijs.si") == "proxy"
    assert egress.mode_for_node("nsc-vfp002") == "proxy"


def test_login_node_goes_direct():
    """The login nodes have their own egress and must NOT use the proxy -
    the whole reason fetch_on_login_node.sh exists."""
    assert egress.mode_for_node("nsc-login1.ijs.si") == "direct"
    assert egress.mode_for_node("nsc-login") == "direct"


def test_unknown_node_defaults_to_proxy():
    """Unknown means unmeasured. Proxy is the safe default: it was measured
    to work for 17/17 hosts, whereas direct works for 3."""
    assert egress.mode_for_node("some-new-box") == "proxy"


def test_explicit_override_wins(monkeypatch):
    monkeypatch.setenv("AERIAL_EGRESS", "direct")
    assert egress.mode_for_node("nsc-vfp004") == "direct"
    monkeypatch.setenv("AERIAL_EGRESS", "proxy")
    assert egress.mode_for_node("nsc-login1") == "proxy"


def test_bad_override_is_refused_not_ignored(monkeypatch):
    """A typo'd mode that silently fell back would reintroduce exactly the
    failure this module exists to stop."""
    monkeypatch.setenv("AERIAL_EGRESS", "prixy")
    with pytest.raises(ValueError, match="AERIAL_EGRESS"):
        egress.mode_for_node("nsc-vfp004")


def test_proxies_mapping_shape():
    p = egress.proxies_for_mode("proxy")
    assert p["http"] == p["https"] == egress.PROXY_URL


def test_loopback_always_bypasses_the_proxy():
    """Sending 127.0.0.1 to an institutional proxy turns a locally refused
    connection into a gateway error from a third party, which is a different
    fault with different handling - it is how `connect_failed` stopped being
    recognised and crops started being retired again.
    """
    for host in ("127.0.0.1", "localhost"):
        p = egress.proxies_for_url("proxy", f"https://{host}:9/sheet.tif")
        assert p == {"http": None, "https": None}
    remote = egress.proxies_for_url("proxy", "https://data.geo.admin.ch/x.tif")
    assert remote["https"] == egress.PROXY_URL


def test_direct_mode_names_no_proxy_at_all():
    d = egress.proxies_for_mode("direct")
    assert d["http"] is None and d["https"] is None


def test_gdal_env_sets_proxy_for_gdal_stack():
    """/vsicurl reads do not go through `requests`, so a proxy that is only
    in the requests session leaves every COG read going direct."""
    env = egress.gdal_egress_env("proxy")
    assert env["GDAL_HTTP_PROXY"] == egress.PROXY_HOSTPORT
    assert "GDAL_HTTP_PROXY" not in egress.gdal_egress_env("direct")


def test_apply_process_env_never_sets_wildcard_no_proxy_in_proxy_mode(monkeypatch):
    """libcurl lets `no_proxy` override GDAL_HTTP_PROXY, so a '*' here is
    indistinguishable from having no proxy at all - measured 2026-08-11, it
    turned a 0.6 s COG read into a 30 s timeout."""
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    egress.apply_process_env("proxy")
    assert os.environ["NO_PROXY"] != "*"
    assert os.environ["no_proxy"] != "*"
    assert "127.0.0.1" in os.environ["NO_PROXY"]
    assert os.environ["https_proxy"] == egress.PROXY_URL


def test_apply_process_env_direct_clears_the_proxy(monkeypatch):
    monkeypatch.setenv("https_proxy", egress.PROXY_URL)
    egress.apply_process_env("direct")
    assert "https_proxy" not in os.environ
    assert os.environ["NO_PROXY"] == "*"


def test_direct_mode_disables_ambient_proxy_for_gdal():
    """Going direct has to be positive, not merely 'we did not set it':
    an inherited http_proxy in the environment would otherwise still apply."""
    env = egress.gdal_egress_env("direct")
    assert env["GDAL_HTTP_PROXY_UNSET"] == "YES"
