import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from factory_engine.cli import main
from factory_engine.stepkit import style

RAW = [
    {"index": 0, "role": "button", "testid": "", "name": "Save", "text": "Save",
     "style": {"color": "rgb(255, 255, 255)", "background-color": "rgb(0, 102, 204)",
               "font-family": "Inter", "font-size": "16px", "font-weight": "600",
               "margin": "0px", "padding": "8px 17px", "gap": "normal", "border-radius": "4px"}},
    {"index": 1, "role": "h1", "testid": "", "name": "Hello", "text": "Hello",
     "style": {"color": "rgb(1, 2, 3)", "background-color": "rgba(0, 0, 0, 0)",
               "font-family": "Inter", "font-size": "32px", "font-weight": "700",
               "margin": "0px", "padding": "0px", "gap": "normal", "border-radius": "0px"}},
]  # fmt: skip


def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.css").write_text(
        ":root { --brand: #0066cc; --white: #fff; --text-md: 1rem; --space-2: 0.5rem;"
        " --radius: 4px; --accent: hsl(0, 100%, 50%); }"
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.css").write_text(":root{--junk:#123456;}")
    (tmp_path / "messages").mkdir()
    (tmp_path / "messages" / "en.json").write_text(json.dumps({"a": {"save": "Save"}}))
    return tmp_path


def test_normalise():
    assert style.normalize_color("#fff") == "rgb(255, 255, 255)"
    assert style.normalize_color("#0066CC") == "rgb(0, 102, 204)"
    assert style.normalize_color("rgb(0,102,204)") == "rgb(0, 102, 204)"
    assert style.normalize_color("hsl(0, 100%, 50%)") == "rgb(255, 0, 0)"
    assert style.normalize_color("rgba(0, 0, 0, 0.5)") == "rgba(0, 0, 0, 0.5)"
    assert style.normalize_length("1rem") == "16px"
    assert style.normalize_length("0.5rem") == "8px"
    assert style.norm("8px 1rem") == "8px 16px"


def test_tokens_and_findings(tmp_path):
    root = repo(tmp_path)
    toks = style.tokens(root)
    assert toks["rgb(0, 102, 204)"] == "--brand" and toks["16px"] == "--text-md"
    assert "rgb(18, 52, 86)" not in toks  # node_modules skipped
    els, findings = style.analyze(RAW, toks, style.catalogue(root))
    assert els[0]["tokens"]["background-color"] == "--brand"
    assert (
        els[0]["tokens"]["padding"] == ["--space-2"] or "--space-2" in els[0]["tokens"]["padding"]
    )
    assert any("no token: padding 17px" in f for f in findings)
    assert any("no token: color rgb(1, 2, 3)" in f for f in findings)
    assert any("no token: font-size 32px" in f for f in findings)
    assert any("text not in copy catalogue: 'Hello'" in f for f in findings)
    assert not any(
        " 0px" in f or "rgba(0, 0, 0, 0)" in f or "catalogue: 'Save'" in f for f in findings
    )


def test_catalogue_variants(tmp_path):
    assert style.catalogue(tmp_path) is None
    (tmp_path / "copy.ts").write_text("export const c = { a: 'Hi {name}', b: \"Bye\" }")
    cat = style.catalogue(tmp_path)
    assert cat is not None and style.in_catalogue("Hi Ann", cat) and style.in_catalogue("Bye", cat)
    assert not style.in_catalogue("Nope", cat)
    assert style.analyze(RAW, {}, None)[1]  # no catalogue: tokens still reported, no text findings
    assert not any("catalogue" in f for f in style.analyze(RAW, {}, None)[1])


def test_decode():
    inner = json.dumps([{"a": 1}])
    assert style.decode(f"warn\n{json.dumps(inner)}\n\n") == [{"a": 1}]
    assert style.decode(inner + "\n") == [{"a": 1}]
    with pytest.raises(ValueError):
        style.decode("\n")


def test_missing(tmp_path):
    ok = {"name": "home-default", "elements": [{"index": 0, "role": "button"}]}
    (tmp_path / "home-default.style.json").write_text(json.dumps(ok))
    assert style.missing(tmp_path, ["home-default", "home-error"]) == ["home-error"]
    (tmp_path / "home-error.style.json").write_text("{}")  # empty, or another name: not a snapshot
    assert style.missing(tmp_path, ["home-error"]) == ["home-error"]
    (tmp_path / "home-error.style.json").write_text(json.dumps({**ok, "name": "home-default"}))
    assert style.missing(tmp_path, ["home-error"]) == ["home-error"]


class _Tty:
    def isatty(self):
        return True


def test_end_to_end_fake_driver(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", _Tty())  # a TTY: the driver is spawned here (the fallback)
    root = repo(tmp_path / "repo")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    canned = tmp_path / "canned.txt"
    canned.write_text(json.dumps(json.dumps(RAW)) + "\n")
    drv = bindir / "agent-browser"
    drv.write_text(f'#!/bin/sh\n[ "$1" = eval ] || exit 3\necho noise\ncat {canned}\n')
    drv.chmod(drv.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    out = tmp_path / "ev"
    monkeypatch.setenv("FACTORY_EVIDENCE_DIR", str(out))
    rc = main(["style", "--port", "1234", "--name", "home-default", "--cwd", str(root)])
    assert rc == 0
    line = capsys.readouterr().out.strip()
    assert line.startswith("STYLE home-default: 2 elements, ") and line.endswith(" findings")
    data = json.loads((out / "home-default.style.json").read_text())
    assert set(data) == {"name", "sha", "elements", "findings"} and len(data["elements"]) == 2
    assert style.missing(out, ["home-default"]) == []


def test_piped_driver_output_and_script(tmp_path, monkeypatch, capsys):
    import io

    root = repo(tmp_path / "repo")
    assert main(["style", "--script"]) == 0
    assert capsys.readouterr().out.strip() == style.SCRIPT.strip()
    monkeypatch.setattr("sys.stdin", io.StringIO("noise\n" + json.dumps(json.dumps(RAW)) + "\n"))
    out = tmp_path / "ev"
    rc = main(["style", "--name", "home-default", "--cwd", str(root), "--out", str(out)])
    assert rc == 0 and style.missing(out, ["home-default"]) == []
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["style", "--name", "x", "--cwd", str(root), "--out", str(out)]) == 1
    assert "STYLE FAIL" in capsys.readouterr().out


def test_driver_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", _Tty())
    monkeypatch.setenv("PATH", str(tmp_path))
    rc = main(
        ["style", "--port", "1", "--name", "x", "--cwd", str(tmp_path), "--out", str(tmp_path)]
    )
    assert rc == 1 and "STYLE FAIL" in capsys.readouterr().out


def test_multi_value_property_keeps_every_component(tmp_path):
    from factory_engine.stepkit import baseline

    toks = style.tokens(repo(tmp_path))

    def view(pad):
        raw = [{**RAW[0], "style": {"padding": pad}}]
        els, _ = style.analyze(raw, toks, None)
        return baseline.normalized({"name": "s", "elements": els})

    assert view("8px 11px") != view("8px 17px")
    assert view("8px 11px")["elements"][0]["styles"]["padding"] == ["--space-2", "11px"]
