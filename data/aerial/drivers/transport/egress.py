"""The one home for the proxy decision.

Reachability is a property of the **(node, host) pair**, not a global setting,
and getting that wrong is what stalled the 2026-08-10 fetch.

Measured 2026-08-11 from `nsc-vfp004`, ranged GETs over the 17 shortlist hosts,
each judged on raster magic bytes rather than on the status line:

| egress | hosts answering with a raster |
|---|---|
| direct | **3 of 17** - schleswig-holstein, niedersachsen, data.geo.admin.ch |
| proxy  | **17 of 17** |

`scripts/fetch_on_login_node.sh` unsets every proxy variable and sets
`NO_PROXY='*'`. That is correct for a login node, which has its own egress and
which the script was written for. The 2026-08-10 run executed it on vfp004 - a
compute node - so 14 of 17 hosts had no route at all, timed out, and tripped
`consecutive_timeouts`. 16,494 crops were shed as `host_circuit_open` and the
run wrote 3,080.

So the mode is chosen from the node, defaults to the measured-safe option, and
an unrecognised override is refused rather than quietly ignored - a silent
fallback here reintroduces precisely the failure this module exists to stop.

Two consumers, both required. `requests` takes a `proxies` mapping; GDAL's
`/vsicurl/` stack does not go through `requests` at all and needs
`GDAL_HTTP_PROXY`, so a proxy set only on the session leaves every COG read
going direct - the same shape of bug as the two incidents recorded in
`gdal_net`.
"""
from __future__ import annotations

import os
import socket
from urllib.parse import urlsplit

PROXY_HOSTPORT = "www-proxy.ijs.si:8080"
PROXY_URL = f"http://{PROXY_HOSTPORT}"

MODES = ("proxy", "direct")

# Never proxied, in either mode. A loopback address sent to an institutional
# proxy comes back as that proxy's gateway error instead of the local socket's
# own refusal - a different fault, classified differently, which is exactly how
# `connect_failed` detection (drivers/transport/faults.py) stops working and
# good crops start being retired again. Caught by the fetch suite on
# 2026-08-11 when this module first set proxies unconditionally.
NO_PROXY_HOSTS = ("127.0.0.1", "localhost", "::1")

# Login nodes have their own egress and must not be sent through the proxy.
# Matched on prefix because `nsc-login` resolves to three addresses.
_DIRECT_NODE_PREFIXES = ("nsc-login",)


def mode_for_node(hostname: str | None = None) -> str:
    """`proxy` or `direct` for this node, honouring an explicit override.

    Unknown nodes get `proxy`: unknown means unmeasured, and the measurement
    says proxy reaches 17 hosts where direct reaches 3.
    """
    override = os.environ.get("AERIAL_EGRESS")
    if override is not None:
        if override not in MODES:
            raise ValueError(
                f"AERIAL_EGRESS={override!r} is not one of {MODES}; refusing to "
                "guess, because a silent fallback here is the 2026-08-10 stall")
        return override

    host = (hostname if hostname is not None else socket.gethostname()) or ""
    host = host.strip().lower()
    if any(host.startswith(p) for p in _DIRECT_NODE_PREFIXES):
        return "direct"
    return "proxy"


def proxies_for_mode(mode: str) -> dict[str, str | None]:
    """A `requests`-shaped proxies mapping.

    `None` values are meaningful: they override any ambient `http_proxy` in
    the environment, so `direct` really is direct.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if mode == "direct":
        return {"http": None, "https": None}
    return {"http": PROXY_URL, "https": PROXY_URL,
            "no_proxy": ",".join(NO_PROXY_HOSTS)}


def is_loopback(url: str) -> bool:
    """Is this URL's host one that must never be proxied?"""
    host = urlsplit(url).hostname or ""
    return host.strip("[]").lower() in NO_PROXY_HOSTS


def proxies_for_url(mode: str, url: str) -> dict[str, str | None]:
    """Per-request proxies, honouring the loopback bypass.

    This is a per-URL decision rather than a session-level one because the
    transport sets `trust_env = False` - which is deliberate, so an ambient
    `http_proxy` cannot silently redirect a run - and that also makes
    `requests` skip `merge_environment_settings`, where the `no_proxy` key
    would otherwise have been applied. So the bypass has to be made here or
    it does not happen at all.
    """
    if is_loopback(url):
        return {"http": None, "https": None}
    return proxies_for_mode(mode)


_PROXY_ENV_VARS = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                   "all_proxy", "ALL_PROXY")


def apply_process_env(mode: str | None = None) -> str:
    """Make the ambient environment agree with `mode`. Returns the mode.

    `GDAL_HTTP_PROXY` is NOT sufficient on its own, and finding that out cost
    a live measurement. libcurl - which is what /vsicurl actually runs on -
    reads `no_proxy` from the process environment and lets it OVERRIDE the
    proxy GDAL configured. `fetch_on_login_node.sh` sets `NO_PROXY='*'`, so
    with that in the environment every GDAL read went direct and timed out
    after 30 s despite `GDAL_HTTP_PROXY=www-proxy.ijs.si:8080` being set and
    verified. Clearing `NO_PROXY` turned the same read into a 0.6 s success
    against a 250000x250000 BigTIFF COG.

    So process env and GDAL config are set together, from one place, or the
    two disagree and the quieter one wins.
    """
    mode = mode or mode_for_node()
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if mode == "proxy":
        for var in _PROXY_ENV_VARS:
            os.environ[var] = PROXY_URL
        # Loopback only. NEVER '*', which is what silently disables the proxy.
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(NO_PROXY_HOSTS)
    else:
        for var in _PROXY_ENV_VARS:
            os.environ.pop(var, None)
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = "*"
    return mode


def gdal_egress_env(mode: str) -> dict[str, str]:
    """Egress options for GDAL's own HTTP stack. Compose, do not copy.

    `GDAL_HTTP_PROXY_UNSET` is how `direct` is made positive rather than
    merely unstated: without it an inherited `http_proxy` would still apply to
    /vsicurl reads even though the caller asked to go direct.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if mode == "direct":
        return {"GDAL_HTTP_PROXY_UNSET": "YES"}
    return {"GDAL_HTTP_PROXY": PROXY_HOSTPORT}
