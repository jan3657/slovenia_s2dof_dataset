"""Release-gate tests: the join of registry, licences and probe records.

    python -m pytest data/aerial/tests/test_gate.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.gate import (
    DEFAULT_USES, legal_gate, release_ready, route_usable, usable_products,
)
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.sources.schema import RIGHTS, AccessRoute, Licence, Product, Registry, Source


def _rights(decision="allow", **overrides):
    r = {name: {"decision": decision, "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
         for name in RIGHTS}
    r["redistribute_model_outputs"] = {"decision": "unknown"}
    r["redistribute_weights"] = {"decision": "unknown"}
    r.update(overrides)
    return r


def _licence(lid="lic", rights=None):
    # spdx=None (a bespoke instrument, per Licence.spdx's own docstring) -
    # the current schema.py (Task 4/7, not to be modified here) rejects a
    # declared CC spdx id whose instrument text does not recognisably match
    # it (design §6.5), and "Test Licence" is deliberately not real CC text.
    return Licence(id=lid, instrument="Test Licence", spdx=None,
                   snapshot_id=f"{lid}@2026-07-29", source_url="https://x",
                   text_sha256="a" * 64,
                   attribution={"required": True, "string": "© Test"},
                   rights=rights or _rights())


def _route(rid="wms", verification="verified_2026-07-29", raster="wms_getmap",
           discovery="ogc_wms_caps", transport="https"):
    return AccessRoute(id=rid, rendered=True, verification=verification,
                       delivered_gsd_m=0.5,
                       discovery={"driver": discovery, "endpoint": "https://x"},
                       transport={"driver": transport, "auth": "none"},
                       raster={"driver": raster})


def _product(routes=None, licence="lic@2026-07-29"):
    return Product(id="prod", geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "jpeg", "quality": 90, "lossy": True},
                   licence=licence,
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "external_table"},
                   training_suitability={"rating": "preferred", "reasons": ["anchor"]},
                   access_routes=routes or [_route()])


def _registry(product=None, rights=None):
    return Registry(licences={"lic": _licence(rights=rights)},
                    sources=[Source(id="src", name="Src", block="si_neighbours",
                                    countries=["SI"], products=[product or _product()])])


@pytest.fixture()
def probed_store(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(
        run_id="run_1", source_id="src", product_id="prod", route_id="wms",
        started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
        route_probed=True))
    return store


# ── legal gate ────────────────────────────────────────────────────────────────
def test_legal_gate_passes_when_every_use_is_allow():
    reg = _registry()
    assert legal_gate(reg, reg.sources[0].products[0], DEFAULT_USES).ok is True


def test_legal_gate_blocks_on_unknown():
    """Absence of evidence is not permission."""
    reg = _registry(rights=_rights(train_research={"decision": "unknown"}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_research",))
    assert r.ok is False and "unknown" in " ".join(r.reasons)


def test_legal_gate_blocks_on_deny():
    reg = _registry(rights=_rights(train_commercial={"decision": "deny"}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_commercial",))
    assert r.ok is False


def test_legal_gate_blocks_unsatisfied_conditional():
    reg = _registry(rights=_rights(train_research={
        "decision": "conditional", "condition": "attribution in-product",
        "evidence": ["ev_x"]}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_research",))
    assert r.ok is False and "condition" in " ".join(r.reasons).lower()


def test_legal_gate_passes_satisfied_conditional():
    reg = _registry(rights=_rights(train_research={
        "decision": "conditional", "condition": "attribution in-product",
        "condition_satisfied": True, "evidence": ["ev_x"]}))
    assert legal_gate(reg, reg.sources[0].products[0], ("train_research",)).ok is True


def test_weights_use_is_blocked_project_wide():
    reg = _registry()
    r = legal_gate(reg, reg.sources[0].products[0], ("redistribute_weights",))
    assert r.ok is False


# ── route usability ───────────────────────────────────────────────────────────
def test_route_is_usable_when_probed(probed_store):
    assert route_usable(_route(), probed_store, "src", "prod").ok is True


def test_pending_route_is_never_usable_even_with_a_passing_record(tmp_path):
    """A probe record on disk cannot override verification: pending."""
    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(run_id="r", source_id="src", product_id="prod",
                            route_id="pend", started_utc="2026-07-29T00:00:00Z",
                            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
                            route_probed=True))
    r = route_usable(_route(rid="pend", verification="pending"), store, "src", "prod")
    assert r.ok is False and "pending" in " ".join(r.reasons)


def test_route_without_a_probe_record_is_not_usable(tmp_path):
    r = route_usable(_route(), ProbeStore(tmp_path), "src", "prod")
    assert r.ok is False and "no probe" in " ".join(r.reasons).lower()


def test_route_on_an_unimplemented_driver_is_not_usable(probed_store):
    r = route_usable(_route(raster="geotiff"), probed_store, "src", "prod")
    assert r.ok is False and "not implemented" in " ".join(r.reasons).lower()


# ── release_ready ─────────────────────────────────────────────────────────────
def test_release_ready_requires_both_a_usable_route_and_the_legal_gate(probed_store):
    reg = _registry()
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert release_ready(reg, src, prod, probed_store, DEFAULT_USES).ok is True


def test_release_ready_fails_when_only_route_is_pending(tmp_path):
    reg = _registry(product=_product(routes=[_route(verification="pending")]))
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert release_ready(reg, src, prod, ProbeStore(tmp_path), DEFAULT_USES).ok is False


def test_release_ready_fails_when_licence_blocks_the_use(probed_store):
    reg = _registry(rights=_rights(redistribute_pixels_crops={"decision": "deny"}))
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert release_ready(reg, src, prod, probed_store, DEFAULT_USES).ok is False


def test_usable_products_lists_only_fully_gated_products(probed_store):
    reg = _registry()
    got = usable_products(reg, probed_store, DEFAULT_USES)
    assert [(s.id, p.id) for s, p in got] == [("src", "prod")]


def test_usable_products_is_empty_when_nothing_is_probed(tmp_path):
    assert usable_products(_registry(), ProbeStore(tmp_path), DEFAULT_USES) == []


# ── each refusal rule, individually, with its specific reason ─────────────────
# The tests above already assert a specific reason for: unknown blocking
# (test_legal_gate_blocks_on_unknown), an unsatisfied conditional
# (test_legal_gate_blocks_unsatisfied_conditional), a pending route surviving a
# passing probe record (test_pending_route_is_never_usable_even_with_a_passing_record),
# a missing probe record (test_route_without_a_probe_record_is_not_usable), and an
# unimplemented driver (test_route_on_an_unimplemented_driver_is_not_usable). The
# tests below fill in the remaining rules that the brief only checked with `ok is
# False`: deny, the redistribute_weights/redistribute_model_outputs never-inferred
# defaults, and the two "empty collection is not a satisfied requirement" hazards.

def test_legal_gate_deny_reason_names_the_use_and_the_decision():
    reg = _registry(rights=_rights(train_commercial={"decision": "deny"}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_commercial",))
    assert r.ok is False
    joined = " ".join(r.reasons)
    assert "train_commercial" in joined and "deny" in joined


def test_weights_block_reason_names_the_use_and_the_unknown_decision():
    """redistribute_weights/redistribute_model_outputs default to unknown in the
    committed registry (never inferred) - the gate must refuse with a reason
    that says which use was blocked, not merely ok=False."""
    reg = _registry()
    r = legal_gate(reg, reg.sources[0].products[0], ("redistribute_weights",))
    assert r.ok is False
    joined = " ".join(r.reasons)
    assert "redistribute_weights" in joined and "unknown" in joined


def test_model_outputs_use_is_blocked_project_wide_with_a_specific_reason():
    reg = _registry()
    r = legal_gate(reg, reg.sources[0].products[0], ("redistribute_model_outputs",))
    assert r.ok is False
    joined = " ".join(r.reasons)
    assert "redistribute_model_outputs" in joined and "unknown" in joined


def test_release_ready_fails_when_product_has_no_access_routes(probed_store):
    """An empty access_routes list is not a satisfied requirement - a product
    with no routes at all must not come back usable."""
    reg = _registry()
    src = reg.sources[0]
    prod = src.products[0].model_copy(update={"access_routes": []})
    r = release_ready(reg, src, prod, probed_store, DEFAULT_USES)
    assert r.ok is False
    assert "no access routes" in " ".join(r.reasons).lower()


def test_usable_products_lists_nothing_for_a_source_with_no_products(probed_store):
    """An empty products list is not a satisfied requirement either - a source
    with no products must not contribute anything to usable_products."""
    reg = _registry()
    empty_src = reg.sources[0].model_copy(update={"products": []})
    reg = reg.model_copy(update={"sources": [empty_src]})
    assert usable_products(reg, probed_store, DEFAULT_USES) == []


# ── the real committed registry ────────────────────────────────────────────────
# This is what proves the gate agrees with reality, not just with fixtures.
# registry.yaml (T7) declares only si_dof/dof050's `gurs_wms` route as
# `verified_2026-07-29`; every other route (the three NAIP routes, si_dof's
# `jgp_bulk`, and at_basemap's `wmts_z19`) is `pending`, so `route_usable` must
# refuse them regardless of any probe record. Every licence in the committed
# registry grants `allow` for both DEFAULT_USES on every product, so the legal
# gate is never the blocker here - route probing status is.
def test_real_registry_with_no_probes_has_nothing_usable(tmp_path):
    """No probe records on disk at all: absence of measurement is not a pass,
    so nothing is usable yet, not even the one verified route."""
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    store = ProbeStore(tmp_path)
    assert usable_products(reg, store, DEFAULT_USES) == []


def test_real_registry_only_the_verified_and_probed_route_is_usable(tmp_path):
    """Give every declared route on every product a passing probe record -
    the pending ones (three NAIP routes, si_dof/jgp_bulk, at_basemap/wmts_z19)
    must still stay unusable because compute_route_probed fails closed on
    verification, so only si_dof/dof050 (via its verified gurs_wms route)
    comes back."""
    reg = load_registry(DEFAULT_REGISTRY_PATH)
    store = ProbeStore(tmp_path)
    for src in reg.sources:
        for prod in src.products:
            for route in prod.access_routes:
                store.write(ProbeRecord(
                    run_id="run_1", source_id=src.id, product_id=prod.id,
                    route_id=route.id, started_utc="2026-07-29T00:00:00Z",
                    checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
                    route_probed=True))

    got = usable_products(reg, store, DEFAULT_USES)
    assert [(s.id, p.id) for s, p in got] == [("si_dof", "dof050")]
