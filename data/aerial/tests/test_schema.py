"""Schema validation tests for the source registry (design §5, §6).

    python -m pytest data/aerial/tests/test_schema.py -v
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from data.aerial.sources.schema import (
    IMPLEMENTED_DRIVERS, NEVER_INFERRED, RIGHTS, VERIFICATION_STATES, AccessRoute, Licence,
    Product, Registry, Right, Source,
)


def _licence(**kw):
    base = dict(
        id="us_naip_pd_attrib", instrument="US Public Domain with Attribution",
        spdx=None, cc_compatible_claim=None, snapshot_id="us_naip_pd_attrib@2026-07-29",
        source_url="https://registry.opendata.aws/naip/", text_sha256="a" * 64,
        attribution={"required": True, "string": "USDA-FSA-APFO NAIP"},
        rights={r: {"decision": "allow", "evidence": ["ev_naip_pd_01"],
                    "reviewed_on": "2026-07-29"} for r in RIGHTS},
    )
    for r in NEVER_INFERRED:
        base["rights"][r] = {"decision": "unknown"}
    base.update(kw)
    return Licence(**base)


def _route(**kw):
    base = dict(id="s3_cog", rendered=False, verification="verified_2026-07-29",
                delivered_gsd_m=0.6, preference=1,
                discovery={"driver": "stac", "endpoint": "https://x/stac"},
                transport={"driver": "s3", "auth": "requester_pays"},
                raster={"driver": "cog"})
    base.update(kw)
    return AccessRoute(**base)


def _product(**kw):
    base = dict(
        id="naip_visualization", geometry="ortho",
        native_gsd_m={"min": 0.6, "max": 0.6}, bands=["R", "G", "B"], bit_depth=8,
        compression={"codec": "jpeg", "quality": 85, "lossy": True},
        licence="us_naip_pd_attrib@2026-07-29",
        acquisition={"level": "asset", "precision": "day", "provenance": "stac_datetime"},
        training_suitability={"rating": "good", "reasons": ["public domain, bulk"]},
        access_routes=[_route()],
    )
    base.update(kw)
    return Product(**base)


# ── rights ────────────────────────────────────────────────────────────────────
def test_right_defaults_to_unknown():
    assert Right().decision == "unknown"


def test_right_rejects_unknown_decision_value():
    with pytest.raises(ValidationError):
        Right(decision="probably")


def test_conditional_requires_condition_text():
    """match text must be unique to this rule: 'conditional' itself contains
    'condition' as a substring, so a bare 'condition' match would also match
    the (unrelated) evidence-requirement message for a conditional decision."""
    with pytest.raises(ValidationError, match="requires a condition string"):
        Right(decision="conditional", evidence=["ev_x"])


def test_conditional_rejects_blank_condition_string():
    """Whitespace-only condition text must not stand in for a real
    condition - same class of hole as blank evidence/reviewer values."""
    with pytest.raises(ValidationError, match="requires a condition string"):
        Right(decision="conditional", condition="   ", evidence=["ev_x"])


def test_conditional_with_condition_is_valid():
    r = Right(decision="conditional", condition="attribution in-product",
              evidence=["ev_x"], reviewed_on="2026-07-29")
    assert r.decision == "conditional"


def test_allow_requires_at_least_one_evidence_ref():
    with pytest.raises(ValidationError, match="evidence"):
        Right(decision="allow")


def test_allow_rejects_blank_evidence_string():
    """A whitespace-only entry must not stand in for a citation."""
    with pytest.raises(ValidationError, match="requires >=1 evidence ref"):
        Right(decision="allow", evidence=["   "])


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_reject_bare_allow(right):
    """Design §6.3: weights/outputs need a reviewed conclusion, never inference.

    match text must be unique to the missing-derivation branch: the
    missing-reviewed_by message also contains the substring
    'reviewed_conclusion' ('...reviewed_conclusion requires reviewed_by'),
    so a bare 'reviewed_conclusion' match cannot tell the two branches
    apart."""
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="derivation: reviewed_conclusion"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_reject_bare_deny(right):
    """Coverage gap: prior tests only exercised decision='allow'; the
    derivation/reviewer/evidence triple must be enforced for every
    non-unknown decision, including 'deny'."""
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "deny", "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="derivation: reviewed_conclusion"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_reject_bare_conditional(right):
    """Coverage gap: and including 'conditional' (with its own Right-level
    condition-text requirement satisfied, so the Licence-level NEVER_INFERRED
    check is what's actually under test)."""
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "conditional", "condition": "x",
                     "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="derivation: reviewed_conclusion"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_require_reviewer_name(right):
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "derivation": "reviewed_conclusion",
                     "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="reviewed_by"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_reject_blank_reviewer_name(right):
    """A whitespace-only reviewed_by must not stand in for a real reviewer."""
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "derivation": "reviewed_conclusion",
                     "reviewed_by": "   ", "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="reviewed_conclusion requires reviewed_by"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_reject_blank_evidence_string(right):
    """Sibling of the blank-reviewer hole: Right._check's own evidence strip
    only fires for decision in (allow, conditional), so a NEVER_INFERRED
    right with decision='deny' (a real reviewer, correct derivation) could
    previously pass with evidence=["   "] - the Licence-level NEVER_INFERRED
    evidence check must independently strip too."""
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "deny", "derivation": "reviewed_conclusion",
                     "reviewed_by": "j.androle", "evidence": ["   "],
                     "reviewed_on": "2026-07-29"}
    with pytest.raises(ValidationError, match="reviewed_conclusion requires >=1 evidence ref"):
        _licence(rights=rights)


