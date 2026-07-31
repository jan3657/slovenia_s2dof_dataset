"""One pooled session, and a guard against unpooled callers coming back.

    python -m pytest data/aerial/tests/test_http_session.py -v
"""
from __future__ import annotations

import pathlib
import re

from data.aerial.drivers.http_session import POOL_SIZE, session

_ROOT = pathlib.Path(__file__).resolve().parents[1]
# Module-level verbs only: `self.session.get(...)` and `s.post(...)` are fine.
_UNPOOLED = re.compile(r"(?<![.\w])requests\.(get|post|put|head|request)\s*\(")

# Deliberate exemptions, each a one-shot diagnostic rather than a pipeline
# path: they run a handful of requests from a single thread, so connection
# reuse buys nothing and the indirection would obscure what they measure.
_EXEMPT = {"range_spike.py", "http_session.py"}


def test_session_is_shared_and_pooled():
    assert session() is session()
    adapter = session().get_adapter("https://example.invalid/")
    assert adapter._pool_maxsize >= 8, "pool must not serialise the workers"
    assert POOL_SIZE >= 8


def test_no_unpooled_requests_calls_in_shipped_aerial_code():
    """The hang moved from HttpsTransport to GeoTiffFileRaster the moment the
    first was fixed, because every caller carried its own unpooled call. This
    test is the reason a third one cannot appear silently."""
    offenders = []
    for path in sorted(_ROOT.rglob("*.py")):
        rel = path.relative_to(_ROOT)
        if rel.parts[0] == "tests" or path.name in _EXEMPT:
            continue
        for i, line in enumerate(path.read_text().splitlines(), 1):
            if _UNPOOLED.search(line) and not line.lstrip().startswith("#"):
                offenders.append(f"{rel}:{i}: {line.strip()}")
    assert not offenders, (
        "these reach the network without the pooled session:\n  "
        + "\n  ".join(offenders))
