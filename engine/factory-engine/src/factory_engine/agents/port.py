"""The agent port: one `run` that starts `claude` or `codex` per the step's role (D7).

`plan` builds the command without side effects (`factory run --dry-run` prints it); `run` writes
the profile, mounts the holdouts for the verifier, starts the child and reads the answer.

Rules decided here, where the plan left them open:

* Only a builder retry resumes (`config.BUILDER_ROLES`). For any other role a session handed in by
  the executor is ignored and the full prompt goes again, with the correction or feedback added,
  so a reviewer never continues its own earlier reasoning.
* The prompt is the step's prompt file, the inputs as JSON (long plan lists as a count, examples
  and a file, `agents.compact`), the mount path (verifier only), and
  the feedback or correction. The answer must end with `<result>{json}</result>`; the JSON is the
  step's output. An `outcome` key in it is ignored: only evals and scripts set outcomes.
* A failed child, a timeout or a missing envelope gives a result with no output, so the executor
  asks once for a correction and then blocks. Plain text is never accepted.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from factory_engine import cleanup
from factory_engine.agents import claude, codex, compact
from factory_engine.agents.parse import AgentRun, extract_envelope
from factory_engine.agents.proc import run_child
from factory_engine.config import BUILDER_ROLES, LOW_MODEL_DEFAULT
from factory_engine.context import VERIFIER, RunContext, call_name
from factory_engine.gate_run import WAITS
from factory_engine.holdouts import mount_path, mounted
from factory_engine.plancheck import TASK_MODELS
from factory_engine.ports import Result, StepCall
from factory_engine.profiles import PLAN_PROGRAM_VERIFIERS, build_profile, write_profile
from factory_engine.repo_commands import browser_test_commands
from factory_engine.scrub import scrubbed
from factory_engine.stepkit.checks import configured
from factory_engine.store import GitRefStore

# The agent's account cannot run anything now: the whole run stops, it is not the step's failure.
UNAVAILABLE = re.compile(
    r"hit your [^.\n]*limit[^.\n]*|usage limit[^.\n]*|organization has disabled[^.\n]*"
    r"|not logged in[^.\n]*|invalid api key[^.\n]*",
    re.IGNORECASE,
)

ENVELOPE_RULE = (
    "Finish with exactly one `<result>{...}</result>` block holding a single JSON object, "
    "your answer to this step. Plain text without that block is discarded."
)


def output_contract(schema: Mapping[str, Any]) -> str:
    """Appended to every agentic prompt, as sous's `outputContract()`: the envelope and the schema
    the step's output is checked against."""
    return (
        "## Output contract\n\n"
        "Finish your final message with exactly one block of this form, JSON only inside the "
        "tags, no code fences: `<result>{...}</result>`. Plain text without that block is "
        "discarded. The JSON must match this JSON Schema:\n\n```json\n"
        + compact.render(schema)
        + "\n```"
    )


@dataclass
class Planned:
    """What one agent call would start."""

    argv: list[str]
    stdin: str
    kind: str
    role: str | None
    profile: dict[str, Any] | None = None
    profile_path: Path | None = None
    identity: bool = False  # the child gets FACTORY_ROLE and FACTORY_TOKEN (verifier only)
    resumed: bool = False
    lists: dict[Path, str] = field(default_factory=dict)  # long plan lists the prompt points at


BROWSER_RULE = (
    "## Browser tests\nRun the repo's browser test commands bare: no pipe, no `&&`, no `;`. "
    "A chained call runs inside the OS sandbox, where Chromium cannot start (EPERM). Send "
    "the reporter output to a file with the tool's own flag and read that file. A run of the "
    "whole suite takes its turn: `factory heavy -- '<command>'`, exactly so. Commands: "
)


