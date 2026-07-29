"""Quota and feasibility report (design §12).

Answers the question Phase 0 exists to answer: is 250,000 crops reachable,
from which products, under which rights, and at what transfer cost?

    python -m data.aerial.plan
"""
from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Sequence

from data.aerial.gate import DEFAULT_USES, release_ready
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, iter_routes, load_registry
from data.aerial.sources.schema import Registry

# Parent §3 block shares.
BLOCK_SHARES = {"si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}
_BLOCK_SHARE_TOLERANCE = 1e-6

TIER1_CROPS = 250_000
CROP_KM2 = (1024 * 1.0 / 1000.0) ** 2       # 1024 px @ 1 m -> 1.024 km square
TIER1_KM2 = TIER1_CROPS * CROP_KM2

# Candidate ground area per product, from the design's verified source table.
# These bound what a block COULD draw; the gate decides what it MAY draw.
#
# Fix round 1 (review): traceability of these figures to the design is weak
# - §5.3 gives GSD, licence and route per source but no km^2 figures, and the
# values below (real approximate land areas of the covering jurisdictions)
# are tied to no evidence ref. Deferred, not fixed here: the figures are
# currently inert (the gate zeroes every product they could apply to), so
# there is nothing live to get wrong yet, but adding an evidence ref before
# this ever contributes a non-zero km^2 to a report is follow-on work.
COVERAGE_KM2 = {
    ("us_naip", "naip_visualization"): 8_080_000.0,
    ("us_naip", "naip_analytic"): 8_080_000.0,
    ("us_naip", "naip_source"): 8_080_000.0,
    ("si_dof", "dof050"): 20_273.0,
    ("at_basemap", "bmaporthofoto30cm"): 83_879.0,
}


def block_targets(total_crops: int = TIER1_CROPS) -> dict[str, float]:
    """km^2 needed per block. Guards, at call time rather than only in a
    test, that BLOCK_SHARES still sums to 1.0: a future edit that lets the
    shares drift would otherwise silently mis-size every target with no
    signal beyond a test suite someone has to remember to run (fix round 1,
    Minor 1). `math.isclose` with a small absolute tolerance, not `==` - the
    committed shares happen to sum exactly in IEEE-754, but that is luck,
    not a guarantee general float arithmetic gives you."""
    share_sum = sum(BLOCK_SHARES.values())
    if not math.isclose(share_sum, 1.0, abs_tol=_BLOCK_SHARE_TOLERANCE):
        raise ValueError(
            f"BLOCK_SHARES must sum to 1.0 (within {_BLOCK_SHARE_TOLERANCE}); "
            f"got {share_sum!r} from {BLOCK_SHARES!r}")
    total_km2 = total_crops * CROP_KM2
    return {block: total_km2 * share for block, share in BLOCK_SHARES.items()}


def transfer_hours(km2: float, km2_per_hour: float) -> float:
    if km2_per_hour <= 0:
        return float("inf")
    return km2 / km2_per_hour


def _route_throughput_km2_per_hour(probe_store: ProbeStore, source_id: str,
                                   product_id: str, route_id: str) -> float | None:
    """The measured km^2/hour for this route's latest probe record's most
    recent passing `throughput` check (design §12, `check_throughput`'s own
    `km2_per_hour` metric), or `None` if throughput has never been measured
    for this route at all.

    `None` (not measured) and `0.0` (measured, and the measurement came out
    to zero) are deliberately never conflated - a route with no probe
    record, or a probe record with no passing `throughput` check, reports
    "not measured" rather than a bare 0 that would read as a real,
    if unfortunate, measurement (fix round 1, IMPORTANT 2)."""
    record = probe_store.latest(source_id, product_id, route_id)
    if record is None:
        return None
    for check in record.checks:
        if check.name == "throughput" and check.status == "pass":
            return check.metrics.get("km2_per_hour")
    return None


def reachable_km2(registry: Registry, probe_store: ProbeStore, uses: Sequence[str],
                  *, allow_only: bool) -> dict[str, float]:
    """km^2 per block, from products that pass the gate.

    `allow_only=True` counts only a product whose every evaluated use is an
    unconditional `allow`; `allow_only=False` (the "total" figure) also
    counts a product relying on a satisfied `conditional`. This is
    deliberately re-derived from `lic.rights[u].decision` rather than routed
    through `legal_gate`: `legal_gate.ok` conflates `allow` and a satisfied
    `conditional` into the same permissive verdict (by design - that IS the
    licence gate), so it cannot express the finer allow-vs-conditional
    distinction this function exists to surface. Reusing it here would not
    save a real lookup, only hide one behind a call that answers a different
    question (fix round 1, Minor 3 - `legal_gate` is imported and used by
    `release_ready` inside `gate.py`; this module no longer imports it
    directly, since it never called it here).

    A source declaring a `block` outside `BLOCK_SHARES` is refused loudly
    rather than silently accumulated into an untracked key: `out` is seeded
    with only the known blocks, and `feasibility_report` only ever iterates
    `block_targets()`'s keys, so a misspelled or novel block would otherwise
    vanish from every report with no error anywhere (fix round 1, Minor 2).
    """
    out = {block: 0.0 for block in BLOCK_SHARES}
    for src in registry.sources:
        if src.block not in BLOCK_SHARES:
            raise ValueError(
                f"source {src.id!r} declares block {src.block!r}, which is not one "
                f"of the known blocks {sorted(BLOCK_SHARES)} - it would silently "
                f"vanish from every feasibility report")
        for prod in src.products:
            gate = release_ready(registry, src, prod, probe_store, uses)
            if not gate.ok:
                continue
            if allow_only:
                lic = registry.licences[prod.licence.split("@", 1)[0]]
                if any(lic.rights[u].decision != "allow" for u in uses):
                    continue
            out[src.block] += COVERAGE_KM2.get((src.id, prod.id), 0.0)
    return out


def feasibility_report(registry: Registry, probe_store: ProbeStore,
                       uses: Sequence[str] = DEFAULT_USES) -> str:
    targets = block_targets()
    allow = reachable_km2(registry, probe_store, uses, allow_only=True)
    total = reachable_km2(registry, probe_store, uses, allow_only=False)

    lines = [
        "# Phase 0 feasibility report",
        "",
        f"Generated: {time.strftime('%Y-%m-%d', time.gmtime())}",
        f"Uses evaluated: {', '.join(uses)}",
        "",
        f"Tier 1 target: **{TIER1_CROPS:,} crops = {TIER1_KM2:,.0f} km²** "
        f"of unique ground ({CROP_KM2:.6f} km² per crop).",
        "",
        "## Reachable area by block",
        "",
        "| Block | Target km² | Allow-only km² | Total km² | Status |",
        "|---|---:|---:|---:|---|",
    ]
    for block, target in targets.items():
        a, t = allow.get(block, 0.0), total.get(block, 0.0)
        status = "ok" if t >= target else "**UNMET**"
        lines.append(f"| {block} | {target:,.0f} | {a:,.0f} | {t:,.0f} | {status} |")

    lines += [
        "",
        "Allow-only counts products whose every evaluated use is unconditionally "
        "`allow`. Total additionally counts products relying on a satisfied "
        "`conditional`. A block is UNMET when no gated product can supply its target.",
        "",
        "## Per-route throughput (design §12)",
        "",
        "Measured km²/hour comes from the latest probe record's passing "
        "`throughput` check. A route with no probe record, or none that "
        "measured throughput, reads **not measured** - never a bare 0, which "
        "would read as a real (if bad) measurement rather than the absence of "
        "one.",
        "",
        "| Route | Measured km²/hour | Hours to move the Tier 1 target |",
        "|---|---:|---:|",
    ]
    for src, prod, route in iter_routes(registry):
        label = f"{src.id}/{prod.id}/{route.id}"
        km2_per_hour = _route_throughput_km2_per_hour(probe_store, src.id, prod.id, route.id)
        if km2_per_hour is None:
            lines.append(f"| {label} | not measured | not measured |")
        else:
            hours = transfer_hours(TIER1_KM2, km2_per_hour)
            lines.append(f"| {label} | {km2_per_hour:,.1f} | {hours:,.1f} |")

    lines += [
        "",
        "## Products not yet release_ready",
        "",
    ]
    for src in registry.sources:
        for prod in src.products:
            gate = release_ready(registry, src, prod, probe_store, uses)
            if not gate.ok:
                lines.append(f"- `{src.id}/{prod.id}` — " + "; ".join(gate.reasons))

    lines += ["", "## Pending candidates (recorded, not usable)", ""]
    lines += [f"- {c}" for c in registry.pending_candidates]
    lines += ["", "## Excluded", ""]
    lines += [f"- `{k}` — {v}" for k, v in registry.excluded.items()]
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    store = ProbeStore(Path("data/aerial/sources/probes"))
    md = feasibility_report(registry, store)
    dest = Path("data/aerial/sources/probes/_reports")
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"feasibility_{time.strftime('%Y-%m-%d', time.gmtime())}.md"
    path.write_text(md)
    print(md)
    print(f"\nwrote {path}")


if __name__ == "__main__":
    main()
