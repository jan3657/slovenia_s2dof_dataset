"""Decode LINZ nz-imagery tile IDs ({sheet}_{scale}_{index}) to EPSG:2193 bounds.
NZ Topo50 sheet grid: 24000 x 36000 m sheets, NW origin (988000, 6234000) at sheet AS00.
Sheet letter pair uses a 24-letter alphabet that SKIPS I and O."""
L = "ABCDEFGHJKLMNPQRSTUVWXYZ"
IDX = {c: i for i, c in enumerate(L)}
SHEET_W, SHEET_H = 24000.0, 36000.0
ORIG_E, ORIG_N = 988000.0, 6234000.0
AS = IDX['A'] * 24 + IDX['S']

def sheet_rowcol(sheet):
    return IDX[sheet[0]] * 24 + IDX[sheet[1]] - AS, int(sheet[2:])

def tile_bounds(sheet, scale, index):
    row, col = sheet_rowcol(sheet)
    n = 50000 // scale
    w, h = SHEET_W / n, SHEET_H / n
    d = len(index) // 2
    r, c = int(index[:d]), int(index[d:])
    left = ORIG_E + col * SHEET_W + (c - 1) * w
    top = ORIG_N - row * SHEET_H - (r - 1) * h
    return left, top - h, left + w, top
