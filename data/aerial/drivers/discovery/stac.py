"""STAC discovery. STAC answers 'which assets cover this AOI, when' — it says
nothing about transport or decoding (design §5.2)."""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timezone

import certifi
import requests

from data.aerial.drivers import http_session
from rasterio.warp import transform_bounds

from data.aerial.acquisition import is_sentinel_datetime, trust_date
from data.aerial.types import SourceTile

_YEAR_RE = re.compile(r"^\d{4}$")
_YEAR_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _was_sentinel(s: str | None) -> bool:
    """True when a STAC date string is the 1-January-midnight placeholder.
    Parsed separately from _parse_date_field so that function keeps its
    (start, end, precision) contract for every other caller."""
    if not s or _YEAR_RE.match(s) or _YEAR_MONTH_RE.match(s):
        return False
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return is_sentinel_datetime(dt)


def _parse_date_field(s: str | None, *, item_id, field_name: str
                       ) -> tuple[date, date, str] | None:
    """Parse one STAC date/datetime-ish field into (start, end, precision).

    Handles a full RFC3339 timestamp (day precision; the instant is
    normalized to UTC before being truncated to a date, because a bare
    timezone offset can otherwise shift the recorded calendar day - design
    §9) and STAC's own truncated 'YYYY' / 'YYYY-MM' forms (year/month
    precision, spanning that period's true first and last day rather than
    fabricating a single day). Returns None if the field is absent or null.

    Raises ValueError for a string this cannot interpret, rather than
    letting the stdlib's own opaque ValueError propagate. Deliberately does
    NOT guess a 'season' precision: no STAC field expresses one, and
    inventing that mapping would be exactly the fabrication design §9
    forbids.
    """
    if not s:
        return None
    if _YEAR_RE.match(s):
        y = int(s)
        return date(y, 1, 1), date(y, 12, 31), "year"
    if _YEAR_MONTH_RE.match(s):
        y, m = int(s[:4]), int(s[5:7])
        last_day = calendar.monthrange(y, m)[1]
        return date(y, m, 1), date(y, m, last_day), "month"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(
            f"STAC item {item_id!r} field {field_name!r} value {s!r} is not a "
            f"recognised timestamp, 'YYYY' or 'YYYY-MM' form (design §9)") from e
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    d = dt.date()
    return d, d, "day"


def _native_gsd_m(props: dict, item_id) -> float:
    """native_gsd_m drives admission (parent §4 V1.3: 1.0 m or finer); a STAC
    item that does not state its own gsd must not have one invented for it."""
    gsd = props.get("gsd")
    if gsd is None:
        raise KeyError(
            f"STAC item {item_id!r} properties have no 'gsd'; native_gsd_m "
            f"must not be invented (design §9)")
    return float(gsd)


def _bbox_in_tile_crs(bbox_wgs84: tuple[float, float, float, float], epsg
                       ) -> tuple[tuple[float, float, float, float], str]:
    """STAC's top-level ``bbox`` is spec-mandated WGS84 (EPSG:4326), but
    SourceTile.bbox must agree with SourceTile.tile_crs: identity.geo_identity
    snaps bbox coordinates by a *metre*-scaled ``snap_m`` (default 1.0), so a
    WGS84-degree bbox paired with a projected tile_crs silently collapses the
    cross-provider dedup / split-leak key that parent §10 depends on. When
    the item declares proj:epsg, reproject the bbox into that CRS so the pair
    is self-consistent; otherwise both stay in EPSG:4326.
    """
    if not epsg:
        return bbox_wgs84, "EPSG:4326"
    crs = f"EPSG:{epsg}"
    bbox = transform_bounds("EPSG:4326", crs, *bbox_wgs84)
    return tuple(bbox), crs


