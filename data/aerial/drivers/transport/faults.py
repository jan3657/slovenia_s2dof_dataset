"""Telling an endpoint's faults apart from a crop's faults.

``fetch_crop`` persists a ``.reject.json`` for every rejection it believes is a
fact about the CROP, and skips any crop that already has one. That is right for
a 404 or a band it cannot resolve, and catastrophic for a connection that never
opened: the crop is perfectly good, the node simply had no route to its host,
and persisting the failure retires it on every future run - including runs from
a node that CAN reach the host.

Measured 2026-08-05: a pass from ``nsc-vfp002``, which has no route to
``nz-imagery``, wrote 84 ``read_failed`` sidecars in twenty minutes before the
breaker tripped, and 165 crops across four products were retired this way
before it was caught. Every one of them was reachable from a login node.

Classify on the CHAIN, never on the type caught, for the reason spelled out in
``resolver.is_resolve_timeout``: what reaches ``fetch_crop`` is three or four
wrappers above the fault. Two families arrive, and they look nothing alike:

  * the ``requests``/``urllib3`` stack, which wraps a refused or reset socket in
    ``ConnectionError`` -> ``MaxRetryError`` -> ``NewConnectionError``, and a
    server that accepted and then said nothing in ``ReadTimeout``;
  * GDAL, which does its own HTTP and reports through ``RasterioIOError`` with
    the libcurl message in the TEXT and no typed cause at all - the shape the
    production sidecars recorded verbatim as
    ``RasterioIOError('CURL error: Connection timed out after 30001 ms')``.

The second family is why this matches on strings. Matching text is a poor
instrument and the phrases below are deliberately narrow: each names a
connection that did not carry bytes, never a status code and never a decode.
"""
from __future__ import annotations

import socket

# Connection-level failures as their libraries SPELL them. Each means the bytes
# never flowed, so none can be true of a crop. Drawn from the sidecars the
# 2026-08-05 pilot50k run actually wrote - see the regression table in
# `test_every_failure_the_pilot_run_recorded_is_classified_by_whether_bytes_arrived`.
_CONNECT_PHRASES = (
    # GDAL / libcurl
    "connection timed out",
    "could not connect",
    "failed to connect",
    "connection refused",
    "connection reset",
    "recv failure",
    "send failure",
    "empty reply from server",
    "remote end closed connection",
    "connection aborted",
    "server closed connection",
    # urllib3: the transfer died mid-body. `ChunkedEncodingError` ->
    # `ProtocolError` -> `IncompleteRead`, none of which is a typed connection
    # error, so only the text can see it. 12 crops.
    "connection broken",
    # TLS torn down without a close_notify - the handshake or the stream died,
    # not the resource. `SSLEOFError` is an `SSLError`, i.e. `OSError`, again
    # not a typed connection error. 8 crops across two hosts.
    "unexpected_eof_while_reading",
    "eof occurred in violation of protocol",
)

# Gateway-class HTTP statuses: the EDGE failed, and nothing was learned about
# the resource behind it. Deliberately excludes 500, which a WMS returns for a
# request it will refuse identically forever - that one stays the crop's fault.
_GATEWAY_PHRASES = (
    "502 server error",
    "503 server error",
    "504 server error",
    "bad gateway",
    "service unavailable",
    "gateway time-out",
    "gateway timeout",
)


def _reads_as_connect_failure(text: str) -> bool:
    low = text.lower()
    return (any(p in low for p in _CONNECT_PHRASES)
            or any(p in low for p in _GATEWAY_PHRASES))


def is_connect_failure(exc: BaseException | None) -> bool:
    """Did this failure mean the endpoint never delivered bytes?

    True for a socket that was refused, reset or never answered; false for
    anything the server actually said, so a 404 or a malformed raster is still
    the crop's own fault and is still persisted.

    Cycle-safe, like ``is_resolve_timeout``: chained exceptions can form loops.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        # Builtin socket-level errors. `ConnectionRefusedError`,
        # `ConnectionResetError` and `ConnectionAbortedError` are all
        # `ConnectionError`, and `http.client.RemoteDisconnected` - the
        # "Remote end closed connection without response" seen 80 times in
        # production - is a `ConnectionResetError`, so it lands here too.
        if isinstance(exc, (ConnectionError, socket.timeout)):
            return True
        if _reads_as_connect_failure(str(exc)):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False
