#!/usr/bin/env python
"""Render the lr_synth_v2 fidelity JSON into a self-contained HTML report.

  python scripts/lr_synth_fidelity_report.py reports/lr_synth_v2_fidelity.json \
      --out reports/lr_synth_v2_fidelity.html

Design: dataviz reference palette (synth = blue slot 1, real S2 = orange
slot 2, both modes pre-validated), IBM Plex Sans/Mono, per-band small
multiples, crosshair tooltips, table fallbacks, light+dark tokens.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BANDS = ["R", "G", "B"]
BAND_S2 = {"R": "B04", "G": "B03", "B": "B02"}

W, H = 340, 240
ML, MR, MT, MB = 46, 12, 14, 34


def nice_ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1e-9
    raw = (hi - lo) / max(n - 1, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            step = m * mag
            break
    t0 = math.ceil(lo / step) * step
    ticks = []
    t = t0
    while t <= hi + 1e-12:
        ticks.append(round(t, 12))
        t += step
    return ticks


def fmt(v):
    if v == 0:
        return "0"
    a = abs(v)
    if a >= 1000:
        return f"{v:,.0f}"
    if a >= 10:
        return f"{v:.0f}"
    if a >= 1:
        return f"{v:.2f}".rstrip("0").rstrip(".")
    if a >= 0.01:
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return f"{v:.1e}".replace("e-0", "e-")


class Chart:
    """One SVG line chart (≤2 series) with crosshair tooltip + table rows."""

    def __init__(self, cid, xlab, ylab, logy=False, vline=None):
        self.cid, self.xlab, self.ylab = cid, xlab, ylab
        self.logy, self.vline = logy, vline
        self.series = []          # (name, cls, xs, ys)

    def add(self, name, cls, xs, ys):
        xs = list(map(float, xs))
        ys = list(map(float, ys))
        if self.logy:
            pairs = [(x, y) for x, y in zip(xs, ys) if y > 0]
            xs = [p[0] for p in pairs]
            ys = [math.log10(p[1]) for p in pairs]
        self.series.append((name, cls, xs, ys))

    def svg(self):
        allx = [x for *_, xs, _ in self.series for x in xs]
        ally = [y for *_, _, ys in self.series for y in ys]
        x0, x1 = min(allx), max(allx)
        y0, y1 = min(ally), max(ally)
        pad = 0.05 * (y1 - y0 or 1)
        y0, y1 = y0 - pad, y1 + pad
        pw, ph = W - ML - MR, H - MT - MB

        def X(x):
            return ML + (x - x0) / (x1 - x0 or 1) * pw

        def Y(y):
            return MT + (1 - (y - y0) / (y1 - y0 or 1)) * ph

        parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" '
                 f'data-cid="{self.cid}" aria-label="{self.ylab} vs {self.xlab}">']
        yticks = nice_ticks(y0, y1)
        for t in yticks:
            if not (y0 <= t <= y1):
                continue
            lbl = fmt(10 ** t) if self.logy else fmt(t)
            parts.append(f'<line class="grid" x1="{ML}" y1="{Y(t):.1f}" '
                         f'x2="{W - MR}" y2="{Y(t):.1f}"/>')
            parts.append(f'<text class="tick" x="{ML - 5}" y="{Y(t) + 3:.1f}" '
                         f'text-anchor="end">{lbl}</text>')
        for t in nice_ticks(x0, x1):
            if not (x0 <= t <= x1):
                continue
            parts.append(f'<text class="tick" x="{X(t):.1f}" y="{H - MB + 14}" '
                         f'text-anchor="middle">{fmt(t)}</text>')
        parts.append(f'<line class="axis" x1="{ML}" y1="{H - MB}" '
                     f'x2="{W - MR}" y2="{H - MB}"/>')
        if self.vline is not None and x0 <= self.vline <= x1:
            parts.append(f'<line class="ref" x1="{X(self.vline):.1f}" y1="{MT}" '
                         f'x2="{X(self.vline):.1f}" y2="{H - MB}"/>')
            parts.append(f'<text class="tick ref-t" x="{X(self.vline) + 3:.1f}" '
                         f'y="{MT + 9}">{fmt(self.vline)}</text>')
        data = []
        for name, cls, xs, ys in self.series:
            d = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}"
                         for i, (x, y) in enumerate(zip(xs, ys)))
            parts.append(f'<path class="line {cls}" d="{d}"/>')
            data.append({"name": name, "cls": cls, "xs": xs,
                         "ys": [(10 ** y if self.logy else y) for y in ys],
                         "px": [round(X(x), 1) for x in xs],
                         "py": [round(Y(y), 1) for y in ys]})
        parts.append(f'<text class="alab" x="{ML + pw / 2:.0f}" y="{H - 4}" '
                     f'text-anchor="middle">{self.xlab}</text>')
        parts.append(f'<text class="alab" transform="rotate(-90)" '
                     f'x="{-(MT + ph / 2):.0f}" y="11" '
                     f'text-anchor="middle">{self.ylab}</text>')
        parts.append(f'<line class="xh" x1="0" y1="{MT}" x2="0" y2="{H - MB}" '
                     f'style="display:none"/>')
        parts.append('</svg>')
        parts.append(f'<script type="application/json" class="cdata">'
                     f'{json.dumps(data)}</script>')
        return "".join(parts)


def band_row(title, sub, charts, table_rows, table_head):
    cells = "".join(f'<figure><figcaption>{b} <span class="mono">'
                    f'({BAND_S2[b]})</span></figcaption>{c.svg()}</figure>'
                    for b, c in zip(BANDS, charts))
    trs = "".join("<tr>" + "".join(f"<td>{v}</td>" for v in r) + "</tr>"
                  for r in table_rows)
    ths = "".join(f"<th>{h}</th>" for h in table_head)
    return f"""