def promote_declared_epsg(item: dict, epsg: int | None) -> dict:
    """Copy a CALLER-DECLARED native EPSG into ``properties['proj:epsg']``,
    but only when the item itself declares none.

    This is the one promotion in this package whose value does NOT come off
    the item, so it is the one that has to justify itself.

    ``_bbox_in_tile_crs`` leaves a tile in EPSG:4326 when no ``proj:epsg`` is
    found, and ``corpus.plan_pool`` then refuses that whole product with
    ``tile_crs_not_projected`` - the crop lattice is metric and cannot be laid
    on degrees. Measured live 2026-07-30, two release-ready Wave A products
    publish no ``proj:epsg`` anywhere in item or asset: Niedersachsen's DOP20
    (the registry's own notes record it) and every LINZ nz-imagery item. Both
    would therefore pool ZERO crops while looking perfectly healthy, because
    discovery succeeds and the refusal is charged to the tile CRS.

    Unlike ``gsd``, a wrong value here cannot fabricate resolution: the bbox
    is reprojected from the item's own spec-mandated WGS84 bbox, so a wrong
    EPSG produces coordinates that do not contain the tile's ground at all
    and every crop from it is rejected loudly at read time. It is still a
    caller assertion, so it follows the precedent already set by
    ``S3PrefixDiscovery.native_gsd_m``: a registry-declared constant, passed
    in explicitly, never a default. ``epsg=None`` (the default) keeps the
    previous behaviour exactly.

    An item's own declaration always wins - this only ever fills a gap.
    """
    if epsg is None:
        return item
    props = dict(item.get("properties", {}))
    if props.get("proj:epsg") is not None:
        return item
    props["proj:epsg"] = int(epsg)
    out = dict(item)
    out["properties"] = props
    return out


def stac_item_to_tile(item: dict, source_id: str, product_id: str,
                      asset_key: str) -> SourceTile:
    props = item.get("properties", {})
    assets = item.get("assets", {})
    item_id = item.get("id")
    if asset_key not in assets:
        raise KeyError(f"STAC item {item_id!r} has no asset {asset_key!r}")

    single = _parse_date_field(props.get("datetime"), item_id=item_id, field_name="datetime")
    if single is not None:
        start, end, precision = single
    else:
        start_field = _parse_date_field(props.get("start_datetime"), item_id=item_id,
                                        field_name="start_datetime")
        end_field = _parse_date_field(props.get("end_datetime"), item_id=item_id,
                                      field_name="end_datetime")
        start = start_field[0] if start_field else None
        end = end_field[1] if end_field else None
        precision = "range"

    # A sentinel can arrive either as `datetime` or as a start/end pair; both
    # must be caught, or the pair form fabricates a 1-January winter.
    sentinel = _was_sentinel(props.get("datetime")) or (
        _was_sentinel(props.get("start_datetime"))
        and _was_sentinel(props.get("end_datetime")))
    start, end, precision = trust_date(start, end, precision,
                                       was_midnight_jan1=sentinel)

    epsg = props.get("proj:epsg")
    bbox_wgs84 = tuple(item["bbox"][:4])
    bbox, crs = _bbox_in_tile_crs(bbox_wgs84, epsg)
    return SourceTile(source_id=source_id, product_id=product_id, tile_id=str(item_id),
                      bbox=bbox, tile_crs=crs,
                      native_gsd_m=_native_gsd_m(props, item_id),
                      acquired_start=start, acquired_end=end, acquired_precision=precision,
                      href=assets[asset_key]["href"])


class StacDiscovery:
    name = "stac"

    def __init__(self, endpoint: str = "", collections: list[str] | None = None,
                 source_id: str = "", product_id: str = "", asset_key: str = "image") -> None:
        self.endpoint = endpoint
        self.collections = collections or []
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """POST /search against a STAC API. HttpsTransport (Task 9) is GET-only
        and cannot carry a JSON search body, so this issues its own request —
        but still pins the CA bundle explicitly, per design §5.8."""
        body: dict = {"bbox": list(aoi_wgs84), "limit": limit}
        if self.collections:
            body["collections"] = self.collections
        if vintage:
            body["datetime"] = f"{vintage[0]}-01-01T00:00:00Z/{vintage[1]}-12-31T23:59:59Z"
        resp = http_session.session().post(f"{self.endpoint.rstrip('/')}/search", json=body,
                             timeout=60, verify=certifi.where())
        resp.raise_for_status()
        return [stac_item_to_tile(f, self.source_id, self.product_id, self.asset_key)
                for f in resp.json().get("features", [])]