@pytest.mark.parametrize("right", NEVER_INFERRED)
def test_never_inferred_rights_accept_full_reviewed_conclusion(right):
    rights = {r: {"decision": "unknown"} for r in RIGHTS}
    rights[right] = {"decision": "allow", "derivation": "reviewed_conclusion",
                     "reviewed_by": "j.androle", "evidence": ["ev_legal_01"],
                     "reviewed_on": "2026-07-29"}
    lic = _licence(rights=rights)
    assert lic.rights[right].decision == "allow"


def test_licence_requires_every_right_to_be_present():
    partial = {r: {"decision": "unknown"} for r in RIGHTS[:3]}
    with pytest.raises(ValidationError, match="missing rights"):
        _licence(rights=partial)


# ── licence identity ──────────────────────────────────────────────────────────
def test_public_domain_must_not_be_labelled_cc0():
    """Design §6.5 / global constraint: never silently upgrade an instrument."""
    with pytest.raises(ValidationError, match="CC0"):
        _licence(instrument="US Public Domain with Attribution", spdx="CC0-1.0")


# The four licences Task 7 actually encodes (per controller ruling on the
# review finding) - the widened guard must accept every one of them.
def test_us_naip_public_domain_with_no_spdx_is_accepted():
    lic = _licence(instrument="US Public Domain with Attribution", spdx=None)
    assert lic.spdx is None


def test_si_gurs_ccby40_spelled_out_instrument_is_accepted():
    lic = _licence(id="si_gurs_ccby40",
                    instrument="Creative Commons Attribution 4.0 International",
                    spdx="CC-BY-4.0", snapshot_id="si_gurs_ccby40@2026-07-29")
    assert lic.spdx == "CC-BY-4.0"


def test_at_ogd_ccby40_instrument_with_comma_and_space_form_is_accepted():
    """The instrument names the licence via 'CC-BY 4.0' (space, not hyphen,
    before the version) after a comma - an exact-string rule would wrongly
    reject this."""
    lic = _licence(id="at_ogd_ccby40",
                    instrument="Open Government Data License Austria, CC-BY 4.0",
                    spdx="CC-BY-4.0", snapshot_id="at_ogd_ccby40@2026-07-29")
    assert lic.spdx == "CC-BY-4.0"


def test_esa_worldcover_ccby40_spelled_out_instrument_is_accepted():
    lic = _licence(id="esa_worldcover_ccby40",
                    instrument="Creative Commons Attribution 4.0 International",
                    spdx="CC-BY-4.0", snapshot_id="esa_worldcover_ccby40@2026-07-29")
    assert lic.spdx == "CC-BY-4.0"


def test_public_domain_instrument_must_not_carry_ccby_spdx():
    """The narrow original check only caught CC0; a public-domain instrument
    must not carry ANY Creative Commons spdx id."""
    with pytest.raises(ValidationError, match="must not carry a"):
        _licence(instrument="US Public Domain with Attribution", spdx="CC-BY-4.0")


def test_pnoa_instrument_must_not_be_labelled_ccby40():
    """Design constraint: PNOA is 'Orden FOM/2807/2015' - not literally
    CC-BY-4.0. An unrelated instrument text must not carry a CC spdx id."""
    with pytest.raises(ValidationError, match="does not recognisably match"):
        _licence(instrument="Orden FOM/2807/2015", spdx="CC-BY-4.0")


