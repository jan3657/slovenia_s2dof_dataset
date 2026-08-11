"""bbox -> pixel window that does not assume which way up the raster is.

`rasterio.windows.from_bounds` assumes a north-up transform: negative `e`, row
0 at the top. That is true of almost every orthophoto and false of AT BEV's
national DOP, whose BigTIFFs are stored SOUTH-UP - bounds come back
`bottom=2750000 > top=2700000`, a positive `e`, row 0 at the southern edge -
and `from_bounds` raises `WindowError: Bounds and transform are inconsistent`.

Nothing is wrong with those files; they read perfectly. The assumption was
wrong. Worth stating how that hid: a PIXEL-window read
(`Window(0, 0, 512, 512)`) succeeds against them and never exercises the
bounds conversion at all, so the source looked verified while the fetch path
could not read a single crop from it.

So the window is derived from the transform actually present. North-up results
are identical to `from_bounds` - every existing source depends on that, and it
is asserted against rasterio itself rather than reimplemented and hoped for.

Rotation and shear are refused rather than approximated: with a rotated
transform an axis-aligned bounding box does not correspond to an axis-aligned
pixel window at all, and returning a plausible-looking box would silently crop
the wrong ground.
"""
from __future__ import annotations

from rasterio.windows import Window

# Below this, an off-axis coefficient is float noise in an axis-aligned
# transform rather than genuine rotation.
_SKEW_TOL = 1e-9


def window_from_bounds(bounds, transform) -> Window:
    """Pixel window covering `bounds`, for north-up or south-up rasters.

    `bounds` is (minx, miny, maxx, maxy) in the raster's own CRS. The returned
    window is in the raster's row/column space, with `row_off` measured from
    row 0 whichever edge that is.
    """
    minx, miny, maxx, maxy = (float(v) for v in bounds)
    if maxx <= minx or maxy <= miny:
        raise ValueError(
            f"degenerate bounds {tuple(bounds)}: a zero-width or inverted box "
            "selects no ground, and a window built from one would silently "
            "read whatever happened to be at the origin")

    if abs(transform.b) > _SKEW_TOL or abs(transform.d) > _SKEW_TOL:
        raise ValueError(
            f"transform has rotation/shear (b={transform.b}, d={transform.d}); "
            "an axis-aligned bbox does not map to an axis-aligned pixel window "
            "under rotation, so no window is returned rather than a "
            "plausible-looking wrong one")

    x_res, y_res = transform.a, transform.e
    if x_res == 0 or y_res == 0:
        raise ValueError(f"transform has a zero pixel size (a={x_res}, e={y_res})")

    # The inverse maps ground -> fractional pixel. Both ground corners are
    # transformed and then ordered, which is what makes this orientation-
    # agnostic: for a north-up raster `maxy` yields the smaller row, for a
    # south-up one `miny` does, and sorting removes the need to know which.
    inv = ~transform
    c0, r0 = inv * (minx, miny)
    c1, r1 = inv * (maxx, maxy)
    col_off, col_end = sorted((c0, c1))
    row_off, row_end = sorted((r0, r1))

    return Window(col_off=col_off, row_off=row_off,
                  width=col_end - col_off, height=row_end - row_off)
