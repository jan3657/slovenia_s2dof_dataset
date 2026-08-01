"""Name resolution, bounded.

`socket.getaddrinfo` is a blocking libc call that ignores every Python socket
timeout there is. On the stalled 300-crop run, 11 of the process's threads were
parked in it. Nothing here touches the network: the "resolver" under test is
always a fake, so the deadline and the single-flight cache can be asserted
deterministically.

    python -m pytest data/aerial/tests/test_transport_resolver.py -v
"""
from __future__ import annotations

import socket
import threading

import pytest

from data.aerial.drivers.transport.resolver import (
    BoundedResolver, ResolveTimeout, install_bounded_resolver,
)

_ANSWER = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 8080))]


class _FakeResolver:
    """Counts lookups and can be made to hang, which is what the real one did."""

    def __init__(self, *, gate=None, answer=None, error=None):
        self.gate, self.answer, self.error = gate, answer or _ANSWER, error
        self.calls = 0
        self._lock = threading.Lock()

    def __call__(self, host, port, family=0, type=0, proto=0, flags=0):
        with self._lock:
            self.calls += 1
        if self.gate is not None:
            self.gate.wait()
        if self.error is not None:
            raise self.error
        return list(self.answer)


def _run_bounded(fn, *, seconds):
    """`fn()`, required to return inside `seconds`.

    Same reason as in `test_corpus_fetch.py`: a liveness test that hangs when
    the guard is removed proves nothing and blocks the suite. On a daemon
    thread with a join deadline, "wedged" is a red assertion instead.
    """
    box = {}

    def body():
        try:
            box["value"] = fn()
        except BaseException as exc:               # noqa: BLE001 - re-raised below
            box["error"] = exc

    thread = threading.Thread(target=body, daemon=True, name="bounded-resolve")
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"call did not return within {seconds}s"
    if "error" in box:
        raise box["error"]
    return box["value"]


def test_a_hung_lookup_fails_instead_of_parking_a_thread_forever():
    """The whole point. An unbounded `getaddrinfo` returns a thread to the
    pool never; a bounded one returns it with a `gaierror`, which `fetch_crop`
    already records as an ordinary `read_failed`."""
    gate = threading.Event()
    fake = _FakeResolver(gate=gate)
    resolver = BoundedResolver(fake, timeout=0.2)
    try:
        with pytest.raises(socket.gaierror, match="proxy.example"):
            _run_bounded(lambda: resolver.getaddrinfo("proxy.example", 8080),
                         seconds=30)
    finally:
        gate.set()


