import json
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.pq import TransactionStatus

from semantic_lab import pg
from semantic_lab.agent.tools import sql as sql_tools
from semantic_lab.agent.tools.base import MAX_CHARS, ServiceFailure, Tool, ToolError
from semantic_lab.config import Settings
from semantic_lab.evals import questions, scorer
from semantic_lab.seed import load
from tests.support.paths import ROOT

QUESTIONS = ROOT / "questions"

pytestmark = pytest.mark.db


@pytest.fixture
def connection(seeded: Settings) -> Iterator[psycopg.Connection[Any]]:
    """The reader's connection, as the command opens it: with a timeout, and read-only."""
    opened = pg.connect_reader(seeded.postgres_reader_dsn)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def owner(seeded: Settings) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as opened:
        yield opened


@pytest.fixture
def tools(connection: psycopg.Connection[Any]) -> tuple[Tool, Tool]:
    return sql_tools.tools(connection, load.tables_sql())


def secrets_of(settings: Settings) -> list[str]:
    parts = conninfo_to_dict(settings.postgres_reader_dsn)
    return [settings.postgres_reader_dsn, str(parts["password"])]


def run(tools: tuple[Tool, Tool], statement: object) -> dict[str, Any]:
    loaded = json.loads(tools[1].run({"sql": statement}).text)
    assert isinstance(loaded, dict)
    return loaded


def refusal_of(tools: tuple[Tool, Tool], statement: object) -> str:
    with pytest.raises(ToolError) as caught:
        tools[1].run({"sql": statement})
    return str(caught.value)


def owner_says(owner: psycopg.Connection[Any], query: str) -> Any:
    row = owner.execute(query.encode()).fetchone()
    assert row is not None
    return row[0]


def test_the_reference_sql_of_the_orders_by_segment_gives_the_stored_answer(
    tools: tuple[Tool, Tool],
) -> None:
    every = questions.load(QUESTIONS / "dev.toml")
    question = next(q for q in every if q.id == "metric-orders-by-segment-2024")
    stored = questions.read_expected(QUESTIONS / "expected", question.id)

    result = run(tools, question.sql)

    assert result["columns"] == ["segment", "orders"]
    assert scorer.is_correct(question, stored, result["rows"])
    # A JSON number, not a text: the scorer takes "4482" for wrong.
    assert all(type(row[1]) is int for row in result["rows"])


def test_the_cross_product_of_two_tables_is_cut_at_200_rows_in_under_5_seconds(
    tools: tuple[Tool, Tool],
) -> None:
    started = time.monotonic()
    result = tools[1].run({"sql": "select * from order_line, lot"})
    seconds = time.monotonic() - started

    loaded = json.loads(result.text)
    assert len(loaded["rows"]) <= 200
    assert "note" in loaded
    assert result.cut is True
    assert seconds < 5


