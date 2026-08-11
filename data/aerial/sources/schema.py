"""Pydantic models for registry.yaml (design §5, §6).

The registry is hand-authored; this module is the machine half of that
contract. It is deliberately strict: it is cheaper to fail validation than to
discover at release time that a licence was assumed.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DISCOVERY_DRIVERS = ("stac", "tile_index", "s3_prefix_listing", "static_manifest",
                     "http_catalogue", "ogc_wms_caps", "ogc_wmts_caps",
                     "stac_items", "stac_static", "wfs_feature")
TRANSPORT_DRIVERS = ("https", "s3")
RASTER_DRIVERS = ("cog", "geotiff", "mrf", "jpeg2000", "ecw", "wms_getmap",
                  "wmts_tile", "wcs_subset")
AUTH_MODES = ("none", "requester_pays", "sigv4", "token")

# Phase 0 scope (design §11 + plan ambiguity resolution 1).
IMPLEMENTED_DRIVERS = {
    "discovery": {"stac", "s3_prefix_listing", "ogc_wms_caps", "ogc_wmts_caps",
                  "stac_items", "stac_static", "wfs_feature", "tile_index"},
    "transport": {"https", "s3"},
    "raster": {"cog", "wms_getmap", "wmts_tile", "geotiff", "wcs_subset"},
}

RIGHTS = ("train_research", "train_commercial", "redistribute_pixels_source",
          "redistribute_pixels_crops", "redistribute_examples",
          "redistribute_model_outputs", "redistribute_weights")
NEVER_INFERRED = ("redistribute_model_outputs", "redistribute_weights")

DECISIONS = ("allow", "conditional", "deny", "unknown")
GEOMETRIES = ("ortho", "true_ortho", "rendered_mosaic", "frame")
SUITABILITY_RATINGS = ("preferred", "good", "fallback", "unsuitable")
ACQ_LEVELS = ("asset", "tile", "product")
ACQ_PRECISIONS = ("day", "month", "season", "year", "range")
# Names the two state *kinds* only, not the accepted field values: a
# "verified" route is always written with a "verified_YYYY-MM-DD" suffix,
# never bare "verified". VERIFICATION_RE below is the actual validator; do
# not validate a route's `verification` field against this tuple directly.
VERIFICATION_STATES = ("pending", "verified")

LICENCE_REF_RE = re.compile(r"^[a-z0-9_]+@\d{4}-\d{2}-\d{2}$")
VERIFICATION_RE = re.compile(r"^(pending|verified_\d{4}-\d{2}-\d{2})$")

# Recognisable instrument tokens for the Creative Commons spdx ids Phase 0
# actually encodes (design §6.5). Keyed by the spdx id as written in the
# registry. An spdx id with no entry here falls back to requiring the
# normalized spdx id itself to appear in the normalized instrument.
_CC_INSTRUMENT_TOKENS: dict[str, tuple[str, ...]] = {
    "CC-BY-4.0": ("cc by 4 0", "creative commons attribution 4 0"),
    "CC0-1.0": ("cc0", "creative commons zero", "public domain dedication"),
}


def _normalize_for_matching(text: str) -> str:
    """Lowercase and collapse every run of non-alphanumeric characters to a
    single space, so 'Public-Domain', 'public domain', 'CC-BY 4.0' and
    'CC BY 4.0' all match consistently (design §6.5)."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# Parent §4 (V1.3): admission binds on native GSD being 1.0 m or finer. There
# is deliberately NO lower bound - imagery finer than 1.0 m area-downsamples to
# the 1.0 m canonical grid carrying more real information, not less. The V1.2
# floor of 0.25 m rejected swisstopo, NRW, Luxembourg, Tirol, Styria, France,
# the Netherlands and NE Italy; swisstopo publishes no 0.25 m asset at all, so
# the floor rejected its native COGs while admitting a rendered Web-Mercator
# copy of the same photography. The protection that actually matters - never
# fabricating detail - lives in the gate's upsample rule, not here.
_MAX_GSD = 1.0


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Evidence(_Strict):
    """A single citation backing a rights decision (design §6.3).

    Rights and licence fields reference evidence by opaque string id
    (e.g. ``"ev_naip_pd_01"``); the id -> record mapping lives in the
    evidence store (Task 5's ``EvidenceRecord``/``EvidenceStore``), not in
    the registry document itself. This model documents that record's shape
    for anything that constructs or validates evidence entries directly
    against the schema, independent of the store's own dataclass.
    """
    evidence_id: str
    url: str
    quote: str
    retrieved_on: str
    sha256: str
    archived_path: str | None = None


