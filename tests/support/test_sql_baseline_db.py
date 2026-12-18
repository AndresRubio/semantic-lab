import json
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from semantic_lab.config import Settings
from semantic_lab.evals import questions
from semantic_lab.evals.questions import Question
from tests.support import sql_baseline
from tests.support.paths import ROOT

QUESTIONS = ROOT / "questions"

pytestmark = pytest.mark.db


@pytest.fixture
def connection(seeded: Settings) -> Iterator[psycopg.Connection[Any]]:
    """A connection opened by the baseline's own function, the one `main` calls."""
    with sql_baseline.read_only_connection(seeded.postgres_dsn) as opened:
        yield opened


def rows_of(
    connection: psycopg.Connection[Any], seeded: Settings, statement: str
) -> tuple[list[list[object]] | None, str]:
    return sql_baseline.run(connection, statement, seeded.postgres_dsn)


def test_the_reference_query_of_every_development_question_is_judged_correct(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    for question in questions.load(QUESTIONS / "dev.toml"):
        stored = questions.read_expected(QUESTIONS / "expected", question.id)

        outcome, detail, rows = sql_baseline.judge(
            connection, question, stored, question.sql + ";", seeded.postgres_dsn
        )

        assert (outcome, detail) == ("correct", ""), question.id
        assert rows is not None and len(rows) == len(stored), question.id


def test_the_rows_keep_the_order_the_query_gives_them(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    rows, _ = rows_of(connection, seeded, "select code from lot order by code desc limit 3")
    again, _ = rows_of(connection, seeded, "select code from lot order by code limit 3")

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
    rows, detail = rows_of(connection, seeded, statement)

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
    assert rows_of(connection, seeded, statement) == ([[value]], "")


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
        connection, one_column(), [["it's; fine"]], r"select E'it\'s; fine';", seeded.postgres_dsn
    )

    assert verdict == ("correct", "", [["it's; fine"]])


def test_a_reply_with_a_second_statement_is_an_sql_error_with_the_reason_postgres_gives(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    outcome, detail, rows = sql_baseline.judge(
        connection, one_column(), [[1]], "select 1; select 2", seeded.postgres_dsn
    )

    assert (outcome, rows) == ("sql_error", None)
    assert detail.startswith("SyntaxError: ") and "multiple commands" in detail


def test_a_failed_query_gives_its_reason_in_one_line_and_the_next_one_still_runs(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    rows, detail = rows_of(connection, seeded, "select nope from lot")
    after, _ = rows_of(connection, seeded, "select count(*) from lot")

    assert rows is None
    assert detail.startswith("UndefinedColumn: ")
    assert len(detail.splitlines()) == 1
    assert after == [[600]]


def test_a_write_the_grammar_lets_through_is_refused_by_the_read_only_transaction(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    # DECLARE takes this query, and on a connection that is not read-only it makes a large
    # object. The statements of the test above never get as far as the transaction.
    rows, detail = rows_of(connection, seeded, "select lo_create(0)")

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

    rows, detail = rows_of(connection, seeded, statement)

    assert (rows, detail) == ([["Infinity", "-Infinity", "NaN", "nan", "-inf"]], "")
    assert json.loads(json.dumps(rows, allow_nan=False)) == rows


def test_a_number_of_thousands_of_digits_is_judged_wrong_and_can_be_written(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    # Python refuses to print a whole number of more than 4,300 digits.
    outcome, detail, rows = sql_baseline.judge(
        connection, one_column(), [[2.5]], "select 10::numeric ^ 5000", seeded.postgres_dsn
    )

    assert (outcome, detail) == ("wrong_rows", "1 rows, 1 stored")
    assert rows is not None and isinstance(rows[0][0], str) and len(rows[0][0]) > 5000
    assert json.loads(json.dumps(rows, allow_nan=False)) == rows


def test_a_query_that_ends_its_own_connection_is_an_sql_error_and_leaves_it_closed(
    seeded: Settings,
) -> None:
    with sql_baseline.read_only_connection(seeded.postgres_dsn) as own:
        rows, detail = sql_baseline.run(
            own, "select pg_terminate_backend(pg_backend_pid())", seeded.postgres_dsn
        )

        assert rows is None
        assert detail and len(detail.splitlines()) == 1
        assert own.closed


def test_a_result_of_very_wide_rows_is_cut_once_it_is_larger_than_any_stored_answer(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    # 300 rows of 400,000 characters, 120 million in all, were they all read. The third row
    # takes the result past a million.
    statement = "select repeat('x', 400000) from generate_series(1, 300)"

    rows, detail = rows_of(connection, seeded, statement)
    verdict = sql_baseline.judge(connection, one_column(), [["x"]], statement, seeded.postgres_dsn)

    assert rows is not None and (len(rows), detail) == (3, "")
    assert verdict == ("wrong_rows", "more than 1000000 characters, 1 stored", None)


def test_a_huge_result_is_cut_after_one_row_more_than_any_stored_answer(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    started = time.monotonic()

    # 36 million rows, were they all read.
    rows, _ = rows_of(connection, seeded, "select * from order_line, lot")

    assert rows is not None and len(rows) == sql_baseline.MAX_ROWS + 1
    assert time.monotonic() - started < 10


def test_a_slow_query_is_stopped_by_the_statement_timeout(
    connection: psycopg.Connection[Any], seeded: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_baseline, "STATEMENT_TIMEOUT", "200ms")
    started = time.monotonic()

    rows, detail = rows_of(connection, seeded, "select pg_sleep(20)")
    after, _ = rows_of(connection, seeded, "select 1")

    assert rows is None
    assert detail.startswith("QueryCanceled: ")
    assert time.monotonic() - started < 10
    assert after == [[1]]


def test_values_json_cannot_hold_come_back_as_text_that_can_be_written(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    statement = (
        "select date '2025-03-01' - date '2025-01-01' as days, interval '2 days' as span, "
        "array[1.5, 2.5] as list, 12.50::numeric as amount, date '2025-03-01' as day, null as none"
    )

    rows, _ = rows_of(connection, seeded, statement)

    assert rows is not None
    assert rows[0][0] == 59
    assert isinstance(rows[0][1], str) and isinstance(rows[0][2], str)
    assert rows[0][3:] == [12.5, "2025-03-01", None]
    assert json.loads(json.dumps(rows)) == rows


def test_a_percent_sign_and_a_brace_in_a_query_are_sent_as_they_are(
    connection: psycopg.Connection[Any], seeded: Settings
) -> None:
    rows, detail = rows_of(connection, seeded, "select 'a%s{b}' like 'a%' as found")

    assert (rows, detail) == ([[True]], "")
