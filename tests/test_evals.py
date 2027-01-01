"""The eval's own code. Nothing here calls Claude."""

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals import grader
from evals.__main__ import regrade, split_for_resume, write
from evals.claude_cli import RunError, clean_env, parse
from evals.grader import ToolCall
from evals.questions import Question, QuestionFile
from evals.report import Call, Results, Run, is_private, to_markdown

KNOWN = {
    "search": frozenset({"query", "section", "size"}),
    "read": frozenset({"id"}),
    "find_stop": frozenset[str](),
    "plan": frozenset({"legs", "arrive_by", "minutes"}),
}
TODAY = date(2026, 12, 31)
MODEL = "claude-test"


def question(**fields: object) -> Question:
    return Question.model_validate({"id": "q", "group": "g", "prompt": "p", **fields})


def search(failed: bool = False, **args: object) -> ToolCall:
    return ToolCall("search", args, failed)


def grade(q: Question, calls: Sequence[ToolCall], known: Mapping[str, frozenset[str]]) -> list[str]:
    return grader.grade(q, calls, known, TODAY)


class TestGrader:
    @pytest.mark.parametrize(
        ("rule", "value", "passes"),
        [
            ("Gent", " gent ", True),
            ("Gent", "Aalst", False),
            (5, 5, True),
            (5, 10, False),
            ("Gent", ["gent"], True),
            ("Gent", ["Gent", "Aalst"], False),
            (["Economie", "Bedrijven"], "bedrijven", True),
            (["Economie", "Bedrijven"], "Sport", False),
            ({"contains": ["climate|cop"]}, "COP31 AND summit", True),
            ({"contains": ["climate|cop"]}, "summit", False),
            ({"contains": ["vrt", "gva"]}, ["gva", "vrt"], True),
            ({"contains": ["vrt", "gva"]}, ["gva"], False),
            ({"present": True}, "anything", True),
            ({"present": True}, None, False),
            ({"present": False}, None, True),
            ({"present": False}, "anything", False),
            ({"optional": 0}, None, True),
            ({"optional": 0}, 0, True),
            ({"optional": 0}, 5, False),
            ({"optional": ["all", "current"]}, "current", True),
            ({"optional": ["all", "current"]}, "planned", False),
            ("Gent-Sint-Pieters", "gent sint pieters", True),
            ("De Brouckère", "DE BROUCKERE", True),
            ("Gent", "Gent-Sint-Pieters", False),
        ],
    )
    def test_argument_rules(self, rule: object, value: object, passes: bool) -> None:
        q = question(expect=[{"tool": "search", "args": {"query": rule}}])
        assert (grade(q, [search(query=value)], KNOWN) == []) is passes

    def test_an_argument_may_have_two_names(self) -> None:
        q = question(expect=[{"tool": "search", "args": {"topic|section": "world"}}])
        assert grade(q, [search(section="world")], KNOWN) == []

    def test_ignores_arguments_the_tool_does_not_have(self) -> None:
        q = question(expect=[{"tool": "search", "args": {"page": 2}}])
        assert grade(q, [search(query="x", page=2)], KNOWN) != []

    def test_ungraded_arguments_do_not_matter(self) -> None:
        q = question(expect=[{"tool": "search", "args": {"query": "x"}}])
        assert grade(q, [search(query="x", size=50)], KNOWN) == []

    def test_every_expected_call_is_needed(self) -> None:
        q = question(expect=[{"tool": "search"}, {"tool": "read", "args": {"id": "a"}}])
        assert grade(q, [ToolCall("read", {"id": "a"}), search()], KNOWN) == []
        assert grade(q, [search()], KNOWN) == ["no successful call matches read(id=a)"]

    def test_a_failed_call_counts_only_if_it_is_corrected(self) -> None:
        q = question(max_calls=1, expect=[{"tool": "search", "args": {"section": "world"}}])
        assert grade(q, [search(failed=True, section="world")], KNOWN) != []
        assert grade(q, [search(failed=True, section="x"), search(section="world")], KNOWN) == []

    def test_other_tools_are_wrong_even_if_they_fail(self) -> None:
        q = question()
        assert grade(q, [], KNOWN) == []
        assert grade(q, [ToolCall("find_stop", {})], KNOWN) == []
        assert grade(q, [ToolCall("read", {}, failed=True)], KNOWN) == [
            "called read, which this question doesn't need"
        ]
        assert grade(question(allow=[]), [ToolCall("find_stop", {})], KNOWN) != []

    def test_call_limit_leaves_out_allowed_tools(self) -> None:
        q = question(max_calls=1, expect=[{"tool": "search"}])
        assert grade(q, [ToolCall("find_stop", {}), search()], KNOWN) == []
        assert grade(q, [search(), search()], KNOWN) == ["made 2 calls instead of at most 1"]

    def test_an_allowed_tool_may_have_a_limit(self) -> None:
        q = question(expect=[{"tool": "search"}], allow=[{"tool": "read", "max": 2}])
        read = ToolCall("read", {"id": "a"})
        assert grade(q, [search(), read, read], KNOWN) == []
        assert grade(q, [search(), read, read, read], KNOWN) == [
            "made 3 calls to read instead of at most 2"
        ]

    def test_an_allowed_call_may_need_certain_arguments(self) -> None:
        q = question(allow=[{"tool": "search", "args": {"section": "world"}}])
        assert grade(q, [search(section="world")], KNOWN) == []
        assert grade(q, [search(section="world"), search()], KNOWN) == [
            "called search in a way that this question doesn't allow"
        ]

    @pytest.mark.parametrize(
        ("value", "passes"),
        [
            ("2027-01-01T09:00", True),
            ("2027-01-01 09:00:00", True),
            ("2027-01-01T09:00+01:00", True),
            ("2027-01-01T08:00Z", True),
            ("2027-01-01T08:59", True),
            ("2027-01-01T09:00Z", False),
            ("2026-12-31T09:00", False),
            ("2027-01-02T09:00", False),
            ("2027-01-01T21:00", False),
            ("2027-01-01", False),
            ("09:00", False),
            ("tomorrow 9:00", False),
            (None, False),
        ],
    )
    def test_a_time_tomorrow(self, value: object, passes: bool) -> None:
        q = question(
            expect=[{"tool": "plan", "args": {"arrive_by": {"tomorrow": ["09:00", "08:59"]}}}]
        )
        assert (grade(q, [ToolCall("plan", {"arrive_by": value})], KNOWN) == []) is passes

    def test_tomorrow_depends_on_the_day_and_the_season(self) -> None:
        q = question(expect=[{"tool": "plan", "args": {"arrive_by": {"tomorrow": "09:00"}}}])
        call = ToolCall("plan", {"arrive_by": "2026-07-02T09:00+02:00"})
        assert grader.grade(q, [call], KNOWN, date(2026, 7, 1)) == []
        assert grader.grade(q, [call], KNOWN, date(2026, 7, 2)) != []

    @pytest.mark.parametrize(
        ("change", "passes"),
        [
            (lambda bus, train: [bus, train], True),
            (lambda bus, train: [bus | {"end": "leuven station"}, train], True),
            (lambda bus, train: [train, bus], False),
            (lambda bus, train: [train], False),
            (lambda bus, train: [bus, train, bus], False),
            (lambda bus, train: [bus | {"by": "train"}, train], False),
            (lambda bus, train: [bus | {"start": "Leuven Station"}, train], False),
            (lambda bus, train: [bus, train | {"end": "Gent"}], False),
            (lambda bus, train: [bus, {"by": "train", "start": "Leuven"}], False),
            (lambda bus, train: ["bus", "train"], False),
            (lambda bus, train: bus, False),
            (lambda bus, train: None, False),
        ],
    )
    def test_legs(
        self, change: Callable[[dict[str, str], dict[str, str]], object], passes: bool
    ) -> None:
        q = question(
            expect=[
                {
                    "tool": "plan",
                    "args": {
                        "legs": [
                            {"by": "De Lijn", "start": "Leuven Markt", "end": "Leuven Station"},
                            {"by": "train", "start": ["Leuven", "Louvain"], "end": "Mechelen"},
                        ]
                    },
                }
            ]
        )
        bus = {"by": "De Lijn", "start": "Leuven Markt", "end": "Leuven Station"}
        train = {"by": "train", "start": "Louvain", "end": "Mechelen"}
        call = ToolCall("plan", {"legs": change(bus, train)})
        assert (grade(q, [call], KNOWN) == []) is passes

    def test_an_end_that_is_left_out_is_not_graded(self) -> None:
        q = question(allow=[{"tool": "plan", "args": {"legs": [{"by": "train", "end": "Leuven"}]}}])
        leg = {"by": "train", "start": "anywhere", "end": "Leuven"}
        assert grade(q, [ToolCall("plan", {"legs": [leg]})], KNOWN) == []
        assert grade(q, [ToolCall("plan", {"legs": [leg | {"by": "metro"}]})], KNOWN) == [
            "called plan in a way that this question doesn't allow"
        ]

    def test_a_call_that_must_be_refused(self) -> None:
        q = question(
            strict=True, expect=[{"tool": "search", "args": {"query": "Gent"}, "fails": True}]
        )
        refused = search(failed=True, query="Gent")
        assert grade(q, [refused], KNOWN) == []
        assert grade(q, [], KNOWN) == ["no refused call matches search(query=Gent)"]
        assert grade(q, [search(query="Gent")], KNOWN) != []
        # Choosing one after the error.
        assert grade(q, [refused, search(query="Gent-Dampoort")], KNOWN) == [
            "a call to search succeeded with other arguments than expected"
        ]

    def test_strict_allows_no_other_successful_call(self) -> None:
        q = question(strict=True, expect=[{"tool": "search", "args": {"query": "x"}}])
        right, wrong = search(query="x"), search(query="y")
        assert grade(q, [search(failed=True, query="y"), right, right], KNOWN) == []
        assert grade(q, [wrong, right], KNOWN) != []
        assert grade(q.model_copy(update={"strict": False}), [wrong, right], KNOWN) == []


