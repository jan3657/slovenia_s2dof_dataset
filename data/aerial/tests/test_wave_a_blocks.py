"""Wave A's single acceptance claim, as a test over the shipped registry.

Every geographic block of parent §3 must hold at least one release_ready
product that needs no credential.

    python -m pytest data/aerial/tests/test_wave_a_blocks.py -v
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.gate import release_ready, usable_products
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry

ROOT = Path("data/aerial/sources")
BLOCKS = ("naip", "eu_rest", "si_neighbours", "southern")
USES = ("train_research", "train_commercial", "redistribute_pixels_crops")


@pytest.fixture(scope="module")
def registry():
    return load_registry(DEFAULT_REGISTRY_PATH)


@pytest.fixture(scope="module")
def store():
    return ProbeStore(ROOT / "probes")


def test_every_declared_block_is_one_of_the_four_parent_blocks(registry):
    assert {s.block for s in registry.sources} <= set(BLOCKS)


@pytest.mark.parametrize("block", BLOCKS)
def test_block_has_at_least_one_release_ready_product(registry, store, block):
    usable = [(s, p) for s, p in usable_products(registry, store, USES) if s.block == block]
    assert usable, (
        f"block {block!r} has no release_ready product for uses {USES}; "
        f"per-product refusals: "
        + "; ".join(f"{s.id}/{p.id}: {release_ready(registry, s, p, store, USES).reasons}"
                    for s in registry.sources if s.block == block for p in s.products))


@pytest.mark.parametrize("block", BLOCKS)
def test_block_release_ready_product_needs_no_credential(registry, store, block):
    """A route is credential-free when its transport auth is `none`.
    requester_pays, sigv4 and token all require an account."""
    usable = [(s, p) for s, p in usable_products(registry, store, USES) if s.block == block]
    free = [(s, p) for s, p in usable
            if any(r.transport.auth == "none" for r in p.access_routes
                   if r.verification != "pending")]
    assert free, f"block {block!r} has release_ready products but none with auth: none"


# Design §7.2 caps any one provider at 50% of a block's target, so a block
# with fewer than two release-ready providers cannot be filled at all. naip
# and southern are exempt: parent §3 DEFINES them as single programmes, so a
# provider cap there would make them infeasible by construction.
MIN_PROVIDERS = {"si_neighbours": 3, "eu_rest": 3, "naip": 1, "southern": 1}


@pytest.mark.parametrize("block", BLOCKS)
def test_block_has_enough_release_ready_providers_for_its_quota(registry, store, block):
    """Coverage is not capacity. eu_rest reaches only 5,712 of its 15,000
    target from Niedersachsen alone, and si_neighbours lands on exactly
    10,000 from SI + CH with zero slack for QC and dedup attrition
    (design §7.3). Both need a third provider."""
    providers = {s.id for s, _ in usable_products(registry, store, USES) if s.block == block}
    assert len(providers) >= MIN_PROVIDERS[block], (
        f"block {block!r} has {len(providers)} release_ready provider(s) "
        f"({sorted(providers)}); design §7.2's 50% provider cap needs at least "
        f"{MIN_PROVIDERS[block]}")


def test_no_release_ready_product_depends_on_an_unimplemented_driver(registry, store):
    from data.aerial.sources.schema import IMPLEMENTED_DRIVERS
    for src, prod in usable_products(registry, store, USES):
        verified = [r for r in prod.access_routes if r.verification != "pending"]
        assert verified, f"{src.id}/{prod.id}"
        for route in verified:
            for axis, name in (("discovery", route.discovery.driver),
                               ("transport", route.transport.driver),
                               ("raster", route.raster.driver)):
                assert name in IMPLEMENTED_DRIVERS[axis], f"{src.id}/{prod.id}/{route.id}"


def test_every_verified_route_has_a_probe_record_on_disk(registry, store):
    from data.aerial.sources.loader import iter_routes
    for src, prod, route in iter_routes(registry):
        if route.verification == "pending":
            continue
        rec = store.latest(src.id, prod.id, route.id)
        assert rec is not None, f"{src.id}/{prod.id}/{route.id} is verified with no record"
        assert rec.route_probed is True, f"{src.id}/{prod.id}/{route.id}: {rec.run_id}"


def test_no_allow_right_cites_evidence_belonging_to_another_licence(registry):
    """A past review caught Austria's rights citing a watermark probe and
    ESA's citing NAIP's public-domain notice. Each licence's `allow` rights
    must cite evidence whose archived snapshot is that licence's own."""
    from data.aerial.sources.stores import EvidenceStore, LicenceStore
    lic_store = LicenceStore(ROOT / "licences")
    ev_store = EvidenceStore(ROOT / "evidence")
    for lic in registry.licences.values():
        text = lic_store.load(lic.snapshot_id).text
        for name, right in lic.rights.items():
            if right.decision != "allow":
                continue
            assert right.evidence, f"{lic.id}.{name}"
            for ev_id in right.evidence:
                rec = ev_store.load(ev_id)
                assert rec.quote.strip(), f"{ev_id} has no quote"
                assert rec.quote in text, (
                    f"{lic.id}.{name} cites {ev_id}, whose quote does not appear in "
                    f"{lic.snapshot_id}'s archived text - the evidence does not back "
                    f"THIS licence")
