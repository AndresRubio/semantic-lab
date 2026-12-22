import json

import pytest

from semantic_lab.agent import trace
from semantic_lab.agent.trace import blanked, line


def test_an_accent_is_written_as_it_is() -> None:
    written = line({"event": "start", "question": "¿Cuántos pedidos de Perú?"})

    assert "¿Cuántos pedidos de Perú?" in written
    assert json.loads(written)["question"] == "¿Cuántos pedidos de Perú?"


def test_the_line_keeps_the_order_of_the_keys() -> None:
    assert line({"event": "end", "outcome": "answered", "steps": 3}) == (
        '{"event": "end", "outcome": "answered", "steps": 3}'
    )


def test_a_lone_surrogate_is_written_as_its_escape_and_read_back() -> None:
    written = line({"event": "end", "text": "a\udc00b"})

    written.encode("utf-8")
    assert "\\udc00" in written
    assert json.loads(written)["text"] == "a\udc00b"


def test_a_lone_surrogate_in_a_key_or_a_nested_row_is_written_the_same_way() -> None:
    event = {"event": "end", "rows": [["\ud800", 1]], "arguments": {"k\udfff": None}}

    written = line(event)

    written.encode("utf-8")
    assert json.loads(written) == event


def test_the_line_breaks_of_unicode_stay_on_one_line() -> None:
    written = line({"event": "end", "text": "a\nb\r c d\x85e"})

    assert len(written.splitlines()) == 1
    assert json.loads(written)["text"] == "a\nb\r c d\x85e"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_number_that_is_not_json_is_refused(bad: float) -> None:
    with pytest.raises(ValueError):
        line({"event": "end", "rows": [[bad]]})


def test_blanked_replaces_each_secret_in_every_text_keys_included() -> None:
    value = {"a": ["x hunter2 y", {"hunter2": 1}]}

    assert blanked(value, ["hunter2", ""]) == {"a": ["x *** y", {"***": 1}]}


def test_blanked_leaves_numbers_booleans_and_none_as_they_are() -> None:
    value = [1, 2.5, True, False, None, "plain"]

    assert blanked(value, ["hunter2"]) == value


def test_blanked_does_not_change_its_argument() -> None:
    value = {"a": ["hunter2"]}

    blanked(value, ["hunter2"])

    assert value == {"a": ["hunter2"]}


def test_blanked_with_no_secret_gives_the_value_back() -> None:
    assert blanked({"a": "x"}, []) == {"a": "x"}
    assert blanked("x", [""]) == "x"


def test_blanked_takes_the_longer_secret_whole_when_one_holds_another() -> None:
    assert blanked("pass-word", ["pass", "pass-word"]) == "***"


def test_blanked_takes_every_occurrence() -> None:
    assert blanked("hunter2 hunter2hunter2", ["hunter2"]) == "*** ******"


def test_blanked_takes_a_secret_as_a_json_text_escapes_it() -> None:
    secret = 'p"w\\é'
    shown = json.dumps({"error": f"bad {secret}"})

    assert secret not in shown
    assert blanked(shown, [secret]) == '{"error": "bad ***"}'
    assert blanked(trace.line({"t": secret}), [secret]) == '{"t": "***"}'


def test_secrets_given_as_one_text_are_refused() -> None:
    with pytest.raises(TypeError, match="secrets"):
        blanked("hunter2", "hunter2")


def test_blanked_keeps_a_tuple_a_tuple() -> None:
    assert blanked(("hunter2", 1), ["hunter2"]) == ("***", 1)


def test_the_start_event_has_the_fields_of_the_trace_in_order() -> None:
    event = trace.start(
        question="Q?",
        columns=["quarter", "revenue"],
        profile="cube",
        model="m",
        tools=["cube_meta", "final_answer"],
        step_limit=10,
    )

    assert list(event) == [
        "event", "question", "columns", "profile", "model", "tools", "step_limit",
    ]
    assert event["event"] == "start"


def test_the_call_event_has_the_fields_of_the_trace_in_order() -> None:
    event = trace.call(
        step=1,
        tool="cube_meta",
        arguments={},
        ok=True,
        error=None,
        rows=None,
        chars=4584,
        cut=False,
        read_from_text=None,
        seconds=0.1,
        model_seconds=1.2,
        prompt_tokens=587,
        output_tokens=13,
    )

    assert list(event) == [
        "event", "step", "tool", "arguments", "ok", "error", "rows", "chars", "cut",
        "read_from_text", "seconds", "model_seconds", "prompt_tokens", "output_tokens",
    ]
    assert event["event"] == "call"


def test_the_end_event_has_the_fields_of_the_trace_in_order() -> None:
    event = trace.end(
        outcome="answered",
        detail="",
        steps=3,
        seconds=17.2,
        rows=[["2025-Q1", 1.5]],
        explanation="x",
        text=None,
    )

    assert list(event) == [
        "event", "outcome", "detail", "steps", "seconds", "rows", "explanation", "text",
    ]
    assert event["event"] == "end"