class Right(_Strict):
    decision: Literal[DECISIONS] = "unknown"  # type: ignore[valid-type]
    condition: str | None = None
    condition_satisfied: bool | None = None
    derivation: Literal["reviewed_conclusion"] | None = None
    reviewed_by: str | None = None
    reviewed_on: str | None = None
    evidence: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "Right":
        if self.decision == "conditional" and not (self.condition or "").strip():
            raise ValueError("conditional decision requires a condition string")
        if (self.decision in ("allow", "conditional")
                and not any(e.strip() for e in self.evidence)):
            raise ValueError(f"{self.decision} decision requires >=1 evidence ref")
        return self


class Attribution(_Strict):
    required: bool
    string: str | None = None
    condition: str | None = Field(
        default=None,
        description=(
            "An extra compliance condition the instrument attaches to the attribution "
            "itself (e.g. a required hyperlink back to the source) that a bare `string` "
            "cannot express. Free text, evidenced by the same licence snapshot."),
    )


class Licence(_Strict):
    id: str
    instrument: str
    spdx: str | None = None
    cc_compatible_claim: str | None = Field(
        default=None,
        description=(
            "Where a non-verbatim compatibility assertion belongs (e.g. "
            "'materially equivalent to CC-BY-4.0'). Do not reach for `spdx` "
            "to express this - `spdx` must be the licence's own verbatim "
            "identifier, or None for a bespoke instrument (design §6.5)."),
    )
    snapshot_id: str
    source_url: str
    text_sha256: str
    attribution: Attribution
    rights: dict[str, Right]

    @field_validator("snapshot_id")
    @classmethod
    def _snapshot_id_format(cls, v: str) -> str:
        if not LICENCE_REF_RE.match(v):
            raise ValueError(
                "snapshot_id must be '<licence_id>@<snapshot YYYY-MM-DD>' (design §6.5)")
        return v

    @model_validator(mode="after")
    def _check(self) -> "Licence":
        missing = set(RIGHTS) - set(self.rights)
        if missing:
            raise ValueError(f"missing rights: {sorted(missing)}")
        unknown = set(self.rights) - set(RIGHTS)
        if unknown:
            raise ValueError(f"unknown rights: {sorted(unknown)}")

        normalized_instrument = _normalize_for_matching(self.instrument)
        is_public_domain_instrument = "public domain" in normalized_instrument
        spdx_is_cc = bool(self.spdx) and self.spdx.upper().startswith("CC")

        # A public-domain instrument may not be silently upgraded to any
        # Creative Commons licence, not just CC0 (design §6.5). This is
        # unconditional: it fires even if the spdx id's own spelled-out name
        # happens to appear in the instrument text.
        if is_public_domain_instrument and spdx_is_cc:
            raise ValueError(
                f"a public-domain instrument ({self.instrument!r}) must not carry a "
                f"Creative Commons spdx id ({self.spdx!r}) - a public-domain "
                f"instrument must not be silently upgraded (design §6.5)")

        # Conversely, a declared CC spdx id must be recognisable in the
        # instrument text itself - an instrument cannot claim a CC identity
        # the text never states (design §6.5, e.g. PNOA's "Orden
        # FOM/2807/2015" must not be labelled spdx: CC-BY-4.0).
        if spdx_is_cc:
            assert self.spdx is not None
            tokens = _CC_INSTRUMENT_TOKENS.get(self.spdx.upper())
            if tokens is None:
                tokens = (_normalize_for_matching(self.spdx),)
            if not any(token in normalized_instrument for token in tokens):
                raise ValueError(
                    f"instrument {self.instrument!r} does not recognisably match "
                    f"spdx {self.spdx!r} (design §6.5)")

        for name in NEVER_INFERRED:
            r = self.rights[name]
            if r.decision == "unknown":
                continue
            if r.derivation != "reviewed_conclusion":
                raise ValueError(
                    f"{name}: any decision other than 'unknown' requires "
                    f"derivation: reviewed_conclusion (design §6.3)")
            if not (r.reviewed_by or "").strip():
                raise ValueError(f"{name}: reviewed_conclusion requires reviewed_by")
            if not any(e.strip() for e in r.evidence):
                raise ValueError(f"{name}: reviewed_conclusion requires >=1 evidence ref")
        return self


class GsdRange(_Strict):
    min: float
    max: float

    @model_validator(mode="after")
    def _check(self) -> "GsdRange":
        if self.min > self.max:
            raise ValueError("native_gsd_m.min must not exceed max")
        if self.min <= 0.0:
            raise ValueError(
                f"native_gsd_m must be greater than 0; got [{self.min}, {self.max}]")
        if self.max > _MAX_GSD:
            raise ValueError(
                f"native_gsd_m must be {_MAX_GSD} m or finer (parent §4); "
                f"got [{self.min}, {self.max}]")
        return self


