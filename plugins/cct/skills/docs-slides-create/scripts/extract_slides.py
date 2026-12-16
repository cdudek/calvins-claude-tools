#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy>=1.26", "pillow>=10"]
# ///
# Usage: uv run extract_slides.py <youtube-url | video file> [--out DIR] [--lang eng] [--pdf-only]
# Pulls every distinct visual state of a talk video (slides, each build step, each new
# overlay line, chapter cards) into a searchable PDF. No LLM: frame differencing on a
# block grid, with the always-moving regions (a speaker cam) masked out, then tesseract.
# Writes the folder DIR/<yyyy-mm-dd>-youtube-<title>/ (DIR defaults to ~/Downloads), holding:
#   <same name>.pdf one page per state, OCR text layer
#   slides.md       per page: timestamp link, image, OCR text
#   manifest.json   the timestamps, read by evals/run_eval.py --manifest
#   slides/         the page images at source resolution
# With --pdf-only just DIR/<name>.pdf; the images then stay in a temp folder and are deleted.
# The downloaded video is always temporary unless --keep-video.
# Needs ffmpeg, tesseract and uv. yt-dlp runs through uvx so it is always current
# (an old yt-dlp gets HTTP 403 from YouTube).
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import date
from pathlib import Path

import numpy as np

W, H, BLOCK = 480, 270, 30  # analysis frame and grid: 16 x 9 blocks
FPS = 4  # analysis frames per second
NOISE = 3.0  # block change below this is compression noise (0-255 scale)
STATE = 6.0  # block change above this makes a new visual state
VOLATILE = 0.35  # a block moving in this share of frames is a speaker cam: masked
EMPTY = 8.0  # a cell with less brightness spread than this holds no content
MIN_STABLE = 0.75  # seconds a state must hold still
MIN_SCENE = 1.5  # seconds of motion with a fixed text overlay that count as a card


def run(cmd: list[str]) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def download(url: str, work: Path) -> tuple[Path, str, str]:
    ytdlp = ["uvx", "--from", "yt-dlp[default]", "yt-dlp", "-q", "--no-warnings", "--no-playlist"]
    meta = json.loads(run(ytdlp + ["-J", url]))
    run(ytdlp + ["-f", "bv*[height<=1080][vcodec^=avc1]/bv*[height<=1080]/b[height<=1080]",
                 "-o", str(work / "video.%(ext)s"), url])
    return next(work.glob("video.*")), meta.get("title") or "video", meta.get("webpage_url") or url


