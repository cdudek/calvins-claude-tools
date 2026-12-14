import subprocess
import sys
import textwrap
import time
import urllib.request
from pathlib import Path

import pytest

from factory_engine import cli_doctor
from factory_engine.cli import main

SERVER = textwrap.dedent("""
    import http.server, sys
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(int(sys.argv[2])); self.end_headers()
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
""")


def git(cwd: Path, *a: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    git(r, "config", "user.email", "t@t")
    git(r, "config", "user.name", "t")
    (r / "a.py").write_text("x = 1\n")
    git(r, "add", ".")
    git(r, "commit", "-qm", "init")
    return r


def serve(cwd: Path, status: int = 200):
    from factory_engine.stepkit.app import free_port

    port = free_port()
    script = cwd.parent / f"srv{port}.py"
    script.write_text(SERVER)
    proc = subprocess.Popen([sys.executable, str(script), str(port), str(status)], cwd=cwd)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            break
        except OSError as e:
            if getattr(e, "code", 0):
                break
            time.sleep(0.1)
    return proc, port


def doctor(port: int, cwd: Path, capsys) -> tuple[int, str]:
    rc = main(["doctor", "--port", str(port), "--cwd", str(cwd)])
    return rc, capsys.readouterr().out.strip()


def test_ok(repo, capsys):
    proc, port = serve(repo)
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--short=12", "HEAD"], text=True
        ).strip()
        assert doctor(port, repo, capsys) == (0, f"DOCTOR OK {sha}")
    finally:
        proc.kill()


def test_wrong_checkout_is_stale(repo, tmp_path, capsys):
    other = tmp_path / "other"
    other.mkdir()
    proc, port = serve(other)
    try:
        rc, out = doctor(port, repo, capsys)
        assert rc == 1 and out.startswith("STALE BUILD:")
    finally:
        proc.kill()


def test_dirty_tree_is_stale_untracked_is_not(repo, capsys):
    proc, port = serve(repo)
    try:
        (repo / "build.js").write_text("out")  # untracked: fine
        assert doctor(port, repo, capsys)[0] == 0
        (repo / "a.py").write_text("x = 2\n")
        rc, out = doctor(port, repo, capsys)
        assert rc == 1 and out.startswith("STALE BUILD:") and "a.py" in out
        assert cli_doctor.check(port, repo, dirty=False) == ""
    finally:
        proc.kill()


def test_500_fails(repo, capsys):
    proc, port = serve(repo, 500)
    try:
        rc, out = doctor(port, repo, capsys)
        assert rc == 1 and out.startswith("DOCTOR FAIL:") and "500" in out
    finally:
        proc.kill()


def test_no_listener_fails(repo, capsys):
    from factory_engine.stepkit.app import free_port

    rc, out = doctor(free_port(), repo, capsys)
    assert rc == 1 and out.startswith("DOCTOR FAIL:")


def test_a_listener_the_sandbox_hides_still_passes_on_a_clean_commit(repo, capsys, monkeypatch):
    proc, port = serve(repo)
    monkeypatch.setattr(cli_doctor, "listener_cwd", lambda _port: None)  # w85: lsof sees nothing
    try:
        rc, out = doctor(port, repo, capsys)
        assert rc == 0 and out.startswith("DOCTOR OK ")
        (repo / "a.py").write_text("x = 3\n")
        assert doctor(port, repo, capsys)[1].startswith("STALE BUILD:")
    finally:
        proc.kill()
