"""One pooled HTTP session for the whole process.

Every driver that reaches the network directly used a module-level
``requests.get``/``requests.post``, which builds a NEW connection, DNS lookup
and TLS handshake per call. Under 8 workers that is thousands of resolutions
through this environment's proxy, and it wedges: measured 2026-07-31 by
SIGUSR1 on a live corpus run, threads sat in ``socket.getaddrinfo`` inside
urllib3's ``_prepare_proxy``. ``getaddrinfo`` is a blocking libc call that
IGNORES Python socket timeouts, so no timeout setting can rescue it - the only
lever is to stop resolving so often.

``HttpsTransport`` was fixed first and the hang simply moved to the next
unpooled caller: ``GeoTiffFileRaster._fetch``, which POSTs for Slovenia's
113 MB sheets. Hence one shared session rather than a per-caller fix - the
property wanted is process-wide - and
``test_no_unpooled_requests_calls_in_shipped_aerial_code`` pins it so the next
driver cannot quietly reintroduce the same hang.
"""
from __future__ import annotations

import threading

import requests
from requests.adapters import HTTPAdapter

# Past the measured 8-worker knee, with headroom for discovery running
# alongside ingest.
POOL_SIZE = 32

_lock = threading.Lock()
_session: requests.Session | None = None


def session() -> requests.Session:
    """The process-wide pooled session.

    Thread-safe to obtain, and ``requests`` sessions are safe for concurrent
    GET/POST across threads.
    """
    global _session
    if _session is None:
        with _lock:
            if _session is None:
                s = requests.Session()
                adapter = HTTPAdapter(pool_connections=POOL_SIZE,
                                      pool_maxsize=POOL_SIZE, max_retries=0)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                _session = s
    return _session
