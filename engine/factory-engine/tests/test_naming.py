"""The issue naming convention: titles, label, body header."""

from __future__ import annotations

from factory_engine import naming
from factory_engine.trackers.fake import FakeTracker

SLUG = "2026-12-19-nymphes-editor-v1-r3"


def test_change_name_run_and_label() -> None:
    assert naming.change_name(SLUG) == "Nymphes editor v1"
    assert naming.run_no(SLUG) == 3
    assert naming.label(SLUG) == "change:nymphes-editor-v1"
    assert naming.run_no("2026-12-18-nymphes-editor-v1") == 1  # no suffix is run 1
    two = naming.label("2026-12-18-nymphes-editor-v1-r2")
    assert two == naming.label("2026-12-18-nymphes-editor-v1")


def test_project_tag_is_short_and_the_same_across_runs() -> None:
    assert naming.project_tag(SLUG) == "Nymphes v1"
    assert naming.project_tag("2026-12-18-nymphes-editor-v1") == "Nymphes v1"
    assert naming.project_tag("2026-01-02-billing-export-redesign-v2-r4") == "Billing export v2"
    assert naming.project_tag("2026-01-02-hubspot-sync") == "Hubspot sync"
    assert naming.project_tag("2026-01-02-editor-app") == "Editor app"  # nothing meaningful left


def test_issue_tag_overrides_the_derived_tag() -> None:
    assert naming.project_tag(SLUG, {"change": {"issueTag": "NYM"}}) == "NYM"
    assert naming.run_title(SLUG, {"issueTag": "NYM"}) == "[NYM] - [Run] - [R3] - Nymphes editor v1"


def test_titles_are_three_tags_then_the_subject() -> None:
    assert naming.run_title(SLUG) == "[Nymphes v1] - [Run] - [R3] - Nymphes editor v1"
    assert naming.milestone_title(SLUG, "M8", "Settings, connection check, menu bar") == (
        "[Nymphes v1] - [Milestone] - [R3-M8] - Settings, connection check, menu bar"
    )
    assert naming.milestone_title(SLUG, "M8") == "[Nymphes v1] - [Milestone] - [R3-M8]"
    assert naming.question_title(SLUG, 28, "Take the release up again?") == (
        "[Nymphes v1] - [Question] - [R3-Q28] - Take the release up again?"
    )
    assert "[R3-Q2]" in naming.question_title(SLUG, 2, "x?")
    assert naming.followup_title(SLUG, "21 open requirements", 1) == (
        "[Nymphes v1] - [Follow-up] - [R3-F1] - 21 open requirements"
    )


def test_subjects_are_at_most_fifty_characters_cut_at_a_word() -> None:
    text = "Decide the 11 open items from release/final-verify?"
    title = naming.question_title(SLUG, 1, text)
    assert title.endswith(" - Decide the 11 open items from release/final-verify")
    assert len(title.split(" - ", 3)[3]) <= naming.SUBJECT_MAX


def test_check_titles_carry_the_repo_and_no_number() -> None:
    title = naming.check_title("nymphes", "no unused exports in src/ipc")
    assert title == "[nymphes] - [Check] - no unused exports in src/ipc"
    assert naming.is_check(title) and naming.is_check("Add a check: x")
    assert not naming.is_check("[Nymphes v1] - [Question] - [R3-Q1] - x")


def test_milestone_subject_is_at_most_fifty_cut_at_a_word_with_no_trailing_punctuation() -> None:
    text = naming.milestone_text(
        "M1 backend: settings, Check connection and the menu bar, then more"
    )
    assert len(text) <= naming.SUBJECT_MAX
    assert text == "Settings, Check connection and the menu bar, then"
    assert naming.milestone_text(
        "M2 ui: one, two, three, four, five, six, seven, eight, nine."
    ) == ("One, two, three, four, five, six, seven, eight")


def test_headings_drop_the_area_word_and_keep_a_heading_without_colon() -> None:
    plan = "### M8 backend: settings, Check connection\n\n### M9 polish and release\n## M10 x: y\n"
    assert naming.headings(plan) == {
        "M8": "Settings, Check connection",
        "M9": "Polish and release",
        "M10": "Y",
    }


