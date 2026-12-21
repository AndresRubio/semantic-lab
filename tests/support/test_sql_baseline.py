import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from semantic_lab import pg
from semantic_lab.agent.model import ModelFailure
from semantic_lab.agent.tools.base import MAX_CHARS, MAX_ROWS, ServiceFailure, ToolError
from semantic_lab.agent.tools.sql import Rows
from semantic_lab.evals import questions
from semantic_lab.evals.questions import Question
from tests.support import envfile, sql_baseline
from tests.support.paths import ROOT
from tests.support.sql_baseline import Outcome, Reply, Run

STACK_ENV = ROOT / "tests" / "stack.env"
PASSWORD = "hunter2-secret"
FAILURE = "ollama: request failed with ConnectError"
URL = "http://ollama.test"
STORED: list[list[object]] = [["cafe", 4482], ["shop", 3227]]
DEV = """
[[question]]
id = "first"
kind = "metric"
text = "How many orders in each segment?"
columns = ["segment", "orders"]
key = ["segment"]
ordered = false
sql = "select 1"

[[question]]
id = "second"
kind = "hierarchy"
text = "How many kilograms?"
columns = ["kg"]
key = ["kg"]
ordered = false
tolerance = { kg = 0.0005 }
sql = "select 2"
"""


def question(ordered: bool = False) -> Question:
    return Question(
        id="first",
        kind="metric",
        text="How many orders in each segment?",
        columns=("segment", "orders"),
        key=("segment",),
        ordered=ordered,
        sql="select 1",
        tolerance=(0.0, 0.0),
    )


def a_run(model: str, name: str, seed: int, outcome: Outcome, seconds: float = 1.0) -> Run:
    return Run(
        model=model,
        reply="fenced",
        seed=seed,
        question=name,
        kind="metric",
        outcome=outcome,
        detail="",
        seconds=seconds,
        prompt_tokens=None,
        output_tokens=None,
        done_reason=None,
        thinking_chars=0,
        sql=None,
        rows=None,
    )


def test_the_prompt_holds_the_schema_the_concepts_the_question_and_its_columns() -> None:
    text = sql_baseline.prompt(question(), "create table t (n integer);", "key | scheme")

    assert text == (
        "Schema:\ncreate table t (n integer);\n\n"
        "Rows of the concept table:\nkey | scheme\n\n"
        "Question: How many orders in each segment?\n"
        "Columns of the result, in order: segment, orders."
    )


def test_the_prompt_of_an_ordered_question_says_that_the_order_matters() -> None:
    text = sql_baseline.prompt(question(ordered=True), "schema", "concepts")

    assert text.endswith("in order: segment, orders. The order of the rows matters.")


def test_only_the_development_questions_are_asked() -> None:
    assert sql_baseline.QUESTIONS_FILE == "dev.toml"


@pytest.mark.parametrize(
    ("content", "reply", "sql"),
    [
        ("Here it is:\n```sql\nselect 1\n```\nDone.", "fenced", "select 1"),
        ("```SQL\nselect 1\n```", "fenced", "select 1"),
        ("```postgresql\nselect 1\n```", "fenced", "select 1"),
        ("```\nSELECT 2;\n```", "fenced", "SELECT 2;"),
        ("```sql\nselect 1\n```\n```sql\nselect 2\n```", "fenced", "select 1"),
        ("  WITH t AS (select 1) select * from t  ", "fenced", "WITH t AS (select 1) select * from t"),
        ("select 3", "fenced", "select 3"),
        ("I cannot answer that.", "fenced", None),
        ("```sql\n\n```", "fenced", None),
        ("", "fenced", None),
        ('{"sql": "select 4"}', "json", "select 4"),
        ('{"sql": "  "}', "json", None),
        ('{"sql": 4}', "json", None),
        ('{"query": "select 4"}', "json", None),
        ('["select 4"]', "json", None),
        ("select 4", "json", None),
    ],
)
def test_the_query_is_taken_out_of_a_reply(content: str, reply: Reply, sql: str | None) -> None:
    assert sql_baseline.extract(content, reply) == sql


