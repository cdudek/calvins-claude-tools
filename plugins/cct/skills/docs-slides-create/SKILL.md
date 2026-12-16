---
name: docs-slides-create
description: Pulls every slide out of a YouTube talk or a local video, each build step and chapter card included, and saves them as a searchable PDF plus a Markdown index with timestamps and slide text. No LLM and no API key, only free tools (yt-dlp, ffmpeg, tesseract OCR, frame differencing). Use when the user says "extract the slides", "get the slides from this video", "slides as PDF", "save the slides from this talk", "screenshot every slide", "keyframes", "slide deck from YouTube", or shares a video URL and wants its slides next to the transcript.
allowed-tools: "Bash(uv run *) Bash(brew install *) Bash(open *)"
user_invocable: true
---

# YouTube slides to PDF

One script, no model. It finds every visual state of the slide, the way a person pressing
screenshot on each new slide would, and writes them into one PDF.

## Prerequisites

| Tool | Check | Install |
|---|---|---|
| uv | `uv --version` | `brew install uv` |
| ffmpeg | `ffmpeg -version` | `brew install ffmpeg` |
| tesseract | `tesseract --version` | `brew install tesseract` (German: `brew install tesseract-lang`) |

yt-dlp needs no install: the script runs the newest one through `uvx`, because an old yt-dlp
gets HTTP 403 from YouTube.

## Run

```bash
uv run <skill-dir>/scripts/extract_slides.py "<youtube-url or video file>"
```

It writes one folder, `~/Downloads/<yyyy-mm-dd>-youtube-<title>/` (today's date, the video
title as a slug; a local file gives `-video-<file name>`). Inside:

- **`<same name>.pdf`:** one page per slide state, with an OCR text layer.
- **`slides.md`:** per page the timestamp linked to that moment, the image and its text.
- **`manifest.json`:** the timestamps, scored by the eval.
- **`slides/`:** the images at source resolution, up to 1080p.

`--out <dir>` puts the folder elsewhere. `--pdf-only` writes just the named PDF, and the images
are deleted with the rest of the temp files. The downloaded video is always temporary unless
`--keep-video`. `--lang deu` or `eng+deu` for German slides. A 12-minute talk takes about a
minute. Then `open` the PDF and tell the user the path and the page count.

## How it decides what a page is

1. **Speaker cam masked:** grid cells that move in most frames (a speaker cam, live
   footage) are ignored, plus their busy neighbours.
2. **Slide region learned:** the cells that change together in big transitions form the
   slide. A notes panel, header or caption beside it does not start a page. Its bottom row
   counts as the caption strip, where quote boxes slide in.
3. **New page:** the slide region changes, and not just by filling empty cells. A highlighted
   pyramid layer is a new page; a bullet appearing on empty space merges into the same page.
4. **Fullest frame:** each page shows the still frame of its slide with the most content,
   so the notes panel and captions are as complete as they get.
5. **Chapter cards:** a title held steady over moving footage counts as a page; a card whose
   text grows (a checklist) keeps only its full version.
6. **No repeats:** a page that an earlier page already shows completely is dropped.

## Evals

`evals/run_eval.py` scores the extractor against people's own manual screenshots. Run it
after any change to the thresholds:

```bash
cd <skill-dir>/evals && uv run run_eval.py
```

- **Case:** `evals/cases/*.json` hold a video URL and the seconds a person took a
  screenshot, never the screenshots themselves.
- **Recall:** a screenshot is found when one page shows everything it shows on the slide.
  Whole-frame recall, notes panel included, is printed for information only.
- **Bar:** recall at least 0.95 and at most 1.5 pages per screenshot (set per case).
- **Baseline:** the 12-minute talk case scores recall 1.00 at 1.45 pages per screenshot.
  Halving the pages drops recall to about 0.5, so the check discriminates.
- **New case:** take screenshots while watching a talk, then
  `uv run label_screenshots.py <video> <screenshot-dir> --url <url> --out cases/<name>.json`.

## Limits

- Live demos and screen recordings without still frames yield few pages.
- A change confined to the slide's bottom row (inside the caption strip) does not start a page.
- Title cards are found by bright text over moving footage; dark text on moving video is missed.
