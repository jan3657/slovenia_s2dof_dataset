"""The release gate (design §4, §6.4).

Joins three independent facts - what the registry declares, what the licence
permits per use, and what the probe measured - into one decision: may this
product be drawn from, for these uses?

Every function here accumulates REASONS TO REFUSE and returns
``ok = not reasons``. This is deliberate: a check that fails to run, an empty
loop, or a collection with nothing in it must never be mistaken for a
satisfied requirement. If nothing had a reason to object, the empty
`reasons` tuple is itself the (correct) permissive signal - it is never a
default that starts `True` and waits to be falsified. `GateResult.reasons`
is a tuple, not a list: the dataclass is frozen, and a mutable list field
would let a caller quietly empty out a refusal after the fact.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from data.aerial.probe.runner import ProbeStore, compute_route_probed
from data.aerial.sources.schema import (
    IMPLEMENTED_DRIVERS, VERIFICATION_RE, AccessRoute, Product, Registry, Source,
)

DEFAULT_USES = ("train_research", "redistribute_pixels_crops")

# A corpus that is private and never distributed exercises only the first of
# those. Asking for the second anyway is not caution, it is a false statement
# about what the corpus does - and because `usable_products` builds the FETCH
# pool, it blocks every source whose instrument grants research use while its
# redistribution terms are still unestablished.
#
# This is a second named profile, NOT a change to DEFAULT_USES and NOT a
# loosening of the gate. `train_research` still has to be granted by a real,
# archived, hashed instrument per source; the profile narrows WHICH rights are
# demanded and never substitutes for evidence that the remaining one was given.
PRIVATE_RESEARCH_USES = ("train_research",)

USE_PROFILES: dict[str, tuple[str, ...]] = {
    "release": DEFAULT_USES,
    "private_research": PRIVATE_RESEARCH_USES,
}


def uses_for_profile(profile: str) -> tuple[str, ...]:
    """The rights a named profile asserts. Unknown names raise.

    Every profile is a strict subset of `DEFAULT_USES` and none is empty -
    both pinned by `test_use_profiles`. A profile that could ADD a right would
    be a way to grant one, and an empty profile would be the "asking for no
    rights" bypass `legal_gate` already refuses.
    """
    if profile not in USE_PROFILES:
        raise KeyError(
            f"unknown use profile {profile!r}; known: {sorted(USE_PROFILES)}")
    return USE_PROFILES[profile]


def profile_is_distributable(profile: str) -> bool:
    """May a corpus built under this profile ever be published?

    DERIVED from the rights the profile demands rather than declared next to
    them, so a future profile cannot claim distributability while never asking
    for a redistribution right. This is the single source of the
    `distributable` flag that gets stamped into pools, reports and manifests,
    and that every release path fails closed on.
    """
    return any(u.startswith("redistribute_") for u in uses_for_profile(profile))

# Never upsample into the corpus (parent §4). A route may deliver pixels
# finer than the admission floor only when the product's own native
# resolution is itself already finer than the floor - see _upsample_reason.
_MAX_ADMITTED_NATIVE_GSD_M = 1.0


@dataclass(frozen=True)
class GateResult:
    ok: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def legal_gate(registry: Registry, product: Product, uses: Sequence[str]) -> GateResult:
    """Rights default to `unknown`. Only an explicit `allow`, or a
    `conditional` whose `condition_satisfied` is `true`, passes - `deny` and
    `unknown` (including a right the licence never declared) both block.
    Absence of evidence is not permission.

    An empty `uses` is refused outright rather than treated as "nothing to
    check, so nothing objects": the same "empty collection is not a
    satisfied requirement" hazard as an empty `access_routes` list, just on
    the caller's input instead of the registry's data - asking for no
    rights must not be a way to bypass the rights check.

    `product.licence` must match the resolved licence's *current*
    `snapshot_id` exactly, not merely share the licence id: a product
    pinned to a stale snapshot cannot be assumed to carry today's rights
    matrix. `loader.schema_valid` also catches this, but the gate is the
    release authority and must not depend on a separate tool having been
    run first.
    """
    if not uses:
        return GateResult(False, (
            "no uses given: an empty `uses` sequence would bypass the rights "
            "check entirely - refusing rather than vacuously passing",))

    licence_id = product.licence.split("@", 1)[0]
    lic = registry.licences.get(licence_id)
    if lic is None:
        return GateResult(False, (f"licence {product.licence} does not resolve",))
    if product.licence != lic.snapshot_id:
        return GateResult(False, (
            f"licence {product.licence} does not match licence {licence_id!r}'s "
            f"current snapshot {lic.snapshot_id} - a stale snapshot reference "
            f"cannot be assumed to carry today's rights matrix",))

    reasons: list[str] = []
    for use in uses:
        right = lic.rights.get(use)
        if right is None:
            reasons.append(f"{use}: not declared")
            continue
        if right.decision == "allow":
            continue
        if right.decision == "conditional":
            if right.condition_satisfied:
                continue
            reasons.append(f"{use}: conditional, condition not recorded as satisfied "
                           f"({right.condition})")
            continue
        # "deny" or "unknown" (default) - both block. Absence of evidence is
        # not permission.
        reasons.append(f"{use}: {right.decision}")
    return GateResult(not reasons, tuple(reasons))


def route_usable(route: AccessRoute, probe_store: ProbeStore,
                 source_id: str, product_id: str) -> GateResult:
    """A route is usable only when it is not merely declared but actually
    measured: implemented on every axis (a driver a source may legally
    declare but Phase 0 does not implement cannot be selected), and backed
    by a probe record whose checks, RE-DERIVED here rather than trusted,
    actually pass gating for this route's own `verification`.

    `compute_route_probed` (Task 15) - not a local `route.verification ==
    "pending"` string comparison, and not the stored record's own
    `route_probed` boolean - is the single source of truth for that last
    part. Both of the shortcuts it replaces were real gaps: a
    schema-accepted-but-unusual verification string (e.g. a trailing
    newline) can diverge from a naive `== "pending"` check, and a
    `ProbeRecord` is revived from plain, unvalidated JSON on disk, so its
    `route_probed` flag is only ever as trustworthy as whoever wrote the
    file - a forged or stale `route_probed: true` with no passing checks
    behind it must not open the gate.
    """
    reasons: list[str] = []

    for axis, name in (("discovery", route.discovery.driver),
                       ("transport", route.transport.driver),
                       ("raster", route.raster.driver)):
        if name not in IMPLEMENTED_DRIVERS[axis]:
            reasons.append(f"route {route.id}: {axis} driver {name!r} is not implemented")

    record = probe_store.latest(source_id, product_id, route.id)
    checks = record.checks if record is not None else []

    if not compute_route_probed(checks, verification=route.verification):
        if route.verification == "pending" or not VERIFICATION_RE.fullmatch(route.verification):
            reasons.append(f"route {route.id}: verification is pending and can never be probed")
        elif record is None:
            reasons.append(f"route {route.id}: no probe record")
        else:
            reasons.append(f"route {route.id}: probe record {record.run_id} did not pass gating")

    return GateResult(not reasons, tuple(reasons))


def _upsample_reason(route: AccessRoute, product: Product) -> str | None:
    """Never upsample into the corpus (parent §4). A route may deliver
    pixels finer than the product's own native resolution only when that
    native resolution is itself already finer than the 1.0 m admission
    floor - at exactly 1.0 m native (the coarsest admissible value),
    delivering anything finer is fabricated resolution, not measured
    detail, so it is refused even though the delivered value alone would
    satisfy the admission range. Since V1.3 removed the 0.25 m floor this
    rule is the ONLY thing standing between the corpus and fabricated
    resolution - the schema no longer constrains fineness at all."""
    native_min = product.native_gsd_m.min
    if route.delivered_gsd_m < native_min and not (native_min < _MAX_ADMITTED_NATIVE_GSD_M):
        return (f"route {route.id}: delivered_gsd_m {route.delivered_gsd_m} is finer than "
               f"native_gsd_m {native_min}, and native is not itself finer than the "
               f"{_MAX_ADMITTED_NATIVE_GSD_M} m admission floor - upsampling into the "
               f"corpus is not permitted")
    return None


def release_ready(registry: Registry, source: Source, product: Product,
                  probe_store: ProbeStore, uses: Sequence[str]) -> GateResult:
    """A product is release-ready only when the legal gate passes for every
    intended use AND at least one of its declared routes is both usable
    (`route_usable`) and not an upsample (`_upsample_reason`). A product
    declaring zero access routes has nothing to be usable through - an
    empty collection is not a satisfied requirement, so it is refused with
    an explicit reason rather than vacuously passing because no route ever
    objected."""
    legal = legal_gate(registry, product, uses)

    route_results: list[GateResult] = []
    for r in product.access_routes:
        res = route_usable(r, probe_store, source.id, product.id)
        upsample_reason = _upsample_reason(r, product)
        if upsample_reason is not None:
            res = GateResult(False, res.reasons + (upsample_reason,))
        route_results.append(res)

    if not route_results:
        route_reasons: list[str] = [f"product {product.id}: no access routes declared"]
    elif any(r.ok for r in route_results):
        route_reasons = []
    else:
        route_reasons = [reason for r in route_results for reason in r.reasons]

    reasons = list(legal.reasons) + route_reasons
    return GateResult(not reasons, tuple(reasons))


def selectable_routes(registry: Registry, source: Source, product: Product,
                      probe_store: ProbeStore,
                      uses: Sequence[str] = DEFAULT_USES) -> tuple[AccessRoute, ...]:
    """Every route ingest may actually draw through, best preference first.

    Kept in lockstep with `release_ready` by calling the same two checks -
    `route_usable` and `_upsample_reason` - behind the same `legal_gate`,
    rather than re-deriving them at the call site. The invariant, asserted by
    the tests, is `bool(selectable_routes(...)) == release_ready(...).ok`: a
    product the gate refuses offers no route, and a product it approves offers
    at least one.

    Ordering is `(preference, id)`, not registry order: preference is the
    registry's own statement of which route to prefer, and the id tiebreak
    keeps the pool deterministic when two routes share a preference.
    """
    if not legal_gate(registry, product, uses).ok:
        return ()
    ok = [r for r in product.access_routes
          if route_usable(r, probe_store, source.id, product.id).ok
          and _upsample_reason(r, product) is None]
    return tuple(sorted(ok, key=lambda r: (r.preference, r.id)))


def usable_products(registry: Registry, probe_store: ProbeStore,
                    uses: Sequence[str]) -> list[tuple[Source, Product]]:
    """Every (source, product) pair `release_ready` approves, and only those
    - kept in lockstep with `release_ready` by calling it directly rather
    than re-deriving its logic, so the two can never drift apart."""
    out: list[tuple[Source, Product]] = []
    for src in registry.sources:
        for prod in src.products:
            if release_ready(registry, src, prod, probe_store, uses).ok:
                out.append((src, prod))
    return out
