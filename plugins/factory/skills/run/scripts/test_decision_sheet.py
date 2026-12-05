"""The decision sheet (factory 1.7.0): who it is for, one valid way to answer, named counts, items routed to the right section, answers bound to a revision."""
import importlib.util
import re
from datetime import datetime, timezone
from pathlib import Path

import test_task_step as T
from test_task_step import P, SLUG, ledger_recs, milestone_repo, pw, step, two_ms_plan

PLAN_MD = "# Plan: Saved searches\n\n### M1 backend: Search storage\n\n### M2 backend: Digest mail\n\n```json factory\n"


def sheet_repo(tmp_path):
    """Two milestones, one real question (with a recommendation), one without, an owner action, an item with no options and a standing rule."""
    plan = two_ms_plan(product="Acme")
    plan["milestones"][0]["deferred"] = [{"item": "sharing", "reason": "out of appetite", "probe": "rg -n share src/ shows no route"}]
    repo, _ = milestone_repo(tmp_path, plan)
    T.git(repo, "switch", "-q", "main")
    (repo / P).write_text((repo / P).read_text().replace("# Plan\n\n```json factory\n", PLAN_MD))
    T.git(repo, "commit", "-qam", "titles")
    T.git(repo, "push", "-q", "origin", "main")
    sha = T.git(repo, "rev-parse", "HEAD")
    T.git(repo, "switch", "-q", f"milestone/{SLUG}-M1")
    T.git(repo, "merge", "-q", "--no-edit", sha)
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "requirement req-1 needs src/x.ts outside mayTouch (security-80)",
       "--why", "M1 cannot be integrated without it", "--options", "approve the files in a plan revision (recommended) the gap is real|drop the clause")
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--req", "req-2", "--what", "accept the High risk of slow search", "--options", "accept it for this release|fix it first",
       "--norec", "both cost something we cannot size")
    pw(repo, sha, "open", "--kind", "owner-action", "--what", "register the GitHub App", "--options", "Done")
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--req", "req-9", "--options", "Owner decides", "--what", "the cross-client test wiring is broken")
    T.TS.ledger.append(repo, SLUG, lambda _: [{"t": "decide", "id": "decision-9", "what": "local merge while CI billing is broken", "standing": True}])
    return repo, sha


