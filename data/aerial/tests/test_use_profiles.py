"""Use profiles: assert the rights this corpus actually exercises, no more.

`DEFAULT_USES` asks for `train_research` AND `redistribute_pixels_crops`, and
because `usable_products` builds the fetch pool, that second right gates
FETCHING and not merely packaging. For a corpus that is private and never
distributed, that is asking permission for something never done - and it
blocks every source whose instrument allows research use but whose
redistribution terms have not been established.

The fix is a second, explicitly named profile, NOT a change to `DEFAULT_USES`
and NOT a loosening of the gate. Three properties make that safe:

  * `private_research` is a strict SUBSET of `DEFAULT_USES`. A profile that
    could add a right would be a way to grant one.
  * asking for nothing is still refused, exactly as `legal_gate` already
    refuses an empty `uses` - "asking for no rights must not be a way to
    bypass the rights check".
  * a corpus built under it is STAMPED, and every release path fails closed on
    that stamp regardless of what the licences later say. The stamp is a fact
    about what was built, and it cannot be argued away by a licence review
    that happens afterwards.

`train_research` itself still has to be granted by a real, archived, hashed
instrument per source. The profile narrows WHICH rights are demanded; it never
substitutes for evidence that the remaining one was given.
"""
from __future__ import annotations

import pytest

from data.aerial import gate


def test_default_uses_is_untouched():
    """The redistribution-safe path is the default and stays the default."""
    assert gate.DEFAULT_USES == ("train_research", "redistribute_pixels_crops")


def test_private_research_asks_only_for_research():
    assert gate.PRIVATE_RESEARCH_USES == ("train_research",)


def test_every_profile_is_a_subset_of_the_default():
    """A profile must never be able to ADD a right. Subset-of-default makes
    that structural rather than a thing reviewers have to notice."""
    for name, uses in gate.USE_PROFILES.items():
        assert set(uses) <= set(gate.DEFAULT_USES), name


def test_no_profile_is_empty():
    """`legal_gate` refuses an empty `uses` so that asking for no rights
    cannot bypass the check; a profile must not smuggle one in."""
    for name, uses in gate.USE_PROFILES.items():
        assert uses, name


def test_profile_lookup_refuses_an_unknown_name():
    with pytest.raises(KeyError, match="nope"):
        gate.uses_for_profile("nope")


def test_profile_lookup_returns_the_declared_tuple():
    assert gate.uses_for_profile("release") == gate.DEFAULT_USES
    assert gate.uses_for_profile("private_research") == gate.PRIVATE_RESEARCH_USES


def test_distributable_only_for_the_release_profile():
    """The single place that decides whether a build may ever be published."""
    assert gate.profile_is_distributable("release") is True
    assert gate.profile_is_distributable("private_research") is False


def test_a_profile_missing_a_redistribution_right_is_not_distributable():
    """Derived from the rights asked for, not asserted alongside them - so a
    new profile cannot be added that claims distributability while never
    demanding a redistribution right."""
    for name, uses in gate.USE_PROFILES.items():
        expected = any(u.startswith("redistribute_") for u in uses)
        assert gate.profile_is_distributable(name) is expected, name


# --- the profile has to reach discovery, not just packaging -----------------
#
# The docstring at the top of this file says the redistribution right gates
# FETCHING. That was true and the profile that fixes it existed, but the
# national discovery path never received it: `national_plans` defaults to
# `DEFAULT_USES`, so a `--private-research --national` build gated its own
# products under one profile in main() and then planned footprints under a
# stricter one. Nothing failed - the pool simply came back a product short.
def _registry_and_probes():
    import scripts.smoke_build as sb
    from data.aerial.probe.runner import ProbeStore
    from data.aerial.sources.loader import load_registry
    return load_registry(sb.REGISTRY_PATH), ProbeStore(sb.PROBES_PATH)


def test_research_only_products_exist_in_the_registry():
    """Guards the premise of the next test. If this ever comes back empty the
    two profiles select the same products and the plumbing below is untestable
    against the real registry - not passing, untestable."""
    reg, probes = _registry_and_probes()
    priv = {(s.id, p.id) for s, p in
            gate.usable_products(reg, probes, gate.PRIVATE_RESEARCH_USES)}
    rel = {(s.id, p.id) for s, p in
           gate.usable_products(reg, probes, gate.DEFAULT_USES)}
    assert priv > rel, "no product distinguishes the profiles"


def test_national_plans_under_private_research_keeps_research_only_products():
    """The measured case: `at_bev/dop_rgb` is usable for research and not for
    redistribution, and it is the source carrying the built and mountain
    shortfall."""
    import scripts.smoke_build as sb
    reg, probes = _registry_and_probes()
    planned = {p.key for p in sb.national_plans(
        sb.build_plans(), reg, probes, uses=gate.PRIVATE_RESEARCH_USES)}
    assert "at_bev/dop_rgb" in planned


def test_the_wrong_profile_stops_the_run_rather_than_shrinking_the_pool():
    """The failure mode this pins is a HARD one, and that is the point: the
    harness plans `at_bev/dop_rgb`, `DEFAULT_USES` refuses to, and rather than
    return a pool one product short `national_plans` raises. A `--national`
    build that forgets to forward its profile dies on its first command."""
    import scripts.smoke_build as sb
    reg, probes = _registry_and_probes()
    with pytest.raises(sb.NationalPlanError, match="at_bev/dop_rgb"):
        sb.national_plans(sb.build_plans(), reg, probes, uses=gate.DEFAULT_USES)


def test_national_discovery_forwards_the_builds_uses_to_the_planner():
    """Pins the wiring itself, so a future caller that forgets `uses=` fails
    here rather than silently discovering a smaller pool."""
    import types
    import pytest as _pytest
    import scripts.smoke_build as sb

    seen = {}

    class _Stop(Exception):
        pass

    def _spy(plans, registry, probe_store, **kw):
        seen.update(kw)
        raise _Stop

    original = sb.national_plans
    sb.national_plans = _spy
    try:
        with _pytest.raises(_Stop):
            sb.national_discovery([], None, None,
                                  types.SimpleNamespace(limit=10),
                                  {}, None, uses=gate.PRIVATE_RESEARCH_USES)
    finally:
        sb.national_plans = original
    assert seen["uses"] == gate.PRIVATE_RESEARCH_USES
