import itertools
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import pytest

from semantic_lab.agent import answer, loop
from semantic_lab.agent.loop import STEP_LIMIT, Run, run
from semantic_lab.agent.model import (
    Call,
    ContextFull,
    ModelFailure,
    Reply,
    ToolSpec,
    Turn,
)
from semantic_lab.agent.prompt import SYSTEM
from semantic_lab.agent.tools.base import ServiceFailure, Tool, ToolError, ToolResult
from tests.support.scripted import ScriptedModel, call

ROWS = [["2025-Q1", 2382767.28]]
FINAL = call("final_answer", rows=ROWS, explanation="By quarter.")


@dataclass
class Fake:
    """A tool that records its calls and answers with the next of its outcomes, or the last
    one again."""

    name: str
    outcomes: list[ToolResult | Exception] = field(default_factory=list)
    calls: list[Mapping[str, object]] = field(default_factory=list)

    def tool(self) -> Tool:
        spec = ToolSpec(
            name=self.name,
            description="A fake.",
            parameters={"type": "object", "properties": {}},
        )
        return Tool(spec=spec, run=self.run)

    def run(self, arguments: Mapping[str, object]) -> ToolResult:
        self.calls.append(arguments)
        outcome = self.outcomes[min(len(self.calls), len(self.outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def result(text: str, rows: int | None = None, cut: bool = False) -> ToolResult:
    return ToolResult(text=text, rows=rows, cut=cut)


def ticking() -> Callable[[], float]:
    """A clock that steps by one second a reading."""
    counter = itertools.count()
    return lambda: float(next(counter))


def go(
    replies: list[Reply | BaseException],
    *tools: Fake,
    **options: object,
) -> tuple[Run, list[dict[str, object]], ScriptedModel]:
    model = ScriptedModel(replies)
    events: list[dict[str, object]] = []
    options.setdefault("clock", ticking())
    outcome = run(
        model,
        "cube",
        [fake.tool() for fake in tools],
        "Revenue by quarter?",
        emit=events.append,
        **options,  # type: ignore[arg-type]  # the options are the keywords of run
    )
    return outcome, events, model


def kinds(events: list[dict[str, object]]) -> list[object]:
    return [event["event"] for event in events]


def silent(text: str = "", cut_short: bool = False) -> Reply:
    return Reply(
        call=None, text=text, seconds=0.5, prompt_tokens=7, output_tokens=3, cut_short=cut_short
    )


def test_a_script_of_two_tools_and_an_answer_gives_an_answered_run() -> None:
    meta = Fake("cube_meta", [result("views...", None)])
    query = Fake("cube_query", [result('{"columns": ["q"], "rows": [["2025-Q1"]]}', rows=1)])

    outcome, events, model = go(
        [call("cube_meta"), call("cube_query", measures=["sales.revenue"]), FINAL],
        meta,
        query,
    )

    assert outcome == Run("answered", "", ROWS, "By quarter.", 3, 5.0)
    assert kinds(events) == ["start", "call", "call", "call", "end"]
    assert meta.calls == [{}]
    assert query.calls == [{"measures": ["sales.revenue"]}]
    assert [event["step"] for event in events[1:4]] == [1, 2, 3]
    assert events[-1] == {
        "event": "end",
        "outcome": "answered",
        "detail": "",
        "steps": 3,
        "seconds": 5.0,
        "rows": ROWS,
        "explanation": "By quarter.",
        "text": None,
    }
    assert len(model.seen) == 3


def test_the_call_events_hold_every_field_of_the_trace() -> None:
    meta = Fake("cube_meta", [result("views...", None)])
    query = Fake("cube_query", [result('{"rows": []}', rows=4, cut=True)])

    _, events, _ = go(
        [call("cube_meta"), call("cube_query", measures=["sales.revenue"]), FINAL], meta, query
    )

    assert events[1] == {
        "event": "call",
        "step": 1,
        "tool": "cube_meta",
        "arguments": {},
        "ok": True,
        "error": None,
        "rows": None,
        "chars": len("views..."),
        "cut": False,
        "read_from_text": None,
        "seconds": 1.0,
        "model_seconds": 0.5,
        "prompt_tokens": 100,
        "output_tokens": 10,
    }
    assert events[2]["rows"] == 4
    assert events[2]["cut"] is True
    assert events[2]["chars"] == len('{"rows": []}')
    assert events[2]["arguments"] == {"measures": ["sales.revenue"]}
    assert events[3] == {
        "event": "call",
        "step": 3,
        "tool": "final_answer",
        "arguments": {"rows": ROWS, "explanation": "By quarter."},
        "ok": True,
        "error": None,
        "rows": 1,
        "chars": 0,
        "cut": False,
        "read_from_text": 0,
        "seconds": 0.0,
        "model_seconds": 0.5,
        "prompt_tokens": 100,
        "output_tokens": 10,
    }


def test_a_number_the_model_wrote_as_text_ends_the_run_answered_and_the_event_counts_it() -> None:
    sent = [["168996"]]

    outcome, events, _ = go([call("final_answer", rows=sent, explanation="Kilograms.")])

    assert (outcome.outcome, outcome.rows, outcome.steps) == ("answered", [[168996]], 1)
    assert events[1]["read_from_text"] == 1
    assert events[1]["arguments"] == {"rows": sent, "explanation": "Kilograms."}
    assert events[-1]["rows"] == [[168996]]


def test_a_number_text_with_a_control_character_around_it_does_not_end_the_run_in_an_exception() -> None:
    sent = [["\x1c96"]]

    outcome, _, _ = go([call("final_answer", rows=sent, explanation="Kilograms.")])

    assert (outcome.outcome, outcome.rows) == ("answered", [[96]])


def test_a_refused_answer_counts_no_number_read_from_text() -> None:
    bad = call("final_answer", rows=[["1"], ["2", "3"]], explanation="x")

    _, events, _ = go([bad, FINAL])

    assert (events[1]["ok"], events[1]["read_from_text"]) == (False, None)


def test_the_second_request_holds_one_turn_with_the_first_result() -> None:
    meta = Fake("cube_meta", [result("views...")])

    _, _, model = go([call("cube_meta"), FINAL], meta)

    system, question, turns, specs = model.seen[0]
    assert (system, question, turns) == (SYSTEM, "Revenue by quarter?", ())
    assert [spec.name for spec in specs] == ["cube_meta", "final_answer"]
    assert specs[-1] is answer.SPEC
    assert model.seen[1][2] == (Turn(Call("cube_meta", {}), "views..."),)
    assert model.seen[1][1] == question


def test_the_question_carries_the_columns_the_caller_named() -> None:
    _, events, model = go(
        [FINAL],
        Fake("cube_meta"),
        columns=["quarter", "revenue"],
    )

    assert model.seen[0][1].endswith("\nColumns of the answer, in order: quarter, revenue.")
    assert events[0]["columns"] == ["quarter", "revenue"]


def test_a_tool_error_goes_back_as_the_result_and_the_run_goes_on() -> None:
    query = Fake("cube_query", [ToolError("no such member")])

    outcome, events, model = go([call("cube_query"), FINAL], query)

    assert outcome.outcome == "answered"
    assert model.seen[1][2][0].result == '{"error": "no such member"}'
    assert events[1]["ok"] is False
    assert events[1]["error"] == "no such member"
    assert events[1]["rows"] is None
    assert events[1]["seconds"] == 1.0
    assert events[1]["chars"] == len('{"error": "no such member"}')


def test_a_call_to_a_tool_the_profile_lacks_is_refused_with_the_tools_it_has() -> None:
    meta = Fake("cube_meta")
    query = Fake("cube_query")

    outcome, events, model = go([call("sql_query", sql="select 1"), FINAL], meta, query)

    refusal = (
        "sql_query is no tool here; the tools are cube_meta, cube_query and final_answer"
    )
    assert model.seen[1][2][0].result == json.dumps({"error": refusal})
    assert events[1]["error"] == refusal
    assert events[1]["ok"] is False
    assert meta.calls == query.calls == []
    assert outcome.outcome == "answered"


def test_an_empty_tool_name_is_refused_as_a_call_that_names_no_tool() -> None:
    outcome, events, model = go([call(""), FINAL], Fake("cube_meta"))

    refusal = "the call names no tool; the tools are cube_meta and final_answer"
    assert model.seen[1][2][0].result == json.dumps({"error": refusal})
    assert events[1]["tool"] == ""
    assert events[1]["ok"] is False
    assert outcome.outcome == "answered"


def test_a_profile_with_no_tool_names_final_answer_alone() -> None:
    _, events, model = go([call("cube_meta"), FINAL])

    refusal = "cube_meta is no tool here; the tools are final_answer"
    assert model.seen[1][2][0].result == json.dumps({"error": refusal})
    assert events[0]["tools"] == ["final_answer"]


def test_arguments_that_are_no_map_go_back_as_an_error_and_the_tool_does_not_run() -> None:
    meta = Fake("cube_meta")
    bad = Reply(
        call=Call("cube_meta", ["sales.revenue"]),  # type: ignore[arg-type]  # the point
        text="",
        seconds=0.5,
        prompt_tokens=None,
        output_tokens=None,
        cut_short=False,
    )

    outcome, events, model = go([bad, FINAL], meta)

    refusal = "the arguments of cube_meta must be an object, not a list"
    assert model.seen[1][2][0].result == json.dumps({"error": refusal})
    assert model.seen[1][2][0].call == Call("cube_meta", {})
    assert events[1]["arguments"] == ["sales.revenue"]
    assert events[1]["prompt_tokens"] is None
    assert meta.calls == []
    assert outcome.outcome == "answered"


def test_the_same_refused_call_three_times_ends_the_run_and_the_tool_ran_twice() -> None:
    query = Fake("cube_query", [ToolError("no such member")])
    same = call("cube_query", measures=["sales.income"])

    outcome, events, model = go([same, same, same, FINAL], query)

    detail = "the model sent the same call a third time"
    assert (outcome.outcome, outcome.detail, outcome.steps) == ("repeated_call", detail, 3)
    assert outcome.rows is None
    assert query.calls == [{"measures": ["sales.income"]}] * 2
    assert kinds(events) == ["start", "call", "call", "call", "end"]
    assert events[3]["ok"] is False
    assert events[3]["error"] == detail
    assert events[3]["chars"] == 0
    assert events[-1]["outcome"] == "repeated_call"
    assert events[-1]["steps"] == 3
    assert len(model.seen) == 3


def test_the_same_call_three_times_with_two_answers_ends_the_same_way() -> None:
    query = Fake("cube_query", [result("one"), result("two")])
    same = call("cube_query", limit=5)

    outcome, events, _ = go([same, same, same], query)

    assert outcome.outcome == "repeated_call"
    assert outcome.steps == 3
    assert len(query.calls) == 2
    assert [event["ok"] for event in events[1:4]] == [True, True, False]


def test_the_same_refused_call_twice_and_then_another_call_goes_on() -> None:
    query = Fake("cube_query", [ToolError("no")])

    outcome, _, _ = go(
        [
            call("cube_query", limit=1),
            call("cube_query", limit=1),
            call("cube_query", limit=2),
            FINAL,
        ],
        query,
    )

    assert outcome.outcome == "answered"
    assert len(query.calls) == 3


def test_a_call_another_and_the_first_twice_more_is_no_third_repeat() -> None:
    query = Fake("cube_query", [result("x")])
    one = call("cube_query", limit=1)
    other = call("cube_query", limit=2)

    outcome, _, _ = go([one, other, one, one, FINAL], query)

    assert outcome.outcome == "answered"
    assert outcome.steps == 5


def test_a_call_that_comes_back_after_two_others_is_no_repeat() -> None:
    query = Fake("cube_query", [result("x")])
    one = call("cube_query", limit=1)

    outcome, _, _ = go(
        [one, one, call("cube_query", limit=2), one, one, FINAL], query
    )

    assert outcome.outcome == "answered"


def test_the_same_arguments_in_another_key_order_are_the_same_call() -> None:
    query = Fake("cube_query", [result("x")])
    first = call("cube_query", measures=["a"], limit=1, time={"dimension": "d", "x": 1})
    second = call("cube_query", limit=1, time={"x": 1, "dimension": "d"}, measures=["a"])

    outcome, _, _ = go([first, second, first], query)

    assert outcome.outcome == "repeated_call"


def test_arguments_that_differ_in_an_int_and_a_float_of_one_value_are_two_calls() -> None:
    query = Fake("cube_query", [result("x")])

    outcome, _, _ = go(
        [
            call("cube_query", limit=5),
            call("cube_query", limit=5.0),
            call("cube_query", limit=5),
            call("cube_query", limit=5.0),
            call("cube_query", limit=True),
            FINAL,
        ],
        query,
    )

    assert outcome.outcome == "answered"


def test_a_call_with_the_same_arguments_to_another_tool_is_another_call() -> None:
    first = Fake("a", [result("x")])
    second = Fake("b", [result("x")])

    outcome, _, _ = go(
        [call("a"), call("b"), call("a"), call("b"), FINAL],
        first,
        second,
    )

    assert outcome.outcome == "answered"


def test_a_final_answer_sent_three_times_is_a_repeated_call() -> None:
    bad = call("final_answer", rows=[["a"], ["b", "c"]], explanation="x")

    outcome, _, _ = go([bad, bad, bad], Fake("cube_meta"))

    assert outcome.outcome == "repeated_call"


def test_a_call_with_deep_arguments_is_compared_and_traced_without_a_crash() -> None:
    deep: object = "x"
    for _ in range(500):
        deep = [deep]
    query = Fake("cube_query", [result("x")])
    same = call("cube_query", deep=deep)

    outcome, events, _ = go([same, same, same], query)

    assert outcome.outcome == "repeated_call"
    json.dumps(events[1]["arguments"])


def test_the_step_limit_ends_a_run_that_gives_no_answer() -> None:
    query = Fake("cube_query", [result("x")])

    outcome, events, model = go(
        [call("cube_query", limit=n) for n in range(5)],
        query,
        step_limit=3,
    )

    assert outcome.outcome == "step_limit"
    assert outcome.detail == "no answer after 3 steps"
    assert outcome.steps == 3
    assert len(model.seen) == 3
    assert events[0]["step_limit"] == 3
    assert events[-1]["outcome"] == "step_limit"
    assert kinds(events) == ["start", "call", "call", "call", "end"]


def test_the_default_step_limit_is_ten() -> None:
    assert STEP_LIMIT == 10
    query = Fake("cube_query", [result("x")])

    outcome, _, model = go([call("cube_query", limit=n) for n in range(20)], query)

    assert outcome.detail == "no answer after 10 steps"
    assert len(model.seen) == 10


def test_a_step_limit_of_one_still_lets_a_final_answer_through() -> None:
    outcome, events, _ = go([FINAL], Fake("cube_meta"), step_limit=1)

    assert outcome.outcome == "answered"
    assert outcome.steps == 1
    assert events[0]["step_limit"] == 1


def test_a_step_limit_of_one_ends_on_a_call_that_is_no_answer_and_says_step_in_the_singular() -> None:
    outcome, _, model = go(
        [call("cube_meta"), FINAL], Fake("cube_meta", [result("x")]), step_limit=1
    )

    assert outcome.outcome == "step_limit"
    assert outcome.detail == "no answer after 1 step"
    assert len(model.seen) == 1


def test_a_step_limit_of_zero_asks_the_model_nothing() -> None:
    outcome, events, model = go([FINAL], Fake("cube_meta"), step_limit=0)

    assert outcome.outcome == "step_limit"
    assert outcome.detail == "no answer after 0 steps"
    assert outcome.steps == 0
    assert model.seen == []
    assert kinds(events) == ["start", "end"]


def test_a_negative_step_limit_is_refused_before_anything_happens() -> None:
    events: list[dict[str, object]] = []

    with pytest.raises(ValueError, match="step_limit"):
        run(ScriptedModel([]), "cube", [], "q", step_limit=-1, emit=events.append)

    assert events == []


def test_a_final_answer_on_the_last_allowed_step_is_accepted() -> None:
    query = Fake("cube_query", [result("x")])

    outcome, _, _ = go(
        [call("cube_query", limit=1), call("cube_query", limit=2), FINAL],
        query,
        step_limit=3,
    )

    assert outcome.outcome == "answered"
    assert outcome.steps == 3


def test_a_refused_final_answer_on_the_last_step_ends_at_the_step_limit() -> None:
    bad = call("final_answer", rows=[["a"], ["b", "c"]], explanation="x")

    outcome, events, _ = go([bad], Fake("cube_meta"), step_limit=1)

    assert outcome.outcome == "step_limit"
    assert events[1]["ok"] is False


def test_a_reply_with_no_call_ends_as_no_call_with_the_first_2000_characters() -> None:
    text = "x" * 2_500

    outcome, events, _ = go([silent(text)], Fake("cube_meta"))

    assert outcome.outcome == "no_call"
    assert outcome.detail == "the reply held no call"
    assert outcome.steps == 0
    assert events[-1]["text"] == "x" * 2_000
    assert events[-1]["rows"] is None
    assert kinds(events) == ["start", "end"]


def test_a_reply_cut_at_the_cap_says_so() -> None:
    outcome, events, _ = go([silent("{", cut_short=True)], Fake("cube_meta"))

    assert outcome.detail == "the reply ended at the cap on its length"
    assert events[-1]["text"] == "{"


def test_a_reply_text_no_encoding_can_hold_reaches_the_trace_as_strict_json() -> None:
    from semantic_lab.agent import trace

    _, events, _ = go([silent("a\udc00b")], Fake("cube_meta"))

    written = trace.line(events[-1])
    written.encode("utf-8")
    assert json.loads(written)["text"] == "a\udc00b"


def test_a_model_failure_ends_as_model_error_with_its_text() -> None:
    outcome, events, _ = go([ModelFailure("ollama: HTTP 404")], Fake("cube_meta"))

    assert (outcome.outcome, outcome.detail) == ("model_error", "ollama: HTTP 404")
    assert events[-1]["outcome"] == "model_error"
    assert events[-1]["text"] is None


def test_a_full_context_ends_as_context_full() -> None:
    outcome, events, _ = go([ContextFull("the prompt fills the window")], Fake("cube_meta"))

    assert (outcome.outcome, outcome.detail) == ("context_full", "the prompt fills the window")
    assert events[-1]["outcome"] == "context_full"


def test_a_store_that_does_not_answer_ends_the_run_as_service_error() -> None:
    query = Fake("cube_query", [ServiceFailure("cube", "load: HTTP 500")])

    outcome, events, model = go([call("cube_query"), FINAL], query)

    assert outcome.outcome == "service_error"
    assert outcome.detail == "cube: load: HTTP 500"
    assert outcome.steps == 1
    assert kinds(events) == ["start", "call", "end"]
    assert events[1]["ok"] is False
    assert events[1]["error"] == "cube: load: HTTP 500"
    assert events[1]["chars"] == 0
    assert events[1]["seconds"] == 1.0
    assert events[-1]["detail"] == "cube: load: HTTP 500"
    assert len(model.seen) == 1


def test_a_tool_that_raises_something_else_closes_the_trace_and_lets_the_exception_out() -> None:
    boom = RuntimeError("connection to postgresql://lab:hunter2@db/x failed")
    query = Fake("cube_query", [boom])
    events: list[dict[str, object]] = []

    with pytest.raises(RuntimeError) as caught:
        run(
            ScriptedModel([call("cube_query"), FINAL]),
            "cube",
            [query.tool()],
            "q",
            emit=events.append,
            secrets=["hunter2"],
            clock=ticking(),
        )

    assert caught.value is boom
    assert kinds(events) == ["start", "call", "end"]
    detail = "cube_query: failed with RuntimeError"
    assert events[1]["ok"] is False
    assert events[1]["error"] == detail
    assert events[1]["seconds"] == 1.0
    assert events[1]["chars"] == 0
    assert events[-1]["outcome"] == "service_error"
    assert events[-1]["detail"] == detail
    assert events[-1]["steps"] == 1
    assert "hunter2" not in json.dumps(events)
    assert "connection to" not in json.dumps(events)


def raising(error: Exception) -> Callable[..., object]:
    def fail(*args: object) -> object:
        raise error

    return fail


@pytest.mark.parametrize(
    ("target", "name", "reply"),
    [
        (answer, "check", FINAL),
        (loop._Session, "resolve", call("cube_query")),
    ],
)
def test_an_answer_check_or_a_lookup_that_raises_something_else_closes_the_trace(
    monkeypatch: pytest.MonkeyPatch, target: object, name: str, reply: Reply
) -> None:
    boom = RuntimeError("password hunter2 in the message")
    monkeypatch.setattr(target, name, raising(boom))
    model = ScriptedModel([reply, FINAL])
    events: list[dict[str, object]] = []

    with pytest.raises(RuntimeError) as caught:
        run(
            model,
            "cube",
            [Fake("cube_query", [result("x")]).tool()],
            "q",
            emit=events.append,
            clock=ticking(),
        )

    assert caught.value is boom
    assert kinds(events) == ["start", "call", "end"]
    assert reply.call is not None
    detail = f"{reply.call.tool}: failed with RuntimeError"
    assert events[1]["ok"] is False
    assert events[1]["error"] == detail
    assert events[-1]["outcome"] == "service_error"
    assert events[-1]["detail"] == detail
    assert events[-1]["steps"] == 1
    assert "hunter2" not in json.dumps(events)
    assert len(model.seen) == 1


def test_a_tool_that_raises_something_else_runs_no_more_steps() -> None:
    query = Fake("cube_query", [KeyError("x")])
    model = ScriptedModel([call("cube_query"), FINAL])

    with pytest.raises(KeyError):
        run(model, "cube", [query.tool()], "q")

    assert len(model.seen) == 1


def test_a_model_that_raises_something_else_closes_the_trace_and_lets_the_exception_out() -> None:
    boom = KeyError("token hunter2 not found")
    model = ScriptedModel([call("cube_meta"), boom])
    events: list[dict[str, object]] = []

    with pytest.raises(KeyError) as caught:
        run(
            model,
            "cube",
            [Fake("cube_meta", [result("x")]).tool()],
            "q",
            emit=events.append,
            secrets=["hunter2"],
            clock=ticking(),
        )

    assert caught.value is boom
    assert kinds(events) == ["start", "call", "end"]
    assert events[-1]["outcome"] == "model_error"
    assert events[-1]["detail"] == "scripted: failed with KeyError"
    assert events[-1]["steps"] == 1
    assert events[-1]["text"] is None
    assert "hunter2" not in json.dumps(events)
    assert "token" not in events[-1]["detail"]  # type: ignore[operator]  # a str


def test_a_model_that_raises_on_its_first_request_still_gets_a_start_and_an_end() -> None:
    boom = ValueError("bad")
    events: list[dict[str, object]] = []

    with pytest.raises(ValueError) as caught:
        run(ScriptedModel([boom]), "cube", [], "q", emit=events.append, clock=ticking())

    assert caught.value is boom
    assert kinds(events) == ["start", "end"]
    assert events[-1]["detail"] == "scripted: failed with ValueError"


def test_a_model_failure_is_still_a_run_and_not_an_exception() -> None:
    outcome, _, _ = go([ModelFailure("x")], Fake("cube_meta"))

    assert outcome.outcome == "model_error"


def test_what_is_no_exception_is_left_alone() -> None:
    class Interrupted:
        name = "interrupted"

        def next_call(
            self,
            system: str,
            question: str,
            turns: Sequence[Turn],
            tools: Sequence[ToolSpec],
        ) -> Reply:
            raise KeyboardInterrupt

    events: list[dict[str, object]] = []

    with pytest.raises(KeyboardInterrupt):
        run(Interrupted(), "cube", [], "q", emit=events.append)

    assert kinds(events) == ["start"]


def test_secrets_given_as_one_text_are_refused_before_anything_happens() -> None:
    events: list[dict[str, object]] = []

    with pytest.raises(TypeError, match="secrets"):
        run(ScriptedModel([]), "cube", [], "q", secrets="hunter2", emit=events.append)

    assert events == []


def test_a_final_answer_with_the_wrong_width_goes_back_and_a_second_one_ends_the_run() -> None:
    wide = call("final_answer", rows=[["2025-Q1", 1.5, 3]], explanation="x")

    outcome, events, model = go(
        [wide, FINAL],
        Fake("cube_meta"),
        columns=["quarter", "revenue"],
    )

    assert outcome.outcome == "answered"
    assert outcome.steps == 2
    assert events[1]["ok"] is False
    message = (
        "each row has 3 values and must have 2, one for each column and nothing else: "
        "quarter, revenue"
    )
    assert events[1]["error"] == message
    assert model.seen[1][2][0].result == json.dumps({"error": message})


def test_the_refusal_of_a_wrong_width_blanks_a_secret_in_a_column_name() -> None:
    wide = call("final_answer", rows=[[1, 2]], explanation="x")
    right = call("final_answer", rows=[[1]], explanation="x")

    _, events, model = go([wide, right], columns=["hunter2\ntotal"], secrets=["hunter2"])

    message = (
        "each row has 2 values and must have 1, one for each column and nothing else: *** total"
    )
    assert events[1]["error"] == message
    assert model.seen[1][2][0].result == json.dumps({"error": message})


def test_a_final_answer_with_an_argument_the_spec_lacks_goes_back_as_an_error() -> None:
    odd = call("final_answer", rows=ROWS, explanation="x", confidence=0.9)

    outcome, events, model = go([odd, FINAL], Fake("cube_meta"))

    assert outcome.outcome == "answered"
    assert outcome.steps == 2
    assert events[1]["ok"] is False
    assert isinstance(events[1]["error"], str)
    assert "confidence" in events[1]["error"]
    assert "confidence" in model.seen[1][2][0].result


def test_a_final_answer_that_leaves_out_an_argument_goes_back_as_an_error() -> None:
    odd = call("final_answer", rows=ROWS)

    outcome, events, _ = go([odd, FINAL], Fake("cube_meta"))

    assert outcome.steps == 2
    assert events[1]["error"] == "final_answer needs the argument explanation"


def test_a_final_answer_with_arguments_that_are_no_map_goes_back_as_an_error() -> None:
    bad = Reply(
        call=Call("final_answer", "42"),  # type: ignore[arg-type]  # the point
        text="",
        seconds=0.0,
        prompt_tokens=None,
        output_tokens=None,
        cut_short=False,
    )

    outcome, events, _ = go([bad, FINAL], Fake("cube_meta"))

    assert outcome.steps == 2
    assert events[1]["error"] == "the arguments of final_answer must be an object, not a text"


def test_an_empty_list_of_rows_is_an_answer() -> None:
    empty = call("final_answer", rows=[], explanation="none")

    outcome, _, _ = go([empty], Fake("cube_meta"), columns=["quarter"])

    assert outcome == Run("answered", "", [], "none", 1, 1.0)


def test_the_answer_of_the_run_does_not_share_the_lists_of_the_call() -> None:
    rows = [["a", 1]]
    reply = call("final_answer", rows=rows, explanation="x")

    outcome, _, _ = go([reply], Fake("cube_meta"))
    assert outcome.rows is not None
    outcome.rows[0].append(2)

    assert rows == [["a", 1]]


def test_the_start_event_names_the_profile_the_model_the_tools_and_the_limit() -> None:
    _, events, _ = go([FINAL], Fake("cube_meta"), Fake("cube_query"), step_limit=7)

    assert events[0] == {
        "event": "start",
        "question": "Revenue by quarter?",
        "columns": None,
        "profile": "cube",
        "model": "scripted",
        "tools": ["cube_meta", "cube_query", "final_answer"],
        "step_limit": 7,
    }


def test_columns_that_are_empty_count_as_none_named() -> None:
    _, events, model = go([FINAL], Fake("cube_meta"), columns=[])

    assert events[0]["columns"] is None
    assert model.seen[0][1] == "Revenue by quarter?"


def test_a_secret_in_a_tool_error_and_a_tool_result_reaches_no_event_and_no_request() -> None:
    first = Fake("cube_query", [ToolError("bad password hunter2"), result('{"k": "hunter2"}')])

    outcome, events, model = go(
        [call("cube_query", limit=1), call("cube_query", limit=2), FINAL],
        first,
        secrets=["hunter2"],
    )

    assert outcome.outcome == "answered"
    assert "hunter2" not in json.dumps(events)
    assert "hunter2" not in repr(model.seen)
    assert model.seen[1][2][0].result == '{"error": "bad password ***"}'
    assert model.seen[2][2][1].result == '{"k": "***"}'
    assert events[1]["error"] == "bad password ***"
    assert events[2]["chars"] == len('{"k": "***"}')


def test_a_secret_with_a_quote_in_a_json_result_is_blanked_as_json_wrote_it() -> None:
    secret = 'pa"ss\\w'
    body = json.dumps({"error": f"bad {secret}"})
    query = Fake("cube_query", [result(body)])

    _, events, model = go([call("cube_query"), FINAL], query, secrets=[secret])

    assert model.seen[1][2][0].result == '{"error": "bad ***"}'
    assert secret not in json.dumps(events)


def test_a_secret_in_a_key_a_nested_list_or_the_model_reply_text_reaches_no_event() -> None:
    text = "I will use hunter2 now " + "x" * 3_000
    leaky = Reply(
        call=Call("cube_query", {"hunter2": ["a", {"b": "hunter2"}]}),
        text=text,
        seconds=0.5,
        prompt_tokens=1,
        output_tokens=1,
        cut_short=False,
    )
    query = Fake("cube_query", [result("x")])

    _, events, model = go([leaky, silent(text)], query, secrets=["hunter2"])

    assert "hunter2" not in json.dumps(events)
    assert "hunter2" not in repr(model.seen)
    assert events[1]["arguments"] == {"***": ["a", {"b": "***"}]}
    assert str(events[-1]["text"]).startswith("I will use *** now ")
    assert model.seen[1][2][0].call.arguments == {"***": ["a", {"b": "***"}]}
    assert query.calls == [{"hunter2": ["a", {"b": "hunter2"}]}]


def test_a_secret_cut_in_half_by_the_cap_on_the_reply_text_leaves_no_part_of_it() -> None:
    text = "x" * 1_997 + "hunter2"

    _, events, _ = go([silent(text)], Fake("cube_meta"), secrets=["hunter2"])

    assert events[-1]["text"] == "x" * 1_997 + "***"


def test_a_secret_in_the_question_the_detail_and_the_answer_is_blanked_everywhere() -> None:
    model = ScriptedModel([call("final_answer", rows=[["hunter2"]], explanation="hunter2 is it")])
    events: list[dict[str, object]] = []

    outcome = run(
        model,
        "cube",
        [],
        "What is hunter2?",
        emit=events.append,
        secrets=["hunter2"],
        clock=ticking(),
    )

    assert outcome.rows == [["***"]]
    assert outcome.explanation == "*** is it"
    assert "hunter2" not in json.dumps(events)
    assert "hunter2" not in repr(model.seen)
    assert events[0]["question"] == "What is ***?"


def test_a_secret_of_digits_in_the_answer_is_blanked_before_it_is_read_as_a_number() -> None:
    secret = "12345678"
    reply = call("final_answer", rows=[[secret, f" {secret} "]], explanation=f"{secret} rows")

    outcome, events, _ = go([reply], Fake("cube_meta"), secrets=[secret])

    assert outcome.rows == [["***", " *** "]]
    assert events[-1]["rows"] == outcome.rows
    assert events[1]["read_from_text"] == 0
    assert secret not in json.dumps(events)


def test_a_secret_in_the_detail_of_a_failure_is_blanked_in_the_run() -> None:
    outcome, _, _ = go(
        [ModelFailure("refused hunter2")], Fake("cube_meta"), secrets=["hunter2"]
    )

    assert outcome.detail == "refused ***"


def test_a_secret_in_a_service_failure_is_blanked_in_the_run_and_the_events() -> None:
    query = Fake("cube_query", [ServiceFailure("cube", "token hunter2 refused")])

    outcome, events, _ = go([call("cube_query")], query, secrets=["hunter2"])

    assert outcome.detail == "cube: token *** refused"
    assert "hunter2" not in json.dumps(events)


def test_every_event_is_strict_json_a_file_can_hold() -> None:
    from semantic_lab.agent import trace

    query = Fake("cube_query", [ToolError("bad \udc00 text")])

    _, events, _ = go(
        [call("cube_query", sql="\ud800"), call("final_answer", rows=[["\udc00"]], explanation="e\udfff")],
        query,
    )

    for event in events:
        trace.line(event).encode("utf-8")


def test_the_run_gives_the_clock_one_reading_at_the_start_the_end_and_around_each_tool() -> None:
    readings: list[float] = []
    clock = ticking()

    def spy() -> float:
        readings.append(clock())
        return readings[-1]

    outcome, _, _ = go([call("cube_meta"), FINAL], Fake("cube_meta", [result("x")]), clock=spy)

    assert len(readings) == 4
    assert outcome.seconds == 3.0


@pytest.mark.parametrize(
    ("sent", "kind"),
    [
        ("text", "a text"),
        (4, "a number"),
        (2.5, "a number"),
        (True, "true or false"),
        (None, "null"),
        ([1], "a list"),
    ],
)
def test_the_error_for_arguments_that_are_no_object_names_what_was_sent(
    sent: object, kind: str
) -> None:
    bad = Reply(
        call=Call("cube_meta", sent),  # type: ignore[arg-type]  # the point
        text="",
        seconds=0.0,
        prompt_tokens=None,
        output_tokens=None,
        cut_short=False,
    )

    _, events, _ = go([bad, FINAL], Fake("cube_meta"))

    assert events[1]["error"] == f"the arguments of cube_meta must be an object, not {kind}"


def test_a_tool_name_with_a_line_break_is_shown_on_one_line() -> None:
    _, events, model = go([call("sql\n  query\r\n;drop"), FINAL], Fake("cube_meta"))

    error = events[1]["error"]
    assert error == "sql query ;drop is no tool here; the tools are cube_meta and final_answer"
    assert "\n" not in json.loads(model.seen[1][2][0].result)["error"]


def test_a_very_long_tool_name_is_cut_in_the_message() -> None:
    _, events, _ = go([call("x" * 5_000), FINAL], Fake("cube_meta"))

    error = str(events[1]["error"])
    assert len(error) < 300
    assert error.startswith("x" * 20)
    assert "..." in error
    assert error.endswith("the tools are cube_meta and final_answer")


def test_calls_that_differ_only_below_the_depth_the_trace_keeps_count_as_one() -> None:
    """The comparison runs on what the trace shows, which stops at 20 levels, so three
    calls that differ only deeper than that are the same call. A model that nests this
    deep is no case worth a second comparison of its own."""

    def nested(leaf: object) -> object:
        value = leaf
        for _ in range(25):
            value = [value]
        return value

    query = Fake("cube_query", [result("x")])

    outcome, _, _ = go(
        [call("cube_query", deep=nested(n)) for n in range(3)], query
    )

    assert outcome.outcome == "repeated_call"