@pytest.mark.parametrize("reply", ["fenced", "json"])
def test_a_query_that_is_no_text_postgres_can_be_sent_is_no_query(reply: Reply) -> None:
    # A lone surrogate is in no UTF-8 text, so the query can neither go to Postgres nor into the
    # file of runs. JSON can spell one, and Ollama's answer is JSON.
    content = {"fenced": "```sql\nselect '\ud800'\n```", "json": '{"sql": "select \'\\ud800\'"}'}

    assert sql_baseline.extract(content[reply], reply) is None


class Runner:
    """Stands in for `sql_baseline.run`: answers a statement from a table and counts the calls."""

    def __init__(self, answers: dict[str, tuple[Rows | None, str]]) -> None:
        self.answers = answers
        self.statements: list[str] = []

    def __call__(self, connection: object, statement: str) -> tuple[Rows | None, str]:
        self.statements.append(statement)
        return self.answers[statement]


def rows_of(rows: list[list[object]], more: bool = False) -> Rows:
    return Rows(("segment", "orders"), rows, more)


def judged(
    monkeypatch: pytest.MonkeyPatch, sql: str | None, answer: tuple[Rows | None, str]
) -> tuple[tuple[Outcome, str, list[list[object]] | None], Runner]:
    runner = Runner({} if sql is None else {sql: answer})
    monkeypatch.setattr(sql_baseline, "run", runner)
    connection: Any = object()
    return sql_baseline.judge(connection, question(), STORED, sql), runner


def test_a_reply_with_no_query_is_judged_without_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verdict, runner = judged(monkeypatch, None, (rows_of(STORED), ""))

    assert verdict == ("no_query", "", None)
    assert runner.statements == []


def test_a_reply_goes_to_the_database_as_the_model_wrote_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Whether a reply holds a second statement is for Postgres to say: see the database tests.
    reason = "SyntaxError: cannot insert multiple commands into a prepared statement"

    verdict, runner = judged(monkeypatch, " select 1; commit;\n", (None, reason))

    assert verdict == ("sql_error", reason, None)
    assert runner.statements == [" select 1; commit;\n"]


def test_a_query_the_database_refuses_is_an_sql_error_with_its_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verdict, _ = judged(monkeypatch, "select 1;", (None, "UndefinedColumn: no such column"))

    assert verdict == ("sql_error", "UndefinedColumn: no such column", None)


def test_the_stored_rows_are_correct_and_others_are_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    right, runner = judged(monkeypatch, "select 1;", (rows_of(STORED[::-1]), ""))
    wrong, _ = judged(monkeypatch, "select 1", (rows_of(STORED[:1]), ""))

    assert right == ("correct", "", STORED[::-1])
    assert runner.statements == ["select 1;"]
    assert wrong == ("wrong_rows", "1 rows, 2 stored", STORED[:1])


def test_a_result_the_read_cut_is_wrong_and_its_rows_are_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows: list[list[object]] = [["cafe", n] for n in range(MAX_ROWS)]

    verdict, _ = judged(monkeypatch, "select 1", (rows_of(rows, more=True), ""))

    assert verdict == ("wrong_rows", "more than 200 rows or 6000 characters, 2 stored", None)


def test_a_run_gives_the_rows_of_the_read_and_a_tool_error_is_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = rows_of(STORED)
    connection: Any = object()
    monkeypatch.setattr(sql_baseline.sql_tools, "read", lambda connection, statement, *rest: result)

    assert sql_baseline.run(connection, "select 1") == (result, "")

    def refused(connection: object, statement: str, *rest: object) -> Rows:
        raise ToolError("UndefinedColumn: no such column")

    monkeypatch.setattr(sql_baseline.sql_tools, "read", refused)

    assert sql_baseline.run(connection, "select 1") == (None, "UndefinedColumn: no such column")


def test_a_service_failure_is_an_sql_error_too(monkeypatch: pytest.MonkeyPatch) -> None:
    def lost(connection: object, statement: str, *rest: object) -> Rows:
        raise ServiceFailure("postgres", "the connection was lost")

    connection: Any = object()
    monkeypatch.setattr(sql_baseline.sql_tools, "read", lost)

    assert sql_baseline.run(connection, "select 1") == (
        None,
        "postgres: the connection was lost",
    )


def test_every_stored_answer_of_the_repository_is_far_under_the_largest_result() -> None:
    directory = ROOT / "questions"
    every = questions.load(directory / "dev.toml") + questions.load(directory / "heldout.toml")
    sizes = [
        sum(len(str(value)) for row in questions.read_expected(directory / "expected", asked.id)
            for value in row)
        for asked in every
    ]

    assert len(sizes) >= 12 and max(sizes) * 5 < MAX_CHARS


