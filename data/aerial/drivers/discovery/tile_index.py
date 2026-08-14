"""Discovery by arithmetic: rasters addressed by a filename computed from a grid.

Seven shortlist sources publish no index of any kind - no STAC, no WFS, no
listable prefix, no catalogue. What they publish is a regular grid and a
filename convention:

    AT BEV     DOP_CRS3035RES50000mN2700000E4450000_20220128.tif   EPSG:3035, 50 km
    DE Bayern  32667_5404.tif                                      EPSG:25832, 1 km
    DE RLP     dop20rgb_32_292_5548_2_rp_2025.jp2                  EPSG:25832, 1 km

For these, discovery is a calculation rather than a network call, which also
makes it free - no listing request per crop, and nothing to rate-limit.

The grid is **declared in the registry, never inferred**. That is the whole
safety property: a template that renders a plausible-but-wrong filename comes
back as a 404 storm, which is indistinguishable at a distance from a host that
has gone away - and the fetcher's response to those two is opposite (retire the
crop vs shed and retry). So an unknown template field raises instead of
rendering empty, and a grid that would enumerate an absurd number of tiles
raises instead of hanging.

Template fields available, all derived from the tile's own origin:

    {e} {n}          origin easting/northing in metres, integer
    {e_km} {n_km}    the same in whole kilometres, integer
    {col} {row}      integer grid indices counted from the declared origin

plus anything supplied in `template_vars` (Bayern's UTM zone prefix, a
publication date, a product code).
"""
from __future__ import annotations

import math

from data.aerial.types import SourceTile

# A query that would expand past this is a declaration bug - a grid whose tile
# size does not match the source, or bounds in the wrong CRS. Enumerating
# millions of hrefs looks exactly like a hang, so refuse with a name instead.
_MAX_TILES = 4096


class TileIndexDiscovery:
    name = "tile_index"

    # Zero, always, and REPORTED rather than absent. Discovery here is
    # arithmetic over a filename grid - `tiles_for_bounds_native` computes
    # names and opens nothing - so this driver can honestly claim no requests.
    # Claiming it by having no counter at all is different: the run sums
    # `http_requests` across whatever drivers it built, and a driver missing
    # from that sum makes the total unfalsifiable rather than small.
    http_requests = 0

    def __init__(self, endpoint: str = "", source_id: str = "", product_id: str = "",
                 grid: dict | None = None, template: str = "",
                 template_vars: dict | None = None, native_gsd_m: float = 0.0,
                 transport=None) -> None:
        grid = dict(grid or {})
        self.crs = grid.get("crs") or ""
        self.origin_e = float(grid.get("origin_e", 0.0))
        self.origin_n = float(grid.get("origin_n", 0.0))
        self.tile_w_m = float(grid.get("tile_w_m", 0.0))
        self.tile_h_m = float(grid.get("tile_h_m", 0.0))
        if self.tile_w_m <= 0:
            raise ValueError(f"grid.tile_w_m must be positive, got {self.tile_w_m!r}")
        if self.tile_h_m <= 0:
            raise ValueError(f"grid.tile_h_m must be positive, got {self.tile_h_m!r}")

        self.endpoint = endpoint.rstrip("/")
        self.source_id = source_id
        self.product_id = product_id
        self.template = template
        self.template_vars = dict(template_vars or {})
        # Registry-declared, like `s3_prefix_listing`'s: a computed filename
        # carries no metadata to infer a GSD from.
        self.native_gsd_m = native_gsd_m
        self.transport = transport

    def _render(self, col: int, row: int) -> str:
        e = self.origin_e + col * self.tile_w_m
        n = self.origin_n + row * self.tile_h_m
        fields = {
            "e": int(e), "n": int(n),
            "e_km": int(e // 1000), "n_km": int(n // 1000),
            "col": col, "row": row,
            **self.template_vars,
        }
        try:
            return self.template.format(**fields)
        except KeyError as exc:
            raise KeyError(
                f"{self.template!r} names field {exc.args[0]!r}, which this grid does "
                f"not define (have: {sorted(fields)}). Refusing to render it empty - "
                "a wrong-but-plausible filename 404s, and a 404 storm is "
                "indistinguishable from an unreachable host") from exc

    def tiles_for_bounds_native(self, bounds) -> list[SourceTile]:
        """Every grid cell intersecting `bounds`, which are in the grid's CRS."""
        minx, miny, maxx, maxy = (float(v) for v in bounds)
        col0 = math.floor((minx - self.origin_e) / self.tile_w_m)
        row0 = math.floor((miny - self.origin_n) / self.tile_h_m)
        # Exclusive upper edge: bounds that stop exactly on a seam belong to
        # the tile below it, not to both.
        col1 = math.ceil((maxx - self.origin_e) / self.tile_w_m) - 1
        row1 = math.ceil((maxy - self.origin_n) / self.tile_h_m) - 1
        col1, row1 = max(col0, col1), max(row0, row1)

        count = (col1 - col0 + 1) * (row1 - row0 + 1)
        if count > _MAX_TILES:
            raise ValueError(
                f"bounds {bounds} over a {self.tile_w_m:g}x{self.tile_h_m:g} m grid "
                f"cover too many tiles ({count} > {_MAX_TILES}); this is a declared-"
                "grid or CRS mismatch, not a query worth issuing")

        out: list[SourceTile] = []
        for row in range(row0, row1 + 1):
            for col in range(col0, col1 + 1):
                name = self._render(col, row)
                e = self.origin_e + col * self.tile_w_m
                n = self.origin_n + row * self.tile_h_m
                out.append(SourceTile(
                    source_id=self.source_id, product_id=self.product_id,
                    tile_id=name, bbox=(e, n, e + self.tile_w_m, n + self.tile_h_m),
                    tile_crs=self.crs, native_gsd_m=self.native_gsd_m,
                    acquired_start=None, acquired_end=None,
                    # No acquisition metadata exists on a computed filename.
                    # Spelled the way `s3_prefix_listing` spells it.
                    acquired_precision="range",
                    href=f"{self.endpoint}/{name}"))
        return out
