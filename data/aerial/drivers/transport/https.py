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

# Sized for the measured 8-worker knee with headroom, so a worker never waits
# on the pool. Connection reuse is not an optimisation here, it is the fix:
# module-level requests.get() built a new connection, DNS lookup and TLS
# handshake per call, and a live run wedged with threads blocked in
# socket.getaddrinfo - a libc call that ignores Python socket timeouts, so no
# timeout setting can rescue it. Fewer resolutions is the only lever.
_POOL_SIZE = 16


class HttpsTransport:
    name = "https"

    def __init__(self, host_pin: str | None = None) -> None:
        self.host_pin = host_pin
        # One session per transport, never shared between transports: a
        # session carries connection state, and two routes with different
        # host pins must not reuse each other's connections.
        self.session = requests.Session()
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

        The CA bundle is design §5.8. The timeouts are here because GDAL
        defaults to NONE: a /vsicurl read that stalls blocks its worker
        forever. Measured 2026-07-31, that wedged a live corpus run after 83
        crops - 0% CPU, zero disk I/O, 83 sleeping threads, last activity on
        nz_linz, whose reads already averaged 43 s. `get()` below has always
        carried a requests timeout, so only the GDAL path could hang, and the
        COG driver reaches the network exclusively through that path.

        300 s is deliberately generous: swisstopo reads at native 0.1 m
        (its overview fidelity measured below the floor) and NAIP quads run to
        hundreds of MB, so a tight timeout would reject slow-but-healthy reads.
        Retries make the timeout a guard against hangs rather than against slow
        public endpoints.
        """
        bundle = certifi.where()
        return {"GDAL_HTTP_CAINFO": bundle, "CURL_CA_BUNDLE": bundle,
                "GDAL_HTTP_TIMEOUT": "300",
                "GDAL_HTTP_CONNECTTIMEOUT": "30",
                "GDAL_HTTP_MAX_RETRY": "3",
                "GDAL_HTTP_RETRY_DELAY": "2"}

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes:
        headers = {}
        if byte_range is not None:
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        resp = self.session.get(self._pin(href), headers=headers, timeout=timeout,
                                verify=certifi.where())
        resp.raise_for_status()
        return resp.content

    def open_path(self, href: str) -> str:
        return f"/vsicurl/{self._pin(href)}"