def recorded(handler_seen: list[dict[str, Any]], reply: Reply) -> dict[str, Any]:
    def handler(request: httpx.Request) -> httpx.Response:
        handler_seen.append({"url": str(request.url), "body": json.loads(request.content)})
        return httpx.Response(200, json={"message": {"content": "hello"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return sql_baseline.chat(client, URL, "a-model", reply, 8, "the prompt")


def test_a_chat_request_carries_the_model_the_seed_and_both_messages() -> None:
    seen: list[dict[str, Any]] = []

    answer = recorded(seen, "fenced")

    assert answer == {"message": {"content": "hello"}}
    assert seen[0]["url"] == f"{URL}/api/chat"
    body = seen[0]["body"]
    assert body["model"] == "a-model"
    assert body["stream"] is False
    assert body["options"] == {**sql_baseline.OPTIONS, "seed": 8}
    assert body["options"]["temperature"] == 0
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    assert body["messages"][0]["content"].endswith("fenced block and nothing else.")
    assert body["messages"][1]["content"] == "the prompt"
    assert "format" not in body


def test_a_json_reply_is_asked_for_with_a_schema_and_no_word_about_fences() -> None:
    seen: list[dict[str, Any]] = []

    recorded(seen, "json")

    body = seen[0]["body"]
    assert body["format"] == sql_baseline.JSON_FORMAT
    assert "fenced" not in body["messages"][0]["content"]


def test_a_chat_request_ollama_refuses_raises_a_model_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "out of memory"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ModelFailure, match="^ollama: HTTP 500: out of memory$"):
            sql_baseline.chat(client, URL, "a-model", "fenced", 7, "the prompt")


def test_an_answer_that_is_json_and_no_object_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ModelFailure, match="^ollama: .*no JSON object"):
            sql_baseline.chat(client, URL, "a-model", "fenced", 7, "the prompt")


def unloaded(handler: Callable[[httpx.Request], httpx.Response]) -> str | None:
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return sql_baseline.unload(client, URL, "a-model")


def test_a_model_is_unloaded_by_a_request_that_keeps_it_alive_for_no_time() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "body": json.loads(request.content)})
        return httpx.Response(200, json={"done": True})

    assert unloaded(handler) is None
    assert seen == [{"url": f"{URL}/api/generate", "body": {"model": "a-model", "keep_alive": 0}}]