def test_hyphenated_public_domain_dedication_is_still_caught():
    """A hyphen must not defeat the public-domain match ('Public-Domain')."""
    with pytest.raises(ValidationError, match="must not carry a"):
        _licence(instrument="Public-Domain Dedication", spdx="CC0-1.0")


def test_licence_snapshot_id_must_carry_a_snapshot_date():
    with pytest.raises(ValidationError, match="snapshot_id must be"):
        _licence(snapshot_id="us_naip_pd_attrib")


def test_licence_ref_must_carry_a_snapshot_date():
    with pytest.raises(ValidationError, match="snapshot"):
        _product(licence="us_naip_pd_attrib")


def test_licence_ref_with_snapshot_is_accepted():
    assert _product().licence == "us_naip_pd_attrib@2026-07-29"


# ── products ──────────────────────────────────────────────────────────────────
def test_native_gsd_above_one_metre_is_rejected():
    """match text must be unique to the band-bounds branch: 'native_gsd_m' is
    the field name pydantic includes in the error location for EVERY
    GsdRange failure (band violation or min>max alike), so a bare
    'native_gsd_m' match cannot tell which rule actually fired."""
    with pytest.raises(ValidationError, match="or finer"):
        _product(native_gsd_m={"min": 1.5, "max": 2.0})


def test_native_finer_than_quarter_metre_is_admitted():
    """V1.3 removed the 0.25 m floor (parent §4 changelog). Imagery finer
    than the old floor downsamples to 1.0 m with MORE real information, not
    less, so rejecting it discarded the best sources - swisstopo publishes
    no 0.25 m asset at all, so the floor rejected its native COGs while
    admitting a rendered Web-Mercator copy of the same photography."""
    assert _product(native_gsd_m={"min": 0.10, "max": 0.10}).native_gsd_m.min == 0.10


def test_native_gsd_must_be_positive():
    """No floor is not the same as no lower bound: a non-positive ground
    sampling distance is not fine imagery, it is a corrupt record."""
    with pytest.raises(ValidationError, match="must be greater than 0"):
        _product(native_gsd_m={"min": 0.0, "max": 0.5})


def test_native_gsd_upper_bound_is_inclusive():
    assert _product(native_gsd_m={"min": 0.25, "max": 1.0}).native_gsd_m.max == 1.0


def test_native_gsd_min_must_not_exceed_max():
    """'min' alone is ambiguous ('native_gsd_m.min' appears in the location
    for every GsdRange failure); match the exact min>max message instead."""
    with pytest.raises(ValidationError, match="must not exceed"):
        _product(native_gsd_m={"min": 0.8, "max": 0.3})


def test_band_count_must_match_declared_bands():
    p = _product(bands=["R", "G", "B", "N"])
    assert len(p.bands) == 4


# ── routes ────────────────────────────────────────────────────────────────────
def test_unknown_driver_name_is_rejected():
    with pytest.raises(ValidationError):
        _route(raster={"driver": "magic"})


def test_rendered_route_is_allowed_and_flagged():
    r = _route(rendered=True, raster={"driver": "wmts_tile"},
               discovery={"driver": "ogc_wmts_caps", "endpoint": "https://x"},
               transport={"driver": "https", "auth": "none"})
    assert r.rendered is True


def test_unimplemented_but_valid_driver_is_accepted_by_schema():
    """schema_valid permits declaring drivers with no implementation
    (mrf, http_catalogue, ...); IMPLEMENTED_DRIVERS is the separate, smaller
    set the runtime gate enforces. The two sets must not collapse.

    The example moves as drivers land - `tile_index` was the discovery one
    until 2026-08-11 - but the property under test does not. Pick another
    still-unimplemented name rather than deleting the test.
    """
    r = _route(raster={"driver": "mrf"},
               discovery={"driver": "http_catalogue", "endpoint": "https://x"})
    assert r.raster.driver == "mrf"
    assert r.discovery.driver == "http_catalogue"
    assert "mrf" not in IMPLEMENTED_DRIVERS["raster"]
    assert "http_catalogue" not in IMPLEMENTED_DRIVERS["discovery"]


# ── per-request size ceiling (data, not a magic number) ──────────────────────
def test_raster_max_request_px_defaults_to_undeclared():
    """Absent means "no measured ceiling", which must keep the single-request
    behaviour every other WMS route relies on. It must NOT default to a
    plausible-looking 4096 - that would be a fabricated measurement."""
    assert _route().raster.max_request_px is None


