import json
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from semantic_lab import pg
from semantic_lab.config import Settings
from semantic_lab.evals import questions
from semantic_lab.evals.questions import Question
from tests.support import sql_baseline
from tests.support.paths import ROOT

QUESTIONS = ROOT / "questions"

pytestmark = pytest.mark.db


@pytest.fixture
def connection(seeded: Settings) -> Iterator[psycopg.Connection[Any]]:
    """A connection as the baseline opens it: every transaction on it is read-only."""
    with pg.connect(seeded.postgres_dsn) as opened:
        opened.read_only = True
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
