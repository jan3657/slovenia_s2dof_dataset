"""The Queensland mixed-rights mosaic filter (national discovery Task 18).

ONE MOSAIC, TWO RIGHTS REGIMES
------------------------------
`Basemaps/LatestStateProgram_AllUsers` publishes Queensland's open aerial
photography AND, over the ground that programme has not flown, a Planet Labs
satellite mosaic. The service says so itself; `copyrightText`, read live
2026-08-03:

    Includes material (c) State of Queensland (Department of Natural Resources
    and Mines, Manufacturing and Regional and Rural Development); (c) Planet
    Labs Netherlands B.V. reproduced under licence from Planet and Geoplex,
    all rights reserved, 2026.

The CKAN record that licenses the SERVICE says `license_id: CC-BY-4.0`,
`isopen: true`. Both statements are true at once: the Queensland material is
CC-BY-4.0 and the Planet material is not, and nothing in a pixel response
distinguishes them. This module is the distinction.

It is the same class of trap as `es_pnoa`'s Melilla/Pleiades zone (registry
`es_pnoa` note 3), and it is handled the same way the registry says that one
must be - by exclusion, not by hope.

THE CLAUSE, AND WHY IT IS THIS ONE
----------------------------------
Grouped over the WHOLE live catalogue on 2026-08-03 (`groupByFieldsForStatistics
=acq_platform,product_type`, 483 scenes):

    acq_platform  product_type                     n   lowps range
    1 Aeroplane   3 Ortho Aerial Photo RGB       425   0.05 .. 0.4
    1 Aeroplane   4 Ortho Aerial Photo Multispec  56   0.1  .. 0.3
    3 Drone       3 Ortho Aerial Photo RGB         1   0.005
    2 Satellite   1 Satellite RGB                  1   2.389

The one satellite row is `QSat_2017_240cm_Planet_Q3_v2`. It is the ONLY
acq_platform=2 row in the mosaic and the ONLY row coarser than 1.0 m, so a
single predicate closes both the rights trap and the parent-spec native-GSD
trap:

    acq_platform = 1 AND lowps <= 1.0

`acq_platform` is a coded-value domain the service publishes on its own item
index: 1 Aeroplane, 2 Satellite, 3 Drone, 4 Terrestrial, 5 Helicopter,
6 Multiple Platforms. The drone row is excluded too. That is deliberate and
conservative: it is a single 0.5 cm capture whose `pixelSizeX` is what makes
the service-level GSD read as 0.005 m, it is one scene out of 483, and
admitting a platform the clause does not name would put the request and the
row-level guard out of step - which is exactly how the two drift apart.

WHY THE FILTER IS ENFORCED THREE TIMES
--------------------------------------
A `where=` a caller remembers to pass is a convention, not a safeguard.

  1. `where_clause()` builds it and takes no argument that can weaken it.
     `combine_where()` AND-s a caller's own narrowing on; there is no code
     path that replaces.
  2. `assert_open_aerial()` re-checks every returned catalogue row against
     the same two numbers. If the clause were ever dropped from the request,
     the Planet row would come back and the driver raises instead of mapping
     it into a `SourceTile`.
  3. `assert_request_filtered()` inspects an `exportImage` request before it
     is sent. On the pixel path there is no row to re-check, so the guard has
     to be on the request; a missing or weakened `mosaicRule` raises rather
     than fetching all-rights-reserved pixels.

MEASURED, NOT ASSUMED (2026-08-03)
----------------------------------
Same 256 m window, `exportImage` with and without the clause:

    Brisbane CBD  aerial + Planet   unfiltered mean 118.377 / filtered 118.377
    Winton        Planet only       unfiltered mean 135.291 / filtered   0.000
    Boulia        Planet only       unfiltered mean 130.880 / filtered   0.000

The clause costs nothing where SISP flew and returns nothing where only
Planet exists. Note the shape of the refusal: HTTP 200 with an all-zero
raster, not an error. A consumer of this module must fold that into `valid`
rather than ingest black ground - the same HTTP-200-blank failure mode the
`es_pnoa` axis-order trap has.
"""
from __future__ import annotations

import json
from typing import Mapping

#: Coded value for "Aeroplane" in the service's own ACQ_PLATFORM domain. The
#: State-of-Queensland SISP programme; every one of the 481 open aerial scenes
#: carries it and the Planet mosaic does not.
AERIAL_ACQ_PLATFORM = 1

#: Parent spec section 4: nothing coarser than 1.0 m native is admitted. On this
#: mosaic the only row above it is the 2.389 m Planet scene, which is why one
#: predicate closes two traps.
MAX_NATIVE_GSD_M = 1.0

#: The clause, verbatim. Written as a literal rather than composed from the two
#: constants above so that a reader of a request log, a probe record or a
#: registry note is looking at the same characters this module sends. The
#: consistency of the three is asserted by
#: `test_the_clause_is_exactly_the_one_measured_against_the_live_catalogue`.
OPEN_AERIAL_WHERE = "acq_platform = 1 AND lowps <= 1.0"

#: The service's own default ordering, stated rather than inherited. A
#: server-side default change must not quietly reorder which scene wins a pixel
#: after the route has been probed.
MOSAIC_METHOD = "esriMosaicNorthwest"


