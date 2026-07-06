"""
data/slovenia/export_align_viewer.py — human alignment-inspection viewer (spec §10)
==================================================================================
READ-ONLY on the corpus (exports COPIES; never modifies .npz). Curates ~12 example tiles, exports
per-tile S2/DOF/edge PNG layers (pixel-identical grids), and emits ONE self-contained offline
align_viewer.html (vanilla JS canvas; metadata embedded so it opens under file:// with no fetch).

    source scripts/_env.sh
    python data/slovenia/export_align_viewer.py
    # then open reports/assets/align_viewer/align_viewer.html in a browser
"""
from __future__ import annotations

import csv
import json
import logging
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage
from pyproj import Transformer

log = logging.getLogger(__name__)
PAIRS = Path("data/sat_data/slovenia_corpus/pairs")
MANIFEST = Path("data/sat_data/slovenia_corpus/manifest.csv")
OUT = Path("reports/assets/align_viewer")
S = 1000                       # export px (longest side ≤1500)
HR_GSD = 0.5
CLASS = {"tree": "forest", "crop": "farmland", "water": "water", "bare": "karst-rock"}
OVERPASS = "https://overpass-api.de/api/interpreter"
T_4326_3794 = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
T_3794_4326 = Transformer.from_crs("EPSG:3794", "EPSG:4326", always_xy=True)