def compose_prompt(
    base: str,
    call: StepCall,
    *,
    resumed: bool,
    mount: Path | None,
    budget: str = "",
    browser: list[str] | tuple[str, ...] = (),
) -> str:
    parts = (
        []
        if resumed
        else [base.rstrip(), "## Inputs\n```json\n" + compact.render(call.inputs) + "\n```"]
    )
    if mount is not None and not resumed:
        parts.append(f"## Holdouts\nThe holdout scenarios are mounted read-only at {mount}.")
    if budget and not resumed:
        parts.append(budget)
    if browser and not resumed:
        parts.append(BROWSER_RULE + ", ".join(f"`{c}`" for c in browser[:4]) + ".")
    if call.feedback:
        parts.append(f"## The last attempt failed\n{call.feedback}")
    if call.correction:
        parts.append(f"## Correction\n{call.correction}\nAnswer again.")
    parts.append(output_contract(call.schema) if call.schema else ENVELOPE_RULE)
    return "\n\n".join(parts) + "\n"


def _task_model(inputs: Mapping[str, Any]) -> str | None:
    """The plan's `model` for the task in hand; a session builds several, so the strongest one.
    A fix visit names its task by id and keeps the role's model."""
    tasks = inputs.get("tasks") or [inputs.get("task")]
    named = [t.get("model") for t in tasks if isinstance(t, Mapping)]
    if not any(named):
        return None
    return max((str(m or "sonnet") for m in named), key=TASK_MODELS.index)


def plan(ctx: RunContext, call: StepCall, mount: Path | None, base_prompt: str) -> Planned:
    cwd = Path(call.cwd) if call.cwd else ctx.cwd
    role = ctx.role(call.role)
    if (
        call.role == VERIFIER
        and call.inputs.get("tier") == "low"
        and call.inputs.get("scope") != "final"
    ):
        role = replace(role, model=role.low_model or LOW_MODEL_DEFAULT)  # L3: a low-risk milestone
    builder = call.role in BUILDER_ROLES
    if builder and not role.model_set and (model := _task_model(call.inputs)):
        role = replace(role, model=model)
    resume = call.session if builder and call.session else None
    budget = ""
    if call.role == VERIFIER and call.phase == "run" and call.inputs.get("scope") == "final":
        cap = (
            role.max_turns or 30
        )  # the CLI has no turn flag: the prompt says it, the span records it
        budget = (
            f"## Turn budget\nYou have at most {cap} turns. Answer only the gaps in this brief "
            "(hidden checks, the requirements in `expected.recheck` and `expected.again`, "
            "`ownerFindings`, `proof.gaps`, boards) and "
            "stop as soon as they are answered; do not explore the repo."
        )
    browser = browser_test_commands(ctx.repo) if builder else []
    folder = ctx.runs / compact.FOLDER
    shown, lists = ({}, {}) if resume else compact.compact(call.inputs, folder)
    stdin = compose_prompt(
        base_prompt, replace(call, inputs=shown), resumed=bool(resume), mount=mount,
        budget=budget, browser=browser,
    )  # fmt: skip
    name = call_name(call)
    identity = call.role == VERIFIER and call.phase == "run"
    if role.kind == "codex":
        argv = codex.build_argv(
            role, cwd, sandbox="workspace-write" if builder else "read-only", resume=resume
        )
        return Planned(
            argv, stdin, "codex", call.role, identity=identity, resumed=bool(resume), lists=lists
        )
    kept = "private-logs" if call.role == VERIFIER else "profiles"
    path = ctx.runs / kept / f"{name}-profile.json"
    inputs: Mapping[str, Any] = call.inputs
    runs_plan = builder or call.role in PLAN_PROGRAM_VERIFIERS  # the plan's programs and checks
    checks = [str(c["command"]) for c in configured(ctx.repo)] if runs_plan else []
    profile = build_profile(
        call.role,
        worktree=cwd,
        repo=ctx.repo,
        runs=ctx.runs,
        record_ref=ctx.record_ref,
        commands=_strings(inputs.get("commands")),
        protected=_strings(inputs.get("protected")),
        edit_only=_strings(inputs.get("editOnly")),
        owned=_owned(inputs) if builder else [],
        read_extra=[*_references(), *_plan_dir(inputs), folder],
        checks=checks,
        # the programs of every repo check too: a compound check (`a || (cd x && cargo test)`)
        # grants nothing as a whole, so a fix builder was refused `cargo` (r3, round 4)
        programs=[*_plan_commands(inputs), *checks] if runs_plan else [],
        mount=mount,
        deny_read=wall_paths(ctx),
        sockets=ctx.sockets,
        evidence=Path(str(inputs["evidenceDir"])) if inputs.get("evidenceDir") else None,
        browser_commands=browser,
    )
    if role.fast:
        if claude.fast_ok(role):
            profile = {**profile, "fastMode": True}  # one --settings file, never the flag twice
        else:
            _say_once(
                ctx, f"role `{call.role}`: fast mode needs an opus or fable model; running without"
            )
    argv = claude.build_argv(role, path, resume=resume)
    return Planned(argv, stdin, "claude", call.role, profile, path, identity, bool(resume), lists)


