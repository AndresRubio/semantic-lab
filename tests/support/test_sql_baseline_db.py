import io
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from semantic_lab import pg
from semantic_lab.agent.tools import sql as sql_tools
from semantic_lab.agent.tools.base import MAX_CHARS, MAX_ROWS
from semantic_lab.config import Settings
from semantic_lab.evals import questions
from semantic_lab.evals.questions import Question
from tests.support import envfile, sql_baseline
from tests.support.paths import ROOT

STACK_ENV = ROOT / "tests" / "stack.env"
QUESTIONS = ROOT / "questions"

pytestmark = pytest.mark.db


@pytest.fixture
def connection(seeded: Settings) -> Iterator[psycopg.Connection[Any]]:
    with pg.connect_reader(seeded.postgres_reader_dsn) as opened:
        yield opened


def rows_of(
    connection: psycopg.Connection[Any], statement: str, budget: float = sql_tools.BUDGET_SECONDS
) -> tuple[list[list[object]] | None, str]:
    result, detail = sql_baseline.run(connection, statement, budget)
    return (None if result is None else result.rows), detail


def test_the_reference_query_of_every_development_question_is_judged_correct(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    for question in questions.load(QUESTIONS / "dev.toml"):
        stored = questions.read_expected(QUESTIONS / "expected", question.id)

        outcome, detail, rows = sql_baseline.judge(
            connection, question, stored, question.sql + ";"
        )

        assert (outcome, detail) == ("correct", ""), question.id
        assert rows is not None and len(rows) == len(stored), question.id


def test_the_rows_keep_the_order_the_query_gives_them(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    rows, _ = rows_of(connection, "select code from lot order by code desc limit 3")
    again, _ = rows_of(connection, "select code from lot order by code limit 3")

    assert rows is not None and again is not None
    assert rows == sorted(rows, reverse=True)
    assert again == sorted(again)


def test_the_concept_table_is_one_line_for_each_concept_under_a_header(
    connection: psycopg.Connection[Any],
) -> None:
    lines = sql_baseline.concept_rows(connection).splitlines()

    assert lines[0] == "key | scheme | label_en | parent_key"
    assert len(lines) == 71
    assert "flavour.fruity | flavour | Fruity | " in lines
    assert any(line.startswith("process.red-honey | process | ") for line in lines)
    assert any(line.endswith(" | process.honey") for line in lines)


@pytest.mark.parametrize(
    "statement",
    [
        "delete from quality_incident",
        "with gone as (delete from quality_incident returning 1) select count(*) from gone",
        "update lot set variety = 'x'",
        "create table mine (n integer)",
        "commit",
        "select 1; delete from quality_incident",
        "select 1; commit; create table mine (n integer)",
        # A dollar sign may stand in a name, so this is no dollar-quoted text: the statement ends
        # at the first semicolon.
        "select 1 as a$b$ ; commit; create table mine (n integer); -- $b$",
    ],
)
def test_nothing_but_a_query_runs_and_no_query_can_write(
    connection: psycopg.Connection[Any], seeded: Settings, statement: str
) -> None:
    rows, detail = rows_of(connection, statement)

    assert rows is None
    assert detail
    with psycopg.connect(seeded.postgres_dsn) as other:
        counted = other.execute("select count(*) from quality_incident").fetchone()
        variety = other.execute("select count(*) from lot where variety = 'x'").fetchone()
        mine = other.execute("select to_regclass('mine')").fetchone()
    assert (counted, variety, mine) == ((2,), (0,), (None,))


@pytest.mark.parametrize(
    ("statement", "value"),
    [
        ("  select 1 ;\n", 1),
        ("select 1;;", 1),
        ("select 'a;b'", "a;b"),
        ("select 'it''s; fine'", "it's; fine"),
        (r"select E'it\'s; fine'", "it's; fine"),
        ('select 1 as "a;b"', 1),
        ("select $$a;b$$", "a;b"),
        ("select $tag$a;b$tag$", "a;b"),
        ("select 1 -- one; two\n + 1", 2),
        ("select 1 /* one; two */ + 1", 2),
    ],
)
def test_a_semicolon_that_ends_no_statement_is_part_of_the_query(
    connection: psycopg.Connection[Any], seeded: Settings, statement: str, value: object
) -> None:
    assert rows_of(connection, statement) == ([[value]], "")


def one_column() -> Question:
    return Question(
        id="said",
        kind="metric",
        text="What was said?",
        columns=("said",),
        key=("said",),
        ordered=False,
        sql="select 1",
        tolerance=(0.0,),
    )


def test_a_reply_is_judged_as_the_model_wrote_it_whatever_text_it_holds(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    verdict = sql_baseline.judge(
        connection, one_column(), [["it's; fine"]], r"select E'it\'s; fine';"
    )

    assert verdict == ("correct", "", [["it's; fine"]])


def test_a_reply_with_a_second_statement_is_an_sql_error_with_the_reason_postgres_gives(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    outcome, detail, rows = sql_baseline.judge(
        connection, one_column(), [[1]], "select 1; select 2"
    )

    assert (outcome, rows) == ("sql_error", None)
    assert detail.startswith("SyntaxError: ") and "multiple commands" in detail


def test_a_failed_query_gives_its_reason_in_one_line_and_the_next_one_still_runs(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    rows, detail = rows_of(connection, "select nope from lot")
    after, _ = rows_of(connection, "select count(*) from lot")

    assert rows is None
    assert detail.startswith("UndefinedColumn: ")
    assert len(detail.splitlines()) == 1
    assert after == [[600]]


def test_a_write_the_grammar_lets_through_is_refused_by_the_read_only_transaction(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    # DECLARE takes this query, and on a connection that is not read-only it makes a large
    # object. The statements of the test above never get as far as the transaction.
    rows, detail = rows_of(connection, "select lo_create(0)")

    assert rows is None
    assert detail.startswith("ReadOnlySqlTransaction: ")
    with psycopg.connect(seeded.postgres_dsn) as other:
        assert other.execute("select count(*) from pg_largeobject_metadata").fetchone() == (0,)


def test_a_number_no_float_can_hold_comes_back_as_text_that_can_be_written(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    statement = (
        "select 'Infinity'::numeric, '-Infinity'::numeric, 'NaN'::numeric, "
        "'NaN'::float8, '-Infinity'::float8"
    )

    rows, detail = rows_of(connection, statement)

    assert (rows, detail) == ([["Infinity", "-Infinity", "NaN", "NaN", "-Infinity"]], "")
    assert json.loads(json.dumps(rows, allow_nan=False)) == rows


def test_a_number_of_thousands_of_digits_is_judged_wrong_and_can_be_written(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    # Python refuses to print a whole number of more than 4,300 digits.
    outcome, detail, rows = sql_baseline.judge(
        connection, one_column(), [[2.5]], "select 10::numeric ^ 5000"
    )

    assert (outcome, detail) == ("wrong_rows", "1 rows, 1 stored")
    assert rows is not None and isinstance(rows[0][0], str) and len(rows[0][0]) > 5000
    assert json.loads(json.dumps(rows, allow_nan=False)) == rows


def test_a_query_that_ends_its_own_connection_is_an_sql_error_and_leaves_it_closed(
    seeded: Settings,
) -> None:
    with pg.connect_reader(seeded.postgres_reader_dsn) as own:
        result, detail = sql_baseline.run(own, "select pg_terminate_backend(pg_backend_pid())")

        assert result is None
        assert detail and len(detail.splitlines()) == 1
        assert own.closed


def test_a_result_of_very_wide_rows_is_cut_at_the_first_row_past_the_largest_result(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    # 300 rows of 400,000 characters, 120 million in all, were they all read.
    statement = "select repeat('x', 400000) from generate_series(1, 300)"

    result, detail = sql_baseline.run(connection, statement)
    verdict = sql_baseline.judge(connection, one_column(), [["x"]], statement)

    assert result is not None and (len(result.rows), result.more, detail) == (1, True, "")
    assert verdict == (
        "wrong_rows",
        f"more than {MAX_ROWS} rows or {MAX_CHARS} characters, 1 stored",
        None,
    )


def test_a_huge_result_is_cut_after_the_rows_the_tool_keeps(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    started = time.monotonic()

    # 36 million rows, were they all read.
    result, _ = sql_baseline.run(connection, "select * from order_line, lot")
    counted, _ = sql_baseline.run(connection, "select n from generate_series(1, 100000) as n")

    assert result is not None and result.more
    assert counted is not None and (len(counted.rows), counted.more) == (MAX_ROWS, True)
    assert time.monotonic() - started < 10


def test_a_slow_query_is_stopped_by_the_budget(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    started = time.monotonic()

    rows, detail = rows_of(connection, "select pg_sleep(20)", budget=0.2)
    after, _ = rows_of(connection, "select 1")

    assert rows is None
    assert detail == "the query ran past 0.2 s"
    assert time.monotonic() - started < 10
    assert after == [[1]]


@pytest.mark.parametrize(
    "statement",
    ["select rolpassword from pg_authid", "select pg_read_file('/etc/hostname')"],
)
def test_the_reader_role_cannot_read_what_the_server_keeps_from_it(
    connection: psycopg.Connection[Any], statement: str
) -> None:
    outcome, detail, rows = sql_baseline.judge(connection, one_column(), [[1]], statement)

    assert (outcome, rows) == ("sql_error", None)
    assert detail.startswith("InsufficientPrivilege: ")


def test_every_value_comes_back_in_a_form_that_can_be_written(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    statement = (
        "select date '2025-03-01' - date '2025-01-01' as days, interval '2 days' as span, "
        "array[1.5, 2.5] as list, 12.50::numeric as amount, date '2025-03-01' as day, null as none"
    )

    rows, _ = rows_of(connection, statement)

    assert rows is not None
    assert rows[0][0] == 59
    assert isinstance(rows[0][1], str)
    assert rows[0][2:] == [[1.5, 2.5], 12.5, "2025-03-01", None]
    assert json.loads(json.dumps(rows)) == rows


def test_a_percent_sign_and_a_brace_in_a_query_are_sent_as_they_are(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    rows, detail = rows_of(connection, "select 'a%s{b}' like 'a%' as found")

    assert (rows, detail) == ([[True]], "")


def refused(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, str]:
    """The exit code and stderr of `main` for a reader it cannot use: no model is asked."""
    monkeypatch.setattr(sql_baseline, "chat", lambda *args: pytest.fail("a model was asked"))
    out, err = io.StringIO(), io.StringIO()
    out_file = tmp_path / "runs.jsonl"
    argv = [
        "--reply", "fenced", "--out", str(out_file), "--questions-dir", str(QUESTIONS), "small"
    ]
    code = sql_baseline.main(argv, env, out, err)
    assert out.getvalue() == ""
    assert not out_file.exists()
    return code, err.getvalue()


def test_a_reader_setting_that_names_a_superuser_ends_the_run_before_any_model(
    seeded: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = env["SEMANTIC_LAB_POSTGRES_DSN"]

    assert refused(env, tmp_path, monkeypatch) == (
        2, "postgres: the connection's role is a superuser\n",
    )


@pytest.mark.parametrize(
    "changes",
    [{"password": "not-the-reader-password"}, {"user": "nobody_here", "password": "nobody-pass-1"}],
)
def test_a_reader_the_server_refuses_names_the_seed_command(
    seeded: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, str]
) -> None:
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = make_conninfo(seeded.postgres_reader_dsn, **changes)

    code, err = refused(env, tmp_path, monkeypatch)

    assert code == 1
    assert err.startswith("postgres: OperationalError: ")
    assert err.endswith("; the seed command makes the reader role\n")
    assert len(err.splitlines()) == 1
    assert changes["password"] not in err
