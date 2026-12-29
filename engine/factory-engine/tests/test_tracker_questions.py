"""M6: Linear and beads ask a question as an issue of its own and take the owner's reply."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from factory_engine.questions import comment_answers, surfacer
from factory_engine.store import GitRefStore
from factory_engine.trackers._cli import RunResult
from factory_engine.trackers.beads import BeadsTracker
from factory_engine.trackers.linear import LinearTracker
from factory_engine.trackers.port import Tracker
from tests.test_owner_questions import parked, repo  # noqa: F401


def _start(repo: Path, t: Tracker) -> tuple[GitRefStore, str]:  # noqa: F811
    run = t.create("run", "b")
    store = GitRefStore(repo, "r")
    store.init(parked(current="build"))
    store.update(lambda r: r.issue.update(id=run))
    store.update(lambda r: r.plan.update(change={"slug": "chg"}))
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    return store, run


def _finish(store: GitRefStore, t: Tracker, question: str, author_is_owner: str) -> None:
    done, refused = comment_answers(store, t, store.load().issue["id"], author_is_owner)  # type: ignore[union-attr]
    assert (done, refused) == (["stop-1=b"], [])
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert (q["status"], q["answer"], q["by"]) == ("answered", "b", "owner")
    assert q["issue"] == question


# ---- Linear: a fake GraphQL transport that keeps issues, labels and comments ----


class FakeLinear:
    def __init__(self) -> None:
        self.issues: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, str] = {}
        self.comments: list[dict[str, Any]] = []
        self.requests: list[str] = []

    def _node(self, ident: str) -> dict[str, Any]:
        row = self.issues[ident]
        names = {v: k for k, v in self.labels.items()}
        return {
            "id": f"u-{ident}", "identifier": ident, "title": row["title"],
            "description": row["description"], "url": "", "parent": None,
            "state": {"type": row["state"]}, "team": {"id": "team"},
            "labels": {"nodes": [{"id": i, "name": names[i]} for i in row["labelIds"]]},
            "comments": {"nodes": [c for c in self.comments if c["issue"]["identifier"] == ident]},
            "children": {"nodes": []},
        }  # fmt: skip

    def __call__(self, request: urllib.request.Request) -> tuple[int, bytes]:
        assert isinstance(request.data, bytes)
        body = json.loads(request.data)
        q, v = str(body["query"]), body["variables"]
        self.requests.append(q)
        data: dict[str, Any]
        if "teams(filter" in q:
            data = {"teams": {"nodes": [{"id": "team"}]}}
        elif "issueLabels(" in q:
            found = (
                [{"id": self.labels[v["name"]], "team": None}] if v["name"] in self.labels else []
            )
            data = {"issueLabels": {"nodes": found}}
        elif "issueLabelCreate" in q:
            self.labels[v["input"]["name"]] = f"l-{len(self.labels)}"
            data = {"issueLabelCreate": {"success": True, "issueLabel": {"id": self.labels[v["input"]["name"]]}}}  # fmt: skip
        elif "issueCreate" in q:
            ident = f"ENG-{len(self.issues) + 1}"
            self.issues[ident] = {**v["input"], "state": "unstarted"}
            data = {"issueCreate": {"success": True, "issue": {"identifier": ident}}}
        elif "issueUpdate" in q:
            self.issues[v["id"].removeprefix("u-")].update(v["input"])
            if "stateId" in v["input"]:
                self.issues[v["id"].removeprefix("u-")]["state"] = "completed"
            data = {"issueUpdate": {"success": True}}
        elif "states { nodes" in q:
            data = {"team": {"states": {"nodes": [{"id": "s-done", "type": "completed", "position": 0}]}}}  # fmt: skip
        elif "commentCreate" in q:
            ident = v["input"]["issueId"].removeprefix("u-")
            self.comments.append({
                "id": f"c{len(self.comments)}", "body": v["input"]["body"],
                "createdAt": f"2099-01-01T00:00:{len(self.comments):02d}Z",
                "user": {"email": "owner@x.dev", "name": "O"}, "issue": {"identifier": ident},
            })  # fmt: skip
            data = {"commentCreate": {"success": True}}
        elif "commentUpdate" in q:
            next(c for c in self.comments if c["id"] == v["id"])["body"] = v["input"]["body"]
            data = {"commentUpdate": {"success": True}}
        elif "comments(first: 250, filter" in q:
            data = {"comments": {"nodes": [c for c in self.comments if c["createdAt"] >= v["since"]]}}  # fmt: skip
        elif "contains: $text" in q:
            data = {"issues": {"nodes": [self._node(i) for i, r in self.issues.items()
                                         if r["state"] == "unstarted"
                                         and v["text"] in r["description"]]}}  # fmt: skip
        elif "issue(id: $id)" in q:
            data = {"issue": self._node(v["id"])}
        else:
            raise AssertionError(q)
        return 200, json.dumps({"data": data}).encode()


def test_linear_asks_a_question_as_a_labelled_sub_issue_and_takes_the_owners_reply(
    repo: Path,  # noqa: F811
) -> None:
    fake = FakeLinear()
    t = LinearTracker("ENG", env={"LINEAR_API_KEY": "k"}, post=fake)
    store, run = _start(repo, t)
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert q["issue"] == "ENG-2" and q["posted"]
    names = {v: k for k, v in fake.labels.items()}
    question = fake.issues["ENG-2"]
    assert question["parentId"] == "u-ENG-1"
    assert {names[i] for i in question["labelIds"]} >= {"factory", "factory:question"}
    assert "factory" in {names[i] for i in fake.issues["ENG-1"]["labelIds"]}
    assert question["description"].startswith("<!-- factory:question run=r id=stop-1")
    # the status is one comment on the run issue, edited in place
    marked = [c for c in fake.comments if c["body"].startswith("<!-- factory:status -->")]
    assert len(marked) == 1 and marked[0]["issue"]["identifier"] == "ENG-1"
    t.upsert_status("ENG-1", "changed")
    assert [c["body"] for c in fake.comments if c["issue"]["identifier"] == "ENG-1"] == [
        "<!-- factory:status -->\nchanged"
    ]
    t.comment("ENG-2", "2")  # the owner's reply on the question issue
    _finish(store, t, "ENG-2", "owner@x.dev")
    assert fake.issues["ENG-2"]["state"] == "completed"  # decided and closed
    assert {names[i] for i in fake.issues["ENG-2"]["labelIds"]} >= {"factory", "factory:question"}
    assert any("Decided" in c["body"] for c in fake.comments if c["issue"]["identifier"] == "ENG-2")


def test_linear_finds_its_own_question_again_after_a_stop() -> None:
    t = LinearTracker("ENG", env={"LINEAR_API_KEY": "k"}, post=FakeLinear())
    runs, mark = [t.create("run", ""), t.create("run", "")], "<!-- factory:question run=r id=q -->"
    where = t.ask(runs[0], "q", f"{mark}\nwords")
    assert t.asked(runs[0], mark) == where and t.asked(runs[1], mark) is None


def test_a_child_cut_off_before_its_links_gets_the_missing_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linear = LinearTracker("ENG", env={"LINEAR_API_KEY": "k"}, post=FakeLinear())
    for name in ("a", "b", "c"):
        linear.create(name, "")
    linked: list[Any] = []
    monkeypatch.setattr(linear, "blockers", lambda i: ["ENG-1"])
    monkeypatch.setattr(linear, "_mutate", lambda q, v: linked.append(v["input"]["issueId"]))
    linear.link_child("ENG-3", "", ["ENG-1", "ENG-2"])
    assert linked == ["u-ENG-2"]
    beads, ran = BeadsTracker(run=lambda *a, **k: None), []  # type: ignore[arg-type,var-annotated]
    monkeypatch.setattr(beads, "blockers", lambda i: ["bd-1"])
    monkeypatch.setattr(beads, "_bd", lambda *a: ran.append(a))
    beads.link_child("bd-3", "", ["bd-1", "bd-2"])
    assert ran == [("dep", "add", "bd-3", "--blocked-by", "bd-2")]


def test_linear_comments_since_is_one_query_for_the_workspace() -> None:
    fake = FakeLinear()
    t = LinearTracker("ENG", env={"LINEAR_API_KEY": "k"}, post=fake)
    t.create("a", "b")
    t.create("c", "d")
    t.comment("ENG-1", "old")
    t.comment("ENG-2", "new")
    fake.comments[0]["createdAt"] = "2000-01-01T00:00:00Z"
    before = len(fake.requests)
    got = t.comments_since("2099-01-01T00:00:00Z", ["ENG-1", "ENG-2"])
    assert [(i, c.body, c.author) for i, c in got] == [("ENG-2", "new", "owner@x.dev")]
    assert len(fake.requests) - before == 1


# ---- beads: a fake `bd` that keeps beads, labels, comments and notes ----


class FakeBd:
    def __init__(self) -> None:
        self.beads: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, list[dict[str, str]]] = {}
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        a = list(argv)
        self.calls.append(a)
        cmd = a[1]

        def flag(name: str) -> str | None:
            return a[a.index(name) + 1] if name in a else None

        def out(data: Any) -> RunResult:
            return RunResult(0, json.dumps(data), "")

        if cmd == "create":
            ident = f"bd-{len(self.beads) + 1}"
            labels = (flag("--labels") or "").split(",")
            self.beads[ident] = {"id": ident, "title": flag("--title"), "description": stdin,
                                 "status": "open", "labels": labels, "priority": 2,
                                 "created_at": f"2099-01-01T00:00:{len(self.beads):02d}Z",
                                 "parent": flag("--parent")}  # fmt: skip
            return out({"id": ident})
        if cmd == "show":
            return out([self.beads[a[2]]])
        if cmd == "comment":
            rows = self.comments.setdefault(a[2], [])
            rows.append({"author": "owner", "created_at": f"2099-01-01T01:00:{len(rows):02d}Z",
                         "text": stdin or ""})  # fmt: skip
            return RunResult(0, "", "")
        if cmd == "comments":
            return out(self.comments.get(a[2], []))
        if cmd == "update":
            if (m := next((x for x in a if x.startswith("--notes=")), None)) is not None:
                self.beads[a[2]]["notes"] = m.removeprefix("--notes=")
            return RunResult(0, "", "")
        if cmd == "close":
            self.beads[a[2]]["status"] = "closed"
            return RunResult(0, "", "")
        if cmd == "list":
            parent = flag("--parent")
            return out([b for b in self.beads.values() if b["parent"] == parent])
        raise AssertionError(a)


def test_beads_asks_a_question_as_a_labelled_child_bead_and_takes_the_owners_reply(
    repo: Path,  # noqa: F811
) -> None:
    bd = FakeBd()
    t = BeadsTracker(bd)
    store, run = _start(repo, t)
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert q["issue"] == "bd-2" and q["posted"]
    assert bd.beads["bd-1"]["labels"] == ["factory"]
    assert bd.beads["bd-2"]["labels"] == ["factory", "factory:question"]
    assert bd.beads["bd-2"]["parent"] == "bd-1"
    assert t.children("bd-1") == []  # a question is not a milestone
    assert bd.comments.get("bd-1", []) == []  # the status is one note, not comments
    t.upsert_status("bd-1", "changed")
    assert bd.beads["bd-1"]["notes"] == "changed"
    t.comment("bd-2", "2")
    _finish(store, t, "bd-2", "owner")
    assert bd.beads["bd-2"]["status"] == "closed"
    assert bd.beads["bd-2"]["labels"] == ["factory", "factory:question"]
