"""HTTPS transport.

Two environment facts are baked in (design §5.8): the CA bundle is always
certifi's, because this environment's Python default trust store fails where
curl succeeds; and a route may pin a single backend host, because sibling
hosts can 503 at the proxy while the canonical host works. ``gdal_env``
carries the certifi CA bundle into GDAL's own HTTP stack too (``/vsicurl/``
reads do not go through ``requests``, so ``verify=`` alone does not cover
them) - the same environment fact, applied on the GDAL side.
"""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

import certifi
import requests
from requests.adapters import HTTPAdapter

from data.aerial.drivers.transport import egress
from data.aerial.drivers.transport.gdal_net import gdal_network_env

# Sized for the measured 8-worker knee with headroom, so a worker never waits
# on the pool. Connection reuse is not an optimisation here, it is the fix:
# module-level requests.get() built a new connection, DNS lookup and TLS
# handshake per call, and a live run wedged with threads blocked in
# socket.getaddrinfo - a libc call that ignores Python socket timeouts, so no
# timeout setting can rescue it. Fewer resolutions is the only lever.
_POOL_SIZE = 16


class HttpsTransport:
    name = "https"

    def __init__(self, host_pin: str | None = None, egress_mode: str | None = None) -> None:
        self.host_pin = host_pin
        # Chosen from the node, not inherited from the ambient environment:
        # `fetch_on_login_node.sh` unsets every proxy variable, which is right
        # on a login node and left the 2026-08-10 compute-node run with no
        # route to 14 of 17 hosts. See `transport/egress.py`.
        self.egress_mode = egress_mode or egress.mode_for_node()
        # One session per transport, never shared between transports: a
        # session carries connection state, and two routes with different
        # host pins must not reuse each other's connections.
        self.session = requests.Session()
        # `trust_env = False` so an ambient `http_proxy` cannot silently
        # redirect a run; the proxy is then chosen per request in `get()`,
        # which is also where the loopback bypass has to live.
        self.session.trust_env = False
        adapter = HTTPAdapter(pool_connections=_POOL_SIZE, pool_maxsize=_POOL_SIZE,
                              max_retries=0)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    def _pin(self, href: str) -> str:
        if not self.host_pin:
            return href
        parts = urlsplit(href)
        return urlunsplit((parts.scheme, self.host_pin, parts.path, parts.query, parts.fragment))

    def gdal_env(self) -> dict[str, str]:
        """Environment for GDAL's own HTTP layer, used by /vsicurl reads.

        Two facts, from two different places on purpose. The CA bundle is
        design §5.8 and is specific to HTTPS, so it lives here. The timeouts
        are not specific to anything - every GDAL network filesystem needs
        them - so they come from `gdal_net.gdal_network_env()`, which records
        why they exist and what a second copy of them cost. `get()` below has
        always carried a requests timeout, so only the GDAL path could hang,
        and the COG driver reaches the network exclusively through that path.
        """
        bundle = certifi.where()
        return {"GDAL_HTTP_CAINFO": bundle, "CURL_CA_BUNDLE": bundle,
                **gdal_network_env(),
                # /vsicurl reads never touch `requests`, so the session proxy
                # above does not cover them. Without this, every COG read went
                # direct regardless of what the transport was told.
                **egress.gdal_egress_env(self.egress_mode)}

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes:
        headers = {}
        if byte_range is not None:
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        url = self._pin(href)
        resp = self.session.get(url, headers=headers, timeout=timeout,
                                verify=certifi.where(),
                                proxies=egress.proxies_for_url(self.egress_mode, url))
        resp.raise_for_status()
        return resp.content

    def open_path(self, href: str) -> str:
        return f"/vsicurl/{self._pin(href)}"
