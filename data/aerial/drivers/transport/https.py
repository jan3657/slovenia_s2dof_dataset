"""HTTPS transport.

Two environment facts are baked in (design §5.8): the CA bundle is always
certifi's, because this environment's Python default trust store fails where
curl succeeds; and a route may pin a single backend host, because sibling
hosts can 503 at the proxy while the canonical host works.
"""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

import certifi
import requests


class HttpsTransport:
    name = "https"

    def __init__(self, host_pin: str | None = None) -> None:
        self.host_pin = host_pin

    def _pin(self, href: str) -> str:
        if not self.host_pin:
            return href
        parts = urlsplit(href)
        return urlunsplit((parts.scheme, self.host_pin, parts.path, parts.query, parts.fragment))

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes:
        headers = {}
        if byte_range is not None:
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        resp = requests.get(self._pin(href), headers=headers, timeout=timeout,
                            verify=certifi.where())
        resp.raise_for_status()
        return resp.content

    def open_path(self, href: str) -> str:
        return f"/vsicurl/{self._pin(href)}"