<section>
  <h2>{title}</h2>
  <p class="sub">{sub}</p>
  <div class="row3">{cells}</div>
  <details><summary>Table view</summary>
    <table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>
  </details>
</section>"""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("json", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    r = json.loads(args.json.read_text())
    has_real = "real" in r

    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True,
                                cwd=Path(__file__).parent).stdout.strip()
    except Exception:
        commit = "?"

    legend = ('<span class="key"><i class="sw synth"></i>synthetic LR</span>'
              + ('<span class="key"><i class="sw real"></i>real S2 burst</span>'
                 if has_real else ""))

    # ── KPI row ──
    tiles = []
    for b in BANDS:
        tiles.append(f'<div class="tile"><div class="tl">PSF FWHM · {b}</div>'
                     f'<div class="tv">{fmt(r["psf"][b]["fwhm_m"])} m</div>'
                     f'<div class="td">Gaussian-only {fmt(r["psf"][b]["gaussian_fwhm_m"])} m</div></div>')
    if has_real:
        ex = r["excess_hf_power_above_0p4"]
        worst = max(BANDS, key=lambda b: (ex[b]["excess_ratio"] or 0))
        wr = ex[worst]["excess_ratio"]
        tiles.insert(0, f'<div class="tile hero"><div class="tl">excess HF power '
                        f'&gt; 0.4 cyc/px (worst band · {worst})</div>'
                        f'<div class="tv big">{fmt(wr)}&times;</div>'
                        f'<div class="td">synth / real ratio of spectral-power '
                        f'fraction above 0.4 cycles/px</div></div>')
    else:
        hf = max(r["synth"][b]["hf040_mean"] for b in BANDS)
        tiles.insert(0, f'<div class="tile hero"><div class="tl">HF power '
                        f'&gt; 0.4 cyc/px (max band)</div>'
                        f'<div class="tv big">{fmt(hf)}</div>'
                        f'<div class="td">fraction of spectral power; real-S2 '
                        f'comparison pending s2stack</div></div>')

    sections = []

    # ── radiometric distribution ──
    charts, rows = [], []
    for b in BANDS:
        c = Chart(f"quant-{b}", "quantile", "reflectance")
        c.add("synthetic LR", "synth", r["synth"][b]["quantiles_q"],
              r["synth"][b]["quantiles"])
        if has_real:
            c.add("real S2 burst", "real", r["real"][b]["quantiles_q"],
                  r["real"][b]["quantiles"])
        charts.append(c)
        for q in (0.05, 0.25, 0.5, 0.75, 0.95):
            i = int(q * (len(r["synth"][b]["quantiles_q"]) - 1))
            row = [b, q, fmt(r["synth"][b]["quantiles"][i])]
            if has_real:
                row.append(fmt(r["real"][b]["quantiles"][i]))
            rows.append(row)
    head = ["band", "q", "synth"] + (["real"] if has_real else [])
    sections.append(band_row(
        "Radiometric distribution",
        "Per-band pixel-value quantile curves on the conditioning grid"
        + (" — the harmonised synthetic distribution against real burst-frame "
           "reflectance (BOA-corrected, valid pixels)." if has_real else
           " (linear light; harmonisation pending s2stack)."),
        charts, rows, head))

    # ── PSF ──
    charts, rows = [], []
    for b in BANDS:
        k = r["psf"][b]["kernel"]
        n = len(k)
        mid = n // 2
        xs = [(i - mid) * 8.0 for i in range(n)]
        prof = k[mid]
        peak = max(prof) or 1.0
        sig = r["psf"][b]["sigma_hr_px"]
        c = Chart(f"psf-{b}", "offset (m)", "normalised response")
        c.add("chain PSF", "synth", xs, [v / peak for v in prof])
        c.add("Gaussian σ (blur only)", "real",
              xs, [math.exp(-(x * x) / (2 * sig * sig)) for x in xs])
        charts.append(c)
        rows.append([b, fmt(r["psf"][b]["fwhm_m"]),
                     fmt(r["psf"][b]["gaussian_fwhm_m"]), fmt(sig)])
    sections.append(band_row(
        "Point-spread behaviour",
        "Measured chain PSF (stages 2–4, impulse ensemble on the 8 m grid) "
        "against the pure optical-blur Gaussian — the difference is the "
        "10 m sampling + conditioning-grid resampling.",
        charts, rows, ["band", "chain FWHM (m)", "Gaussian FWHM (m)", "σ (HR px)"]))

    # ── radial power spectrum ──
    charts, rows = [], []
    for b in BANDS:
        c = Chart(f"ps-{b}", "cycles / px", "power", logy=True, vline=0.4)
        c.add("synthetic LR", "synth", r["synth"][b]["spectrum_freqs"],
              r["synth"][b]["spectrum_mean"])
        if has_real:
            c.add("real S2 burst", "real", r["real"][b]["spectrum_freqs"],
                  r["real"][b]["spectrum_mean"])
        charts.append(c)
        row = [b, f'{r["synth"][b]["hf025_mean"]:.2e}',
               f'{r["synth"][b]["hf040_mean"]:.2e}']
        if has_real:
            row += [f'{r["real"][b]["hf040_mean"]:.2e}',
                    fmt(r["excess_hf_power_above_0p4"][b]["excess_ratio"])]
        rows.append(row)
    head = ["band", "synth &gt;0.25", "synth &gt;0.4"] + \
        (["real &gt;0.4", "excess ratio"] if has_real else [])
    sections.append(band_row(
        "Radial power spectrum",
        "Hann-windowed, radially averaged periodogram (mean over the sample); "
        "the reference line marks 0.4 cycles/px, above which the known excess "
        "spectral power is explicitly measured.",
        charts, rows, head))

    # ── edge energy ──
    charts, rows = [], []
    for b in BANDS:
        c = Chart(f"edge-{b}", "quantile", "gradient magnitude", logy=True)
        c.add("synthetic LR", "synth", r["synth"][b]["edge_quantiles_q"],
              r["synth"][b]["edge_quantiles"])
        if has_real:
            c.add("real S2 burst", "real", r["real"][b]["edge_quantiles_q"],
                  r["real"][b]["edge_quantiles"])
        charts.append(c)
        for q in (0.5, 0.9, 0.99):
            i = int(q * (len(r["synth"][b]["edge_quantiles_q"]) - 1))
            row = [b, q, f'{r["synth"][b]["edge_quantiles"][i]:.2e}']
            if has_real:
                row.append(f'{r["real"][b]["edge_quantiles"][i]:.2e}')
            rows.append(row)
    head = ["band", "q", "synth"] + (["real"] if has_real else [])
    sections.append(band_row(
        "Edge-energy distribution",
        "Quantiles of per-pixel gradient magnitude on the conditioning grid.",
        charts, rows, head))

    if has_real:
        wtab = "".join(
            f'<tr><td>{b}</td>'
            f'<td>{fmt(r["excess_hf_power_above_0p4"][b]["wasserstein_refl"])}</td>'
            f'<td>{fmt(r["excess_hf_power_above_0p4"][b]["excess_ratio"])}</td></tr>'
            for b in BANDS)
        extra = (f'<section><h2>Distribution distance</h2>'
                 f'<p class="sub">Per-band W₁ (reflectance) between pooled '
                 f'synthetic and real pixels, and the excess-HF ratio.</p>'
                 f'<table class="solo"><thead><tr><th>band</th>'
                 f'<th>Wasserstein-1</th><th>excess HF &gt;0.4</th></tr></thead>'
                 f'<tbody>{wtab}</tbody></table></section>')
    else:
        extra = ('<section><h2>Real-S2 comparison</h2><p class="sub">Pending: '
                 's2stack_v1 payloads were not yet available for this run; '
                 'the harness re-runs with --params once harmonisation is '
                 'fitted, adding the real-S2 side to every panel above.</p>'
                 '</section>')

    strata = ", ".join(f"{k}&nbsp;{v}" for k, v in
                       sorted(r["strata"].items())[:6]) + " …"
    mode = r.get("params_mode", {})
    html = f"""<title>LR-Synth Fidelity</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap">
