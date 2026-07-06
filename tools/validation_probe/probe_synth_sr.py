"""
tools/validation_probe/probe_synth_sr.py — lightweight learnability VALIDATION probe (NOT training dev)
========================================================================================================
VALIDATION ONLY. A tiny ×4 SR refiner trained for a few hundred steps to answer ONE corpus-QC question:
is `lr_synth` usable as pixel-faithful supervision, and is real `lr_coreg` (mis-aligned) unusable for
pixel supervision? It is NOT a benchmark, NOT a model, and NOT part of corpus generation — it is the
corpus-side analogue of validate_sen2naip.py (does the corpus support the intended learning?).

Self-contained: reads the corpus directly, imports nothing from the modelling repo. Eval is always on
ALIGNED synth val controls (true SR fidelity); coreg val is reported as the real-domain reference.

    source scripts/_env.sh
    python -m tools.validation_probe.probe_synth_sr --arms A B C --steps 400 --train_tiles 120
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
from pathlib import Path

import numpy as np

log = logging.getLogger("probe_synth_sr")
CORPUS = "data/sat_data/slovenia_corpus"
SR = 4


def _names(corpus, split):
    rows = list(csv.DictReader(open(corpus / "manifest.csv")))
    return [r["name"] for r in rows if r.get("split") == split
            and r.get("misreg_flag") != "True" and r.get("quarantine") != "True"]


def _control(lr_refl, torch, F):
    """Decoupled control builder (bicubic ×4 → [-1,1]); identical transform across all arms, so the
    A/B/C comparison is fair. Simpler than the modelling repo's gamma control on purpose (no model dep)."""
    up = F.interpolate(lr_refl.unsqueeze(0), scale_factor=SR, mode="bicubic",
                       align_corners=False).squeeze(0)
    return (up.clamp(0, 1) * 2 - 1)


def _load(corpus, name, torch, F):
    z = np.load(corpus / "pairs" / f"{name}.npz", allow_pickle=True)
    hr = torch.from_numpy(z["hr_2.5"].astype(np.float32))
    tgt = hr * 2 - 1
    cor = _control(torch.from_numpy(z["lr_coreg"].astype(np.float32)), torch, F)
    sp = corpus / "pairs" / f"{name}.synth.npz"
    syn = None
    if sp.exists():
        syn = _control(torch.from_numpy(np.load(sp, allow_pickle=True)["lr_synth"].astype(np.float32)),
                       torch, F)
    return tgt, cor, syn


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=CORPUS)
    ap.add_argument("--arms", nargs="+", default=["A", "B", "C"], choices=["A", "B", "C"])
    ap.add_argument("--steps", type=int, default=400)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--train_tiles", type=int, default=120)
    ap.add_argument("--val_tiles", type=int, default=72)
    ap.add_argument("--synth_prob", type=float, default=0.7)
    ap.add_argument("--real_pixel_loss_weight", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="reports/probe_synth_sr.json")
    a = ap.parse_args()

    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    corpus = Path(a.corpus)

    def preload(names):
        out = []
        for n in names:
            try:
                tgt, cor, syn = _load(corpus, n, torch, F)
                if syn is not None:
                    out.append((tgt, cor, syn))
            except Exception as e:
                log.warning("skip %s (%s)", n, repr(e)[:80])
        return out
    train = preload(_names(corpus, "train")[:a.train_tiles])
    val = preload(_names(corpus, "val")[:a.val_tiles])
    log.info("usable: %d train, %d val (device=%s)", len(train), len(val), dev)

    class TinySR(nn.Module):
        def __init__(s, ch=64, nb=4):
            super().__init__()
            s.head = nn.Conv2d(3, ch, 3, padding=1)
            s.body = nn.ModuleList([nn.Conv2d(ch, ch, 3, padding=1) for _ in range(nb)])
            s.tail = nn.Conv2d(ch, 3, 3, padding=1)

        def forward(s, x):
            h = F.relu(s.head(x))
            for c in s.body:
                h = h + F.relu(c(h))
            return (x + torch.tanh(s.tail(h))).clamp(-1, 1)

    def psnr_mse(net, ctrls, tgts, identity=False, bs=4):
        tl1 = tse = 0.0; n = 0
        with torch.no_grad():
            for i in range(0, len(ctrls), bs):
                x = torch.stack(ctrls[i:i + bs]).to(dev); y = torch.stack(tgts[i:i + bs]).to(dev)
                p = x if identity else net(x)
                tl1 += float((p - y).abs().sum()); tse += float(((p - y) ** 2).sum()); n += y.numel()
        mse = tse / n
        return tl1 / n, (99.0 if mse <= 1e-10 else 10.0 * np.log10(4.0 / mse))

    results = {}
    vt = [t for t, _, _ in val]; vco = [c for _, c, _ in val]; vsy = [s for _, _, s in val]
    for arm in a.arms:
        torch.manual_seed(a.seed); rng = np.random.default_rng(a.seed)
        net = TinySR().to(dev); opt = torch.optim.Adam(net.parameters(), lr=2e-3)
        tg = [t for t, _, _ in train]; co = [c for _, c, _ in train]; sy = [s for _, _, s in train]
        for step in range(a.steps):
            idx = rng.choice(len(train), a.batch)
            y = torch.stack([tg[i] for i in idx]).to(dev)
            if arm == "A":
                x = torch.stack([co[i] for i in idx]).to(dev); pf = torch.zeros(a.batch, device=dev)
            elif arm == "B":
                x = torch.stack([sy[i] for i in idx]).to(dev); pf = torch.ones(a.batch, device=dev)
            else:
                us = rng.random(a.batch) < a.synth_prob
                x = torch.stack([(sy[i] if u else co[i]) for i, u in zip(idx, us)]).to(dev)
                pf = torch.from_numpy(us.astype(np.float32)).to(dev)
            l1 = (net(x) - y).abs().flatten(1).mean(1)
            w = pf + (1 - pf) * a.real_pixel_loss_weight
            loss = (w * l1).sum() / w.sum().clamp_min(1e-8)
            opt.zero_grad(set_to_none=True); loss.backward(); opt.step()
        net.eval()
        sl1, sps = psnr_mse(net, vsy, vt); cl1, cps = psnr_mse(net, vco, vt)
        results[arm] = {"val_synth_L1": sl1, "val_synth_PSNR": sps,
                        "val_coreg_L1": cl1, "val_coreg_PSNR": cps}
        log.info("arm %s: val_synth L1=%.4f PSNR=%.2f | val_coreg PSNR=%.2f", arm, sl1, sps, cps)
    il1, ips = psnr_mse(None, vsy, vt, identity=True)
    results["identity"] = {"val_synth_L1": il1, "val_synth_PSNR": ips}

    print("\n===== VALIDATION PROBE (eval on aligned synth val = true SR fidelity; NOT a benchmark) =====")
    print(f"  identity (upsampled LR): L1={il1:.4f} PSNR={ips:.2f}")
    for arm in a.arms:
        r = results[arm]
        print(f"  arm {arm}: val_synth L1={r['val_synth_L1']:.4f} PSNR={r['val_synth_PSNR']:.2f} | "
              f"val_coreg PSNR={r['val_coreg_PSNR']:.2f}")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(results, indent=2))
    print(f"\nwrote {a.out}  (VALIDATION artefact — see ../../docs/plans/slovenia_synthetic_lr_v5.md)")


if __name__ == "__main__":
    main()
