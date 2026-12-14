"""The style snapshot: what a page really renders, mapped to the repo's design tokens.

`collect` drives the page the builder already has open (agent-browser `eval` of one fixed script),
`tokens` reads the repo's CSS custom properties, `catalogue` its copy catalogue. Findings are
values with no token and visible texts missing from the catalogue; stdlib only.

Tokens: `--name: value;` in *.css/*.scss under the repo (colours hex/rgb/hsl, lengths px/rem).
Catalogue: messages/*.json, locales/**.json, i18n/**.json, and copy/messages/strings .ts/.js files
(every quoted string); no catalogue means no text findings.
"""

from __future__ import annotations

import colorsys
import json
import re
import subprocess
from pathlib import Path

from factory_engine.stepkit import proof

SKIP_DIRS = {"node_modules", ".git", ".worktrees", "dist", "build", ".next", ".venv", "evidence"}
PROPS = ("color", "background-color", "font-family", "font-size", "font-weight", "margin",
         "padding", "gap", "border-radius")  # fmt: skip
# findings only for these; the others are mapped when a token matches
FINDING_PROPS = ("color", "background-color", "font-size", "margin", "padding", "gap",
                 "border-radius")  # fmt: skip

SCRIPT = r"""(() => {
const P = __PROPS__;
const IMPLICIT = 'button,a[href],input,select,textarea,h1,h2,h3,h4,h5,h6,nav,main,form,'
  + 'ul>li,ol>li';
const own = e => [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ');
const out = [];
let i = 0;
for (const e of document.querySelectorAll('*')) {
  const tag = e.tagName.toLowerCase();
  const role = e.getAttribute('role') || (e.matches(IMPLICIT) ? tag : '');
  const id = e.getAttribute('data-testid') || '';
  if (!role && !id) continue;
  let text = own(e).replace(/\s+/g, ' ').trim();
  if (!text && /^(button|a|h[1-6])$/.test(tag)) {
    text = (e.innerText || '').replace(/\s+/g, ' ').trim();
  }
  text = text.slice(0, 120);
  const name = e.getAttribute('aria-label') || text || e.getAttribute('placeholder')
    || e.value || '';
  const cs = getComputedStyle(e), style = {};
  for (const p of P) style[p] = cs.getPropertyValue(p);
  out.push({index: i++, role: role || 'testid', testid: id, name: String(name).slice(0, 120),
    text, style});
}
return JSON.stringify(out);
})()""".replace("__PROPS__", json.dumps(PROPS))


def decode(raw: str) -> object:
    """The driver's stdout: the last non-empty line, JSON-decoded until it is no longer a string."""
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("the driver printed nothing")
    val: object = lines[-1]
    for _ in range(3):
        if not isinstance(val, str):
            break
        val = json.loads(val)
    return val


def normalize_color(v: str) -> str:
    """hex, rgb(a) and hsl(a) as `rgb(r, g, b)` (`rgba(r, g, b, a)` below full opacity)."""
    v = v.strip().lower()
    m = re.fullmatch(r"#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", v)
    if m:
        h = m[1] if len(m[1]) > 4 else "".join(c * 2 for c in m[1])
        r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return _rgb(r, g, b, a)
    m = re.fullmatch(r"(rgba?|hsla?)\(([^)]*)\)", v)
    if not m:
        return v
    nums = re.findall(r"-?\d*\.?\d+%?", m[2])
    if len(nums) < 3:
        return v
    a = float(nums[3].rstrip("%")) / (100 if nums[3].endswith("%") else 1) if len(nums) > 3 else 1.0
    if m[1].startswith("rgb"):
        r, g, b = (round(float(n[:-1]) * 2.55 if n.endswith("%") else float(n)) for n in nums[:3])
    else:
        h, s, light = (
            float(nums[0].rstrip("%")) / 360,
            float(nums[1][:-1]) / 100,
            float(nums[2][:-1]) / 100,
        )
        r, g, b = (round(c * 255) for c in colorsys.hls_to_rgb(h % 1, light, s))
    return _rgb(r, g, b, a)


def _rgb(r: int, g: int, b: int, a: float) -> str:
    return f"rgb({r}, {g}, {b})" if a >= 1 else f"rgba({r}, {g}, {b}, {round(a, 3):g})"


def normalize_length(v: str) -> str:
    """px as `Npx`, rem (16px) converted; anything else unchanged."""
    v = v.strip().lower()
    m = re.fullmatch(r"(-?\d*\.?\d+)(px|rem)", v)
    if not m:
        return v
    return f"{float(m[1]) * (16 if m[2] == 'rem' else 1):g}px"


def norm(value: str) -> str:
    v = value.strip().lower()
    if v.startswith(("#", "rgb", "hsl")):
        return normalize_color(v)
    return " ".join(normalize_length(p) for p in v.split())


def _files(root: Path, *globs: str):  # type: ignore[no-untyped-def]
    for g in globs:
        for p in sorted(root.rglob(g)):
            if not SKIP_DIRS & set(p.relative_to(root).parts):
                yield p


def tokens(root: Path) -> dict[str, str]:
    """Normalised value -> token name; the first declaration of a value wins."""
    out: dict[str, str] = {}
    for p in _files(root, "*.css", "*.scss"):
        for name, val in re.findall(
            r"(--[\w-]+)\s*:\s*([^;}{]+?)\s*[;}]", p.read_text(errors="ignore")
        ):
            if not val.startswith("var("):
                out.setdefault(norm(val), name)
    return out