<style>
:root {{
  --surface:#fcfcfb; --surface-2:#f0efec; --text:#0b0b0b; --text-2:#52514e;
  --grid:#e7e5e0; --synth:#2a78d6; --real:#eb6834; --ref:#8f8d88;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --surface:#1a1a19; --surface-2:#262624; --text:#ffffff; --text-2:#c3c2b7;
    --grid:#2c2c2a; --synth:#3987e5; --real:#d95926; --ref:#8f8d88;
  }}
}}
:root[data-theme="dark"] {{
  --surface:#1a1a19; --surface-2:#262624; --text:#ffffff; --text-2:#c3c2b7;
  --grid:#2c2c2a; --synth:#3987e5; --real:#d95926; --ref:#8f8d88;
}}
body {{ background:var(--surface); color:var(--text);
  font:15px/1.55 "IBM Plex Sans", system-ui, sans-serif;
  margin:0; padding:32px 20px 60px; }}
main {{ max-width:1100px; margin:0 auto; }}
h1 {{ font-size:26px; font-weight:600; margin:0 0 4px; text-wrap:balance; }}
h2 {{ font-size:18px; font-weight:600; margin:36px 0 2px; }}
.sub {{ color:var(--text-2); margin:2px 0 12px; max-width:68ch; }}
.mono, .chips {{ font-family:"IBM Plex Mono", ui-monospace, monospace; }}
.chips {{ display:flex; flex-wrap:wrap; gap:8px; margin:10px 0 22px;
  font-size:12px; color:var(--text-2); }}