def test_raster_max_request_px_is_declarable_on_a_wms_route():
    r = _route(rendered=True, raster={"driver": "wms_getmap", "max_request_px": 4096},
               discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
               transport={"driver": "https", "auth": "none"})
    assert r.raster.max_request_px == 4096


def test_raster_max_request_px_must_be_positive():
    with pytest.raises(ValidationError):
        _route(rendered=True, raster={"driver": "wms_getmap", "max_request_px": 0},
               discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
               transport={"driver": "https", "auth": "none"})


def test_raster_max_request_px_is_refused_for_a_driver_that_ignores_it():
    """A ceiling declared on a COG route would be silently inert. The schema
    is `extra="forbid"` precisely so that declarations mean something."""
    with pytest.raises(ValidationError, match="max_request_px"):
        _route(raster={"driver": "cog", "max_request_px": 4096})


def test_verification_pending_is_a_valid_state():
    assert _route(verification="pending").verification == "pending"


def test_verification_must_be_pending_or_verified_dated():
    with pytest.raises(ValidationError, match="verification"):
        _route(verification="probably fine")


def test_route_quality_defaults_to_none_until_measured():
    """Global constraint: no fidelity claim without measurement."""
    assert _route().route_quality is None


def test_s3_requester_pays_is_a_valid_auth_mode():
    assert _route().transport.auth == "requester_pays"


def test_product_requires_at_least_one_route():
    with pytest.raises(ValidationError):
        _product(access_routes=[])


# ── verification states ─────────────────────────────────────────────────────
def test_verification_states_names_kinds_not_accepted_values():
    """VERIFICATION_STATES is documentation of the two kinds; it is not a
    tuple of accepted `verification` field values. `verified` never appears
    bare - it is always dated (design §5 / Task 7's registry data)."""
    assert VERIFICATION_STATES == ("pending", "verified")


def test_verification_dated_form_is_accepted():
    assert _route(verification="verified_2026-07-29").verification == "verified_2026-07-29"


def test_bare_verified_without_date_is_rejected():
    with pytest.raises(ValidationError, match="verification"):
        _route(verification="verified")


def test_verification_pending_with_trailing_newline_is_rejected():
    """Fix round 1 (Task 17 review), CRITICAL: with a bare `.match`, `$`
    matches just before a trailing newline, so "pending\\n" - producible via
    ordinary YAML spellings like `verification: |` or `verification: >` -
    would validate here while `compute_route_probed` (which already uses
    `.fullmatch`) would correctly treat it as not "pending". `.fullmatch`
    closes that gap at load time."""
    with pytest.raises(ValidationError, match="verification"):
        _route(verification="pending\n")


def test_verification_dated_form_with_trailing_newline_is_rejected():
    with pytest.raises(ValidationError, match="verification"):
        _route(verification="verified_2026-07-29\n")


# ── registry ──────────────────────────────────────────────────────────────────
def test_registry_rejects_duplicate_source_ids():
    src = Source(id="us_naip", name="NAIP", block="naip", countries=["US"],
                 products=[_product()])
    with pytest.raises(ValidationError, match="duplicate source ids"):
        Registry(licences={"us_naip_pd_attrib": _licence()}, sources=[src, src],
                 stratification_sources=[])


def test_registry_rejects_duplicate_product_ids_within_a_source():
    with pytest.raises(ValidationError, match="duplicate product ids"):
        Source(id="us_naip", name="NAIP", block="naip", countries=["US"],
               products=[_product(), _product()])


def test_registry_rejects_duplicate_route_ids_within_a_product():
    with pytest.raises(ValidationError, match="duplicate route ids"):
        _product(access_routes=[_route(), _route()])


def test_registry_rejects_licence_key_id_mismatch():
    """The legal gate resolves a licence by dict key; a key that disagrees
    with Licence.id would make the gate read the wrong rights matrix."""
    lic = _licence()
    src = Source(id="us_naip", name="NAIP", block="naip", countries=["US"],
                 products=[_product()])
    with pytest.raises(ValidationError, match="does not match Licence.id"):
        Registry(licences={"wrong_key": lic}, sources=[src], stratification_sources=[])


def test_registry_rejects_snapshot_id_licence_id_mismatch():
    lic = _licence(snapshot_id="someone_else_id@2026-07-29")
    src = Source(id="us_naip", name="NAIP", block="naip", countries=["US"],
                 products=[_product()])
    with pytest.raises(ValidationError, match="does not reference licence id"):
        Registry(licences={"us_naip_pd_attrib": lic}, sources=[src],
                 stratification_sources=[])