class RestrictedRightsScene(RuntimeError):
    """A catalogue row that the open-aerial filter does not admit.

    Raised rather than skipped. A row reaching this guard means the request's
    `where` did not do its job, and silently dropping it would hide that the
    one thing standing between the corpus and all-rights-reserved pixels has
    stopped working.
    """


class UnfilteredMosaicRequest(RuntimeError):
    """An `exportImage` request that does not carry the open-aerial clause."""


def where_clause() -> str:
    """THE clause. Deliberately parameterless: an argument that can turn a
    licence filter off is a licence filter that will be turned off."""
    return OPEN_AERIAL_WHERE


def combine_where(extra: str | None) -> str:
    """`extra` narrowed ONTO the filter, never in place of it.

    Both sides are parenthesised because ArcGIS `where` is SQL-ish and `A AND
    B OR C` would otherwise let a caller's trailing `OR` re-admit everything
    the filter just excluded.
    """
    extra = (extra or "").strip()
    if not extra:
        return OPEN_AERIAL_WHERE
    return f"({OPEN_AERIAL_WHERE}) AND ({extra})"


def open_aerial_mosaic_rule() -> str:
    """The `mosaicRule` JSON an `exportImage` must carry, as a string.

    Serialised here rather than at the call site so there is exactly one
    spelling of it in the process, and so `assert_request_filtered` can be
    given the very object the driver is about to send.
    """
    return json.dumps({"mosaicMethod": MOSAIC_METHOD,
                       "where": OPEN_AERIAL_WHERE})


def assert_open_aerial(attributes: Mapping) -> None:
    """Refuse a catalogue row the open-aerial filter does not admit.

    Fails closed on ABSENCE as well as on a bad value: a row carrying no
    `acq_platform`, or no `lowps`, cannot be shown to be State of Queensland
    material, and absence of evidence is not permission - the same rule
    `gate.legal_gate` applies to rights.
    """
    name = attributes.get("name", "<unnamed>")
    oid = attributes.get("objectid", "<no objectid>")

    platform = attributes.get("acq_platform")
    if platform is None:
        raise RestrictedRightsScene(
            f"catalogue row {oid} ({name!r}) declares no acq_platform, so it "
            f"cannot be shown to be State of Queensland aerial material. This "
            f"mosaic also carries Planet Labs imagery that is all rights "
            f"reserved; an undeclared platform is refused rather than assumed "
            f"open. Filter: {OPEN_AERIAL_WHERE}")
    if int(platform) != AERIAL_ACQ_PLATFORM:
        raise RestrictedRightsScene(
            f"catalogue row {oid} ({name!r}) has acq_platform={platform}, not "
            f"{AERIAL_ACQ_PLATFORM} (Aeroplane). Platform 2 is the Planet Labs "
            f"satellite mosaic, which is all rights reserved and must never "
            f"reach an openly licensed corpus. If this row was returned, the "
            f"request lost its filter: {OPEN_AERIAL_WHERE}")

    lowps = attributes.get("lowps")
    if lowps is None:
        raise RestrictedRightsScene(
            f"catalogue row {oid} ({name!r}) declares no lowps, so its native "
            f"resolution is unknown and the {MAX_NATIVE_GSD_M} m admission bar "
            f"cannot be applied. Filter: {OPEN_AERIAL_WHERE}")
    if float(lowps) > MAX_NATIVE_GSD_M:
        raise RestrictedRightsScene(
            f"catalogue row {oid} ({name!r}) has lowps={lowps} m, coarser than "
            f"the {MAX_NATIVE_GSD_M} m native-GSD admission bar (parent section "
            f"4). Filter: {OPEN_AERIAL_WHERE}")


def assert_request_filtered(params: Mapping) -> None:
    """Refuse an `exportImage` parameter set that does not carry the clause.

    The pixel path's guard. `exportImage` answers with an image, not with the
    rows that made it, so nothing downstream can tell Queensland pixels from
    Planet pixels - the check has to happen before the request leaves.
    """
    rule = params.get("mosaicRule")
    if rule is None:
        raise UnfilteredMosaicRequest(
            f"exportImage request carries no mosaicRule. Without it the "
            f"service composes the WHOLE mosaic, including the Planet Labs "
            f"scene that is all rights reserved. Required where: "
            f"{OPEN_AERIAL_WHERE}")
    try:
        decoded = json.loads(rule) if isinstance(rule, (str, bytes)) else dict(rule)
    except (TypeError, ValueError) as exc:
        raise UnfilteredMosaicRequest(
            f"exportImage mosaicRule is not readable JSON ({exc}); it cannot "
            f"be shown to carry the required where: {OPEN_AERIAL_WHERE}") from exc

    where = (decoded.get("where") or "").strip()
    if where != OPEN_AERIAL_WHERE:
        raise UnfilteredMosaicRequest(
            f"exportImage mosaicRule where is {where!r}, not the pinned open-"
            f"aerial clause {OPEN_AERIAL_WHERE!r}. A weakened clause admits the "
            f"Planet Labs mosaic, whose pixels are all rights reserved.")
