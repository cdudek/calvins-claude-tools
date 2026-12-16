#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy>=1.26", "pillow>=10"]
# ///
# Usage: uv run run_eval.py [cases/*.json ...] [--cache DIR] [--manifest out/manifest.json]
# Scores the extractor against people's manual screenshots. A screenshot counts as found
# when one extracted page shows everything it shows on the slide (same state, or a fuller
# build of it). Whole-frame recall, notes panel and captions included, is printed too.
# Prints per case: recall, pages, pages per screenshot, and every miss with its second.
# Exit 1 when a case misses its bar (min_recall, max_pages_ratio in the case file).
import argparse
import json
import sys
from pathlib import Path

from common import cached_video, ex, grab

ap = argparse.ArgumentParser()
ap.add_argument("cases", nargs="*")
ap.add_argument("--cache", default=str(Path.home() / ".cache" / "yt-slides-evals"))
ap.add_argument("--manifest", help="score an existing run instead of extracting again")
a = ap.parse_args()
cases = [Path(c) for c in a.cases] or sorted((Path(__file__).parent / "cases").glob("*.json"))
failed = False
for case_path in cases:
    case = json.loads(case_path.read_text())
    video = cached_video(case["url"], Path(a.cache) / case_path.stem)
    mask = ex.volatile_mask(video)
    region = ex.slide_region(video, mask)
    times = (json.loads(Path(a.manifest).read_text())["times"] if a.manifest
             else ex.states(video, mask, region))
    pages = [grab(video, t) for t in times]
    misses, full = [], 0
    for row in case["truth"]:
        f = grab(video, row["t"])
        full += any(ex.covers(p, f, ~mask) for p in pages)
        if any(ex.covers(p, f, region) for p in pages):
            continue
        moving = ex.distance(f, grab(video, row["t"] + 0.5), mask) >= ex.NOISE
        if moving and any(ex.overlay(p, f) > 0.6 for p in pages):
            continue  # a title card over moving footage: the same title counts
        near = min(range(len(pages)), key=lambda i: ex.distance(f, pages[i], mask))
        d = ex.distance(f, pages[near], mask)
        misses.append((row["t"], d, times[near]))
    n = len(case["truth"])
    recall = 1 - len(misses) / n
    ratio = len(times) / n
    ok = recall >= case.get("min_recall", 0.95) and ratio <= case.get("max_pages_ratio", 1.5)
    failed |= not ok
    print(f"{'PASS' if ok else 'FAIL'} {case_path.stem}: recall {recall:.2f} "
          f"({n - len(misses)}/{n}), pages {len(times)} ({ratio:.2f} per screenshot), "
          f"masked cells {int(mask.sum())}, slide cells {int(region.sum())}; "
          f"whole-frame recall {full / n:.2f} (notes panel and captions too)")
    for t, d, near in misses:
        print(f"  miss {ex.stamp(t)} ({t:.2f}s): nearest page {near:.2f}s, distance {d:.1f}")
sys.exit(1 if failed else 0)