class Compression(_Strict):
    codec: str
    quality: int | None = None
    lossy: bool


class Acquisition(_Strict):
    level: Literal[ACQ_LEVELS]  # type: ignore[valid-type]
    precision: Literal[ACQ_PRECISIONS]  # type: ignore[valid-type]
    provenance: str
    seam_source: str | None = None


class TrainingSuitability(_Strict):
    rating: Literal[SUITABILITY_RATINGS]  # type: ignore[valid-type]
    reasons: list[str] = Field(default_factory=list)


# Discovery drivers that consume a declared grid. Same rule as
# `max_request_px` below: a field the driver ignores is refused, not accepted
# and dropped, because a value that does nothing looks exactly like a value
# that works right up until a crop is silently addressed wrong.
GRID_DRIVERS = ("tile_index",)


class Discovery(_Strict):
    driver: Literal[DISCOVERY_DRIVERS]  # type: ignore[valid-type]
    endpoint: str
    grid: dict | None = Field(
        default=None,
        description=(
            "The publisher's own tile grid, for sources that expose no index "
            "at all and address rasters by a computed filename: keys `crs`, "
            "`origin_e`, `origin_n`, `tile_w_m`, `tile_h_m`. DECLARED, never "
            "inferred - a wrong grid yields plausible URLs that 404, and a 404 "
            "storm is indistinguishable from a host that has gone away."),
    )
    template: str | None = Field(
        default=None,
        description=(
            "Filename format for a grid cell. Fields: {e} {n} (origin in "
            "metres), {e_km} {n_km}, {col} {row}, plus any `template_vars`."),
    )
    template_vars: dict | None = Field(
        default=None,
        description="Constants the template needs (a UTM zone, a capture date).",
    )

    @model_validator(mode="after")
    def _grid_fields_are_consumed(self) -> "Discovery":
        declared = [n for n in ("grid", "template", "template_vars")
                    if getattr(self, n) is not None]
        if declared and self.driver not in GRID_DRIVERS:
            raise ValueError(
                f"{sorted(declared)} declared for discovery driver "
                f"{self.driver!r}, which ignores them; only {GRID_DRIVERS} "
                "consume a grid")
        if self.driver in GRID_DRIVERS and (self.grid is None or not self.template):
            raise ValueError(
                f"discovery driver {self.driver!r} addresses rasters by "
                "arithmetic and cannot work without both `grid` and "
                "`template`; there is no index to fall back on")
        return self


class Transport(_Strict):
    driver: Literal[TRANSPORT_DRIVERS]  # type: ignore[valid-type]
    auth: Literal[AUTH_MODES] = "none"  # type: ignore[valid-type]
    host_pin: str | None = None
    evidence: list[str] = Field(
        default_factory=list,
        description=(
            "Evidence ids backing a non-default transport claim (e.g. that a bucket "
            "really is requester-pays). Not cross-checked by schema_valid today - "
            "recorded for audit, same id space as licence rights evidence."),
    )


# Raster drivers that consume `max_request_px`. Declaring a ceiling on any
# other driver is refused rather than ignored: a value that does nothing is
# indistinguishable from a value that works until a crop is lost to it.
MAX_REQUEST_PX_DRIVERS = ("wms_getmap",)

# Raster drivers that consume a WCS coverage declaration.
COVERAGE_DRIVERS = ("wcs_subset",)


class Raster(_Strict):
    driver: Literal[RASTER_DRIVERS]  # type: ignore[valid-type]
    level: int | None = None
    overview_fidelity: Literal["safe", "lossy", "unusable", "unknown"] = "unknown"
    max_request_px: int | None = Field(
        default=None, gt=0,
        description=(
            "Largest WIDTH or HEIGHT this service will render in one GetMap, "
            "MEASURED against the live endpoint. A request above it is split "
            "into a grid of sub-requests in the same CRS and assembled "
            "(drivers/raster/wms_getmap.tile_request_grid). None means no "
            "ceiling has been measured for the route, and the driver issues "
            "one request whatever its size - it is deliberately not defaulted, "
            "because the value differs per service (es_pnoa publishes a hard "
            "4096 per-axis cap; it_fvg publishes nothing and enforces a "
            "22.4-megapixel render-memory budget instead) and a default would "
            "assert an unmeasured fact about every other route."),
    )

    coverage_id: str | None = Field(
        default=None,
        description=(
            "WCS CoverageId to subset. Host-declared, from DescribeCoverage."),
    )
    axis_labels: tuple[str, str] | None = Field(
        default=None,
        description=(
            "The coverage's own axis labels, in (x, y) order - E/N here, x/y "
            "or Long/Lat elsewhere. Per-coverage and declared, because a "
            "guessed label returns a 400 that reads like a dead endpoint."),
    )

    @model_validator(mode="after")
    def _max_request_px_is_consumed(self) -> "Raster":
        if self.max_request_px is not None and self.driver not in MAX_REQUEST_PX_DRIVERS:
            raise ValueError(
                f"max_request_px is declared for driver {self.driver!r}, which "
                f"ignores it; only {MAX_REQUEST_PX_DRIVERS} consume it")
        return self

    @model_validator(mode="after")
    def _coverage_fields_are_consumed(self) -> "Raster":
        declared = [n for n in ("coverage_id", "axis_labels")
                    if getattr(self, n) is not None]
        if declared and self.driver not in COVERAGE_DRIVERS:
            raise ValueError(
                f"{sorted(declared)} declared for raster driver {self.driver!r}, "
                f"which ignores them; only {COVERAGE_DRIVERS} consume a coverage")
        if self.driver in COVERAGE_DRIVERS and not self.coverage_id:
            raise ValueError(
                f"raster driver {self.driver!r} needs a `coverage_id`: a WCS "
                "GetCoverage without one is not a request for anything")
        return self


