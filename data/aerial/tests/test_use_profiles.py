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
