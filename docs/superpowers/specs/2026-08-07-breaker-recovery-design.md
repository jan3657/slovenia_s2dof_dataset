# Host breaker recovery and a deferred retry phase

**Status:** implemented 2026-08-07.

## The problem

A `fetch_pool` run ends at its first breaker cascade. On 2026-08-05 a pass wrote
1,244 crops in 90 minutes and then shed 26,302; on 2026-08-06 a pass wrote 139
in 30 minutes and shed 26,177. Both ended with the same four hosts open on
`consecutive_timeouts`. At roughly 1,000 crops per pass, the 26,197 still
outstanding would need ~20 relaunches.

Two properties combined to cause this:

1. **A tripped host stays open for the rest of the run**, by design.
2. **Shedding is instant.** An open breaker does not slow the pool; it drains
   the entire remaining backlog in seconds.

## Why the original design is safe to relax

`_HostBreaker`'s docstring justified never reopening a host:

> Measured, the fault does not recover on its own - dumps 200 s apart show every
> stuck thread in the byte-identical frame, and one run stayed that way for
> 10h31m.

**That measurement was of the `load_registry` wedge** (see
`2dcda2f`): every crop group re-parsed a 68 KB `registry.yaml` under the GIL, so
threads genuinely never advanced. With that fixed, the observed trips are
transient:

| host | timeouts | permits retired | reading |
|---|---|---|---|
| service.pdok.nl | 10 | **0** | every thread came back |
| www.ign.es | 10 | **0** | every thread came back |
| data.geo.admin.ch | 8 | 8 | groups exceeded the 900 s budget |
| nz-imagery | 8 | 8 | same |

PDOK and IGN retired no width at all, and both answered normally minutes later.
Independently measured: DNS on the login node resolves in 34–89 ms with 32
concurrent lookups in 0.16 s, and `BoundedResolver` produced zero timeouts over
768 lookups at 64-way concurrency. So the faults appear only under fetch load
and clear on their own — precisely the case a cooldown is for.

## Design

**1. Recovery for `consecutive_timeouts` only.** `permits_exhausted` stays
terminal. Those permits are gone because the threads holding them never
returned, and those threads are still alive; minting replacements would break
the guarantee that at most `len(hosts) × workers` body threads can ever exist,
which is what stops a wedged host from consuming the process.

**2. Defer instead of shed.** Groups for an open host go to a per-host deferred
list. They are deliberately *not* released: `outstanding` is decremented exactly
once per group, and a deferred group still owes that release, which the deferred
phase pays through the ordinary path.

**3. A deferred phase after the main pass.** For each host holding deferred
work, wait out any remaining cooldown, then `reopen_if_cooled`. The wait is
load-bearing: when every host trips, the main pass drains in milliseconds and
would otherwise reach the gate before any cooldown expired — shedding exactly
what the phase exists to save.

**4. One trial group, judged on its own outcome.** After reopening, run a single
group. If it returns any host-fault reason (`fetch_timeout`,
`host_circuit_open`, `resolve_timeout`, `connect_failed`) or returns nothing,
shed the rest. Only on a clean trial does the remaining backlog run.

Judging the trial by `breaker.is_open` instead would be wrong and was caught by
a test: one failure does not reach `host_failure_limit`, so a host that had just
failed its trial would drag the whole backlog through the same fault one group
at a time — re-creating the grind the breaker exists to prevent.

**5. Bounded.** `max_recoveries=1` per host, one deferred phase per run (no
loop), no new permits, cooldown default 300 s.

## Reporting

`FetchReport` gains `breaker_recoveries` (host → count), `deferred_retried` and
`deferred_shed`, so the next run is judged on evidence rather than inference.

## Failure behaviour

A host that never cools, fails its trial, or was dropped for
`permits_exhausted` sheds its deferred groups as `host_circuit_open` — exactly
today's behaviour. The change can raise a run's yield and cannot lower it.

## Scope

This addresses PDOK and IGN (~15,900 outstanding crops). It does **not** address
swisstopo and NZ (~10,300), whose groups genuinely exceed the 900 s budget —
swissimage-dop10 is a 0.1 m source, so a 1 m 1024 px crop reads ~10,240² native
pixels. That needs a different change (larger budget, or smaller groups for
high-resolution sources) and is deliberately out of scope here.