def catalogue(root: Path) -> set[str] | None:
    """Every string of the repo's copy catalogue, or None when it has none."""
    out: set[str] = set()
    found = False
    for p in _files(root, "messages/*.json", "locales/**/*.json", "i18n/**/*.json"):
        found = True
        _strings(json.loads(p.read_text(errors="ignore") or "{}"), out)
    for p in _files(
        root, "copy.ts", "copy.js", "messages.ts", "messages.js", "strings.ts", "strings.js"
    ):
        found = True
        out.update(
            a or b
            for a, b in re.findall(
                r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"", p.read_text(errors="ignore")
            )
        )
    return out if found else None


def _strings(node: object, out: set[str]) -> None:
    if isinstance(node, str):
        out.add(" ".join(node.split()))
    elif isinstance(node, dict):
        for v in node.values():
            _strings(v, out)
    elif isinstance(node, list):
        for v in node:
            _strings(v, out)


def in_catalogue(text: str, cat: set[str]) -> bool:
    if text in cat:
        return True
    if len(text) >= 120 and any(c.startswith(text) for c in cat):  # the script cut it
        return True
    # {name} / {{name}} placeholders match any text
    return any(
        "{" in c and re.fullmatch(re.sub(r"\\\{+[^}]*\\\}+", ".+?", re.escape(c)), text)
        for c in cat
    )


def _ignored(prop: str, value: str) -> bool:
    return value in ("", "0px", "normal", "auto", "inherit", "initial", "transparent", "none") or (
        prop == "background-color" and value == "rgba(0, 0, 0, 0)"
    )


def analyze(raw: list[dict], toks: dict[str, str], cat: set[str] | None) -> tuple[list, list]:  # type: ignore[type-arg]
    """The elements with a `tokens` map per property, and the findings."""
    elements, findings = [], []
    for e in raw:
        mapped: dict[str, str | list[str]] = {}
        label = f"[{e['index']}] {e['role']} {e['name'] or e['testid']!r}".strip()
        for prop, val in e["style"].items():
            parts = [norm(val)] if prop in ("color", "background-color") else norm(val).split()
            if prop == "font-family":
                parts = [norm(val)]
            if any(p in toks for p in parts):  # every component stays: its token, else its value
                mapped[prop] = (
                    toks[parts[0]] if len(parts) == 1 else [toks.get(p, p) for p in parts]
                )
            if prop in FINDING_PROPS:
                findings += [f"{label}: no token: {prop} {p}" for p in parts
                             if p not in toks and not _ignored(prop, p)]  # fmt: skip
        if (
            cat is not None
            and e["text"]
            and re.search(r"[^\W\d_]", e["text"])
            and not in_catalogue(e["text"], cat)
        ):
            findings.append(f"{label}: text not in copy catalogue: {e['text']!r}")
        elements.append({**e, "tokens": mapped})
    return elements, findings


def collect(cwd: Path, port: int, drivers: tuple[str, ...] | None = None) -> list[dict]:  # type: ignore[type-arg]
    """Run the first working driver's `eval` of SCRIPT on the page already open."""
    del port  # the driver's session holds the page; the port only identifies the app
    errs = []
    for d in drivers or proof.drivers(cwd):
        try:
            p = subprocess.run(
                [*d.split(), "eval", SCRIPT], capture_output=True, text=True, timeout=60, cwd=cwd
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            errs.append(f"{d}: {e}")
            continue
        if p.returncode == 0:
            data = decode(p.stdout)
            if isinstance(data, list):
                return data
            errs.append(f"{d}: not a list")
        else:
            errs.append(f"{d}: {(p.stderr or p.stdout).strip()[:200]}")
    raise RuntimeError("no driver read the page: " + "; ".join(errs))


def missing(evidence_dir: Path, names: list[str]) -> list[str]:
    """The names with no usable `<name>.style.json` in the evidence folder: a file that is not a
    snapshot of that name with at least one element (an empty `{}` or another screen's) is none."""
    out = []
    for n in names:
        try:
            doc = json.loads((evidence_dir / f"{n}.style.json").read_text())
        except (OSError, ValueError):
            doc = None
        if not (isinstance(doc, dict) and doc.get("name") == n and doc.get("elements")):
            out.append(n)
    return out


def snapshot(
    cwd: Path, port: int, name: str, out: Path, drivers: tuple[str, ...] | None = None,
    raw: str | None = None,
) -> str:  # fmt: skip
    """Write `<out>/<name>.style.json`; returns the one summary line. `raw` is the driver's
    output already read (piped in, for a sandbox that cannot start the driver); else the driver
    is run here."""
    data = collect(cwd, port, drivers) if raw is None else decode(raw)
    if not isinstance(data, list):
        raise ValueError("the driver output is not a list")
    elements, findings = analyze(data, tokens(cwd), catalogue(cwd))
    sha = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--short=12", "HEAD"],
                         capture_output=True, text=True).stdout.strip()  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.style.json").write_text(
        json.dumps({"name": name, "sha": sha, "elements": elements, "findings": findings}, indent=1)
    )
    return f"STYLE {name}: {len(elements)} elements, {len(findings)} findings"