def test_header_links_the_run_issue_and_follows_a_hidden_marker() -> None:
    assert naming.header(SLUG, "8") == "**Change:** Nymphes editor v1 · run 3 · run issue #8"
    assert naming.header(SLUG, "ENG-1").endswith("run issue ENG-1")
    body = naming.with_header("<!-- m -->\n## Question: x", SLUG, "8")
    assert body.split("\n")[0] == "<!-- m -->"
    assert body.split("\n")[1].startswith("**Change:** Nymphes editor v1")
    assert naming.with_header("## T", SLUG, "8").startswith("**Change:**")


def test_tag_puts_the_change_label_with_a_description() -> None:
    t = FakeTracker()
    i = t.create("t", "b")
    naming.tag(t, i, SLUG, "run")
    naming.tag(t, i, SLUG, "run")  # idempotent
    assert t.get(i).labels.count("change:nymphes-editor-v1") == 1
    assert "factory:run" in t.get(i).labels and t.label_descriptions["factory:run"]
    assert "Nymphes editor v1" in t.label_descriptions["change:nymphes-editor-v1"]


def test_sub_milestone_ids_and_eval_slugs() -> None:
    assert naming.headings("### M2c ui: the thing\n") == {"M2c": "The thing"}
    eval_slug = "2026-12-15-e3-01-w204"
    assert naming.project_tag(eval_slug) == "E3 01 w204"  # no version token: keep it whole
    assert naming.project_tag("2026-12-03-e4-redesign") == "E4 redesign"
    assert naming.milestone_title(eval_slug, "M2c").endswith("[R1-M2c]")


def test_subject_of_strips_every_tag_style_so_a_rename_is_idempotent() -> None:
    assert naming.subject_of("[A b] - [Question] - [R3-Q1] - Take it?") == "Take it?"
    assert naming.subject_of("[A b] [Question] [R3-Q1] Take it?") == "Take it?"
    assert naming.subject_of("Take it?") == "Take it?"


def test_subject_of_reads_the_colon_style_too() -> None:
    assert naming.subject_of("[A b] - [Question] - [R3-Q1]: Take it?") == "Take it?"
    assert naming.subject_of("[A b] - [Question] - [R3-Q1] - Take it?") == "Take it?"


def test_question_numbers_are_sequential_per_run_in_the_order_raised() -> None:
    qs = [
        {"id": "item-4", "at": 30.0, "posted": True, "issue": "13"},
        {
            "id": "stop-4",
            "at": 10.0,
            "posted": True,
            "issue": "11",
        },  # same number in its id, another question
        {"id": "stop-9", "at": 20.0, "posted": True, "issue": "12"},
        {"id": "stop-1", "at": 5.0, "posted": True},  # answered by default: no issue, no number
        {"id": "stop-10", "at": 40.0, "posted": False},  # not posted, not in the batch
    ]
    assert naming.question_numbers(qs) == {"stop-4": 1, "stop-9": 2, "item-4": 3}
    # the live posting counts the batch it is about to post: the repair later agrees
    live = naming.question_numbers(qs, {"stop-10"})
    assert live == {"stop-4": 1, "stop-9": 2, "item-4": 3, "stop-10": 4}


def test_header_names_the_readable_question_id() -> None:
    line = naming.header(SLUG, "8", "Question stop-28")
    assert line == "**Change:** Nymphes editor v1 · run 3 · run issue #8 · Question stop-28"


def test_milestone_subject_falls_back_to_task_titles_then_the_body_sentence() -> None:
    plan = "- **T1:** `src/a/`: Scaffold the app. More.\n- **T2:** Add the health endpoint\n"
    titles = naming.task_titles(plan)
    assert titles == {"T1": "Scaffold the app", "T2": "Add the health endpoint"}
    assert naming.milestone_subject("Heading", ["T1"], titles, "") == "Heading"
    assert (
        naming.milestone_subject("", ["T1", "T2"], titles, "")
        == "Scaffold the app; Add the health endpoint"
    )
    body = "M1a (backend): covers req-128, req-129; tasks T1, T2\n\nPlan `x`, approved at `abc`."
    assert naming.milestone_subject("", ["T9"], titles, body) == "Backend: covers req-128, req-129"
    assert naming.milestone_subject("", [], {}, "") == ""