def sheet_text(repo, sha, tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    out = tmp_path / "sheet.md"
    pw(repo, sha, "items", "--md", "--out", str(out))
    return out.read_text()


def section_order(md):
    return [m.group(1) for m in re.finditer(r"^## (.+)$", md, re.M)]


def test_the_sheet_opens_with_the_project_the_change_and_a_berlin_time(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    assert md.splitlines()[0] == "# Acme — Saved searches — Decisions needed", md
    assert re.search(r"\*\*Generated:\*\* [A-Z][a-z]+day \d{1,2} [A-Z][a-z]+ \d{4}, \d{1,2}:\d\d (AM|PM) (CET|CEST)", md), md
    assert f"**Change:** `{SLUG}` · M1: Search storage, M2: Digest mail" in md and "revision 1 (`" in md and "**Origin:** session " in md
    assert "**Delivers:** people do x" in md  # from intent.md, never invented


def test_sections_come_in_the_agreed_order_and_empty_ones_are_left_out(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    assert section_order(md) == ["Context and status", "How to answer", "Decisions needed", "Your actions", "Agent work remaining", "External dependencies", "Deferred work", "Previous decisions and standing rules"], section_order(md)
    assert "Owner decides" not in md and "Questions only you can answer" not in md and "For the end message" not in md


def test_counts_are_named_and_never_zero(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    line = next(ln for ln in md.splitlines() if ln.startswith("- **Needs you:**"))
    other = next(ln for ln in md.splitlines() if ln.startswith("- **Not yours:**"))
    assert "2 questions awaiting your answer" in line and "1 action only you can take" in line and "1 item the run still owes" in other and "1 wait on other work" in other, (line, other)
    assert not re.search(r"\b0 ", line + other), line


def test_a_decision_is_a_short_question_with_options_a_recommendation_and_refs(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    heads = re.findall(r"^### (D\d+): (.+)$", md, re.M)
    assert [h for h, _ in heads] == ["D1", "D2"] and all(len(q.split()) <= 15 and not re.search(r"security-\d|req-\d|M\d", q) for _, q in heads), heads
    d1 = md.split("### D1:")[1].split("### D2:")[0]
    assert "- **D1-a** approve the files in a plan revision (recommended) the gap is real" in d1, d1
    assert "- **D1-b** drop the clause" in d1 and "- **Refs:** M1, req-1, requirement-1" in d1 and "**Why you:** M1 cannot be integrated without it" in d1
    d2 = md.split("### D2:")[1].split("## ")[0]
    assert "- **Recommendation:** none. both cost something we cannot size" in d2


def test_how_to_answer_shows_the_real_command_and_the_exact_approval_scope(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    digest = re.search(r"revision 1 \(`([0-9a-f]{8})`\)", md).group(1)
    cmd = f"python3 .factory/task-step.py answers {P} --choose D1=a --rev {digest} --approved {sha}"
    assert f"`{cmd}`" in md and f"(run in `{repo}`)" in md
    assert "**Approving the sheet accepts exactly:** D1 option a (recommended)" in md and "does not:** answer a question without a recommendation (D2)" in md


def test_items_are_routed_to_actions_agent_work_deferred_and_standing_rules(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    actions = md.split("## Your actions")[1].split("\n## ")[0]
    assert "register the GitHub App" in actions and "- **When:** Before merge" in actions and "- **Who:** you" in actions
    agent = md.split("## Agent work remaining")[1].split("\n## ")[0]
    assert "the cross-client test wiring is broken" in agent and "no options were recorded" in agent
    assert "sharing: out of appetite" in md.split("## Deferred work")[1]
    prev = md.split("## Previous decisions and standing rules")[1]
    assert "**Standing rule:** local merge while CI billing is broken (recorded " in prev and "previous decision" not in prev  # a standing rule is not counted as history


def test_the_second_sheet_names_what_changed(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    sheet_text(repo, sha, tmp_path)
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-3", "--options", "keep it|drop it", "--what", "where does the event go")
    md = sheet_text(repo, sha, tmp_path / "again")
    assert "revision 2 (`" in md and "**Changed since last review:** new or changed: requirement-5" in md, md


def load():
    spec = importlib.util.spec_from_file_location("ts_sheet", T.SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_berlin_time_is_twelve_hour_with_the_season_label():
    ts = load()
    assert ts.berlin(datetime(2026, 12, 5, 13, 30, tzinfo=timezone.utc).timestamp()) == "Saturday 5 December 2026, 2:30 PM CET"
    assert ts.berlin(datetime(2026, 7, 1, 22, 5, tzinfo=timezone.utc).timestamp()) == "Thursday 2 July 2026, 12:05 AM CEST"


def test_an_answer_made_against_an_older_sheet_is_refused_and_names_what_changed(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    old = re.search(r"revision 1 \(`([0-9a-f]{8})`\)", md).group(1)
    T.TS.ledger.append(repo, SLUG, lambda _: [{"t": "resolve", "id": "requirement-1", "evidence": "answered elsewhere"}])
    code, out = pw(repo, sha, "answers", "--choose", "D1=a", "--rev", old)  # D1 of the old sheet is no longer open
    assert code == 1 and "not open any more" in out and "nothing was recorded" in out, out
    assert not [r for r in ledger_recs(repo) if r["t"] == "answer"]


def test_a_current_answer_is_confirmed_with_what_was_accepted_and_what_remains(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    md = sheet_text(repo, sha, tmp_path)
    digest = re.search(r"revision 1 \(`([0-9a-f]{8})`\)", md).group(1)
    code, out = pw(repo, sha, "answers", "--choose", "requirement-1=b", "--rev", digest)  # by the stable item id
    assert code == 0 and "ANSWERS OK 1 recorded" in out and "ACCEPTED D1 (requirement-1): drop the clause" in out and "REMAINING 1 question still open" in out, out
    code, out = pw(repo, sha, "answers", "--choose", "requirement-1=a")
    assert code == 1 and "item requirement-1 is not an open question" in out, out


def test_blanket_approval_accepts_only_marked_recommendations(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    fx = Path(__file__).parent / "fixtures"
    assert pw(repo, sha, "answers", "--answers-json", str(fx / "plannotator-approved.json"))[0] == 0
    ans = [r for r in ledger_recs(repo) if r["t"] == "answer"]
    assert [r["item"] for r in ans] == ["requirement-1"], ans  # D2 carries no recommendation and stays open


def test_open_refuses_a_long_or_coded_question_and_more_than_three_options(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    base = ("open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "x")
    assert pw(repo, sha, *base, "--options", "a|b|c|d")[0] == 1
    assert pw(repo, sha, *base, "--options", "a|b", "--question", "Should we ship M1 with req-1 open?")[0] == 1  # codes belong on the Refs line
    assert pw(repo, sha, *base, "--options", "a|b", "--question", " ".join(["word"] * 16))[0] == 1
    assert pw(repo, sha, *base, "--options", "a", "--question", "Ship it?")[0] == 1  # one path is an action, not a question
    assert pw(repo, sha, *base, "--options", "a (recommended)|b", "--norec", "no reason")[0] == 1
    assert pw(repo, sha, *base, "--options", "ship it (recommended)|wait", "--question", "Ship it now or wait?")[0] == 0
    assert [r["question"] for r in ledger_recs(repo) if r["t"] == "open"] == ["Ship it now or wait?"]


def test_the_sheet_lines_start_with_who_they_are_for(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(product="Acme"))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "a one|b two", "--what", "accept the High risk")
    out = step(repo, "items", P, "--sheet", "--approved", sha)[1]
    assert re.search(r"^FOR Acme · " + SLUG + r" · M1: name unknown · \w+day \d+ \w+ \d{4}, \d{1,2}:\d\d (AM|PM) (CET|CEST)$", out, re.M), out


def test_a_project_without_a_product_name_prints_unknown_never_the_folder(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "a one|b two", "--what", "accept the High risk")
    assert sheet_text(repo, sha, tmp_path / "o").splitlines()[0].startswith("# unknown — ")


def test_answers_can_follow_one_another_on_the_same_sheet_by_the_numbers_it_showed(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    digest = re.search(r"revision 1 \(`([0-9a-f]{8})`\)", sheet_text(repo, sha, tmp_path / "s")).group(1)
    assert pw(repo, sha, "answers", "--choose", "D1=b", "--rev", digest)[0] == 0
    code, out = pw(repo, sha, "answers", "--choose", "D2=a", "--rev", digest)  # D2 of the sheet shown, now the only open question
    assert code == 0 and "ACCEPTED D1 (requirement-2): accept it for this release" in out, out
    assert [r["item"] for r in ledger_recs(repo) if r["t"] == "answer"] == ["requirement-1", "requirement-2"]


def test_a_plannotator_answer_to_an_older_sheet_is_refused(tmp_path):
    repo, sha = sheet_repo(tmp_path)
    sheet_text(repo, sha, tmp_path / "s")
    T.TS.ledger.append(repo, SLUG, lambda _: [{"t": "resolve", "id": "requirement-1", "evidence": "answered elsewhere"}])
    fx = Path(__file__).parent / "fixtures"
    code, out = pw(repo, sha, "answers", "--answers-json", str(fx / "plannotator-annotated.json"))
    assert code == 1 and "not open any more" in out and not [r for r in ledger_recs(repo) if r["t"] == "answer"], out


def test_an_item_opened_with_no_option_gets_one_sentence_to_fix_it_and_real_options_make_it_askable(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "Owner decides", "--what", "what should the label say?")
    out = step(repo, "items", P, "--sheet", "--approved", sha)[1]
    assert "AGENT requirement-1" in out
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "say Save (recommended)|say Store", "--what", "what should the label say?")
    assert "DECISION 1 (requirement-1)" in step(repo, "items", P, "--sheet", "--approved", sha)[1]
    assert [r for r in ledger_recs(repo) if r["t"] == "reoption"]