.chips span {{ background:var(--surface-2); border-radius:4px; padding:2px 8px; }}
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr));
  gap:12px; margin:18px 0 8px; }}
.tile {{ background:var(--surface-2); border-radius:6px; padding:12px 14px; }}
.tile .tl {{ font-size:12px; color:var(--text-2); letter-spacing:.02em; }}
.tile .tv {{ font-size:26px; font-weight:600; margin-top:2px; }}
.tile .tv.big {{ font-size:34px; }}
.tile .td {{ font-size:12px; color:var(--text-2); margin-top:2px; }}
.row3 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr));
  gap:14px; }}
figure {{ margin:0; position:relative; }}
figcaption {{ font-size:13px; font-weight:500; margin:0 0 2px 6px; }}
figcaption .mono {{ color:var(--text-2); font-size:12px; }}
.chart {{ width:100%; height:auto; display:block; }}
.grid {{ stroke:var(--grid); stroke-width:1; }}
.axis {{ stroke:var(--text-2); stroke-width:1; }}
.ref {{ stroke:var(--ref); stroke-width:1; stroke-dasharray:none; }}
.ref-t {{ fill:var(--ref); }}
.tick {{ font:10px "IBM Plex Mono", monospace; fill:var(--text-2); }}
.alab {{ font:11px "IBM Plex Sans", sans-serif; fill:var(--text-2); }}
.line {{ fill:none; stroke-width:2; stroke-linejoin:round; stroke-linecap:round; }}
.line.synth {{ stroke:var(--synth); }}
.line.real {{ stroke:var(--real); }}
.xh {{ stroke:var(--text-2); stroke-width:1; }}
.keys {{ display:flex; gap:16px; margin:6px 0 0; font-size:13px;
  color:var(--text-2); }}