def test_a_model_ollama_does_not_unload_comes_back_with_the_reason() -> None:
    def refusing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="busy")

    def absent(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    assert unloaded(refusing) == "ollama: HTTP 500"
    assert unloaded(absent) == "ollama: request failed with ConnectError"


def test_the_summary_counts_a_question_only_when_every_seed_got_it_right() -> None:
    runs = [
        a_run("small", "first", 7, "correct", 1.0),
        a_run("small", "first", 8, "correct", 2.0),
        a_run("small", "second", 7, "correct", 3.0),
        a_run("small", "second", 8, "sql_error", 10.0),
        a_run("large", "first", 7, "wrong_rows", 40.0),
        a_run("large", "second", 7, "no_query", 50.0),
    ]

    # Two questions and two seeds make four runs for a model, and `large` has two.
    assert sql_baseline.summary(runs, 4) == [
        "small  1 of 2 right with every seed  median 2.5 s  correct 3, sql_error 1",
        "large  0 of 2 right with every seed  median 45.0 s  no_query 1, wrong_rows 1"
        "  cut short at 2 of 4 runs",
    ]


def test_the_summary_of_no_runs_is_empty() -> None:
    assert sql_baseline.summary([], 4) == []


class FakeInfo:
    def __init__(self, superuser: str) -> None:
        self.superuser = superuser

    def parameter_status(self, name: str) -> str | None:
        return self.superuser if name == "is_superuser" else None


class FakeConnection:
    read_only = False
    autocommit = False
    closed = False
    broken = False

    def __init__(self, superuser: str = "off") -> None:
        self.info = FakeInfo(superuser)

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class Model:
    """Stands in for `sql_baseline.chat`: replies from a script and keeps what it was asked."""

    def __init__(self, failing: set[tuple[str, str]] | None = None) -> None:
        self.calls: list[tuple[str, int, str]] = []
        self.failing = failing or set()

    def __call__(
        self, client: object, url: str, model: str, reply: Reply, seed: int, text: str
    ) -> dict[str, Any]:
        warm_up = text == sql_baseline.WARM_UP
        asked = "warm-up" if warm_up else text.split("Question: ")[1].splitlines()[0]
        self.calls.append((model, seed, asked))
        if (model, asked) in self.failing:
            raise ModelFailure(FAILURE)
        sql = "select 1" if "orders" in text else "select 2"
        return {
            "message": {"content": f"```sql\n{sql}\n```", "thinking": "hm"},
            "prompt_eval_count": 100,
            "eval_count": 10,
            "done_reason": "stop",
        }


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    """A questions directory with two development questions and no held-out file."""
    path = tmp_path / "questions"
    (path / "expected").mkdir(parents=True)
    (path / "dev.toml").write_text(DEV, encoding="utf-8")
    (path / "expected" / "first.json").write_text(json.dumps({"rows": STORED}), encoding="utf-8")
    (path / "expected" / "second.json").write_text('{"rows": [[168996]]}', encoding="utf-8")
    return path


@pytest.fixture
def faked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Postgres and the unloading of a model replaced. Returns the models that were unloaded."""
    unloaded: list[str] = []
    answers: dict[str, tuple[Rows | None, str]] = {
        "select 1": (rows_of(STORED), ""),
        "select 2": (Rows(("kg",), [[168996.004]], False), ""),
    }
    monkeypatch.setattr(sql_baseline.pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(sql_baseline, "concept_rows", lambda connection: "key | scheme")
    monkeypatch.setattr(sql_baseline, "run", Runner(answers))
    monkeypatch.setattr(sql_baseline, "unload", lambda client, url, model: unloaded.append(model))
    return unloaded


def run_main(directory: Path, out_file: Path, *models: str) -> tuple[int, list[str], str]:
    out, err = io.StringIO(), io.StringIO()
    argv = ["--reply", "fenced", "--out", str(out_file), "--questions-dir", str(directory), *models]
    code = sql_baseline.main(argv, envfile.read(STACK_ENV), out, err)
    return code, out.getvalue().splitlines(), err.getvalue()


def test_every_question_is_asked_with_every_seed_and_each_run_is_a_line_of_the_file(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model()
    monkeypatch.setattr(sql_baseline, "chat", model)
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small")

    assert (code, err) == (0, "")
    # The warm-up comes first, and the same question is never asked twice in a row.
    orders, kilograms = "How many orders in each segment?", "How many kilograms?"
    assert model.calls == [
        ("small", 7, "warm-up"),
        ("small", 7, orders),
        ("small", 7, kilograms),
        ("small", 8, orders),
        ("small", 8, kilograms),
        ("small", 9, orders),
        ("small", 9, kilograms),
    ]
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [(run["seed"], run["question"]) for run in runs] == [
        (7, "first"),
        (7, "second"),
        (8, "first"),
        (8, "second"),
        (9, "first"),
        (9, "second"),
    ]
    assert runs[0] == {
        "model": "small",
        "reply": "fenced",
        "seed": 7,
        "question": "first",
        "kind": "metric",
        "outcome": "correct",
        "detail": "",
        "seconds": runs[0]["seconds"],
        "prompt_tokens": 100,
        "output_tokens": 10,
        "done_reason": "stop",
        "thinking_chars": 2,
        "sql": "select 1",
        "rows": STORED,
    }
    # Four grams off, where the question's tolerance is half a gram.
    assert (runs[1]["outcome"], runs[1]["detail"]) == ("wrong_rows", "1 rows, 1 stored")
    assert lines[0].startswith("small  seed 7  first  correct  ")
    assert lines[1].startswith("small  seed 7  second  wrong_rows  ")
    assert lines[1].endswith("s  1 rows, 1 stored")
    assert lines[-1].startswith("small  1 of 2 right with every seed  median ")
    assert lines[-1].endswith("  correct 3, wrong_rows 3")
    assert len(lines) == 7


def test_the_run_connects_as_the_reader_and_every_transaction_is_read_only(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = FakeConnection()
    dsns: list[str] = []

    def connect(dsn: str) -> FakeConnection:
        dsns.append(dsn)
        return opened

    monkeypatch.setattr(sql_baseline.pg, "connect", connect)
    monkeypatch.setattr(sql_baseline, "chat", Model())

    code, _, _ = run_main(directory, tmp_path / "runs.jsonl", "small")

    assert code == 0
    assert dsns == [envfile.read(STACK_ENV)["SEMANTIC_LAB_POSTGRES_READER_DSN"]]
    assert opened.read_only is True


def test_a_reader_that_is_a_superuser_exits_2_before_any_model_and_leaves_no_file(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model()
    monkeypatch.setattr(sql_baseline.pg, "connect", lambda dsn: FakeConnection(superuser="on"))
    monkeypatch.setattr(sql_baseline, "chat", model)
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small")

    assert (code, lines) == (2, [])
    assert err == "postgres: the connection's role is a superuser\n"
    assert model.calls == []
    assert faked == []
    assert not out_file.exists()


def test_a_reader_the_server_refuses_exits_1_and_names_the_seed_command(
    directory: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(dsn: str) -> None:
        raise pg.ConnectError("OperationalError: password authentication failed", login_refused=True)

    monkeypatch.setattr(sql_baseline.pg, "connect", refuse)

    code, lines, err = run_main(directory, tmp_path / "runs.jsonl", "small")

    assert (code, lines) == (1, [])
    assert err == (
        "postgres: OperationalError: password authentication failed; "
        "the seed command makes the reader role\n"
    )


def test_a_model_that_cannot_be_loaded_is_named_and_the_next_one_is_still_asked(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_baseline, "chat", Model(failing={("absent", "warm-up")}))
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "absent", "small")

    assert code == 1
    assert err == f"absent: not asked: {FAILURE}\n"
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert {run["model"] for run in runs} == {"small"}
    assert len(runs) == 6
    assert len(lines) == 7
    assert faked == ["absent", "small"]


def test_each_model_is_unloaded_before_the_next_one_loads_and_the_last_one_too(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model()
    monkeypatch.setattr(sql_baseline, "chat", model)
    monkeypatch.setattr(
        sql_baseline, "unload", lambda client, url, name: model.calls.append((name, 0, "unload"))
    )

    code, lines, _ = run_main(directory, tmp_path / "runs.jsonl", "small", "large", "huge")

    assert code == 0
    assert [(name, what) for name, _, what in model.calls if what in ("warm-up", "unload")] == [
        ("small", "warm-up"),
        ("small", "unload"),
        ("large", "warm-up"),
        ("large", "unload"),
        ("huge", "warm-up"),
        ("huge", "unload"),
    ]
    assert model.calls[-1] == ("huge", 0, "unload")
    assert [line.split("  ")[0] for line in lines[-3:]] == ["small", "large", "huge"]


def test_a_model_that_never_loaded_is_not_named_again_when_it_cannot_be_unloaded(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ollama answers 404 to the unloading of a model it does not have.
    monkeypatch.setattr(sql_baseline, "chat", Model(failing={("absent", "warm-up")}))
    monkeypatch.setattr(
        sql_baseline,
        "unload",
        lambda client, url, model: "ollama: HTTP 404" if model == "absent" else None,
    )

    code, _, err = run_main(directory, tmp_path / "runs.jsonl", "absent", "small")

    assert code == 1
    assert err == f"absent: not asked: {FAILURE}\n"


def test_a_model_that_stays_loaded_is_named_and_the_run_does_not_end_clean(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The next model then loads beside it, and its seconds are no longer its own.
    monkeypatch.setattr(sql_baseline, "chat", Model())
    monkeypatch.setattr(sql_baseline, "unload", lambda client, url, model: "ConnectError: gone")
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small", "large")

    assert code == 1
    assert err == (
        "small: not unloaded: ConnectError: gone\nlarge: not unloaded: ConnectError: gone\n"
    )
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [run["model"] for run in runs] == ["small"] * 6 + ["large"] * 6
    assert [line.split("  ")[0] for line in lines[-2:]] == ["small", "large"]


def test_a_lost_connection_ends_the_run_after_the_line_of_the_query_that_lost_it(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = "AdminShutdown: terminating connection due to administrator command"

    def losing(connection: FakeConnection, statement: str) -> tuple[Rows | None, str]:
        connection.closed = True
        return None, reason

    monkeypatch.setattr(sql_baseline, "chat", Model())
    monkeypatch.setattr(sql_baseline, "run", losing)
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small", "large")

    assert code == 1
    assert err == "postgres: the connection was lost at small, seed 7, first\n"
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [(run["model"], run["question"], run["outcome"], run["detail"]) for run in runs] == [
        ("small", "first", "sql_error", reason)
    ]
    assert lines[-1].startswith("small  0 of 1 right with every seed  ")
    assert lines[-1].endswith("  sql_error 1  cut short at 1 of 6 runs")
    assert faked == ["small"]


def test_an_interrupt_ends_the_run_with_one_line_the_summary_and_the_model_unloaded(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model()

    def interrupted(
        client: object, url: str, name: str, reply: Reply, seed: int, text: str
    ) -> dict[str, Any]:
        if seed == 8 and "kilograms" in text:
            raise KeyboardInterrupt
        return model(client, url, name, reply, seed, text)

    monkeypatch.setattr(sql_baseline, "chat", interrupted)
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small", "large")

    assert code == 1
    assert err == "interrupted at small, with 3 runs written\n"
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [(run["model"], run["seed"], run["question"]) for run in runs] == [
        ("small", 7, "first"),
        ("small", 7, "second"),
        ("small", 8, "first"),
    ]
    # The first question was right with both seeds it was asked with, which is no score.
    assert lines[-1].startswith("small  1 of 2 right with every seed  ")
    assert lines[-1].endswith("  correct 2, wrong_rows 1  cut short at 3 of 6 runs")
    assert faked == ["small"]


def test_an_interrupt_while_a_model_loads_asks_it_to_leave_and_leaves_no_file(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*args: object) -> dict[str, Any]:
        raise KeyboardInterrupt

    monkeypatch.setattr(sql_baseline, "chat", interrupted)
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small")

    assert (code, lines) == (1, [])
    assert err == "interrupted at small, with 0 runs written\n"
    assert faked == ["small"]
    assert not out_file.exists()


def test_a_request_that_fails_is_that_run_and_the_next_question_is_still_asked(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = {("small", "How many orders in each segment?")}
    monkeypatch.setattr(sql_baseline, "chat", Model(failing=failing))
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small")

    assert (code, err) == (0, "")
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [run["outcome"] for run in runs] == ["model_error", "wrong_rows"] * 3
    assert runs[0]["detail"] == FAILURE
    assert (runs[0]["sql"], runs[0]["rows"], runs[0]["thinking_chars"]) == (None, None, 0)
    assert lines[-1].endswith("  model_error 3, wrong_rows 3")


def test_an_answer_ollama_garbles_is_that_run_and_the_next_question_is_still_asked(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model()

    def garbled(
        client: object, url: str, name: str, reply: Reply, seed: int, text: str
    ) -> dict[str, Any]:
        if "orders" in text:
            raise ModelFailure("ollama: the answer is no JSON object")
        return model(client, url, name, reply, seed, text)

    monkeypatch.setattr(sql_baseline, "chat", garbled)
    out_file = tmp_path / "runs.jsonl"

    code, _, err = run_main(directory, out_file, "small")

    assert (code, err) == (0, "")
    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert [run["outcome"] for run in runs] == ["model_error", "wrong_rows"] * 3
    assert runs[0]["detail"] == "ollama: the answer is no JSON object"


def test_a_run_that_asked_no_model_leaves_no_file(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_baseline, "chat", Model(failing={("absent", "warm-up")}))
    out_file = tmp_path / "runs.jsonl"

    code, lines, _ = run_main(directory, out_file, "absent")

    assert (code, lines) == (1, [])
    assert not out_file.exists()


def test_a_run_that_fails_before_its_first_line_leaves_no_file(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> dict[str, Any]:
        raise RuntimeError("no such thing")

    monkeypatch.setattr(sql_baseline, "chat", broken)
    out_file = tmp_path / "runs.jsonl"

    with pytest.raises(RuntimeError):
        run_main(directory, out_file, "small")

    assert not out_file.exists()


def test_a_new_file_refuses_a_path_that_exists_and_leaves_what_is_there(tmp_path: Path) -> None:
    out_file = tmp_path / "runs.jsonl"
    out_file.write_text("", encoding="utf-8")

    with pytest.raises(FileExistsError):
        with sql_baseline.new_file(out_file):
            pytest.fail("opened")

    assert out_file.exists()


def test_a_new_file_taken_away_during_the_run_does_not_hide_the_error_of_the_run(
    tmp_path: Path,
) -> None:
    out_file = tmp_path / "runs.jsonl"

    with pytest.raises(RuntimeError, match="the first"):
        with sql_baseline.new_file(out_file):
            out_file.unlink()
            raise RuntimeError("the first")

    assert not out_file.exists()


def test_a_model_named_twice_exits_2_before_any_connection(
    directory: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Its runs would be one line of the summary, with twice the runs of a model.
    monkeypatch.setattr(sql_baseline.pg, "connect", lambda dsn: pytest.fail("connected"))
    out_file = tmp_path / "runs.jsonl"

    code, lines, err = run_main(directory, out_file, "small", "large", "small")

    assert (code, lines) == (2, [])
    assert err == "models: small is named twice\n"
    assert not out_file.exists()


def test_an_answer_with_no_message_is_a_reply_with_no_query(
    directory: Path, tmp_path: Path, faked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_baseline, "chat", lambda *args: {"message": "not a table"})
    out_file = tmp_path / "runs.jsonl"

    code, _, _ = run_main(directory, out_file, "small")

    runs = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert code == 0
    assert {run["outcome"] for run in runs} == {"no_query"}


def test_a_file_that_exists_is_never_added_to(
    directory: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_file = tmp_path / "runs.jsonl"
    out_file.write_text("an earlier run\n", encoding="utf-8")
    monkeypatch.setattr(sql_baseline.pg, "connect", lambda dsn: pytest.fail("connected"))

    code, lines, err = run_main(directory, out_file, "small")

    assert code == 2
    assert err == f"out: {out_file} exists, and a run writes a new file only\n"
    assert lines == []
    assert out_file.read_text(encoding="utf-8") == "an earlier run\n"


def test_a_folder_is_no_file_of_runs(directory: Path, tmp_path: Path) -> None:
    code, lines, err = run_main(directory, tmp_path, "small")

    assert (code, lines) == (2, [])
    assert err == f"out: {tmp_path} exists, and a run writes a new file only\n"


def test_a_missing_setting_exits_2(directory: Path, tmp_path: Path) -> None:
    env = {k: v for k, v in envfile.read(STACK_ENV).items() if k != "SEMANTIC_LAB_OLLAMA_URL"}
    out, err = io.StringIO(), io.StringIO()
    argv = ["--reply", "json", "--out", str(tmp_path / "runs.jsonl"), "small"]

    assert sql_baseline.main(argv, env, out, err) == 2
    assert err.getvalue() == "missing setting: SEMANTIC_LAB_OLLAMA_URL\n"
    assert out.getvalue() == ""


@pytest.mark.parametrize(
    "argv",
    [
        ["--out", "runs.jsonl", "small"],
        ["--reply", "fenced", "small"],
        ["--reply", "fenced", "--out", "runs.jsonl"],
        ["--reply", "xml", "--out", "runs.jsonl", "small"],
    ],
)
def test_a_bad_argument_exits_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        sql_baseline.main(argv, envfile.read(STACK_ENV), io.StringIO(), io.StringIO())

    assert stopped.value.code == 2


def test_a_questions_directory_without_the_file_exits_1_before_any_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_baseline.pg, "connect", lambda dsn: pytest.fail("connected"))

    code, lines, err = run_main(tmp_path, tmp_path / "runs.jsonl", "small")

    assert code == 1
    assert err.startswith("questions: ")
    assert len(err.splitlines()) == 1
    assert lines == []


def test_postgres_down_exits_1_with_one_line_no_password_and_no_file(
    directory: Path, tmp_path: Path
) -> None:
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = f"postgresql://lab_reader:{PASSWORD}@127.0.0.1:1/lab"
    out, err = io.StringIO(), io.StringIO()
    out_file = tmp_path / "runs.jsonl"
    argv = ["--reply", "fenced", "--out", str(out_file), "--questions-dir", str(directory), "small"]

    code = sql_baseline.main(argv, env, out, err)

    assert code == 1
    assert err.getvalue().startswith("postgres: ")
    assert len(err.getvalue().splitlines()) == 1
    assert PASSWORD not in out.getvalue() + err.getvalue()
    assert not out_file.exists()