_SAID: set[str] = set()


def _say_once(ctx: RunContext, line: str) -> None:
    key = f"{ctx.runs}:{line}"
    if key in _SAID:
        return
    _SAID.add(key)
    ctx.runs.mkdir(parents=True, exist_ok=True)
    with (ctx.runs / "run.log").open("a") as f:
        f.write(line + "\n")


def wall_paths(ctx: RunContext) -> list[Path]:
    """What no builder or reviewer may read: the holdout store of this change with its results, a
    verifier's per-visit mount and its private logs, in this run and in every other one here. The
    runs of this change are named from its plan: one may start beside a builder already at work."""
    root = ctx.run_id.split("/")[0]
    rec = GitRefStore(ctx.repo, root).load()
    parts = [str(m["id"]) for m in (rec.plan.get("milestones") if rec else None) or []]
    all_runs = ctx.repo / ".factory" / "runs"
    dirs = [ctx.runs, all_runs / root, *(all_runs / root / p for p in [*parts, "release"])]
    names = ("holdout", "private-logs")
    paths = [d / n for d in dirs for n in names]
    # a run or a run's part; deeper lies a checkout's own content
    there = [d for n in names for depth in ("*", "*/*") for d in all_runs.glob(f"{depth}/{n}")]
    paths += sorted(d for d in there if d.parent.name != "wt")
    store = ctx.holdouts
    files = ("results.jsonl", "withheld.json")
    kept = [store, *(store.parent / f"{store.name}.{f}" for f in files)] if store else []
    return list(dict.fromkeys([*kept, *paths]))


REFERENCES = Path(__file__).resolve().parents[1] / "references"


def _references() -> list[Path]:
    """The reference notes the step prompts name (scorers.md, review-policy.md, ...): the engine
    ships them, and every role may read them."""
    return [REFERENCES]


def _plan_dir(inputs: Mapping[str, Any]) -> list[Path]:
    """The approved change folder a builder reads (it is outside the task worktree)."""
    return [Path(str(inputs["planDir"]))] if inputs.get("planDir") else []


def _owned(inputs: Mapping[str, Any]) -> list[str]:
    """The files the approved plan gives the task in hand; a fix visit names its task by id and
    carries what it owns in `owned` (every task's files in the release run)."""
    task = inputs.get("task")
    return (
        _strings(task.get("files")) if isinstance(task, Mapping) else _strings(inputs.get("owned"))
    )