.key {{ display:inline-flex; align-items:center; gap:6px; }}
.sw {{ width:14px; height:3px; border-radius:2px; display:inline-block; }}
.sw.synth {{ background:var(--synth); }}
.sw.real {{ background:var(--real); }}
details {{ margin:8px 0 0; font-size:13px; color:var(--text-2); }}
summary {{ cursor:pointer; }}
table {{ border-collapse:collapse; margin-top:8px;
  font-variant-numeric:tabular-nums; font-size:13px; }}
th, td {{ text-align:right; padding:3px 12px; border-bottom:1px solid var(--grid); }}
th:first-child, td:first-child {{ text-align:left; }}
table.solo {{ margin-top:12px; color:var(--text); }}
#tip {{ position:fixed; display:none; pointer-events:none; z-index:9;
  background:var(--surface-2); color:var(--text); border:1px solid var(--grid);
  border-radius:4px; padding:5px 8px; font:12px "IBM Plex Mono", monospace; }}
footer {{ margin-top:44px; color:var(--text-2); font-size:12.5px; }}
@media (prefers-reduced-motion: reduce) {{ * {{ transition:none !important; }} }}
</style>
<main>
<h1>lr_synth_v2 fidelity</h1>
<p class="sub">Spec §4 required-fidelity measurements for the synthetic-LR
degradation chain on a stratified sample of {r["n_sample"]} crops
({len(r["strata"])} strata over 8 providers × built-up terciles).</p>
<div class="chips">
  <span>version {r["version"]}</span>
  <span>params {r["params_hash"][:12]}</span>
  <span>harmonisation: {mode.get("harmonisation", "?")}</span>
  <span>noise: {mode.get("noise", "?")}</span>
  {"<span>real frames: " + str(r.get("n_real_frames", 0)) + "</span>" if has_real else ""}
  <span>commit {commit}</span>
</div>
<div class="kpis">{"".join(tiles)}</div>
<div class="keys">{legend}</div>
{"".join(sections)}
{extra}
<footer>Strata (first 6): {strata}<br>
Built from {args.json.name} · chain commit {commit} · shared grid operator
v{r.get("grid_operator_version", "1.0")} (parity-locked with the deploy loader).</footer>
</main>
<div id="tip"></div>
<script>
(function () {{
  var tip = document.getElementById("tip");
  document.querySelectorAll("figure").forEach(function (fig) {{
    var svg = fig.querySelector("svg.chart");
    var dataEl = fig.querySelector("script.cdata");
    if (!svg || !dataEl) return;
    var series = JSON.parse(dataEl.textContent);
    var xh = svg.querySelector(".xh");
    svg.addEventListener("mousemove", function (ev) {{
      var pt = svg.createSVGPoint();
      pt.x = ev.clientX; pt.y = ev.clientY;
      var p = pt.matrixTransform(svg.getScreenCTM().inverse());
      var s0 = series[0];
      var best = 0, bd = 1e9;
      for (var i = 0; i < s0.px.length; i++) {{
        var d = Math.abs(s0.px[i] - p.x);
        if (d < bd) {{ bd = d; best = i; }}
      }}
      if (bd > 25) {{ tip.style.display = "none"; xh.style.display = "none"; return; }}
      xh.setAttribute("x1", s0.px[best]); xh.setAttribute("x2", s0.px[best]);
      xh.style.display = "";
      var lines = ["x " + Number(s0.xs[best]).toPrecision(3)];
      series.forEach(function (s) {{
        var j = Math.min(best, s.ys.length - 1);
        lines.push(s.name + " " + Number(s.ys[j]).toPrecision(4));
      }});
      tip.innerHTML = lines.join("<br>");
      tip.style.display = "block";
      tip.style.left = (ev.clientX + 14) + "px";
      tip.style.top = (ev.clientY + 10) + "px";
    }});
    svg.addEventListener("mouseleave", function () {{
      tip.style.display = "none"; xh.style.display = "none";
    }});
  }});
}})();
</script>
"""
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html)
    print(f"wrote {args.out} ({len(html) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
