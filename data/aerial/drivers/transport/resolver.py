"""A name resolver with a deadline, because ``getaddrinfo`` has none.

``socket.getaddrinfo`` is a blocking libc call. It honours no Python socket
timeout, no ``requests`` timeout and no GDAL setting, so a thread that enters it
and does not come out is gone for good. That is one of the three ways a live
corpus run wedges: in faulthandler dumps taken 200 s apart off a stalled run,
two of the ten threads were at ``socket.py:974 getaddrinfo`` in BOTH dumps -
one under ``https.get``, one under ``geotiff_file._fetch``.

The lookups are not slow because the resolver is loaded. A control test of 45
concurrent lookups across all eight source hosts returned in 0.04 s with zero
errors while a run was wedged. So the hang is not contention and cannot be
cured by asking less often. THE DEADLINE IS THE FIX; the cache only limits how
many threads can be lost to it.

  * A DEADLINE. The real lookup runs on a daemon thread and the caller waits
    on it for ``timeout`` seconds, then raises ``socket.gaierror`` - which
    ``fetch_crop`` already records as an ordinary ``read_failed``. Be exact
    about what that buys: the libc call is NOT cancelled - it cannot be - and
    its thread is leaked. What is returned is the CALLER, which is the thread
    the pool needs back.
  * SINGLE FLIGHT plus a short-TTL cache. Every thread asking for a host that
    is already being resolved waits on the one lookup in progress rather than
    starting its own, and a resolved host is not asked about again until its
    entry expires. This bounds the leak to one abandoned thread per host per
    stuck lookup instead of one per fetch worker. ``http_session`` already
    attacked the frequency of resolutions from the other side (one pooled
    session instead of one connection per call).

Failures are never cached: a cached ``gaierror`` would take a host out for the
whole TTL over one blip, and the cache exists to spare the resolver, not to
remember bad news.
"""
from __future__ import annotations

import socket
import threading
import time
from typing import Callable

# Long enough that a merely slow resolver still answers - the proxy's own DNS
# round trip is milliseconds when healthy - and short enough that a wedged one
# costs a fetch worker seconds rather than hours.
DEFAULT_RESOLVE_TIMEOUT_S = 15.0

# Short: this is a liveness cache, not a DNS cache. It exists to collapse the
# burst of lookups a wide pool makes against the handful of hosts a run talks
# to, not to outlive a legitimate DNS change.
DEFAULT_RESOLVE_TTL_S = 300.0


class ResolveTimeout(socket.gaierror):
    """A name lookup that did not come back inside its deadline.

    A subclass rather than a bare ``gaierror`` because the two mean opposite
    things to the fetch pool: "this name does not exist" is a fact about the
    crop's URL, while "this host stopped resolving" is a fact about the host
    and has to count against its circuit breaker. Still a ``gaierror``, so
    every existing caller and ``except`` clause is unaffected.
    """


