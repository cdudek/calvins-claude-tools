"""Helpers shared by the eval scripts: the extractor's own frame code, plus one-frame grabs."""
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import extract_slides as ex  # noqa: E402


def grab(video: Path, t: float) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
         "-vf", f"scale={ex.W}:{ex.H},format=gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True).stdout
    return np.frombuffer(raw[: ex.W * ex.H], np.uint8).reshape(ex.H, ex.W)


def cached_video(url: str, cache: Path) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    hit = list(cache.glob("video.*"))
    return hit[0] if hit else ex.download(url, cache)[0]