def _plan_commands(inputs: Mapping[str, Any]) -> list[str]:
    """The commands the approved plan makes a builder run: the plan's `setup`, and the `check` and
    `setup` of the task in hand, of the session's tasks and of every task of the milestone (a fix
    visit runs any of them). A builder that cannot run its own check hands in an unchecked commit
    (or, headless, a `blocked` it cannot cure)."""
    milestone = inputs.get("milestone")
    every = inputs.get("milestones")  # the release verifier sees every milestone of the plan
    tasks = [
        inputs.get("task"),
        *(inputs.get("tasks") or [] if isinstance(inputs.get("tasks"), list) else []),
        *(milestone.get("tasks") or [] if isinstance(milestone, Mapping) else []),
        *(
            t
            for m in (every if isinstance(every, list) else [])
            if isinstance(m, Mapping) and isinstance(m.get("tasks"), list)
            for t in m["tasks"]
        ),
    ]
    cmds = [inputs.get("setup")]
    for t in tasks:
        if isinstance(t, Mapping):
            cmds += [t.get("check"), t.get("setup")]
    return [c for c in cmds if isinstance(c, str) and c.strip()]


def _strings(v: Any) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


class AgentRouter:
    def __init__(self, ctx: RunContext) -> None:
        self.ctx = ctx

    def run(self, call: StepCall) -> Result:
        ctx = self.ctx
        path = ctx.find(call.name)
        if path is None:
            return Result(log=f"prompt `{call.name}` not found in the step folders")
        role = ctx.role(call.role)
        cwd = Path(call.cwd) if call.cwd else ctx.cwd
        src = ctx.holdouts if call.role == VERIFIER else None
        try:
            with (
                mounted(src, mount_path(ctx.runs, call.step, call.visit)) as mount,
                scrubbed(ctx.base_env, cwd) as env,
                # its own temp folder, gone with the visit: builders copy whole checkouts there.
                # Short, and in /tmp: a long path makes Claude Code fall back to the shared one
                tempfile.TemporaryDirectory(
                    dir="/tmp", prefix="fac-", ignore_cleanup_errors=True
                ) as tmp,
            ):
                cleanup.own(Path(tmp), ctx.repo, ctx.run_id)  # so the next start can clear it
                waits = str(Path(tmp) / "waits")  # `factory heavy` in its shell can write here
                p = plan(ctx, call, mount, path.read_text())
                compact.write(p.lists)
                if p.profile is not None and p.profile_path is not None:
                    write_profile(p.profile_path, p.profile)
                res = run_child(
                    p.argv, stdin=p.stdin, cwd=cwd,
                    env={**ctx.child_env(env, call), "CLAUDE_CODE_TMPDIR": tmp,
                         WAITS: waits},
                    log_path=ctx.log_path(call), waits=Path(waits),
                    idle=role.idle_timeout, deadline=role.deadline,
                )  # fmt: skip
        except OSError as e:
            return Result(log=f"cannot prepare the agent call: {e}")
        if res.timeout or res.error or res.code is None:
            return Result(log=res.error or f"killed after the {res.timeout} timeout")
        run = (claude.parse if p.kind == "claude" else codex.parse)(res.stdout)
        return _result(run, res.code, res.stderr)


def _result(run: AgentRun, code: int, stderr: str) -> Result:
    def made(**fields: Any) -> Result:
        return Result(
            session=run.session,
            model=run.model,
            tokens=run.tokens,
            cost=run.cost,
            turns=run.turns,
            first_turn=run.first_turn,
            denied=run.denied,
            **fields,
        )

    if run.error or not run.text or code != 0:
        tail = f"\n{stderr[-1000:]}" if stderr.strip() else ""
        failed = f"{run.error or 'no final text'} (exit {code}){tail}"
        # only the CLI's own error line: the agent's text or a tool's stderr may quote anything
        gone = UNAVAILABLE.search(run.error or "")
        return made(log=failed, unavailable=gone.group(0) if gone else "")
    env, why = extract_envelope(run.text)
    if env is None:
        return made(log=f"{why}\n{run.text[-1000:]}")
    commits = [c for c in env.get("commits", []) if isinstance(c, str)] if "commits" in env else []
    return made(output=env, log=run.text, commits=commits)  # the agent never sets the outcome