def test_eleven_concurrent_lookups_of_one_host_cost_one_resolution():
    """Eleven because that is how many threads the live stall had parked in
    `getaddrinfo` at once. Single-flight makes them one lookup, so a slow
    resolver is paid for once rather than eleven times."""
    gate = threading.Event()
    fake = _FakeResolver(gate=gate)
    resolver = BoundedResolver(fake, timeout=30.0)
    results, lock = [], threading.Lock()

    def lookup():
        got = resolver.getaddrinfo("proxy.example", 8080)
        with lock:
            results.append(got)

    threads = [threading.Thread(target=lookup, daemon=True) for _ in range(11)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(30)
        assert not t.is_alive()

    assert len(results) == 11 and all(r == _ANSWER for r in results)
    assert fake.calls == 1, f"eleven callers caused {fake.calls} resolutions"


def test_a_resolved_host_is_not_resolved_again_until_its_entry_expires():
    now = [1000.0]
    fake = _FakeResolver()
    resolver = BoundedResolver(fake, timeout=5.0, ttl=300.0,
                               clock=lambda: now[0])
    assert resolver.getaddrinfo("proxy.example", 8080) == _ANSWER
    now[0] += 299.0
    resolver.getaddrinfo("proxy.example", 8080)
    assert fake.calls == 1
    now[0] += 2.0                                   # past the ttl
    resolver.getaddrinfo("proxy.example", 8080)
    assert fake.calls == 2


def test_a_lookup_that_never_returns_is_retried_by_the_next_caller():
    """The pending entry has to expire, or the single-flight table becomes a
    permanent tombstone.

    `_resolve_into` clears the pending slot only when the real lookup
    RETURNS - and the whole reason this module exists is that it sometimes
    never does. Left as it was, one hung lookup would make every later caller
    for that host wait its own full deadline and fail, for the life of the
    process. Those failures land as `read_failed`, which IS persisted, so the
    run would reject that host's entire backlog one deadline at a time and no
    rerun could recover it. A caller arriving after the leader's own deadline
    has passed takes over instead.
    """
    gate = threading.Event()
    fake = _FakeResolver(gate=gate)
    resolver = BoundedResolver(fake, timeout=0.2)
    try:
        for _ in range(2):
            with pytest.raises(socket.gaierror):
                _run_bounded(lambda: resolver.getaddrinfo("proxy.example", 8080),
                             seconds=30)
        assert fake.calls == 2, (
            f"the second caller inherited the hung lookup instead of starting "
            f"its own: {fake.calls} lookup(s)")
    finally:
        gate.set()


def test_a_lookup_still_inside_its_deadline_is_shared_not_restarted():
    """The other side of the rule above: takeover must not defeat single
    flight for lookups that are merely in progress."""
    gate = threading.Event()
    fake = _FakeResolver(gate=gate)
    resolver = BoundedResolver(fake, timeout=30.0)
    started = threading.Event()

    def first():
        started.set()
        return resolver.getaddrinfo("proxy.example", 8080)

    t = threading.Thread(target=first, daemon=True)
    t.start()
    assert started.wait(10)
    second = threading.Thread(
        target=lambda: resolver.getaddrinfo("proxy.example", 8080), daemon=True)
    second.start()
    gate.set()
    for th in (t, second):
        th.join(30)
        assert not th.is_alive()
    assert fake.calls == 1


def test_a_timed_out_lookup_is_distinguishable_from_an_ordinary_failure():
    """`fetch_crop` has to tell "this host stopped resolving" from "this name
    does not exist": the first is a host fault that must count against the
    breaker and must NOT be written to disk. A bare `gaierror` cannot carry
    that, so the deadline raises its own subclass - still a `gaierror`, so
    every existing caller and `except` clause is unaffected."""
    gate = threading.Event()
    resolver = BoundedResolver(_FakeResolver(gate=gate), timeout=0.2)
    try:
        with pytest.raises(ResolveTimeout):
            _run_bounded(lambda: resolver.getaddrinfo("proxy.example", 8080),
                         seconds=30)
        assert issubclass(ResolveTimeout, socket.gaierror)
        # an ordinary resolution failure is NOT one of these
        plain = BoundedResolver(
            _FakeResolver(error=socket.gaierror(socket.EAI_NONAME, "no such host")),
            timeout=5.0)
        with pytest.raises(socket.gaierror) as exc:
            plain.getaddrinfo("nowhere.example", 8080)
        assert not isinstance(exc.value, ResolveTimeout)
    finally:
        gate.set()


def test_a_failed_lookup_is_not_cached():
    """A cached failure would take a host out for the whole TTL on one blip -
    the cache exists to spare the resolver, not to remember bad news."""
    fake = _FakeResolver(error=socket.gaierror(socket.EAI_AGAIN, "temporary"))
    resolver = BoundedResolver(fake, timeout=5.0)
    for _ in range(2):
        with pytest.raises(socket.gaierror):
            resolver.getaddrinfo("proxy.example", 8080)
    assert fake.calls == 2


def test_the_answer_a_caller_mutates_does_not_corrupt_the_cache():
    fake = _FakeResolver()
    resolver = BoundedResolver(fake, timeout=5.0)
    first = resolver.getaddrinfo("proxy.example", 8080)
    first.clear()
    assert resolver.getaddrinfo("proxy.example", 8080) == _ANSWER
    assert fake.calls == 1


def test_install_replaces_getaddrinfo_once_and_keeps_the_real_one():
    """Idempotent because it is process-global and `fetch_pool` calls it on
    every run: installing twice would wrap the wrapper, and each layer would
    add its own full timeout to the worst case."""
    import data.aerial.drivers.transport.resolver as mod

    original, installed = socket.getaddrinfo, mod._installed
    mod._installed = None
    try:
        first = install_bounded_resolver()
        assert socket.getaddrinfo == first.getaddrinfo
        assert first.resolve is original
        assert install_bounded_resolver() is first
        assert socket.getaddrinfo == first.getaddrinfo
    finally:
        socket.getaddrinfo = original
        mod._installed = installed
