"""References and the skipUnless predicate. Hand-parsed; nothing is ever eval'd or exec'd."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

ROOTS = ("steps", "plan", "issue")
STEP_FIELDS = ("log", "output", "commits", "visits", "rejections", "outcome")
_REF = re.compile(r"^[A-Za-z_][\w-]*(\.[A-Za-z_][\w-]*)*$")
_TOKEN = re.compile(r"\s*(\(|\)|<=|\+|[A-Za-z_][\w.-]*)")


def is_ref(value: Any) -> bool:
    """A `with` value is a reference when it is a string rooted at steps., plan. or issue."""
    return isinstance(value, str) and value.split(".", 1)[0] in ROOTS and "." in value


def ref_error(ref: str, step_ids: set[str], plan_schema: dict[str, str]) -> str | None:
    """Why `ref` is not a well-formed reference into the run record, or None."""
    if not _REF.match(ref):
        return f"`{ref}` is not a dotted reference"
    parts = ref.split(".")
    root = parts[0]
    if root not in ROOTS:
        return f"`{ref}` must start with one of {', '.join(ROOTS)}"
    if root == "steps":
        if len(parts) < 3 or parts[2] not in STEP_FIELDS:
            return f"`{ref}` must be steps.<id>.{{{'|'.join(STEP_FIELDS)}}}"
        if parts[1] not in step_ids:
            return f"`{ref}` names no step `{parts[1]}`"
        if len(parts) > 3 and parts[2] != "output":
            return f"`{ref}` has a path after `{parts[2]}`; only `output` has fields"
    elif root == "plan" and ".".join(parts[1:]) not in plan_schema:
        return f"`{ref}` is not a key of the plan schema"
    elif root == "issue" and len(parts) < 2:
        return f"`{ref}` needs a field"
    return None


class RecordView(Protocol):
    visits: dict[str, int]
    rejections: dict[str, int]
    outcomes: dict[str, str]
    data: dict[str, dict[str, Any]]
    plan: dict[str, Any]
    issue: dict[str, Any]


def _dig(value: Any, path: list[str]) -> Any:
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def resolve(ref: str, rec: RecordView) -> Any:
    """The value of a reference in the run record; None when not set yet."""
    parts = ref.split(".")
    if parts[0] == "plan":
        return _dig(rec.plan, parts[1:])
    if parts[0] == "issue":
        return _dig(rec.issue, parts[1:])
    sid, name = parts[1], parts[2]
    if name == "visits":
        return rec.visits.get(sid, 0)
    if name == "rejections":
        return rec.rejections.get(sid, 0)
    if name == "outcome":
        return rec.outcomes.get(sid)
    return _dig(rec.data.get(sid, {}).get(name), parts[3:])


# ---- predicate: expr := or ; or := and ('or' and)* ; and := not ('and' not)* ;
#      not := 'not' not | atom ; atom := '(' expr ')' | ref | sum '<=' sum ; sum := ref ('+' ref)*
#      (the counters, `visits` and `rejections`: "this step ran no more often than that many times")


@dataclass
class Ref:
    path: str


@dataclass
class Not:
    operand: Pred


@dataclass
class BinOp:
    op: str  # "and" | "or"
    left: Pred
    right: Pred


@dataclass
class AtMost:
    left: list[str]  # the refs added up on each side
    right: list[str]


Pred = Ref | Not | BinOp | AtMost


class PredicateError(ValueError):
    pass


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    pos = 0
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise PredicateError(f"unexpected character {text[pos:].strip()[:1]!r}")
        out.append(m.group(1))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, tokens: list[str]) -> None:
        self.t = tokens
        self.i = 0

    def peek(self) -> str | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def take(self) -> str:
        tok = self.peek()
        if tok is None:
            raise PredicateError("unexpected end of predicate")
        self.i += 1
        return tok

    def expr(self) -> Pred:
        left = self.and_()
        while self.peek() == "or":
            self.take()
            left = BinOp("or", left, self.and_())
        return left

    def and_(self) -> Pred:
        left = self.not_()
        while self.peek() == "and":
            self.take()
            left = BinOp("and", left, self.not_())
        return left

    def not_(self) -> Pred:
        if self.peek() == "not":
            self.take()
            return Not(self.not_())
        return self.atom()

    def atom(self) -> Pred:
        tok = self.take()
        if tok == "(":
            inner = self.expr()
            if self.take() != ")":
                raise PredicateError("expected `)`")
            return inner
        if tok in (")", "and", "or", "not", "+", "<="):
            raise PredicateError(f"unexpected `{tok}`")
        if self.peek() not in ("+", "<="):
            return Ref(tok)
        left = self.sum_(tok)
        if self.take() != "<=":
            raise PredicateError("expected `<=`")
        return AtMost(left, self.sum_(self.take()))

    def sum_(self, first: str) -> list[str]:
        refs = [first]
        while self.peek() == "+":
            self.take()
            refs.append(self.take())
        return refs


def parse_predicate(text: str) -> Pred:
    p = _Parser(_tokens(text))
    tree = p.expr()
    if p.peek() is not None:
        raise PredicateError(f"unexpected `{p.peek()}`")
    return tree


def predicate_refs(pred: Pred) -> list[str]:
    if isinstance(pred, Ref):
        return [pred.path]
    if isinstance(pred, Not):
        return predicate_refs(pred.operand)
    if isinstance(pred, AtMost):
        return [*pred.left, *pred.right]
    return predicate_refs(pred.left) + predicate_refs(pred.right)


def evaluate(pred: Pred, rec: RecordView) -> bool:
    if isinstance(pred, Ref):
        return bool(resolve(pred.path, rec))
    if isinstance(pred, Not):
        return not evaluate(pred.operand, rec)
    if isinstance(pred, AtMost):

        def total(refs: list[str]) -> int:
            return sum(v for r in refs if isinstance(v := resolve(r, rec), int))

        return total(pred.left) <= total(pred.right)
    if pred.op == "and":
        return evaluate(pred.left, rec) and evaluate(pred.right, rec)
    return evaluate(pred.left, rec) or evaluate(pred.right, rec)
