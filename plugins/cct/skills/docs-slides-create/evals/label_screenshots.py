#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy>=1.26", "pillow>=10"]
# ///
# Usage: uv run label_screenshots.py <video> <screenshot-dir> --url URL --out cases/<name>.json
#        [--crop X,Y,W]   (video area inside the screenshots; default: fitted)
# Turns a person's manual screenshots of a talk into an eval case: the second in the video
# each screenshot shows. Commit the case, never the screenshots.
import argparse
import json
from pathlib import Path

import numpy as np
from common import ex
from PIL import Image

ap = argparse.ArgumentParser()
ap.add_argument("video")
ap.add_argument("shots")
ap.add_argument("--url", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--crop", help="x,y,width of the video inside each screenshot")
a = ap.parse_args()
video = Path(a.video)
mask = ex.volatile_mask(video)
coarse = list(ex.frames(video, fps=2))
paths = sorted(Path(a.shots).glob("*.png"))


def load(p: Path, x: int, y: int, w: int) -> np.ndarray:
    img = Image.open(p).convert("L").crop((x, y, x + w, y + round(w * 9 / 16)))
    return np.asarray(img.resize((ex.W, ex.H), Image.BILINEAR), np.uint8)


def score(a_: np.ndarray, b: np.ndarray) -> float:
    """Mean of the 90% best-matching watched cells: a player bar or caption may cover some."""
    cells = np.sort(ex.blocks(a_, b)[~mask])
    return float(cells[: int(len(cells) * 0.9)].mean())


if a.crop:
    x, y, w = map(int, a.crop.split(","))
else:  # fit the crop on the first screenshot against its best coarse frame
    first = Image.open(paths[0])
    best = (1e9, 0, 0, first.width)
    g0 = load(paths[0], 0, 0, first.width)
    t0 = min(coarse, key=lambda tf: score(g0, tf[1]))[0]
    ref = dict(coarse)[t0]
    for w_ in range(first.width - 40, first.width + 1, 2):
        for x_ in range(0, 24, 2):
            for y_ in range(-12, 13, 2):
                d = score(load(paths[0], x_, y_, w_), ref)
                if d < best[0]:
                    best = (d, x_, y_, w_)
    _, x, y, w = best
    print(f"crop x={x} y={y} w={w}")

truth = []
for p in paths:
    g = load(p, x, y, w)
    t = min(coarse, key=lambda tf: score(g, tf[1]))[0]
    fine = list(ex.frames(video, fps=15, start=max(0.0, t - 1.5), length=3))
    t, f = min(fine, key=lambda tf: score(g, tf[1]))
    truth.append({"t": round(t, 2), "fit": round(score(g, f), 2), "shot": p.name})
    print(f"{t:7.2f}s fit={truth[-1]['fit']:5.2f} {p.name}")
truth.sort(key=lambda r: r["t"])
Path(a.out).write_text(json.dumps({"url": a.url, "crop": [x, y, w], "truth": truth}, indent=1))