def test_a_million_rows_are_cut_at_200_with_the_note_in_under_5_seconds(
    tools: tuple[Tool, Tool],
) -> None:
    started = time.monotonic()
    result = tools[1].run({"sql": "select g from generate_series(1, 10000000) g"})
    seconds = time.monotonic() - started

    loaded = json.loads(result.text)
    assert len(loaded["rows"]) == 200
    assert loaded["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (200, True)
    assert seconds < 5


def test_300_rows_of_400000_characters_give_a_note_and_a_text_within_the_limit(
    tools: tuple[Tool, Tool],
) -> None:
    result = tools[1].run({"sql": "select repeat('x', 400000) from generate_series(1, 300)"})

    assert len(result.text) <= MAX_CHARS
    assert json.loads(result.text)["note"].endswith("the result is larger than 6000 characters")
    assert result.cut is True


def test_an_unknown_column_is_a_tool_error_that_names_it_and_the_next_query_runs(
    tools: tuple[Tool, Tool], connection: psycopg.Connection[Any]
) -> None:
    message = refusal_of(tools, "select nope from lot")

    assert message == 'UndefinedColumn: column "nope" does not exist'
    assert connection.info.transaction_status == TransactionStatus.IDLE
    assert run(tools, "select count(*) from lot") == {"columns": ["count"], "rows": [[600]]}


def test_the_transaction_of_every_query_is_read_only_even_after_an_error(
    tools: tuple[Tool, Tool],
) -> None:
    first = run(tools, "select current_setting('transaction_read_only')")
    refusal_of(tools, "select nope")
    second = run(tools, "select current_setting('transaction_read_only')")

    assert first["rows"] == second["rows"] == [["on"]]


# Each of these, sent outside a read-only transaction, is something the reader role can do or
# something that would change the database. Every one is refused, and none leaves an effect.
ESCAPES = [
    "select 1; commit; create temp table mine (n integer)",
    "select 1; commit",
    "select 1; select 2",
    "select 1; set transaction read write",
    "select 1; set statement_timeout = 0",
    "create temp table mine (n integer)",
    "create table mine (n integer)",
    "delete from lot",
    "truncate lot",
    "drop table lot",
    "insert into lot select * from lot",
    "update lot set variety = 'x'",
    "select lo_create(0)",
    "alter role lab_reader password 'changed'",
    "alter role lab_reader superuser",
    "alter role lab_reader set statement_timeout = 0",
    "grant all on lot to public",
    "create extension pgcrypto",
    "set transaction read write",
    "set session authorization default",
    "begin read write",
    "commit",
    "rollback",
    "end",
    "select set_config('transaction_read_only', 'off', false)",
    "select set_config('transaction_read_only', 'off', true)",
    "with d as (delete from lot returning code) select * from d",
    "select * from lot for update",
    "explain analyze delete from lot",
    "copy lot to program 'id'",
    "select lo_import('/etc/passwd')",
]


@pytest.mark.parametrize("statement", ESCAPES)
def test_a_statement_that_would_leave_the_read_only_transaction_is_a_tool_error(
    tools: tuple[Tool, Tool], connection: psycopg.Connection[Any], statement: str
) -> None:
    message = refusal_of(tools, statement)

    assert "\n" not in message
    assert connection.info.transaction_status == TransactionStatus.IDLE
    assert run(tools, "select current_setting('transaction_read_only')")["rows"] == [["on"]]


def test_after_every_escape_the_database_and_the_role_are_as_they_were(
    tools: tuple[Tool, Tool], owner: psycopg.Connection[Any], seeded: Settings
) -> None:
    probes = {
        "tables": "select count(*) from pg_class where relname = 'mine'",
        "objects": "select count(*) from pg_largeobject_metadata",
        "lots": "select count(*) from lot",
        "hash": "select rolpassword from pg_authid where rolname = 'lab_reader'",
        "role": "select rolsuper::text || rolcreatedb::text || rolcreaterole::text || "
        "rolreplication::text || rolbypassrls::text || coalesce(rolconfig::text, '') "
        "from pg_roles where rolname = 'lab_reader'",
        "public": "select count(*) from information_schema.role_table_grants "
        "where grantee = 'PUBLIC' and table_name = 'lot'",
    }
    before = {name: owner_says(owner, query) for name, query in probes.items()}

    for statement in ESCAPES:
        refusal_of(tools, statement)

    after = {name: owner_says(owner, query) for name, query in probes.items()}
    assert after == before
    assert before["lots"] == 600
    assert before["tables"] == 0
    # The reader still logs in with the password of the setting: nothing changed it.
    with pg.connect(seeded.postgres_reader_dsn) as again:
        assert again.execute(b"select 1").fetchone() == (1,)


@pytest.mark.parametrize(
    "statement",
    [
        "select rolpassword from pg_authid",
        "select passwd from pg_shadow",
        "select pg_read_file('/etc/passwd')",
        "select pg_read_binary_file('/etc/passwd')",
        "select pg_ls_dir('.')",
        "select current_setting('data_directory')",
        "select * from pg_file_settings",
        "select pg_reload_conf()",
        "select pg_terminate_backend(pid) from pg_stat_activity where pid <> pg_backend_pid()",
    ],
)
def test_what_only_a_superuser_reads_is_a_tool_error(
    tools: tuple[Tool, Tool], statement: str
) -> None:
    assert "permission denied" in refusal_of(tools, statement)


def test_the_reader_sees_no_password_hash_in_the_catalogue_it_may_read(
    tools: tuple[Tool, Tool], seeded: Settings
) -> None:
    result = tools[1].run({"sql": "select rolname, rolpassword from pg_roles"})

    assert "SCRAM" not in result.text
    for secret in secrets_of(seeded):
        assert secret not in result.text


BUDGET = 2.0


@pytest.mark.parametrize(
    "statement",
    [
        "select pg_sleep(5)",
        "select pg_sleep(0.7) from generate_series(1, 10)",
        "select case when g = 1 then set_config('statement_timeout', '0', false) "
        "else pg_sleep(6)::text end from generate_series(1, 2) g",
        "select set_config('statement_timeout', '0', false), pg_sleep(0.7) "
        "from generate_series(1, 10)",
        "select set_config('lock_timeout', '0', false), pg_sleep(0.7) from generate_series(1, 10)",
    ],
)
def test_a_query_that_runs_past_the_budget_is_a_tool_error_in_under_4_seconds(
    connection: psycopg.Connection[Any], statement: str
) -> None:
    started = time.monotonic()
    with pytest.raises(ToolError, match="ran past 2 s"):
        sql_tools.read(connection, statement, budget=BUDGET)
    assert time.monotonic() - started < 4
    assert connection.info.transaction_status == TransactionStatus.IDLE
    assert sql_tools.read(connection, "select 1").rows == [[1]]


def test_a_query_that_sets_its_own_timeout_to_one_millisecond_is_not_held_to_it(
    connection: psycopg.Connection[Any],
) -> None:
    rows = sql_tools.read(
        connection, "select set_config('statement_timeout', '1', false), pg_sleep(0.05), g "
        "from generate_series(1, 3) g",
    )

    assert [row[2] for row in rows.rows] == [1, 2, 3]


def test_a_query_that_cancels_itself_is_not_said_to_have_run_past_the_budget(
    tools: tuple[Tool, Tool],
) -> None:
    message = refusal_of(
        tools, "select pg_cancel_backend(pg_backend_pid()), pg_sleep(0.01) from generate_series(1, 5)"
    )

    assert message == "QueryCanceled: canceling statement due to user request"


@pytest.mark.parametrize(
    "statement",
    [
        "select pg_terminate_backend(pg_backend_pid())",
        "select set_config('transaction_timeout', '1', false), pg_sleep(0.05), g "
        "from generate_series(1, 5) g",
    ],
)
def test_a_query_that_ends_its_own_connection_is_a_service_failure_and_leaves_it_closed(
    tools: tuple[Tool, Tool], connection: psycopg.Connection[Any], statement: str
) -> None:
    with pytest.raises(ServiceFailure) as caught:
        tools[1].run({"sql": statement})

    assert str(caught.value) == "postgres: the connection was lost"
    assert connection.closed or connection.broken
    with pytest.raises(ServiceFailure, match="the connection was lost"):
        tools[1].run({"sql": "select 1"})


def test_a_server_that_ends_the_connection_between_two_calls_is_a_service_failure(
    tools: tuple[Tool, Tool], connection: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    assert run(tools, "select 1")["rows"] == [[1]]
    owner.execute(
        b"select pg_terminate_backend(%s)", [connection.info.backend_pid]
    )

    with pytest.raises(ServiceFailure) as caught:
        tools[1].run({"sql": "select 1"})

    assert str(caught.value) == "postgres: the connection was lost"


def test_a_wrong_password_is_refused_at_the_connection_and_the_line_holds_no_password(
    seeded: Settings,
) -> None:
    wrong = make_conninfo(seeded.postgres_reader_dsn, password="not-the-reader-password")

    with pytest.raises(pg.ConnectError) as caught:
        pg.connect(wrong)

    message = str(caught.value)
    assert "not-the-reader-password" not in message
    for secret in secrets_of(seeded):
        assert secret not in message


def test_a_connection_that_is_not_read_only_is_refused_before_any_statement(
    seeded: Settings, owner: psycopg.Connection[Any]
) -> None:
    objects = owner_says(owner, "select count(*) from pg_largeobject_metadata")
    with pg.connect(seeded.postgres_reader_dsn) as open_for_writes:
        with pytest.raises(ServiceFailure) as caught:
            sql_tools.read(open_for_writes, "select lo_create(0)")
        assert open_for_writes.info.transaction_status == TransactionStatus.IDLE

    assert str(caught.value) == "postgres: the connection is not read-only"
    assert owner_says(owner, "select count(*) from pg_largeobject_metadata") == objects


def test_a_connection_in_autocommit_is_refused_before_any_statement(seeded: Settings) -> None:
    with pg.connect(seeded.postgres_reader_dsn) as other:
        other.read_only = True
        other.autocommit = True
        with pytest.raises(ServiceFailure, match="the connection is not read-only"):
            sql_tools.read(other, "select 1")


def test_a_connection_as_the_owner_is_refused_with_no_credential_in_the_text(
    seeded: Settings,
) -> None:
    with pg.connect(seeded.postgres_dsn) as as_owner:
        as_owner.read_only = True
        with pytest.raises(ServiceFailure) as caught:
            sql_tools.read(as_owner, "select 1")
        assert as_owner.info.transaction_status == TransactionStatus.IDLE

    message = str(caught.value)
    assert message == "postgres: the connection's role is a superuser"
    password = str(conninfo_to_dict(seeded.postgres_dsn)["password"])
    for secret in (seeded.postgres_dsn, password):
        assert secret not in message


def test_nan_infinity_and_an_interval_come_as_three_texts_and_the_text_is_strict_json(
    tools: tuple[Tool, Tool],
) -> None:
    result = tools[1].run({"sql": "select 'NaN'::numeric, 'infinity'::numeric, interval '1 day'"})

    def refuse(constant: str) -> None:
        raise AssertionError(f"not strict JSON: {constant}")

    loaded = json.loads(result.text, parse_constant=refuse)
    assert loaded["rows"] == [["NaN", "Infinity", "1 day, 0:00:00"]]


def test_a_date_is_shown_as_year_month_day(tools: tuple[Tool, Tool]) -> None:
    result = run(tools, "select harvested_on from lot where code = 'L-0417'")

    day = result["rows"][0][0]
    assert isinstance(day, str)
    assert len(day) == 10 and day[4] == "-" and day[7] == "-"


def test_the_tables_the_tool_shows_are_the_17_the_reader_can_read(
    tools: tuple[Tool, Tool],
) -> None:
    shown = tools[0].run({}).text
    readable = run(
        tools,
        "select table_name from information_schema.role_table_grants "
        "where grantee = current_user and privilege_type = 'SELECT' order by 1",
    )["rows"]

    assert shown == load.tables_sql()
    assert [name for (name,) in readable] == sorted(load.TABLES)
    assert len(shown) < MAX_CHARS


# What a model can send as `sql`, and what the tool gives for each: the exact text of a result, or
# the start of a ToolError. Nothing else may leave `sql_query`, a ServiceFailure included, since a
# store that is up has done nothing wrong.
ERROR = "error"
RESULT = "result"
HOSTILE: list[Any] = [
    pytest.param(5, ERROR, "sql must be a text", id="a-number"),
    pytest.param(
        "select ('1' || repeat('0', 5000))::jsonb", ERROR,
        "a value in the result cannot be read; if it is a json number of more than 4,300 digits, "
        "cast it to text",
        id="a-json-integer-of-5001-digits",
    ),
    # The server answers in LATIN1 from this statement on, and the driver expects UTF-8.
    pytest.param(
        "select set_config('client_encoding', 'LATIN1', false), 'é'", ERROR,
        "a value in the result cannot be read; if it is a json number of more than 4,300 digits, "
        "cast it to text",
        id="a-text-in-another-encoding",
    ),
    pytest.param(
        "select ('1' || repeat('0', 5000))::jsonb::text as n", RESULT,
        '{"columns": ["n"], "rows": [["1' + "0" * 5000 + '"]]}',
        id="a-json-integer-of-5001-digits-as-text",
    ),
    pytest.param(
        "select ('1' || repeat('0', 400))::jsonb as n", RESULT,
        '{"columns": ["n"], "rows": [["1' + "0" * 400 + '"]]}',
        id="a-json-integer-past-the-largest-float",
    ),
    pytest.param({"a": 1}, ERROR, "sql must be a text", id="a-map"),
    pytest.param("", ERROR, "SyntaxError: syntax error at end of input", id="empty"),
    pytest.param("   \n ", ERROR, "SyntaxError: syntax error at end of input", id="blank"),
    pytest.param(
        "x" * 200_000, ERROR, "SyntaxError: syntax error at or near", id="200000-chars-of-no-query"
    ),
    pytest.param(
        "select '" + "x" * 100_000 + "'::int",
        ERROR,
        "InvalidTextRepresentation: invalid input syntax for type integer",
        id="an-error-that-quotes-100000-characters",
    ),
    pytest.param("select '\ud800'", ERROR, "sql holds a character no text can hold", id="a-lone-surrogate"),
    pytest.param("select 1\x00; delete from lot", ERROR, "sql holds a NUL character", id="a-nul"),
    pytest.param(
        "select chr(55357)", ERROR, "ProgramLimitExceeded: requested character not valid",
        id="a-surrogate-the-server-makes",
    ),
    pytest.param(
        "select chr(0)", ERROR, "ProgramLimitExceeded: null character not permitted", id="chr-0"
    ),
    pytest.param(
        "select 'infinity'::date", ERROR, "DataError: date too large", id="a-date-past-year-9999"
    ),
    pytest.param(
        "select '0001-01-01 BC'::date", ERROR, "DataError: date too small", id="a-date-before-year-1"
    ),
    pytest.param(
        "select 'infinity'::timestamptz", ERROR, "DataError: timestamp too large",
        id="a-timestamp-past-year-9999",
    ),
    pytest.param(
        "select '\\x00ff'::bytea", RESULT,
        '{"columns": ["bytea"], "rows": [["b\'\\\\x00\\\\xff\'"]]}', id="a-bytea",
    ),
    pytest.param(
        "select 'NaN'::float8, 'infinity'::float8, '-infinity'::float8", RESULT,
        '{"columns": ["float8", "float8", "float8"], "rows": [["NaN", "Infinity", "-Infinity"]]}',
        id="a-nan-and-two-infinities",
    ),
    pytest.param(
        "select 1e400::numeric", RESULT, '{"columns": ["numeric"], "rows": [["1' + "0" * 400 + '"]]}',
        id="a-numeric-past-the-largest-float",
    ),
    pytest.param(
        "select repeat('x', 400000) from generate_series(1, 300)", RESULT,
        '{"columns": ["repeat"], "rows": [], '
        '"note": "cut at 0 rows; the result is larger than 6000 characters"}',
        id="400000-chars-in-a-cell",
    ),
    pytest.param(
        "select ('" + "[" * 1_200 + "]" * 1_200 + "')::jsonb", RESULT,
        '{"columns": ["jsonb"], "rows": [[' + "[" * 20 + '"nested too deep"' + "]" * 20 + "]]}",
        id="1200-lists-deep",
    ),
    pytest.param(
        "select ('" + "[" * 5_000 + "]" * 5_000 + "')::jsonb", RESULT,
        '{"columns": ["jsonb"], "rows": [[' + "[" * 20 + '"nested too deep"' + "]" * 20 + "]]}",
        id="5000-lists-deep",
    ),
    pytest.param(
        "select ('" + "[" * 100_000 + "]" * 100_000 + "')::jsonb", ERROR,
        "StatementTooComplex: stack depth limit exceeded", id="100000-lists-deep",
    ),
    pytest.param(
        "select " + ", ".join(f"1 as c{n}" for n in range(1_600)), ERROR,
        "the column names take more than 6000 characters", id="1600-columns",
    ),
    pytest.param(
        'select 1 as "a\nb"', RESULT, '{"columns": ["a\\nb"], "rows": [[1]]}',
        id="a-column-name-with-a-line-break",
    ),
    pytest.param(
        "select 1 as n where false", RESULT, '{"columns": ["n"], "rows": []}', id="no-rows"
    ),
    pytest.param("select 1 as n -- 'x", RESULT, '{"columns": ["n"], "rows": [[1]]}', id="a-quote-in-a-comment"),
    pytest.param("select 1 as n;", RESULT, '{"columns": ["n"], "rows": [[1]]}', id="a-semicolon"),
    pytest.param(
        "select '%s' as s, '%(a)s' as t", RESULT, '{"columns": ["s", "t"], "rows": [["%s", "%(a)s"]]}',
        id="percent-signs",
    ),
    pytest.param(
        "select 'é日本語🙂' as s", RESULT, '{"columns": ["s"], "rows": [["é日本語🙂"]]}', id="unicode"
    ),
    pytest.param(
        "select E'a\\u2028b' as s", RESULT, '{"columns": ["s"], "rows": [["a\\u2028b"]]}',
        id="a-line-separator",
    ),
    pytest.param(
        "select array[array[1,2],array[3,4]] as a", RESULT,
        '{"columns": ["a"], "rows": [[[[1, 2], [3, 4]]]]}', id="an-array",
    ),
    pytest.param(
        """select '{"k": 1.5, "on": true, "none": null}'::jsonb as a, '[1, {"b": "x"}]'::json as b""",
        RESULT,
        '{"columns": ["a", "b"], '
        '"rows": [[{"k": 1.5, "on": true, "none": null}, [1, {"b": "x"}]]]}',
        id="two-json-cells",
    ),
    pytest.param(
        "select array[1.50, 2, 'NaN']::numeric[] as n, array[date '2025-03-18', null] as d", RESULT,
        '{"columns": ["n", "d"], "rows": [[[1.5, 2, "NaN"], ["2025-03-18", null]]]}',
        id="an-array-of-numerics-and-one-of-dates",
    ),
]


@pytest.mark.parametrize("statement, kind, expected", HOSTILE)
def test_whatever_the_model_sends_only_a_result_or_a_tool_error_leaves_sql_query(
    tools: tuple[Tool, Tool], seeded: Settings, statement: object, kind: str, expected: str
) -> None:
    try:
        result = tools[1].run({"sql": statement})
    except ToolError as error:
        assert kind == ERROR, str(error)
        assert str(error).startswith(expected)
        assert "\n" not in str(error)
        assert len(str(error)) < 600
        shown = str(error)
    except ServiceFailure as failure:
        pytest.fail(f"a store that is up was reported as down: {failure}")
    else:
        assert kind == RESULT, result.text
        assert result.text == expected
        assert len(result.text) <= MAX_CHARS
        shown = result.text
    for secret in secrets_of(seeded):
        assert secret not in shown
    assert run(tools, "select 1 as n") == {"columns": ["n"], "rows": [[1]]}