def frames(video: Path, fps: float = FPS, start: float = 0, length: float = 0):
    """Yield (seconds, gray uint8 HxW) frames, streamed so long talks fit in memory."""
    cmd = ["ffmpeg", "-loglevel", "error"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(video)]
    if length:
        cmd += ["-t", str(length)]
    cmd += ["-vf", f"fps={fps},scale={W}:{H},format=gray", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    n = 0
    while chunk := proc.stdout.read(W * H):
        if len(chunk) < W * H:
            break
        yield start + n / fps, np.frombuffer(chunk, np.uint8).reshape(H, W)
        n += 1
    proc.wait()


def blocks(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Mean absolute difference per BLOCK x BLOCK cell."""
    d = np.abs(a.astype(np.int16) - b.astype(np.int16)).astype(np.float32)
    return d.reshape(H // BLOCK, BLOCK, W // BLOCK, BLOCK).mean(axis=(1, 3))


def volatile_mask(video: Path) -> np.ndarray:
    """True for cells that move most of the time (speaker cam, live video): ignored.
    Core cells move in VOLATILE of frames; the mask then grows into neighbours that move
    clearly more than a typical cell, so a cam's edges (hair, shoulders) are covered too."""
    moving, count, prev = None, 0, None
    for _, f in frames(video, fps=2):
        if prev is not None:
            m = blocks(f, prev) > NOISE
            moving = m.astype(np.int32) if moving is None else moving + m
            count += 1
        prev = f
    share = moving / max(count, 1)
    mask = share > VOLATILE
    busy = share > 1.5 * np.median(share)
    for _ in range(2):
        grown = mask.copy()
        grown[1:] |= mask[:-1]
        grown[:-1] |= mask[1:]
        grown[:, 1:] |= mask[:, :-1]
        grown[:, :-1] |= mask[:, 1:]
        mask |= grown & busy
    return mask


def slide_region(video: Path, mask: np.ndarray) -> np.ndarray:
    """Cells of the slide itself: the bounding box of the cells that change together in big
    transitions. A notes panel, a header or a caption bar changes less often and stays out.
    A full-screen slide video gets (almost) the whole frame."""
    hits, big, ref, prev = np.zeros(mask.shape), 0, None, None
    for _, f in frames(video, fps=2):
        if prev is not None and distance(f, prev, mask) < NOISE:
            changed = (blocks(f, ref) > STATE) & ~mask if ref is not None else None
            if changed is not None and changed.sum() > 0.3 * (~mask).sum():
                hits += changed
                big += 1
            if ref is None or changed.any():
                ref = f
        prev = f
    if big < 3:
        region = ~mask
    else:
        rows, cols = np.nonzero(hits / big >= 0.5)
        region = np.zeros_like(mask)
        region[rows.min():rows.max() + 1, cols.min():cols.max() + 1] = True
    rows = np.nonzero(region.any(axis=1))[0]
    region[rows.max()] = False  # lower third: captions and quote boxes slide in here
    return region & ~mask


def distance(a: np.ndarray, b: np.ndarray, mask: np.ndarray) -> float:
    """Largest change in any watched cell: one new bullet line is enough to count."""
    return float(blocks(a, b)[~mask].max())


def ink(f: np.ndarray) -> np.ndarray:
    """Spread of brightness per cell: an empty cell is flat, text or drawing is not."""
    return f.reshape(H // BLOCK, BLOCK, W // BLOCK, BLOCK).std(axis=(1, 3))


def covers(page: np.ndarray, shot: np.ndarray, cells: np.ndarray) -> bool:
    """True when `page` shows everything `shot` shows in `cells`: each cell is the same, or
    was empty in `shot` and got filled (a build step: a new bullet, a note, a quote box)."""
    changed = (blocks(page, shot) > STATE) & cells
    return bool((ink(shot)[changed] < EMPTY).all())


def glyphs(f: np.ndarray) -> np.ndarray:
    """Bright pixels on a sharp edge: the outline of light text, not a flat white area."""
    g = f.astype(np.int16)
    edge = np.zeros_like(g)
    edge[:, 1:] = np.abs(g[:, 1:] - g[:, :-1])
    edge[1:, :] = np.maximum(edge[1:, :], np.abs(g[1:, :] - g[:-1, :]))
    return (g > 200) & (edge > 60)


def contains(a: np.ndarray, b: np.ndarray) -> bool:
    """True when title card `a` shows all of card `b`'s text (a checklist that grew)."""
    pb = glyphs(b)
    return pb.sum() > W * H * 0.002 and float((glyphs(a) & pb).sum() / pb.sum()) > 0.8


def overlay(a: np.ndarray, b: np.ndarray) -> float:
    """Share of light-text outline two frames have in common: a title held on moving video."""
    pa, pb = glyphs(a), glyphs(b)
    union = (pa | pb).sum()
    return float((pa & pb).sum() / union) if union > W * H * 0.002 else 0.0


def states(video: Path, mask: np.ndarray, region: np.ndarray) -> list[float]:
    """Seconds of one page per slide state, in order. A new page starts when the slide
    region changes in a way that is not a build step (only adding content). Each page is the
    fullest still frame of its slide: the most notes, the caption if one shows."""
    kept: list[tuple[float, np.ndarray]] = []
    prev = card = ref = None
    best: tuple[float, np.ndarray] | None = None
    stills = 0
    card_since = 0.0
    card_best = None

    def fullness(f: np.ndarray) -> float:
        return float(ink(f)[~mask].sum())

    def keep(t: float, f: np.ndarray, card: bool = False) -> None:
        if any(covers(k, f, region) for _, k in kept):
            return  # an earlier page already shows this slide
        if card and kept and contains(f, kept[-1][1]):
            kept[-1] = (kept[-1][0], f)  # the card grew: show the full version
            return
        kept.append((t, f))

    def close() -> None:
        if best is not None and stills * (1 / FPS) >= MIN_STABLE:
            keep(*best)

    for t, f in frames(video):
        still = prev is not None and distance(f, prev, mask) < NOISE
        if still:
            if card_best is not None:
                keep(*card_best, card=True)  # a title held over moving footage
            card = card_best = None
            if ref is not None and (covers(f, ref, region) or covers(ref, f, region)):
                if covers(f, ref, region):
                    ref = f  # the slide grew a build step
                if fullness(f) >= fullness(best[1]):
                    best = (t, f)
                stills += 1
            else:
                close()
                ref, best, stills = f, (t, f), 1
        elif prev is not None:
            if card is not None and overlay(f, card) > 0.6:
                if t - card_since >= MIN_SCENE:
                    card_best = (t, f)
            else:
                if card_best is not None:
                    keep(*card_best, card=True)
                card, card_since, card_best = f, t, None
        prev = f
    close()
    if card_best is not None:
        keep(*card_best, card=True)
    kept.sort(key=lambda k: k[0])
    return [t for t, _ in kept]


def stamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def slug(text: str) -> str:
    """'Building AI Agents: Lauren Tan!' -> 'building-ai-agents-lauren-tan'; whole words, <= 80 chars."""
    ascii_ = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    kept = ""
    for word in "".join(c if c.isalnum() else " " for c in ascii_.lower()).split():
        if len(kept) + len(word) + 1 > 80:
            break
        kept = f"{kept}-{word}" if kept else word
    return kept or ascii_.lower()[:80].strip() or "video"


def main() -> None:
    ap = argparse.ArgumentParser(description="Extract every visual state of a talk into a PDF.")
    ap.add_argument("source", help="YouTube URL or a local video file")
    ap.add_argument("--out", default="~/Downloads", help="where the output folder goes")
    ap.add_argument("--lang", default="eng", help="tesseract language(s), e.g. eng+deu")
    ap.add_argument("--pdf-only", action="store_true",
                    help="write just the PDF; images, slides.md and manifest.json are discarded")
    ap.add_argument("--keep-video", action="store_true", help="copy the downloaded video next to the PDF")
    a = ap.parse_args()

    for tool in ("ffmpeg", "tesseract", "uvx"):
        if not shutil.which(tool):
            sys.exit(f"missing {tool}: brew install {'uv' if tool == 'uvx' else tool}")

    out = Path(a.out).expanduser()
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(a.source).expanduser()
        if src.is_file():
            video, title, link = src, src.stem, ""
        else:
            video, title, link = download(a.source, Path(tmp))
        name = f"{date.today():%Y-%m-%d}-{'youtube' if link else 'video'}-{slug(title)}"
        full = not a.pdf_only
        work = out / name if full else Path(tmp) / "work"
        pdf = work / f"{name}.pdf" if full else out / f"{name}.pdf"
        (work / "slides").mkdir(parents=True, exist_ok=True)
        if a.keep_video and link:
            shutil.copy(video, pdf.with_suffix(video.suffix))
        mask = volatile_mask(video)
        region = slide_region(video, mask)
        times = states(video, mask, region)
        if not times:
            sys.exit("no stable frames found")
        images = []
        for n, t in enumerate(times, 1):
            dest = work / "slides" / f"{n:03d}-{stamp(t).replace(':', '-')}.jpg"
            run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", str(video),
                 "-frames:v", "1", "-q:v", "2", str(dest)])
            images.append(dest)

        listing = work / "list.txt"
        listing.write_text("\n".join(str(p.resolve()) for p in images) + "\n")
        run(["tesseract", str(listing), str(work / "ocr"), "-l", a.lang, "txt", "pdf"])
        out.mkdir(parents=True, exist_ok=True)
        shutil.move(work / "ocr.pdf", pdf)
        if full:
            texts = (work / "ocr.txt").read_text().split("\f")
            md = [f"# {title}", ""] + ([f"**Source:** {link}", ""] if link else [])
            sep = "&" if "?" in link else "?"
            for n, (t, img) in enumerate(zip(times, images, strict=True), 1):
                at = f"[{stamp(t)}]({link}{sep}t={int(t)}s)" if link else stamp(t)
                text = texts[n - 1].strip() if n <= len(texts) else ""
                md += [f"## {n} · {at}", "", f"![]({img.relative_to(work)})", "", text, ""]
            (work / "slides.md").write_text("\n".join(md))
            (work / "manifest.json").write_text(json.dumps(
                {"title": title, "source": link or str(a.source), "masked_cells": int(mask.sum()),
                 "slide_cells": int(region.sum()), "times": [round(t, 2) for t in times]}, indent=1))
            listing.unlink()
            (work / "ocr.txt").unlink()
    print(f"{len(times)} pages -> {pdf}")


if __name__ == "__main__":
    main()