def is_resolve_timeout(exc: BaseException | None) -> bool:
    """Did this failure come from a lookup that gave up, however deep?

    Classify on the CHAIN, never on the type you caught, because nothing a
    caller catches is a ``ResolveTimeout`` - or even a ``gaierror``. Measured
    against the installed ``requests 2.33.1`` / ``urllib3 2.6.3``, with
    ``socket.getaddrinfo`` patched to raise one and the real
    ``HttpsTransport.get`` called::

        proxied : ProxyError -> MaxRetryError -> urllib3.ProxyError
                             -> NameResolutionError -> ResolveTimeout
        direct  : ConnectionError -> MaxRetryError
                             -> NameResolutionError -> ResolveTimeout

    ``urllib3`` raises ``NameResolutionError ... from e``, and every wrapper
    above it is raised inside an ``except``, so the whole chain is reachable
    through ``__cause__``/``__context__``. An ``except ResolveTimeout`` clause
    is dead code on every production path; this is what replaces it.

    Cycle-safe: chained exceptions can form loops, and a walk that trusted
    them not to would hang - which would be a poor joke in this module.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, ResolveTimeout):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


class _Lookup:
    __slots__ = ("done", "value", "error", "started")

    def __init__(self, started: float) -> None:
        self.done = threading.Event()
        self.value: list | None = None
        self.error: BaseException | None = None
        # When the real lookup was handed to its thread. A lookup past its own
        # deadline is not trusted to ever finish, so a later caller takes over
        # rather than inheriting it - see `getaddrinfo`.
        self.started = started


class BoundedResolver:
    """``getaddrinfo`` with a deadline, single flight and a short-TTL cache."""

    def __init__(self, resolve: Callable[..., list], *,
                 timeout: float = DEFAULT_RESOLVE_TIMEOUT_S,
                 ttl: float = DEFAULT_RESOLVE_TTL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.resolve = resolve
        self.timeout = float(timeout)
        self.ttl = float(ttl)
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[tuple, tuple[float, list]] = {}
        self._pending: dict[tuple, _Lookup] = {}

    def getaddrinfo(self, host, port, family=0, type=0, proto=0, flags=0):
        key = (host, port, family, type, proto, flags)
        with self._lock:
            now = self._clock()
            cached = self._cache.get(key)
            if cached is not None and cached[0] > now:
                return list(cached[1])
            lookup = self._pending.get(key)
            # A pending lookup past its OWN deadline is not coming back - that
            # is the whole fault this module guards. Inheriting it would make
            # the single-flight table a permanent tombstone: every later
            # caller for this host would wait a full deadline and fail, for
            # the life of the process. Take over instead. The abandoned lookup
            # keeps its thread (it cannot be cancelled) but loses the slot.
            if lookup is not None and now - lookup.started >= self.timeout:
                lookup = None
            leader = lookup is None
            if leader:
                lookup = self._pending[key] = _Lookup(now)

        if leader:
            # Daemon: if the libc call never returns, this thread never
            # returns, and the process must still be able to exit.
            threading.Thread(target=self._resolve_into, args=(key, lookup),
                             name=f"resolve-{host}", daemon=True).start()

        if not lookup.done.wait(self.timeout):
            raise ResolveTimeout(
                socket.EAI_AGAIN,
                f"name resolution for {host!r}:{port} exceeded {self.timeout}s; "
                f"the lookup is not cancellable and has been abandoned")
        if lookup.error is not None:
            raise lookup.error
        return list(lookup.value or [])

    def _resolve_into(self, key: tuple, lookup: _Lookup) -> None:
        try:
            lookup.value = self.resolve(*key)
        except BaseException as exc:              # noqa: BLE001 - re-raised in caller
            lookup.error = exc
        with self._lock:
            # Cache success only, and drop the pending entry either way so the
            # next caller after a failure gets a fresh attempt.
            if lookup.error is None:
                self._cache[key] = (self._clock() + self.ttl, list(lookup.value or []))
            if self._pending.get(key) is lookup:
                del self._pending[key]
        lookup.done.set()


_install_lock = threading.Lock()
_installed: BoundedResolver | None = None


def install_bounded_resolver(
        *, timeout: float = DEFAULT_RESOLVE_TIMEOUT_S,
        ttl: float = DEFAULT_RESOLVE_TTL_S) -> BoundedResolver:
    """Replace ``socket.getaddrinfo`` process-wide, once.

    Process-wide rather than per-transport because the callers that hang are
    not ours: ``socket.create_connection`` and urllib3 both reach the module
    global, and there is no hook either of them offers to swap a resolver in.

    Idempotent, and it must be - ``fetch_pool`` calls it on every run, and
    wrapping the wrapper would add a full ``timeout`` to the worst case per
    layer.
    """
    global _installed
    with _install_lock:
        if _installed is None:
            resolver = BoundedResolver(socket.getaddrinfo, timeout=timeout, ttl=ttl)
            socket.getaddrinfo = resolver.getaddrinfo
            _installed = resolver
        return _installed
