"""The one home for GDAL's network timeouts.

GDAL defaults every one of these to NONE. A read that stalls on any of its
network filesystems - `/vsicurl/`, `/vsis3/`, and every sibling built on the
same VSICurl handler - therefore blocks its caller forever, and a serial stage
that does it once has stopped for good.

Two runs a day apart, same signature:

- 2026-07-31, FETCH: a live corpus run wedged after 83 crops - 0% CPU, zero
  disk I/O, 83 sleeping threads, last activity on nz_linz whose reads already
  averaged 43 s. The `requests` path had always carried a timeout; only the
  GDAL path could hang. The four options below were added to
  `HttpsTransport.gdal_env`.
- 2026-08-01, LABELLING: the full-scale rehearsal got through fetch cleanly and
  then sat in the cover-label stage for 5 h 24 m on 21 min of CPU, 63 threads,
  10 sockets in CLOSE-WAIT. That stage reads WorldCover windows over `/vsis3/`
  from a `rasterio.Env` it builds itself, and the fix above had never reached
  it.

So the constants live here rather than in any one transport: a copied constant
is a constant that some call site is missing, and the second incident is what
that costs. Every GDAL environment in this repo composes `gdal_network_env()`
and adds only what is specific to it - the certifi CA bundle for HTTPS
(design §5.8), the AWS options for S3.

The values are one posture, deliberately shared:

- 300 s per request is generous on purpose. swisstopo reads at native 0.1 m and
  NAIP quads run to hundreds of MB, so a tight timeout would reject
  slow-but-healthy reads. With retries, the timeout is a guard against hangs,
  not against slow public endpoints.
- 30 s to connect: a healthy endpoint answers a TCP/TLS handshake in well under
  a second, so a connect that has not landed in 30 s is not going to.
- 3 retries, 2 s apart: enough to ride out a single dropped connection to a
  public bucket without turning a flaky endpoint into a rejected crop.

None of this makes a read cancellable. GDAL is free not to honour a timeout -
the 2026-07-31 fetch wedge happened with `GDAL_HTTP_TIMEOUT=300` verified bound
and STILL did not fire, because the threads were parked below libcurl in
`socket.getaddrinfo`. Treat this as defence in depth: a caller that must
guarantee it finishes needs its own wall-clock deadline on the result side
(`corpus.fetch.fetch_pool`, `corpus.label_cover.read_cover_window`), not just
these options.
"""
from __future__ import annotations

# Per-request ceiling and connect ceiling, in seconds; retry count and the
# delay between retries. Change them here or nowhere.
GDAL_HTTP_TIMEOUT_S = 300
GDAL_HTTP_CONNECTTIMEOUT_S = 30
GDAL_HTTP_MAX_RETRY = 3
GDAL_HTTP_RETRY_DELAY_S = 2


def gdal_network_env() -> dict[str, str]:
    """GDAL config options that bound a network read. Compose, do not copy.

    `GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR` is not a timeout, and it belongs
    here anyway, for the same reason the timeouts do. Without it every
    `/vsicurl` or `/vsis3` open goes shopping for the object's neighbours -
    the directory listing, `.ovr`, `.aux.xml`, `.msk` - so one tile costs
    several requests instead of one. On a bucket the size of WorldCover's that
    is a round trip per crop for nothing; on the FETCH path it is several
    extra chances per tile to meet the fault that stopped a live acquisition
    dead at 50 crops on 2026-08-03, with sixteen threads parked in
    `rasterio.open`, no fetch sockets at all and three left in CLOSE-WAIT.

    It was already in this repo - in `corpus.label_cover`, added for the
    cover-label stage - and the busiest /vsicurl consumer in the pipeline did
    not have it. That is exactly the failure this module's own docstring warns
    about, one incident later.
    """
    return {"GDAL_HTTP_TIMEOUT": str(GDAL_HTTP_TIMEOUT_S),
            "GDAL_HTTP_CONNECTTIMEOUT": str(GDAL_HTTP_CONNECTTIMEOUT_S),
            "GDAL_HTTP_MAX_RETRY": str(GDAL_HTTP_MAX_RETRY),
            "GDAL_HTTP_RETRY_DELAY": str(GDAL_HTTP_RETRY_DELAY_S),
            "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR"}
