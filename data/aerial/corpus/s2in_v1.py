"""S2IN-v1 — the production Sentinel-2 input contract (`spec_s2in_v1.md`).

This module builds the T=10 stack that (a) the future 10 m→1 m consumer
receives and (b) every deploy-recoverability measurement must mirror exactly.
The sibling repo's `sgen/temporal_features.py` builder is **not** S2IN-v1 and
may not stand in for it: it is HR-assisted-registered, self-declares
`deployment_equivalent: False`, carries four bands and keeps no raw SCL.

Selection is pure and the network is injected. `select_frames` takes a
`probe(scene)` callable that returns admissibility measured **over the crop
window** - the SCL read - or `None` for "not admissible". Everything the
specification says about frame choice is therefore decidable in a unit test,
and the expensive part is called lazily, in proximity order, only until the
slots fill.

Two constants the specification leaves open, decided here and recorded in
DECISIONS.md (D-019):

  * `ANCHOR_MAX_LAG_DAYS = 45`. A seasonal anchor is defined by its day of
    year, so it has to *be* in that season; the anchors are ~91 days apart,
    and ±45 is the widest window that keeps them disjoint. Beyond it the slot
    ships masked rather than letting a July scene wear a January label.
  * `NEAR_DATE_MAX_LAG_DAYS = 365`. The burst means "near the reference"; a
    reference resolved from a four-year acquisition range would otherwise
    pull frames from either end of the archive and call them near-date. The
    signed `days_from_reference` and the reference precision both ship, so a
    consumer can discount what remains.

Anchors resolve first and the burst backfills, which is the specification's
rule read literally: "a scene selected by both rules occupies one slot; the
near-date rule then takes the next-closest admissible scene." The effect is
that a stack holds ten *distinct* scenes wherever the archive can supply
them, rather than nine and a duplicate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable, Mapping, Sequence

S2IN_VERSION = "S2IN-v1"

N_FRAMES = 10
N_NEAR_DATE = 6
ANCHOR_DOYS: tuple[tuple[int, int], ...] = ((1, 15), (4, 15), (7, 15),
                                            (10, 15))
ANCHOR_MAX_LAG_DAYS = 45
NEAR_DATE_MAX_LAG_DAYS = 365
DEFAULT_CLOUD_THRESHOLD = 0.35

CAUSALITY_MODES = ("bidirectional", "causal")
DEFAULT_CAUSALITY_MODE = "bidirectional"

# §2 spectral contract: the 10-band superset. 20 m bands are resampled onto
# the 10 m grid and the method is recorded per frame.
BANDS_10M = ("B02", "B03", "B04", "B08")
BANDS_20M = ("B05", "B06", "B07", "B8A", "B11", "B12")
BANDS = BANDS_10M + BANDS_20M
# Earth Search (element84 v1) asset keys; verified against a live item by
# `scripts/ps2_fetch.py --verify-assets` before any band read.
ASSET_KEYS = {
    "B02": "blue", "B03": "green", "B04": "red", "B08": "nir",
    "B05": "rededge1", "B06": "rededge2", "B07": "rededge3",
    "B8A": "nir08", "B11": "swir16", "B12": "swir22",
    "SCL": "scl",
}

# SCL classes. Cloud fraction over the crop window counts medium/high cloud,
# thin cirrus and cloud shadow; nodata is accounted separately so a partly
# covered footprint is not mistaken for a cloudy one.
SCL_NODATA = frozenset({0, 1})
SCL_CLOUD = frozenset({3, 8, 9, 10})
SCL_CLEAR = frozenset({4, 5, 6, 7, 11, 2})

REFERENCE_SOURCES = ("user", "acquisition_metadata", "system_default")
REFERENCE_PRECISIONS = ("day", "month", "range")

MISSING_PRE_S2_EPOCH = "pre_s2_epoch"
MISSING_NO_ADMISSIBLE_SCENE = "no_admissible_scene"
S2_EPOCH_START = date(2015, 6, 27)


# ---------------------------------------------------------------------------
# reference date (§4)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ReferenceDate:
    date: date
    source: str
    precision: str
    window: tuple[date, date]

    def as_dict(self) -> dict:
        return {"target_reference_date": self.date.isoformat(),
                "target_reference_date_source": self.source,
                "target_reference_date_precision": self.precision,
                "window": [self.window[0].isoformat(),
                           self.window[1].isoformat()]}


def _parse(value) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def resolve_reference_date(crop_meta: Mapping,
                           supplied: date | None = None,
                           system_default: date | None = None
                           ) -> ReferenceDate:
    """§4: always resolved before stack construction. There is exactly one
    stack-selection distribution, so an unresolvable reference is an error
    and never an "absent reference" mode.

    Under `range` (and `year`) precision the reference is the window
    midpoint; the precision field carries the interval and is a first-class
    model input, so the consumer - and G-DEPLOY's stratification - can
    discount it.
    """
    if supplied is not None:
        return ReferenceDate(supplied, "user", "day", (supplied, supplied))

    start = _parse(crop_meta.get("acquired_start"))
    end = _parse(crop_meta.get("acquired_end")) or start
    declared = crop_meta.get("acquired_precision")
    if start is not None:
        if end < start:
            start, end = end, start
        precision = {"day": "day", "month": "month",
                     "range": "range", "year": "range"}.get(declared)
        if precision is None:
            precision = "day" if start == end else "range"
        midpoint = date.fromordinal((start.toordinal() + end.toordinal()) // 2)
        return ReferenceDate(midpoint, "acquisition_metadata", precision,
                             (start, end))

    if system_default is not None:
        return ReferenceDate(system_default, "system_default", "day",
                             (system_default, system_default))

    raise ValueError(
        "no target reference date could be resolved: supply one, give the "
        "crop an acquisition window, or declare a system default. S2IN-v1 §4 "
        "has no absent-reference mode.")


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Scene:
    """One candidate S2 L2A scene, before admissibility is measured."""
    scene_id: str
    datetime: date
    tile: str | None = None
    orbit: int | None = None
    metadata_cloud: float | None = None
    assets: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Frame:
    """One of the ten slots. A masked slot fabricates nothing: no scene, no
    timestamp, no lag."""
    role: str
    valid: bool
    scene_id: str | None = None
    datetime: date | None = None
    doy: int | None = None
    days_from_reference: int | None = None
    tile: str | None = None
    orbit: int | None = None
    cloud_fraction: float | None = None
    valid_fraction: float | None = None
    missing_reason: str | None = None

    def as_dict(self) -> dict:
        return {"role": self.role, "valid": self.valid,
                "scene_id": self.scene_id,
                "scene_datetime": self.datetime.isoformat()
                if self.datetime else None,
                "doy": self.doy,
                "days_from_reference": self.days_from_reference,
                "tile": self.tile, "orbit": self.orbit,
                "cloud_fraction": self.cloud_fraction,
                "valid_fraction": self.valid_fraction,
                "missing_reason": self.missing_reason}


@dataclass(frozen=True)
class Stack:
    frames: tuple[Frame, ...]
    manifest: Mapping

    @property
    def n_valid(self) -> int:
        return sum(1 for f in self.frames if f.valid)


def _masked(role: str, reason: str) -> Frame:
    return Frame(role=role, valid=False, missing_reason=reason)


def _fill(role: str, scene: Scene, reference: date, probed: Mapping) -> Frame:
    return Frame(role=role, valid=True, scene_id=scene.scene_id,
                 datetime=scene.datetime,
                 doy=scene.datetime.timetuple().tm_yday,
                 days_from_reference=(scene.datetime - reference).days,
                 tile=scene.tile, orbit=scene.orbit,
                 cloud_fraction=probed.get("cloud_fraction"),
                 valid_fraction=probed.get("valid_fraction"))


def _take_first_admissible(candidates: Iterable[Scene], claimed: set[str],
                           probe: Callable[[Scene], Mapping | None],
                           cloud_threshold: float):
    """Probe in the order given and stop at the first admissible scene.

    The probe is the SCL read over the crop window - the expensive call - so
    this is where the cost of a stack is decided. A selector that scored the
    whole archive before choosing would pay two orders of magnitude more.
    """
    for scene in candidates:
        if scene.scene_id in claimed:
            continue
        probed = probe(scene)
        if probed is None:
            continue
        cloud = probed.get("cloud_fraction")
        if cloud is not None and cloud > cloud_threshold:
            continue
        return scene, probed
    return None, None


def _alternating(before: Sequence[Scene], after: Sequence[Scene],
                 reference: date) -> list[Scene]:
    """The burst order: closest first, alternating sides, draining whichever
    side still has scenes when the other runs out."""
    out: list[Scene] = []
    i = j = 0
    # start on the side whose head is closer; ties go to the past, so a
    # bidirectional stack and a future causal profile agree on frame 1
    take_before = True
    if before and after:
        take_before = (abs((before[0].datetime - reference).days)
                       <= abs((after[0].datetime - reference).days))
    elif after:
        take_before = False
    while i < len(before) or j < len(after):
        if take_before and i < len(before):
            out.append(before[i])
            i += 1
        elif j < len(after):
            out.append(after[j])
            j += 1
        elif i < len(before):
            out.append(before[i])
            i += 1
        take_before = not take_before
    return out


def select_frames(pool: Iterable[Scene], reference: date,
                  probe: Callable[[Scene], Mapping | None], *,
                  cloud_threshold: float = DEFAULT_CLOUD_THRESHOLD,
                  causality_mode: str = DEFAULT_CAUSALITY_MODE) -> Stack:
    """The T=10 frame set of `spec_s2in_v1.md` §1.

    Anchors resolve first, the near-date burst backfills around them, and a
    slot with no admissible scene ships masked and empty - never imputed,
    never filled by relaxing admissibility.
    """
    if causality_mode not in CAUSALITY_MODES:
        raise ValueError(f"unknown causality_mode {causality_mode!r}; "
                         f"expected one of {CAUSALITY_MODES}. A causal "
                         f"deployment is a separate profile with its own "
                         f"G-DEPLOY pass, never a silent change.")
    usable = [s for s in pool if isinstance(s.datetime, date)]
    if causality_mode == "causal":
        usable = [s for s in usable if s.datetime <= reference]
    claimed: set[str] = set()
    frames: list[Frame] = []

    for month, day in ANCHOR_DOYS:
        role = f"anchor_{month:02d}"
        try:
            target = date(reference.year, month, day)
        except ValueError:                      # pragma: no cover - 15th only
            frames.append(_masked(role, MISSING_NO_ADMISSIBLE_SCENE))
            continue
        candidates = sorted(
            (s for s in usable
             if abs((s.datetime - target).days) <= ANCHOR_MAX_LAG_DAYS),
            key=lambda s: (abs((s.datetime - target).days), s.datetime,
                           s.scene_id))
        scene, probed = _take_first_admissible(candidates, claimed, probe,
                                               cloud_threshold)
        if scene is None:
            frames.append(_masked(role, MISSING_NO_ADMISSIBLE_SCENE))
        else:
            claimed.add(scene.scene_id)
            frames.append(_fill(role, scene, reference, probed))

    near = [s for s in usable
            if abs((s.datetime - reference).days) <= NEAR_DATE_MAX_LAG_DAYS]
    before = sorted((s for s in near if s.datetime <= reference),
                    key=lambda s: (-s.datetime.toordinal(), s.scene_id))
    after = sorted((s for s in near if s.datetime > reference),
                   key=lambda s: (s.datetime.toordinal(), s.scene_id))
    ordered = _alternating(before, after, reference)

    taken = 0
    cursor = 0
    while taken < N_NEAR_DATE:
        scene, probed = _take_first_admissible(ordered[cursor:], claimed,
                                               probe, cloud_threshold)
        if scene is None:
            break
        cursor = ordered.index(scene) + 1
        claimed.add(scene.scene_id)
        frames.append(_fill("near_date", scene, reference, probed))
        taken += 1
    for _ in range(N_NEAR_DATE - taken):
        frames.append(_masked("near_date", MISSING_NO_ADMISSIBLE_SCENE))

    valid = sorted((f for f in frames if f.valid),
                   key=lambda f: (f.datetime, f.scene_id))
    masked = [f for f in frames if not f.valid]
    manifest = {
        "s2in_version": S2IN_VERSION,
        "causality_mode": causality_mode,
        "cloud_threshold": cloud_threshold,
        "anchor_doys": [list(a) for a in ANCHOR_DOYS],
        "anchor_max_lag_days": ANCHOR_MAX_LAG_DAYS,
        "near_date_max_lag_days": NEAR_DATE_MAX_LAG_DAYS,
        "bands": list(BANDS),
        "registration": "geolocation_only",
        "deployment_equivalent": True,
        "target_reference_date": reference.isoformat(),
        "n_valid": len(valid),
    }
    return Stack(frames=tuple(valid + masked), manifest=manifest)
