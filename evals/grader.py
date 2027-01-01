"""Grade a run by its tool calls: names and arguments only, never the answer text."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from evals.questions import (
    Contains,
    ExpectedCall,
    Leg,
    Optional,
    Present,
    Question,
    Rule,
    Tomorrow,
)

type KnownArgs = Mapping[str, frozenset[str]]
"""The argument names in each tool's schema."""

BRUSSELS = ZoneInfo("Europe/Brussels")


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool: str
    args: Mapping[str, object]
    failed: bool = False


def grade(
    question: Question, calls: Sequence[ToolCall], known_args: KnownArgs, asked_on: date
) -> list[str]:
    """What is wrong with these calls. An empty list is a pass.

    A failed call only meets an expectation that says the server refuses it. It isn't held
    against the run either if a later call does better: recovering from an error message is
    what the messages are for.
    """

    def fits(expected: ExpectedCall, call: ToolCall) -> bool:
        return _fits(expected, call, known_args, asked_on)

    expected_tools = {e.tool for e in question.expect}
    allowed = [[c for c in calls if fits(a, c)] for a in question.allow]
    extra = [c for c in calls if not any(c in group for group in allowed)]
    sometimes = {a.tool for a in question.allow}
    problems = [
        f"called {tool} in a way that this question doesn't allow"
        if tool in sometimes
        else f"called {tool}, which this question doesn't need"
        for tool in sorted({c.tool for c in extra} - expected_tools)
    ]
    problems.extend(
        f"no {'refused' if expected.fails else 'successful'} call matches {describe(expected)}"
        for expected in question.expect
        if not any(call.failed == expected.fails and fits(expected, call) for call in calls)
    )
    if question.strict:
        wrong = {
            c.tool
            for c in extra
            if c.tool in expected_tools
            and not c.failed
            and not any(not e.fails and fits(e, c) for e in question.expect)
        }
        problems.extend(
            f"a call to {tool} succeeded with other arguments than expected"
            for tool in sorted(wrong)
        )
    for rule, group in zip(question.allow, allowed, strict=True):
        made = sum(not c.failed for c in group)
        if rule.max is not None and made > rule.max:
            problems.append(f"made {made} calls to {rule.tool} instead of at most {rule.max}")

    counted = sum(not c.failed for c in extra)
    if question.max_calls is not None and counted > question.max_calls:
        problems.append(f"made {counted} calls instead of at most {question.max_calls}")
    return problems


def describe(expected: ExpectedCall) -> str:
    return f"{expected.tool}({', '.join(_describe(*item) for item in expected.args.items())})"


def _describe(name: str, rule: Rule) -> str:
    match rule:
        case Present():
            return f"{name} {'given' if rule.present else 'left out'}"
        case Contains():
            return f"{name} containing {' and '.join(rule.contains)}"
        case Optional():
            return f"{_describe(name, rule.optional)} or left out"
        case Tomorrow():
            return f"{name}=tomorrow {' or '.join(f'{t:%H:%M}' for t in _several(rule.tomorrow))}"
        case tuple():
            legs = [_describe_leg(item) for item in rule if isinstance(item, Leg)]
            return f"{name}={', then '.join(legs) if legs else ' or '.join(map(str, rule))}"
        case _:
            return f"{name}={rule}"


def _describe_leg(leg: Leg) -> str:
    # The first name is enough to recognise a place.
    start, end = ("any" if p is None else _several(p)[0] for p in (leg.start, leg.end))
    return f"{leg.by} from {start} to {end}"


def _fits(expected: ExpectedCall, call: ToolCall, known_args: KnownArgs, asked_on: date) -> bool:
    if call.tool != expected.tool:
        return False
    # The server ignores arguments it doesn't have, so a made-up one achieves nothing.
    known = known_args.get(call.tool, frozenset())
    given = {k: v for k, v in call.args.items() if k in known and v is not None}
    return all(
        _accepts(rule, next((given[n] for n in names.split("|") if n in given), None), asked_on)
        for names, rule in expected.args.items()
    )


def _accepts(rule: Rule, value: object, asked_on: date) -> bool:
    if isinstance(rule, Present):
        return rule.present == (value is not None)
    if isinstance(rule, Optional):
        return value is None or _accepts(rule.optional, value, asked_on)
    if value is None:
        return False
    if isinstance(rule, Tomorrow):
        return _is_tomorrow(rule, value, asked_on)
    if isinstance(rule, Contains):
        text = _normalise(value)
        return all(any(o in text for o in _normalise(c).split("|")) for c in rule.contains)
    if isinstance(rule, tuple) and (legs := [item for item in rule if isinstance(item, Leg)]):
        return (
            isinstance(value, list) and len(value) == len(legs) and all(map(_same_leg, legs, value))
        )
    if isinstance(value, list) and len(value) == 1:
        value = value[0]  # a list of one is the same request as the item itself
    return _is_one_of(_several(rule), value)


def _is_tomorrow(rule: Tomorrow, value: object, asked_on: date) -> bool:
    try:
        given = datetime.fromisoformat(str(value).strip())
    except ValueError:
        return False
    # The server reads a time without an offset as Belgian time.
    given = given.replace(tzinfo=BRUSSELS) if given.tzinfo is None else given.astimezone(BRUSSELS)
    day = asked_on + timedelta(days=1)
    return given.date() == day and given.time() in _several(rule.tomorrow)


def _same_leg(leg: Leg, given: object) -> bool:
    return (
        isinstance(given, dict)
        and given.get("by") == leg.by
        and all(
            names is None or _is_one_of(_several(names), given.get(end))
            for end, names in (("start", leg.start), ("end", leg.end))
        )
    )


def _several[T](value: T | tuple[T, ...]) -> tuple[T, ...]:
    return value if isinstance(value, tuple) else (value,)


def _is_one_of(accepted: Sequence[object], value: object) -> bool:
    return _plain(value) in map(_plain, accepted)


def _normalise(value: object) -> str:
    return str(value).strip().casefold()


def _plain(value: object) -> str:
    """Without accents and punctuation too: "Gent Sint Pieters" is "Gent-Sint-Pieters"."""
    letters = unicodedata.normalize("NFKD", _normalise(value))
    return " ".join(re.findall(r"\w+", "".join(c for c in letters if not unicodedata.combining(c))))