def init(**changes: object) -> dict[str, object]:
    return {
        "type": "system",
        "subtype": "init",
        "model": MODEL,
        "tools": ["mcp__transit__search"],
        "mcp_servers": [{"name": "transit", "status": "connected"}],
        **changes,
    }


def message(role: str, *blocks: dict[str, object]) -> dict[str, object]:
    return {"type": role, "message": {"content": list(blocks)}}


def tool_use(call_id: str, **args: object) -> dict[str, object]:
    return {"type": "tool_use", "id": call_id, "name": "mcp__transit__search", "input": args}


RESULT: dict[str, object] = {
    "type": "result",
    "is_error": False,
    "result": "Done.",
    "total_cost_usd": 0.5,
}


def lines(*events: dict[str, object]) -> str:
    return "\n".join(map(json.dumps, events)) + "\n"


class TestParse:
    def test_reads_calls_and_which_of_them_failed(self) -> None:
        output = lines(
            init(),
            message("assistant", {"type": "text", "text": "Searching."}, tool_use("1", query="a")),
            message("user", {"type": "tool_result", "tool_use_id": "1", "is_error": True}),
            message("assistant", tool_use("2", query="b")),
            message("user", {"type": "tool_result", "tool_use_id": "2", "content": "ok"}),
            {"type": "rate_limit_event"},
            RESULT,
            {"type": "system", "subtype": "something_after_the_result"},
        )
        transcript = parse(output, server="transit", model=MODEL)
        assert transcript.calls == (search(query="a", failed=True), search(query="b"))
        assert transcript.answer == "Done."
        assert transcript.cost_usd == 0.5

    @pytest.mark.parametrize(
        ("output", "message"),
        [
            (lines(init()), "without a result"),
            ("not json\n", "unreadable output"),
            (
                lines(init(), {**RESULT, "is_error": True, "result": "usage limit reached"}),
                "usage limit reached",
            ),
            (lines(init(model="claude-other"), RESULT), "ran on claude-other"),
            (lines(init(mcp_servers=[{"name": "transit", "status": "failed"}]), RESULT), "failed"),
            (
                lines(
                    init(
                        mcp_servers=[
                            {"name": "transit", "status": "connected"},
                            {"name": "gmail", "status": "connected"},
                        ]
                    ),
                    RESULT,
                ),
                "gmail",
            ),
            (lines(init(tools=["Bash", "mcp__transit__search"]), RESULT), "other tools.*Bash"),
        ],
    )
    def test_an_unusable_run_is_an_error(self, output: str, message: str) -> None:
        with pytest.raises(RunError, match=message):
            parse(output, server="transit", model=MODEL)