class AccessRoute(_Strict):
    id: str
    rendered: bool
    verification: str
    delivered_gsd_m: float
    preference: int = 1
    discovery: Discovery
    transport: Transport
    raster: Raster
    route_quality: float | None = None

    @field_validator("verification")
    @classmethod
    def _verification(cls, v: str) -> str:
        # .fullmatch, not .match: with .match, `$` is permitted to match just
        # before a trailing newline, so a value like "pending\n" (producible
        # via the ordinary YAML block-scalar spellings `verification: |` or
        # `verification: >`, or a quoted "pending\n") would validate here
        # while diverging from data.aerial.probe.runner.compute_route_probed,
        # which already uses .fullmatch and would correctly refuse it. Fix
        # round 1 (Task 17 review), CRITICAL: reject the same values at load
        # time that the release gate would refuse downstream.
        if not VERIFICATION_RE.fullmatch(v):
            raise ValueError("verification must be 'pending' or 'verified_YYYY-MM-DD'")
        return v


class Product(_Strict):
    id: str
    geometry: Literal[GEOMETRIES]  # type: ignore[valid-type]
    native_gsd_m: GsdRange
    bands: list[str]
    bit_depth: int
    compression: Compression
    licence: str
    acquisition: Acquisition
    training_suitability: TrainingSuitability
    access_routes: list[AccessRoute] = Field(min_length=1)
    notes: str | None = None

    @field_validator("licence")
    @classmethod
    def _licence_ref(cls, v: str) -> str:
        if not LICENCE_REF_RE.match(v):
            raise ValueError(
                "licence must be '<licence_id>@<snapshot YYYY-MM-DD>' (design §6.5)")
        return v

    @model_validator(mode="after")
    def _unique_routes(self) -> "Product":
        ids = [r.id for r in self.access_routes]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate route ids in product {self.id}")
        return self


class Source(_Strict):
    id: str
    name: str
    block: str
    countries: list[str]
    products: list[Product] = Field(min_length=1)
    notes: str | None = None

    @model_validator(mode="after")
    def _unique_products(self) -> "Source":
        ids = [p.id for p in self.products]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate product ids in source {self.id}")
        return self


class StratificationSource(_Strict):
    id: str
    name: str
    # None for a vector layer. A boundary polygon set has no ground sampling
    # distance, and a plausible-looking number would be fabricated metadata
    # (design §9). Raster layers such as esa_worldcover still declare theirs.
    gsd_m: float | None = None
    licence: str
    endpoint: str
    versions: list[str]
    attribution_string: str


class Registry(_Strict):
    licences: dict[str, Licence]
    sources: list[Source]
    stratification_sources: list[StratificationSource] = Field(default_factory=list)
    pending_candidates: list[str] = Field(default_factory=list)
    excluded: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "Registry":
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate source ids in registry")

        # The legal gate resolves a product's licence by this dict key
        # (registry.licences[product.licence.split("@", 1)[0]]); a key that
        # disagrees with the Licence.id beneath it would make the gate read
        # a different licence's rights matrix than the one a product names.
        for key, lic in self.licences.items():
            if key != lic.id:
                raise ValueError(
                    f"licences key {key!r} does not match Licence.id {lic.id!r} - "
                    f"the gate resolves a licence by this dict key (design §6.5)")
            snapshot_licence_id = lic.snapshot_id.split("@", 1)[0]
            if snapshot_licence_id != lic.id:
                raise ValueError(
                    f"licence {lic.id!r} snapshot_id {lic.snapshot_id!r} does not "
                    f"reference licence id {lic.id!r}")
        return self
