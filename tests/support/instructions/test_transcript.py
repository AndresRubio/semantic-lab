import json
from collections.abc import Mapping

import pytest

from tests.support.instructions import transcript

INIT = {"type": "system", "subtype": "init", "claude_code_version": "2.1.317"}


def assistant(message_id: str, *content: object, **usage: int) -> dict[str, object]:
    return {
        "type": "assistant",
        "message": {"id": message_id, "content": list(content), "usage": usage},
    }


def tool(name: str, **given: str) -> dict[str, object]:
    return {"type": "tool_use", "name": name, "input": given}


def bash(command: str) -> dict[str, object]:
    return tool("Bash", command=command)


RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Done.",
    "num_turns": 3,
    "total_cost_usd": 0.12,
    "duration_ms": 61500,
}


def stream(*events: Mapping[str, object]) -> str:
    return "\n".join(json.dumps(event) for event in events) + "\n"


UNKNOWN = 3.0


def parse(text: str) -> transcript.Transcript:
    return transcript.parse(text, unknown_cost=UNKNOWN)


def test_the_answer_the_commands_and_the_figures_are_read() -> None:
    read = parse(
        stream(
            INIT,
            assistant("a", {"type": "text", "text": "Looking."}, bash("ls")),
            assistant(
                "b", bash("uv run pytest"), tool("Read", file_path="/w/AGENTS.md"),
                tool("Grep", pattern="db", path="/w/docs"), tool("Glob", pattern="*.md"),
            ),
            RESULT,
        )
    )

    assert read.answer == "Done."
    assert read.commands == ("ls", "uv run pytest")
    assert read.reads == ("/w/AGENTS.md", "/w/docs")
    assert read.turns == 3
    assert read.cost_usd == 0.12
    assert read.seconds == 61.5
    assert read.cli == "2.1.317"
    assert read.error is None
    assert read.lost is None


def test_the_first_prompt_counts_every_kind_of_input_token() -> None:
    read = parse(
        stream(
            INIT,
            assistant(
                "a", input_tokens=3, cache_creation_input_tokens=9000, cache_read_input_tokens=500
            ),
            assistant("b", input_tokens=4, cache_read_input_tokens=9503),
            RESULT,
        )
    )

    assert read.first_prompt_tokens == 9503


def test_a_stream_with_no_result_is_an_error() -> None:
    read = parse(stream(INIT))

    assert read.error == "no result"
    assert read.answer == ""
    assert read.cost_usd == 0.0, "nothing was asked of the model"


def test_a_session_that_worked_and_left_no_result_costs_the_most_a_run_can() -> None:
    read = parse(stream(INIT, assistant("a", bash("ls"))))

    assert read.error == "no result"
    assert read.cost_usd == UNKNOWN


@pytest.mark.parametrize(
    "event",
    [
        {**RESULT, "total_cost_usd": None},
        {**RESULT, "duration_ms": None},
        {**RESULT, "num_turns": "three"},
        {"type": "assistant"},
        {"type": "assistant", "message": {"content": ["plain text"]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
    ],
)
def test_a_stream_that_cannot_be_read_is_an_error_that_costs_the_most(
    event: Mapping[str, object],
) -> None:
    read = parse(stream(INIT, event, RESULT))

    assert read.error is not None and read.error.startswith("unreadable stream: ")
    assert read.cost_usd == UNKNOWN
    assert read.lost is None

def test_a_failed_result_is_an_error_with_its_text() -> None:
    failed = {**RESULT, "is_error": True, "result": "API Error: 429 limit\nreached"}

    assert parse(stream(INIT, failed)).error == "success: API Error: 429 limit reached"


def test_a_run_stopped_by_its_budget_is_lost_and_no_error_of_the_service() -> None:
    stopped = {"type": "result", "subtype": "error_max_budget_usd", "is_error": True}

    read = parse(stream(INIT, stopped))

    assert read.lost == "error_max_budget_usd"
    assert read.error is None


def test_a_line_that_is_no_json_is_skipped() -> None:
    assert parse("a warning\n" + stream(INIT, RESULT)).error is None


def test_a_unicode_line_separator_does_not_cut_an_event_in_two() -> None:
    events = json.dumps({**RESULT, "result": "one\u2028two\u0085three"}, ensure_ascii=False)

    read = parse(stream(INIT) + events + "\n")

    assert read.answer == "one\u2028two\u0085three"
    assert read.error is None