def test_the_calling_environment_does_not_leak_in() -> None:
    env = clean_env(
        {"PATH": "p", "CLAUDE_EFFORT": "max", "ANTHROPIC_API_KEY": "k", "CLAUDE_CONFIG_DIR": "c"}
    )
    assert env["PATH"] == "p"
    assert env["CLAUDE_CONFIG_DIR"] == "c"
    assert "CLAUDE_EFFORT" not in env
    assert "ANTHROPIC_API_KEY" not in env


def example_results() -> Results:
    return Results(
        date="2026-12-23",
        model=MODEL,
        effort="medium",
        claude_code="1.0",
        server_commit="abc",
        uncommitted_changes=False,
        runs_per_question=2,
        api_cost_usd=0,
        runs=[
            Run(
                asked_on=TODAY,
                question="a",
                run=1,
                calls=[Call(tool="search", args={}, failed=False)] * 2,
            ),
            Run(asked_on=TODAY, question="a", run=2, error="timed out"),
            Run(asked_on=TODAY, question="b", run=1, problems=["wrong tool"]),
            Run(asked_on=TODAY, question="b", run=2, problems=["wrong tool"]),
        ],
    )


def test_resuming_repeats_only_the_errors() -> None:
    results = example_results()
    a, b = question(id="a"), question(id="b")
    done, jobs = split_for_resume(results, [a, b])
    assert done == [r for r in results.runs if r.error is None]
    assert jobs == [(a, 2)]


