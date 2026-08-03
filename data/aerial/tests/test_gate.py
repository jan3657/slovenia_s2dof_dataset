"""Release-gate tests: the join of registry, licences and probe records.

    python -m pytest data/aerial/tests/test_gate.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.gate import (
    DEFAULT_USES, legal_gate, release_ready, route_usable, selectable_routes,
    usable_products,
)
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, iter_routes, load_registry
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


def _product(routes=None, licence="lic@2026-07-29", native_gsd_m=None):
    return Product(id="prod", geometry="ortho",
                   native_gsd_m=native_gsd_m or {"min": 0.5, "max": 0.5},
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
    r = route_usable(_route(raster="mrf"), probed_store, "src", "prod")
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


def test_real_registry_only_the_verified_and_probed_routes_are_usable(tmp_path):
    """Give every declared route on every product a passing probe record -
    the pending ones (the three NAIP requester-pays routes, si_dof/jgp_bulk,
    at_basemap/wmts_z19) must still stay unusable because
    compute_route_probed fails closed on verification, so only products
    holding a verified route come back.

    Re-pointed by Wave A Task 1: the enumeration used to read
    [("si_dof", "dof050")] alone, which was true only while si_dof/gurs_wms
    was the registry's single verified route. us_naip/naip_pc/pc_blob_cog is
    now verified_2026-07-30 against a live probe, so it joins the list. The
    RULE this test exists for is unchanged and is asserted directly as well
    as through the enumeration: a `pending` route stays unusable however good
    its probe record.

    Re-pointed by every Wave A source task that verified a route against a
    live probe: Task 3 (de_niedersachsen/dop20/stac_cog), Task 4
    (ch_swisstopo/swissimage_dop10/stac_cog), Task 10 (es_pnoa/pnoa_ma/
    ign_wms), Task 11 (nl_pdok/ortho25/pdok_wmts_rd) and Task 12
    (it_fvg/trueorto_1720/irdat_wms), Task 6 (nz_linz/nz_imagery/
    s3_static_cog) and Task 9 (si_dof's native download route). The
    enumeration is a roster of what is verified TODAY and grows with every
    verified route by design; the rule asserted below it is what this test
    actually protects."""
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
    assert sorted((s.id, p.id) for s, p in got) == [("au_qld", "qld_sisp"),
                                                   ("ch_swisstopo", "swissimage_dop10"),
                                                   ("de_niedersachsen", "dop20"),
                                                   ("es_pnoa", "pnoa_ma"),
                                                   ("it_fvg", "trueorto_1720"),
                                                   ("nl_pdok", "ortho25"),
                                                   ("nz_linz", "nz_imagery"),
                                                    ("si_dof", "dof050"),
                                                    ("us_naip", "naip_pc"),
                                                    ("uy_ideuy", "ideuy_cn_032")]

    # The rule itself, not merely today's enumeration of it.
    pending = [(src, prod, route) for src, prod, route in iter_routes(reg)
               if route.verification == "pending"]
    assert pending, "the fixture only means something while pending routes exist"
    for src, prod, route in pending:
        assert not route_usable(route, store, src.id, prod.id).ok, f"{prod.id}/{route.id}"


# ── fix round 1 (Task 17 review): probe re-derivation ──────────────────────────
def test_a_forged_route_probed_flag_with_no_checks_is_refused(tmp_path):
    """`ProbeRecord.route_probed` is writer-supplied, unvalidated JSON on
    disk - the gate must re-derive it via `compute_route_probed`, never
    trust the stored flag. CRITICAL 2 in the round-1 review."""
    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(run_id="forged", source_id="src", product_id="prod",
                            route_id="wms", started_utc="2026-07-29T00:00:00Z",
                            checks=[], route_probed=True))
    r = route_usable(_route(), store, "src", "prod")
    assert r.ok is False
    assert "did not pass gating" in " ".join(r.reasons).lower()


def test_a_forged_route_probed_flag_with_failing_checks_is_refused(tmp_path):
    store = ProbeStore(tmp_path)
    store.write(ProbeRecord(
        run_id="forged2", source_id="src", product_id="prod", route_id="wms",
        started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="fail") for n in GATING_CHECKS],
        route_probed=True))
    r = route_usable(_route(), store, "src", "prod")
    assert r.ok is False
    assert "did not pass gating" in " ".join(r.reasons).lower()


def test_route_usable_does_not_reimplement_pending_as_a_string_comparison(probed_store):
    """A verification value the schema now rejects at load time (a trailing
    newline - see test_schema.py) must still be refused here even if
    something ever hands the gate an unvalidated route object directly:
    route_usable must derive "not usable" via compute_route_probed, not via
    `route.verification == "pending"`, which diverges on this exact edge
    case. CRITICAL 1 in the round-1 review."""
    route = _route().model_copy(update={"verification": "pending\n"})
    r = route_usable(route, probed_store, "src", "prod")
    assert r.ok is False


# ── fix round 1: legal_gate hardening ───────────────────────────────────────────
def test_legal_gate_refuses_an_empty_uses_sequence():
    """An empty `uses` must not be a way to bypass the rights check - the
    same 'empty collection is not a satisfied requirement' hazard as an
    empty access_routes list. IMPORTANT 3 in the round-1 review."""
    reg = _registry()
    r = legal_gate(reg, reg.sources[0].products[0], ())
    assert r.ok is False
    assert r.reasons


def test_usable_products_refuses_everything_when_uses_is_empty(probed_store):
    reg = _registry()
    assert usable_products(reg, probed_store, ()) == []


def test_legal_gate_blocks_a_stale_licence_snapshot_reference():
    """`_registry()`'s licence `lic` has snapshot_id "lic@2026-07-29"; a
    product pinned to an older snapshot of the same licence id must not
    silently use today's rights matrix. IMPORTANT 4 in the round-1 review."""
    reg = _registry()
    stale_prod = _product(licence="lic@1999-01-01")
    r = legal_gate(reg, stale_prod, DEFAULT_USES)
    assert r.ok is False
    assert "snapshot" in " ".join(r.reasons).lower()


# ── fix round 1: never-upsample (IMPORTANT 5) ───────────────────────────────────
def test_release_ready_refuses_upsampling_at_the_1m_admission_floor(probed_store):
    """Never upsample into the corpus: at exactly native_gsd_m = 1.0 m (the
    coarsest admissible native resolution), a route may not deliver pixels
    finer than that - there is no genuine detail behind the extra
    resolution. `_route()`'s delivered_gsd_m is 0.5, finer than 1.0."""
    prod = _product(native_gsd_m={"min": 1.0, "max": 1.0},
                    routes=[_route(verification="verified_2026-07-29")])
    reg = _registry(product=prod)
    src = reg.sources[0]
    r = release_ready(reg, src, prod, probed_store, DEFAULT_USES)
    assert r.ok is False
    assert "upsampl" in " ".join(r.reasons).lower()


def test_release_ready_permits_a_finer_delivered_gsd_when_native_is_already_sub_metre(
        probed_store):
    """When the product's own native resolution is already finer than the
    1.0 m admission floor, a route delivering pixels finer than that native
    value is a tolerated oversampled intermediate, not fabricated detail.
    `_route()`'s delivered_gsd_m (0.5) is finer than native (0.6) here, but
    native itself is already sub-metre."""
    prod = _product(native_gsd_m={"min": 0.6, "max": 0.6},
                    routes=[_route(verification="verified_2026-07-29")])
    reg = _registry(product=prod)
    src = reg.sources[0]
    r = release_ready(reg, src, prod, probed_store, DEFAULT_USES)
    assert r.ok is True


# ── fix round 1: previously-untested refusal paths (IMPORTANT 6) ───────────────
def test_legal_gate_reason_for_a_use_not_in_rights():
    reg = _registry()
    r = legal_gate(reg, reg.sources[0].products[0], ("some_future_use",))
    assert r.ok is False
    joined = " ".join(r.reasons)
    assert "some_future_use" in joined and "not declared" in joined


def test_legal_gate_blocks_an_unresolvable_licence_reference():
    reg = _registry()
    ghost_prod = _product(licence="ghost@2026-07-29")
    r = legal_gate(reg, ghost_prod, DEFAULT_USES)
    assert r.ok is False
    assert "does not resolve" in " ".join(r.reasons).lower()


def test_legal_gate_blocks_conditional_with_condition_satisfied_explicitly_false():
    reg = _registry(rights=_rights(train_research={
        "decision": "conditional", "condition": "attribution in-product",
        "condition_satisfied": False, "evidence": ["ev_x"]}))
    r = legal_gate(reg, reg.sources[0].products[0], ("train_research",))
    assert r.ok is False
    assert "condition" in " ".join(r.reasons).lower()


# ── selectable routes (the route ingest may actually draw through) ────────────
def test_selectable_routes_is_empty_exactly_when_release_ready_refuses(probed_store):
    reg = _registry()
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert bool(selectable_routes(reg, src, prod, probed_store, DEFAULT_USES)) is True
    assert release_ready(reg, src, prod, probed_store, DEFAULT_USES).ok is True

    denied = _registry(rights=_rights("deny"))
    dsrc, dprod = denied.sources[0], denied.sources[0].products[0]
    assert selectable_routes(denied, dsrc, dprod, probed_store, DEFAULT_USES) == ()
    assert release_ready(denied, dsrc, dprod, probed_store, DEFAULT_USES).ok is False


def test_selectable_routes_drops_an_unprobed_route(tmp_path):
    """No probe record: the route is declared, not measured, so it cannot be
    drawn through."""
    reg = _registry()
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert selectable_routes(reg, src, prod, ProbeStore(tmp_path), DEFAULT_USES) == ()


def test_selectable_routes_drops_an_upsampling_route(probed_store):
    """native 1.0 m delivered at 0.5 m is fabricated resolution (parent §4)."""
    route = _route(rid="wms")
    route = AccessRoute(id="wms", rendered=True, verification="verified_2026-07-29",
                        delivered_gsd_m=0.5,
                        discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "wms_getmap"})
    prod = _product(routes=[route], native_gsd_m={"min": 1.0, "max": 1.0})
    reg = _registry(product=prod)
    assert selectable_routes(reg, reg.sources[0], prod, probed_store, DEFAULT_USES) == ()


def test_selectable_routes_orders_by_preference_then_id(tmp_path):
    store = ProbeStore(tmp_path)
    for rid in ("wms_a", "wms_b", "wms_c"):
        store.write(ProbeRecord(
            run_id="run_1", source_id="src", product_id="prod", route_id=rid,
            started_utc="2026-07-29T00:00:00Z",
            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
            route_probed=True))
    routes = [_route(rid="wms_c"), _route(rid="wms_a"), _route(rid="wms_b")]
    routes[0] = AccessRoute(**{**routes[0].model_dump(), "preference": 2})
    prod = _product(routes=routes)
    reg = _registry(product=prod)
    got = selectable_routes(reg, reg.sources[0], prod, store, DEFAULT_USES)
    assert [r.id for r in got] == ["wms_a", "wms_b", "wms_c"]


def test_selectable_routes_refuses_an_empty_uses(probed_store):
    """Same hazard legal_gate guards: asking for no rights must not be a way
    to bypass the rights check."""
    reg = _registry()
    assert selectable_routes(reg, reg.sources[0], reg.sources[0].products[0],
                             probed_store, ()) == ()