def fetch_overpass(bbox_core, retries=2):
    """Query Overpass over the tile bbox (reprojected to WGS84) for highways/buildings/water/landuse.
    Plain HTTP→JSON (stdlib); `out geom;` returns inline node geometry so no ref resolution needed."""
    minE, minN, maxE, maxN = bbox_core
    pts = [T_3794_4326.transform(e, n) for e in (minE, maxE) for n in (minN, maxN)]
    lons = [p[0] for p in pts]; lats = [p[1] for p in pts]
    s, w, n, e = min(lats), min(lons), max(lats), max(lons)   # Overpass bbox order S,W,N,E
    b = f"({s},{w},{n},{e})"
    q = ("[out:json][timeout:40];("
         f'way["highway"]{b};way["railway"]{b};way["building"]{b};way["natural"="water"]{b};'
         f'way["water"]{b};way["waterway"]{b};way["natural"="coastline"]{b};way["landuse"]{b};'
         f');out geom;')
    data = urllib.parse.urlencode({"data": q}).encode()
    for a in range(retries + 1):
        try:
            req = urllib.request.Request(OVERPASS, data=data,
                                         headers={"User-Agent": "slovenia-corpus-aligncheck/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read().decode())
        except Exception as ex:
            if a == retries:
                raise
            time.sleep(6)


def osm_to_pixel_and_geojson(oj, bbox_core):
    """Reproject OSM ways → tile pixel coords (for the viewer) + a WGS84 GeoJSON cache (for T5)."""
    minE, minN, maxE, maxN = bbox_core; dE = maxE - minE; dN = maxN - minN

    def px(lon, lat):
        x, y = T_4326_3794.transform(lon, lat)
        return [round((x - minE) / dE * S, 1), round((maxN - y) / dN * S, 1)]   # north-up

    cats = {"roads": [], "rail": [], "buildings": [], "water": [], "waterway": [], "landuse": []}
    RAIL = {"rail", "light_rail", "tram", "subway", "narrow_gauge", "monorail"}
    AREA_W = ("reservoir", "basin")               # landuse area-water
    WLINE = ("river", "stream", "canal", "ditch", "drain", "brook", "tidal_channel")
    feats = []
    for el in oj.get("elements", []):
        g = el.get("geometry")
        if not g:
            continue
        tags = el.get("tags", {})
        pix = [px(p["lon"], p["lat"]) for p in g]
        lonlat = [[p["lon"], p["lat"]] for p in g]
        closed = len(lonlat) > 2 and lonlat[0] == lonlat[-1]
        is_area_water = (tags.get("natural") == "water" or "water" in tags
                         or tags.get("landuse") in AREA_W or tags.get("waterway") in ("riverbank", "dock"))
        if "highway" in tags:
            cats["roads"].append(pix)
        elif tags.get("railway") in RAIL:
            cats["rail"].append(pix)
        elif "building" in tags:
            cats["buildings"].append(pix)
        elif is_area_water:
            (cats["water"] if closed else cats["waterway"]).append(pix)   # FILL only if a closed ring
        elif tags.get("waterway") in WLINE or tags.get("natural") == "coastline":
            cats["waterway"].append(pix)                                   # linear → drawn as a line
        elif "landuse" in tags:
            cats["landuse"].append(pix)
        feats.append({"type": "Feature", "properties": tags, "geometry":
                      {"type": "Polygon" if closed else "LineString",
                       "coordinates": [lonlat] if closed else lonlat}})
    return cats, {"type": "FeatureCollection", "features": feats}


def cls_of(r):
    return "urban" if r["group"] == "urban" else CLASS.get(r["label"], r["label"])


def curate(rows):
    """3 clean high-PSR urban (distinct granules) + ALL misreg_flag + 1 tail/urban per remaining
    granule spanning forest/farm/water/karst."""
    by = {r["name"]: r for r in rows}
    psr = lambda r: float(r["anchor_psr"] or 0)
    sel, grp = [], {}
    # clean urban, distinct granules, highest PSR
    clean = sorted([r for r in rows if r["group"] == "urban" and r["misreg_flag"] != "True"],
                   key=lambda r: -psr(r))
    seen_g = set()
    for r in clean:
        if r["mgrs_tile"] not in seen_g:
            sel.append(r["name"]); grp[r["name"]] = "clean"; seen_g.add(r["mgrs_tile"])
        if len([n for n in sel if grp[n] == "clean"]) >= 3:
            break
    # all misreg-flagged
    for r in rows:
        if r["misreg_flag"] == "True" and r["name"] not in grp:
            sel.append(r["name"]); grp[r["name"]] = "misreg"
    covered = {by[n]["mgrs_tile"] for n in sel}
    classes = {cls_of(by[n]) for n in sel}
    # cover every granule (prefer a tail cell; label its class), and ensure karst present
    all_g = sorted({r["mgrs_tile"] for r in rows})
    for g in all_g:
        if g in covered:
            continue
        cand = [r for r in rows if r["mgrs_tile"] == g and r["name"] not in grp]
        tail = [r for r in cand if r["group"] == "tail"] or cand
        if tail:
            pick = sorted(tail, key=lambda r: -psr(r))[0]
            sel.append(pick["name"]); grp[pick["name"]] = "tail"; covered.add(g); classes.add(cls_of(pick))
    for need in ("karst-rock", "forest", "farmland", "water"):
        if need not in classes:
            cand = sorted([r for r in rows if cls_of(r) == need and r["name"] not in grp],
                          key=lambda r: -psr(r))
            if cand:
                sel.append(cand[0]["name"]); grp[cand[0]["name"]] = "tail"; classes.add(need)
    return [(n, grp[n], by[n]) for n in sel]


def stretch8(chw):
    """Per-channel 2–98 percentile stretch → uint8 [H,W,3]."""
    out = np.zeros((*chw.shape[1:], 3), np.uint8)
    for c in range(3):
        a = chw[c]; lo, hi = np.percentile(a, (2, 98))
        out[..., c] = np.clip((a - lo) / (hi - lo + 1e-6), 0, 1) * 255 if hi > lo else 0
    return out


def export_tile(name, meta):
    z = np.load(PAIRS / f"{name}.npz", allow_pickle=True)             # READ-ONLY
    s2 = z["lr_coreg"].astype(np.float32) if "lr_coreg" in z.files else z["lr"].astype(np.float32)
    hr = z["hr_core"].astype(np.float32) if "hr_core" in z.files else z["hr"].astype(np.float32)
    # S2 RGB: percentile stretch → NEAREST upsample to DOF grid (keep blocky 10 m pixels visible)
    s2_rgb = Image.fromarray(stretch8(s2)).resize((S, S), Image.NEAREST)
    # DOF RGB: same extent, pixel-identical dims
    dof_rgb = Image.fromarray((np.clip(hr, 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8)).resize(
        (S, S), Image.LANCZOS)
    # S2 Sobel edges (on the blocky upsampled luminance) → white edges, alpha=strength (overlay tint)
    lum = np.asarray(s2_rgb.convert("L"), np.float32)
    g = np.hypot(ndimage.sobel(lum, 0), ndimage.sobel(lum, 1)); g = g / (g.max() + 1e-6)
    edge = np.zeros((S, S, 4), np.uint8); edge[..., 0] = edge[..., 1] = edge[..., 2] = 255
    edge[..., 3] = (np.clip(g * 2.2, 0, 1) * 255).astype(np.uint8)
    s2_rgb.save(OUT / f"{name}_s2.png"); dof_rgb.save(OUT / f"{name}_dof.png")
    Image.fromarray(edge, "RGBA").save(OUT / f"{name}_edge.png")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    OUT.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(open(MANIFEST)))
    chosen = curate(rows)
    log.info("curated %d tiles", len(chosen))
    (OUT / "osm").mkdir(exist_ok=True)
    tiles = []
    for name, grp, m in chosen:
        try:
            export_tile(name, m)
        except Exception as e:
            log.warning("export %s failed: %s", name, repr(e)[:120]); continue
        pj = json.loads((PAIRS / f"{name}.json").read_text())   # full bbox_core / size_m
        bbox_core = pj["bbox_core"]
        # OSM truth layer via Overpass (cached GeoJSON = start of T5 conditioning channels)
        osm = {"roads": [], "rail": [], "buildings": [], "water": [], "waterway": [], "landuse": []}
        try:
            oj = fetch_overpass(bbox_core)
            osm, gj = osm_to_pixel_and_geojson(oj, bbox_core)
            (OUT / "osm" / f"{name}.geojson").write_text(json.dumps(gj))
            log.info("  OSM %-16s roads=%d rail=%d bldg=%d water=%d waterway=%d landuse=%d", name,
                     len(osm["roads"]), len(osm["rail"]), len(osm["buildings"]), len(osm["water"]),
                     len(osm["waterway"]), len(osm["landuse"]))
            time.sleep(2)                                        # polite pause between Overpass queries
        except Exception as e:
            log.warning("  OSM %s failed (viewer still works): %s", name, repr(e)[:120])
        appl = json.loads(pj["shift_m"]) if isinstance(pj.get("shift_m"), str) else pj.get("shift_m", [0, 0])
        tiles.append({
            "id": name, "grp": grp, "cls": cls_of(m), "granule": m["mgrs_tile"],
            "anchor_psr": m.get("anchor_psr"), "anchor_date": m.get("anchor_date"),
            "residual_m": m.get("residual_m"), "trusted": m.get("trusted_scales"),
            "misreg": m.get("misreg_flag") == "True", "own_vs_anchor_m": m.get("own_vs_anchor_m"),
            "shift_m": appl, "size_m": float(pj.get("size_m", 1280.0)),
            "s2": f"{name}_s2.png", "dof": f"{name}_dof.png", "edge": f"{name}_edge.png", "osm": osm})
        log.info("  %-16s [%-7s] %-10s %s psr=%s resid=%s misreg=%s", name, grp, tiles[-1]["cls"],
                 m["mgrs_tile"], m.get("anchor_psr"), m.get("residual_m"), tiles[-1]["misreg"])
    size_m = tiles[0]["size_m"] if tiles else 1280.0
    html = HTML.replace("/*__TILES__*/", json.dumps(tiles)).replace("/*__S__*/", str(S)) \
               .replace("/*__MPP__*/", repr(size_m / S)).replace("/*__HRGSD__*/", repr(HR_GSD))
    (OUT / "align_viewer.html").write_text(html)
    mb = sum(f.stat().st_size for f in OUT.glob("*.png")) / 1e6
    log.info("WROTE %s/align_viewer.html  (+%d PNGs, %.1f MB) — open in a browser",
             OUT, len(list(OUT.glob('*.png'))), mb)


HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Slovenia S2↔DOF alignment viewer</title>
<style>
 body{margin:0;background:#15171c;color:#dde;font:13px/1.4 system-ui,sans-serif;display:flex}
 #side{width:300px;padding:12px;box-sizing:border-box;background:#1d2027;height:100vh;overflow:auto}
 #main{flex:1;display:flex;align-items:center;justify-content:center;position:relative}
 canvas{background:#000;cursor:grab;touch-action:none}
 h1{font-size:15px;margin:0 0 8px} h2{font-size:12px;color:#8ab;margin:14px 0 4px;text-transform:uppercase;letter-spacing:.5px}
 select,button{background:#2a2f3a;color:#dde;border:1px solid #3a4150;border-radius:5px;padding:5px;font:inherit}
 button{cursor:pointer} button:hover{background:#36506e} button.on{background:#3a72c4;border-color:#5a92e4}
 .row{display:flex;align-items:center;gap:6px;margin:5px 0} .row label{flex:0 0 70px;color:#9ab}
 input[type=range]{flex:1} .grid{display:grid;grid-template-columns:repeat(3,1fr);gap:4px}
 #meta{background:#13151a;border:1px solid #2a2f3a;border-radius:6px;padding:8px;margin-top:8px;font-size:12px}
 #meta b{color:#9cf} .flag{color:#f96;font-weight:bold} .ok{color:#7d8}
 #readout{font-family:ui-monospace,monospace;font-size:11px;color:#bdf;background:#10141c;padding:6px;border-radius:5px;margin-top:6px;white-space:pre}
 kbd{background:#333;border-radius:3px;padding:0 4px;border:1px solid #555}
</style></head><body>
<div id="side">
 <h1>S2 ↔ DOF alignment</h1>
 <select id="tile" style="width:100%"></select>
 <div id="meta"></div>

 <h2>Layers</h2>
 <div class="row"><label>S2</label><input type=range id=opS2 min=0 max=1 step=.02 value=1></div>
 <div class="row"><label>DOF</label><input type=range id=opDOF min=0 max=1 step=.02 value=1></div>
 <div class="row"><label>S2 edges</label><input type=range id=opEdge min=0 max=1 step=.02 value=0></div>
 <div class="row"><label>S2 resample</label><button id=smooth>nearest</button></div>

 <h2>OSM (alignment truth)</h2>
 <div class="row"><label>OSM</label><input type=range id=opOSM min=0 max=1 step=.02 value=.9></div>
 <div class="grid">
  <button id=osmR class=on style="color:#ffe14d">roads</button>
  <button id=osmRail class=on style="color:#ff7be0">railways</button>
  <button id=osmB class=on style="color:#7fe9ff">buildings</button>
  <button id=osmW class=on style="color:#9cf">water</button>
 </div>
 <div style="color:#9ab;font-size:11px;margin-top:4px">OSM is fixed to the DOF/master grid (not nudged).
  OSM-on-DOF ⇒ checks HR georeferencing; OSM+DOF vs S2 ⇒ checks S2 registration.</div>

 <h2>Mode</h2>
 <div class="grid">
  <button class=modeb data-m=overlay>Overlay</button>
  <button class=modeb data-m=swipe>Swipe</button>
  <button class=modeb data-m=blink>Blink</button>
  <button class=modeb data-m=diff>Diff</button>
  <button class=modeb data-m=checker>Checker</button>
 </div>
 <div class="row" id=swipeRow style="display:none"><label>swipe side</label><button id=swipeSide>S2 left / DOF right</button></div>
 <div class="row" id=blinkRow style="display:none"><label>blink Hz</label><input type=range id=blinkHz min=1 max=4 step=.5 value=2><span id=blinkHzv>2</span></div>

 <h2>Manual nudge (DIY residual)</h2>
 <div class="grid" style="grid-template-columns:repeat(3,1fr);max-width:150px">
  <span></span><button id=nU>↑</button><span></span>
  <button id=nL>←</button><button id=nReset>⟲</button><button id=nR>→</button>
  <span></span><button id=nD>↓</button><span></span>
 </div>
 <div style="color:#9ab;margin-top:4px">step = 1 HR px (0.5 m). <kbd>shift+drag</kbd>=nudge · arrows=nudge</div>
 <div id=readout></div>

 <h2>View</h2>
 <div class="row"><button id=zin>zoom +</button><button id=zout>zoom −</button><button id=vReset>reset view</button></div>
 <div style="color:#9ab;font-size:11px">wheel=zoom · drag=pan · (swipe mode: drag=divider)</div>
</div>
<div id="main"><canvas id=cv width=820 height=820></canvas></div>
<script>
const TILES=/*__TILES__*/; const S=/*__S__*/; const MPP=/*__MPP__*/; const HRGSD=/*__HRGSD__*/;
const cv=document.getElementById('cv'), ctx=cv.getContext('2d'), W=cv.width, H=cv.height;
let st={idx:0,zoom:1,panX:0,panY:0,nx:0,ny:0,opS2:1,opDOF:1,opEdge:0,smooth:false,
        mode:'overlay',swipeSide:'s2left',swipePos:0.5,blinkHz:2,blinkOn:false,
        opOSM:0.9,osmR:true,osmRail:true,osmB:true,osmW:true};
let img={}, ready=false, blinkTimer=null;

function fillSelect(){
 const sel=document.getElementById('tile'); const groups={clean:'Clean urban (high PSR)',misreg:'Misreg-flagged (~1 px residual)',tail:'Tail / per-granule coverage'};
 for(const g of ['clean','misreg','tail']){
   const og=document.createElement('optgroup'); og.label=groups[g];
   TILES.forEach((t,i)=>{ if(t.grp===g){const o=document.createElement('option');o.value=i;o.textContent=`${t.id}  ·  ${t.cls}  ·  ${t.granule}`;og.appendChild(o);}});
   if(og.children.length) sel.appendChild(og);
 }
 sel.onchange=()=>load(+sel.value);
}
function load(i){
 st.idx=i; st.nx=0; st.ny=0; ready=false; const t=TILES[i];
 let n=0; const done=()=>{if(++n===3){ready=true;resetView();draw();showMeta();}};
 img={}; for(const k of ['s2','dof','edge']){const im=new Image();im.onload=done;im.onerror=done;im.src=t[k];img[k]=im;}
}
function showMeta(){
 const t=TILES[st.idx];
 document.getElementById('meta').innerHTML=
  `<b>${t.id}</b> · ${t.cls} · granule ${t.granule}<br>`+
  `anchor PSR <b>${t.anchor_psr}</b> (leaf-off ${t.anchor_date||'?'})<br>`+
  `residual <b>${t.residual_m} m</b> · trusted ${t.trusted}<br>`+
  `computed shift (applied): N ${t.shift_m[0]} m, E ${t.shift_m[1]} m<br>`+
  (t.misreg?`<span class=flag>⚠ misreg_flag: own lock ${t.own_vs_anchor_m} m off granule shift — 2.5 m fidelity suspect</span>`
           :`<span class=ok>✓ no misreg flag</span>`);
 readout();
}
function readout(){
 const hp=x=>(x/HRGSD).toFixed(1);
 document.getElementById('readout').textContent=
  `your nudge:  E ${st.nx>=0?'+':''}${st.nx.toFixed(2)} m  N ${st.ny>=0?'+':''}${st.ny.toFixed(2)} m\n`+
  `          =  ( ${hp(st.nx)} , ${hp(st.ny)} ) HR px @0.5m\n`+
  `zoom ${st.zoom.toFixed(2)}×   (nudge moves S2; find the nudge that\n`+
  `aligns edges → that ≈ the residual misalignment)`;
}
function resetView(){const b=W/(S);st.zoom=1;st.panX=(W-S*b)/2;st.panY=(H-S*b)/2;}
function eff(){return (W/S)*st.zoom;}
function layer(im,useN,alpha,op){
 if(alpha<=0)return; ctx.globalAlpha=alpha; ctx.globalCompositeOperation=op||'source-over';
 ctx.imageSmoothingEnabled=(im===img.dof)?true:st.smooth;
 const e=eff(); const ox=useN?(st.nx/MPP)*e:0, oy=useN?(-st.ny/MPP)*e:0;  // +N = up
 ctx.drawImage(im,st.panX+ox,st.panY+oy,S*e,S*e);
}
function draw(){
 if(!ready)return; ctx.setTransform(1,0,0,1,0,0); ctx.globalAlpha=1; ctx.globalCompositeOperation='source-over';
 ctx.fillStyle='#000'; ctx.fillRect(0,0,W,H); const e=eff();
 if(st.mode==='overlay'){ layer(img.dof,false,st.opDOF); layer(img.s2,true,st.opS2); layer(img.edge,true,st.opEdge,'screen'); }
 else if(st.mode==='diff'){ layer(img.dof,false,1); layer(img.s2,true,1,'difference'); }
 else if(st.mode==='blink'){ st.blinkOn?layer(img.s2,true,1):layer(img.dof,false,1); }
 else if(st.mode==='swipe'){
   const div=st.swipePos*W; const s2L=(st.swipeSide==='s2left');
   layer(s2L?img.dof:img.s2, s2L?false:true, 1);            // right side base
   ctx.save(); ctx.beginPath(); ctx.rect(0,0,div,H); ctx.clip();
   layer(s2L?img.s2:img.dof, s2L?true:false, 1); ctx.restore();
   ctx.globalAlpha=1;ctx.globalCompositeOperation='source-over';ctx.strokeStyle='#fd5';ctx.lineWidth=2;
   ctx.beginPath();ctx.moveTo(div,0);ctx.lineTo(div,H);ctx.stroke();
 } else if(st.mode==='checker'){
   layer(img.dof,false,1); const n=8,cw=W/n,ch=H/n;
   for(let i=0;i<n;i++)for(let j=0;j<n;j++){ if((i+j)%2)continue;
     ctx.save();ctx.beginPath();ctx.rect(i*cw,j*ch,cw,ch);ctx.clip();layer(img.s2,true,1);ctx.restore(); }
 }
 drawOSM();
 ctx.setTransform(1,0,0,1,0,0);ctx.globalAlpha=1;ctx.globalCompositeOperation='source-over';
}
function drawOSM(){
 const t=TILES[st.idx], o=t&&t.osm; if(!o||st.opOSM<=0)return; const e=eff();
 ctx.save(); ctx.beginPath(); ctx.rect(st.panX,st.panY,S*e,S*e); ctx.clip();   // clip to tile extent
 ctx.globalCompositeOperation='source-over'; ctx.lineJoin='round';
 const path=poly=>{ctx.beginPath(); for(let i=0;i<poly.length;i++){const sx=st.panX+poly[i][0]*e, sy=st.panY+poly[i][1]*e; i?ctx.lineTo(sx,sy):ctx.moveTo(sx,sy);}};
 if(st.osmW){
    for(const p of o.water){ path(p); ctx.closePath();          // closed area water → fill+outline
      ctx.globalAlpha=st.opOSM*0.30; ctx.fillStyle='#2f7bff'; ctx.fill();
      ctx.globalAlpha=st.opOSM*0.85; ctx.strokeStyle='#9cf'; ctx.lineWidth=1; ctx.stroke(); }
    ctx.globalAlpha=st.opOSM*0.9; ctx.strokeStyle='#3a9bff'; ctx.lineWidth=1.4;  // rivers/streams → lines
    for(const p of (o.waterway||[])){ path(p); ctx.stroke(); } }
 if(st.osmB){ ctx.globalAlpha=st.opOSM; ctx.strokeStyle='#7fe9ff'; ctx.lineWidth=1.2;
    for(const p of o.buildings){ path(p); ctx.closePath(); ctx.stroke(); } }
 if(st.osmRail){ ctx.globalAlpha=st.opOSM; ctx.strokeStyle='#ff7be0'; ctx.lineWidth=1.6; ctx.setLineDash([7,4]);
    for(const p of (o.rail||[])){ path(p); ctx.stroke(); } ctx.setLineDash([]); }
 if(st.osmR){ ctx.globalAlpha=st.opOSM; ctx.strokeStyle='#ffe14d'; ctx.lineWidth=1.7;
    for(const p of o.roads){ path(p); ctx.stroke(); } }
 ctx.restore(); ctx.globalAlpha=1;
}
// nudge
function nudge(dx,dy){st.nx+=dx;st.ny+=dy;readout();draw();}
const STEP=HRGSD;
document.getElementById('nU').onclick=()=>nudge(0,STEP);
document.getElementById('nD').onclick=()=>nudge(0,-STEP);
document.getElementById('nL').onclick=()=>nudge(-STEP,0);
document.getElementById('nR').onclick=()=>nudge(STEP,0);
document.getElementById('nReset').onclick=()=>{st.nx=0;st.ny=0;readout();draw();};
addEventListener('keydown',e=>{const s=e.shiftKey?5*STEP:STEP;
 if(e.key==='ArrowUp'){nudge(0,s);e.preventDefault();} if(e.key==='ArrowDown'){nudge(0,-s);e.preventDefault();}
 if(e.key==='ArrowLeft'){nudge(-s,0);e.preventDefault();} if(e.key==='ArrowRight'){nudge(s,0);e.preventDefault();}});
// layers
opS2.oninput=e=>{st.opS2=+e.target.value;draw();}; opDOF.oninput=e=>{st.opDOF=+e.target.value;draw();};
opEdge.oninput=e=>{st.opEdge=+e.target.value;draw();};
smooth.onclick=()=>{st.smooth=!st.smooth;smooth.textContent=st.smooth?'bilinear':'nearest';smooth.classList.toggle('on',st.smooth);draw();};
// OSM truth layer
opOSM.oninput=e=>{st.opOSM=+e.target.value;draw();};
osmR.onclick=()=>{st.osmR=!st.osmR;osmR.classList.toggle('on',st.osmR);draw();};
osmRail.onclick=()=>{st.osmRail=!st.osmRail;osmRail.classList.toggle('on',st.osmRail);draw();};
osmB.onclick=()=>{st.osmB=!st.osmB;osmB.classList.toggle('on',st.osmB);draw();};
osmW.onclick=()=>{st.osmW=!st.osmW;osmW.classList.toggle('on',st.osmW);draw();};
// modes
document.querySelectorAll('.modeb').forEach(b=>b.onclick=()=>{
 st.mode=b.dataset.m; document.querySelectorAll('.modeb').forEach(x=>x.classList.toggle('on',x===b));
 document.getElementById('swipeRow').style.display=st.mode==='swipe'?'flex':'none';
 document.getElementById('blinkRow').style.display=st.mode==='blink'?'flex':'none';
 if(blinkTimer){clearInterval(blinkTimer);blinkTimer=null;}
 if(st.mode==='blink'){blinkTimer=setInterval(()=>{st.blinkOn=!st.blinkOn;draw();},500/st.blinkHz);}
 draw();
});
document.getElementById('swipeSide').onclick=()=>{st.swipeSide=st.swipeSide==='s2left'?'dofleft':'s2left';
 document.getElementById('swipeSide').textContent=st.swipeSide==='s2left'?'S2 left / DOF right':'DOF left / S2 right';draw();};
blinkHz.oninput=e=>{st.blinkHz=+e.target.value;document.getElementById('blinkHzv').textContent=st.blinkHz;
 if(blinkTimer){clearInterval(blinkTimer);blinkTimer=setInterval(()=>{st.blinkOn=!st.blinkOn;draw();},500/st.blinkHz);}};
// view
zin.onclick=()=>{st.zoom*=1.3;draw();}; zout.onclick=()=>{st.zoom/=1.3;draw();}; vReset.onclick=()=>{resetView();draw();};
cv.onwheel=e=>{e.preventDefault();const f=e.deltaY<0?1.12:1/1.12;
 const mx=e.offsetX,my=e.offsetY; st.panX=mx-(mx-st.panX)*f; st.panY=my-(my-st.panY)*f; st.zoom*=f; draw();};
// drag: pan / nudge(shift) / swipe-divider
let drag=null;
cv.onmousedown=e=>{drag={x:e.offsetX,y:e.offsetY,sh:e.shiftKey};cv.style.cursor='grabbing';};
addEventListener('mousemove',e=>{ if(!drag)return; const mx=e.offsetX??0,my=e.offsetY??0;
 const dx=e.movementX, dy=e.movementY;
 if(st.mode==='swipe'){ const r=cv.getBoundingClientRect(); st.swipePos=Math.max(0,Math.min(1,(e.clientX-r.left)/W)); }
 else if(drag.sh){ st.nx+=dx*MPP/eff(); st.ny-=dy*MPP/eff(); readout(); }
 else { st.panX+=dx; st.panY+=dy; }
 draw(); });
addEventListener('mouseup',()=>{drag=null;cv.style.cursor='grab';});
fillSelect(); load(0);
</script></body></html>"""


if __name__ == "__main__":
    main()