def test_regrading_keeps_the_calls_and_the_errors() -> None:
    before = example_results()
    questions = [question(id="a", expect=[{"tool": "read"}], allow=["search"]), question(id="b")]
    after = regrade(before, "old.json", questions, KNOWN)
    assert [r.calls for r in after.runs] == [r.calls for r in before.runs]
    assert after.runs[0].problems == ["no successful call matches read()"]
    assert after.runs[1].error == "timed out"
    assert after.runs[2].passed
    assert "[`old.json`](old.json)" in to_markdown("transit", after, questions)


def test_report_keeps_gaps_and_errors_apart() -> None:
    questions = [question(id="a"), question(id="b", gap="no paging")]
    page = to_markdown("transit", example_results(), questions)
    assert "Without the known gaps: 1/1 (100%)" in page
    assert "Known gaps: 0/2 (0%)" in page
    assert "All questions: 1/3 (33%)" in page
    assert "| g (known gap) | 0/2 (0%) |" in page
    assert "| `a` | g | 1/1 (100%) | 2.0 |" in page
    assert "`a` run 2: timed out" in page
    assert "Run 1: wrong tool. Made: no calls" in page


def test_report_without_gaps_has_one_score() -> None:
    page = to_markdown("transit", example_results(), [question(id="a"), question(id="b")])
    assert "**All questions: 1/3 (33%)**" in page
    assert "nown gaps" not in page


def test_typos_and_duplicate_ids_are_rejected() -> None:
    with pytest.raises(ValidationError):
        question(expects=[])
    with pytest.raises(ValidationError, match="unique"):
        QuestionFile(question=(question(), question()))


def test_a_place_stands_for_its_names() -> None:
    def file(place: str) -> QuestionFile:
        expect = [
            {"tool": "plan", "args": {"legs": [{"by": "train", "start": {"place": place}}]}},
            {"tool": "search", "args": {"query": {"optional": {"place": place}}}},
        ]
        return QuestionFile.model_validate(
            {
                "place": {"leuven": ["Leuven", "Louvain"]},
                "question": [{"id": "q", "group": "g", "prompt": "p", "expect": expect}],
            }
        )

    [q] = file("leuven").question
    leg = {"by": "train", "start": "Louvain", "end": "x"}
    assert grade(q, [ToolCall("plan", {"legs": [leg]}), search(query="Leuven")], KNOWN) == []
    with pytest.raises(ValidationError, match="unknown place: gent"):
        file("gent")


@pytest.mark.parametrize(
    ("text", "private"),
    [
        ("someone@example.com", True),
        (r"C:\Users\someone\project", True),
        (json.dumps(r"in D:\project"), True),
        ("/home/someone/project", True),
        ("https://www.delijn.be/nl/haltes/103761/", False),
        ('{"by": "train", "start": "Leuven", "arrive_by": "2027-01-01T09:00"}', False),
    ],
)
def test_recognises_private_details(text: str, private: bool) -> None:
    assert is_private(text) is private


def test_only_results_without_private_details_go_to_the_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw, public = tmp_path / "raw", tmp_path / "results"
    raw.mkdir()
    questions = [question(id="a"), question(id="b")]
    results = example_results()
    leaking = results.model_copy(
        update={
            "runs": [
                Run(asked_on=TODAY, question="a", run=1, error="no login for me@example.com"),
                *results.runs[1:],
            ]
        }
    )
    page = write(leaking, raw, public, "transit", questions)
    assert page.parent == raw
    assert not public.exists()
    assert "Not saved" in capsys.readouterr().err

    page = write(results, raw, public, "transit", questions)
    assert page.parent == public
    assert len(list(public.iterdir())) == 2


def test_results_have_no_place_for_an_answer() -> None:
    assert "answer" not in {*Run.model_fields, *Results.model_fields, *Call.model_fields}
