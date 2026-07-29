"""The release gate (design §4, §6.4).

Joins three independent facts - what the registry declares, what the licence
permits per use, and what the probe measured - into one decision: may this
product be drawn from, for these uses?

Every function here accumulates REASONS TO REFUSE and returns
``ok = not reasons``. This is deliberate: a check that fails to run, an empty
loop, or a collection with nothing in it must never be mistaken for a
satisfied requirement. If nothing had a reason to object, the empty
`reasons` list is itself the (correct) permissive signal - it is never a
default that starts `True` and waits to be falsified.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.schema import (
    IMPLEMENTED_DRIVERS, AccessRoute, Product, Registry, Source,
)

DEFAULT_USES = ("train_research", "redistribute_pixels_crops")


@dataclass(frozen=True)
class GateResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def legal_gate(registry: Registry, product: Product, uses: Sequence[str]) -> GateResult:
    """Rights default to `unknown`. Only an explicit `allow`, or a
    `conditional` whose `condition_satisfied` is `true`, passes - `deny` and
    `unknown` (including a right the licence never declared) both block.
    Absence of evidence is not permission."""
    licence_id = product.licence.split("@", 1)[0]
    lic = registry.licences.get(licence_id)
    if lic is None:
        return GateResult(False, [f"licence {product.licence} does not resolve"])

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
    return GateResult(not reasons, reasons)


def route_usable(route: AccessRoute, probe_store: ProbeStore,
                 source_id: str, product_id: str) -> GateResult:
    """A route is usable only when it is not merely declared but actually
    measured: verified (never `pending`, regardless of any probe record on
    disk - Task 15's `compute_route_probed` enforces that, and this function
    must not route around it), implemented on every axis (a driver a source
    may legally declare but Phase 0 does not implement cannot be selected),
    and backed by a probe record that itself passed gating. No probe record
    at all is not a pass - absence of a fidelity measurement is not usable."""
    reasons: list[str] = []
    if route.verification == "pending":
        reasons.append(f"route {route.id}: verification is pending and can never be probed")

    for axis, name in (("discovery", route.discovery.driver),
                       ("transport", route.transport.driver),
                       ("raster", route.raster.driver)):
        if name not in IMPLEMENTED_DRIVERS[axis]:
            reasons.append(f"route {route.id}: {axis} driver {name!r} is not implemented")

    record = probe_store.latest(source_id, product_id, route.id)
    if record is None:
        reasons.append(f"route {route.id}: no probe record")
    elif not record.route_probed:
        reasons.append(f"route {route.id}: probe record {record.run_id} did not pass gating")

    return GateResult(not reasons, reasons)


def release_ready(registry: Registry, source: Source, product: Product,
                  probe_store: ProbeStore, uses: Sequence[str]) -> GateResult:
    """A product is release-ready only when the legal gate passes for every
    intended use AND at least one of its declared routes is usable. A
    product declaring zero access routes has nothing to be usable through -
    an empty collection is not a satisfied requirement, so it is refused
    with an explicit reason rather than vacuously passing because no route
    ever objected."""
    legal = legal_gate(registry, product, uses)

    route_results = [route_usable(r, probe_store, source.id, product.id)
                     for r in product.access_routes]
    if not route_results:
        route_reasons = [f"product {product.id}: no access routes declared"]
    elif any(r.ok for r in route_results):
        route_reasons = []
    else:
        route_reasons = [reason for r in route_results for reason in r.reasons]

    reasons = legal.reasons + route_reasons
    return GateResult(not reasons, reasons)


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
