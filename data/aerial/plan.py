"""Quota and feasibility report (design §12).

Answers the question Phase 0 exists to answer: is 250,000 crops reachable,
from which products, under which rights, and at what transfer cost?

    python -m data.aerial.plan
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Sequence

from data.aerial.gate import DEFAULT_USES, legal_gate, release_ready
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.sources.schema import Registry

# Parent §3 block shares.
BLOCK_SHARES = {"si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}

TIER1_CROPS = 250_000
CROP_KM2 = (1024 * 1.0 / 1000.0) ** 2       # 1024 px @ 1 m -> 1.024 km square
TIER1_KM2 = TIER1_CROPS * CROP_KM2

# Candidate ground area per product, from the design's verified source table.
# These bound what a block COULD draw; the gate decides what it MAY draw.
COVERAGE_KM2 = {
    ("us_naip", "naip_visualization"): 8_080_000.0,
    ("us_naip", "naip_analytic"): 8_080_000.0,
    ("us_naip", "naip_source"): 8_080_000.0,
    ("si_dof", "dof050"): 20_273.0,
    ("at_basemap", "bmaporthofoto30cm"): 83_879.0,
}


def block_targets(total_crops: int = TIER1_CROPS) -> dict[str, float]:
    total_km2 = total_crops * CROP_KM2
    return {block: total_km2 * share for block, share in BLOCK_SHARES.items()}


def transfer_hours(km2: float, km2_per_hour: float) -> float:
    if km2_per_hour <= 0:
        return float("inf")
    return km2 / km2_per_hour


def reachable_km2(registry: Registry, probe_store: ProbeStore, uses: Sequence[str],
                  *, allow_only: bool) -> dict[str, float]:
    out = {block: 0.0 for block in BLOCK_SHARES}
    for src in registry.sources:
        for prod in src.products:
            gate = release_ready(registry, src, prod, probe_store, uses)
            if not gate.ok:
                continue
            if allow_only:
                lic = registry.licences[prod.licence.split("@", 1)[0]]
                if any(lic.rights[u].decision != "allow" for u in uses):
                    continue
            out[src.block] = out.get(src.block, 0.0) + \
                COVERAGE_KM2.get((src.id, prod.id), 0.0)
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
