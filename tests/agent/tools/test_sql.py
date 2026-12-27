import inspect
import json
import sys
import time
from datetime import date, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

import pytest
from psycopg import errors

from semantic_lab.agent.tools import sql as sql_tools
from semantic_lab.agent.tools.base import (
    MAX_CHARS,
    MAX_DEPTH,
    MAX_ROWS,
    ServiceFailure,
    Tool,
    ToolError,
)
from semantic_lab.agent.tools.sql import BUDGET_SECONDS, QUERY, SCHEMA, Rows, read


UNREADABLE = (
    "a value in the result cannot be read; if it is a json number of more than 4,300 digits, "
    "cast it to text"
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Column:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeCursor:
    """A server-side cursor over the rows of a `FakeConnection`."""

    def __init__(self, connection: "FakeConnection") -> None:
        self.connection = connection
        self.description = [Column(name) for name in connection.columns]

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.connection.events.append("close")

    def execute(self, query: bytes) -> None:
        self.connection.events.append(("declare", query))
        if self.connection.declare_error is not None:
            raise self.connection.declare_error

    def fetchmany(self, size: int) -> list[tuple[object, ...]]:
        connection = self.connection
        assert size == 1
        connection.fetches += 1
        connection.clock.now += connection.step
        if connection.fetch_error is not None and connection.fetches == connection.fail_at:
            if connection.lost_by is not None:
                setattr(connection, connection.lost_by, True)
            raise connection.fetch_error
        return [next(connection.rows)] if connection.has_next() else []


class FakeInfo:
    """The parameters the server reported when the connection opened."""

    def __init__(self) -> None:
        self.status = {"is_superuser": "off"}

    def parameter_status(self, name: str) -> str | None:
        return self.status.get(name)


class FakeConnection:
    """What `read` asks of a psycopg connection, with a clock that each fetch moves on."""

    def __init__(
        self,
        rows: list[tuple[object, ...]] | None = None,
        columns: tuple[str, ...] = ("n",),
        step: float = 0.0,
        endless: bool = False,
    ) -> None:
        self.read_only: bool | None = True
        self.autocommit = False
        self.info = FakeInfo()
        self.closed = False
        self.broken = False
        self.columns = columns
        self.clock = Clock()
        self.step = step
        self.fetches = 0
        self.events: list[str | tuple[str, bytes]] = []
        self.declare_error: Exception | None = None
        self.fetch_error: Exception | None = None
        self.fail_at = 1
        self.lost_by: str | None = None  # the flag the error sets, as a dying socket does
        self._rows = iter(rows or [])
        self._peeked: list[tuple[object, ...]] = []
        self._endless = endless
        self.rows = self._take()

    def _take(self) -> Any:
        while True:
            if self._peeked:
                yield self._peeked.pop()
            elif self._endless:
                yield (1,)
            else:
                try:
                    yield next(self._rows)
                except StopIteration:
                    return

    def has_next(self) -> bool:
        if self._endless:
            return True
        try:
            self._peeked.append(next(self._rows))
        except StopIteration:
            return False
        return True

    def execute(self, query: bytes) -> None:
        self.events.append(("execute", query))

    def cursor(self, name: str) -> FakeCursor:
        assert name
        return FakeCursor(self)

    def rollback(self) -> None:
        self.events.append("rollback")

    @property
    def timeouts(self) -> list[int]:
        prefix = b"set local statement_timeout = "
        return [
            int(query.removeprefix(prefix))
            for kind, query in self._queries()
            if kind == "execute"
        ]

    @property
    def declared(self) -> list[bytes]:
        return [query for kind, query in self._queries() if kind == "declare"]

    def _queries(self) -> list[tuple[str, bytes]]:
        return [event for event in self.events if isinstance(event, tuple)]


def run(connection: FakeConnection, statement: str = "select 1", **keywords: Any) -> Rows:
    keywords.setdefault("clock", connection.clock)
    return read(connection, statement, **keywords)  # type: ignore[arg-type]  # the fake has the parts read uses


def refusal_of(connection: FakeConnection, statement: str = "select 1", **keywords: Any) -> str:
    with pytest.raises(ToolError) as caught:
        run(connection, statement, **keywords)
    return str(caught.value)


def test_the_budget_is_30_seconds_and_the_clock_is_a_monotonic_one() -> None:
    assert BUDGET_SECONDS == 30.0
    assert inspect.signature(read).parameters["clock"].default is time.monotonic


def test_read_gives_the_columns_the_rows_and_no_more() -> None:
    connection = FakeConnection([(1, "a"), (2, "b")], columns=("n", "s"))

    rows = run(connection)

    assert rows == Rows(("n", "s"), [[1, "a"], [2, "b"]], more=False)
    assert connection.declared == [b"select 1"]
    assert connection.events[-2:] == ["close", "rollback"]


def test_a_statement_with_two_columns_of_one_name_keeps_both() -> None:
    connection = FakeConnection([(1, 2)], columns=("a", "a"))

    assert run(connection).columns == ("a", "a")


@pytest.mark.parametrize("read_only", [False, None])
def test_a_connection_that_is_not_read_only_is_refused_before_any_statement(
    read_only: bool | None,
) -> None:
    connection = FakeConnection([(1,)])
    connection.read_only = read_only

    with pytest.raises(ServiceFailure) as caught:
        run(connection)

    assert str(caught.value) == "postgres: the connection is not read-only"
    assert connection.events == []


def test_a_connection_in_autocommit_is_refused_before_any_statement() -> None:
    connection = FakeConnection([(1,)])
    connection.autocommit = True

    with pytest.raises(ServiceFailure, match="the connection is not read-only"):
        run(connection)

    assert connection.events == []


def test_a_connection_whose_role_is_a_superuser_is_refused_before_any_statement() -> None:
    connection = FakeConnection([(1,)])
    connection.info.status["is_superuser"] = "on"

    with pytest.raises(ServiceFailure) as caught:
        run(connection)

    assert str(caught.value) == "postgres: the connection's role is a superuser"
    assert connection.events == []


@pytest.mark.parametrize("flag", ["closed", "broken"])
def test_a_connection_that_is_already_lost_is_a_service_failure(flag: str) -> None:
    connection = FakeConnection([(1,)])
    setattr(connection, flag, True)

    with pytest.raises(ServiceFailure) as caught:
        run(connection)

    assert str(caught.value) == "postgres: the connection was lost"
    assert connection.events == []


def test_the_timeout_is_set_before_the_declare_and_before_each_fetch_to_what_is_left() -> None:
    connection = FakeConnection([(1,), (2,), (3,)], step=0.25)

    run(connection, budget=2.0)

    # One set before the DECLARE and one before each of the four fetches, the last one empty.
    assert connection.timeouts == [2000, 2000, 1750, 1500, 1250]
    kinds = [e if isinstance(e, str) else e[0] for e in connection.events]
    assert kinds == [
        "execute", "declare", "execute", "execute", "execute", "execute", "close", "rollback",
    ]


def test_a_budget_that_runs_out_between_two_fetches_is_a_tool_error_with_the_budget() -> None:
    connection = FakeConnection(step=0.5, endless=True)

    message = refusal_of(connection, budget=2.0)

    assert message == "the query ran past 2 s"
    assert connection.timeouts == [2000, 2000, 1500, 1000, 500]
    assert connection.events[-1] == "rollback"


def test_a_timeout_never_goes_below_one_millisecond() -> None:
    connection = FakeConnection([(1,)], step=0.0)

    run(connection, budget=0.0004)

    assert connection.timeouts[0] == 1


def test_the_message_names_the_default_budget_as_30() -> None:
    connection = FakeConnection(step=31.0, endless=True)

    assert refusal_of(connection) == "the query ran past 30 s"


@pytest.mark.parametrize(
    "message",
    [
        "canceling statement due to statement timeout",
        "cancelando la sentencia debido a que se agotó el tiempo de espera de sentencias",
    ],
)
def test_a_query_cancelled_once_the_budget_is_spent_is_a_tool_error_with_the_budget(
    message: str,
) -> None:
    connection = FakeConnection(endless=True, step=2.0)
    connection.fetch_error = errors.QueryCanceled(message)

    assert refusal_of(connection, budget=2.0) == "the query ran past 2 s"
    assert connection.events[-1] == "rollback"


@pytest.mark.parametrize(
    "message",
    [
        "canceling statement due to user request",
        "cancelando la sentencia debido a una petición del usuario",
    ],
)
def test_a_query_cancelled_inside_the_budget_is_no_budget_that_ran_out(message: str) -> None:
    connection = FakeConnection(endless=True, step=0.5)
    connection.fetch_error = errors.QueryCanceled(message)

    assert refusal_of(connection, budget=2.0) == f"QueryCanceled: {message}"


def test_the_timeout_is_never_shorter_than_what_is_left_of_the_budget() -> None:
    # One that ended before the budget did would read as a query that somebody else cancelled.
    connection = FakeConnection([(1,)], step=0.0004)

    run(connection, budget=2.0)

    assert connection.timeouts == [2000, 2000, 2000]


def test_a_201st_row_stops_the_reading_and_is_not_kept() -> None:
    connection = FakeConnection(endless=True)

    rows = run(connection)

    assert connection.fetches == MAX_ROWS + 1
    assert len(rows.rows) == MAX_ROWS
    assert rows.more is True


def test_exactly_200_rows_are_no_more_than_200() -> None:
    connection = FakeConnection([(n,) for n in range(MAX_ROWS)])

    rows = run(connection)

    assert len(rows.rows) == MAX_ROWS
    assert rows.more is False


def test_the_reading_stops_at_the_row_that_takes_the_characters_past_the_limit() -> None:
    connection = FakeConnection([("x" * 1_000,) for _ in range(300)])

    rows = run(connection)

    # A row of one cell of 1,000 characters is 1,004 characters of JSON: the sixth passes 6,000.
    assert connection.fetches == 6
    assert len(rows.rows) == 6
    assert rows.more is True


def test_a_cell_larger_than_the_limit_is_the_only_row_read() -> None:
    connection = FakeConnection([("x" * 400_000,) for _ in range(300)])

    rows = run(connection)

    assert connection.fetches == 1
    assert rows.more is True


def test_a_value_no_json_holds_becomes_a_text() -> None:
    values = (
        Decimal("NaN"),
        Decimal("Infinity"),
        float("inf"),
        float("nan"),
        timedelta(days=1),
        Decimal("1.50"),
        date(2025, 3, 18),
        None,
        True,
        b"\x00\xff",
    )
    connection = FakeConnection([values], columns=tuple(f"c{n}" for n in range(len(values))))

    row = run(connection).rows[0]

    assert row == [
        "NaN",
        "Infinity",
        "Infinity",
        "NaN",
        "1 day, 0:00:00",
        1.5,
        "2025-03-18",
        None,
        True,
        "b'\\x00\\xff'",
    ]


def test_a_json_cell_and_an_array_keep_their_structure_with_each_value_as_a_plain_cell() -> None:
    values: tuple[object, ...] = (
        {"k": 1.5, "on": True, "none": None, "list": [1, {"far": float("inf")}]},
        [Decimal("1.50"), Decimal("2"), Decimal("NaN"), date(2025, 3, 18), timedelta(days=1)],
        [[1, 2], [3, 4]],
        [],
        {},
    )
    connection = FakeConnection([values], columns=("a", "b", "c", "d", "e"))

    assert run(connection).rows == [
        [
            {"k": 1.5, "on": True, "none": None, "list": [1, {"far": "Infinity"}]},
            [1.5, 2, "NaN", "2025-03-18", "1 day, 0:00:00"],
            [[1, 2], [3, 4]],
            [],
            {},
        ]
    ]


def test_a_json_cell_nested_past_the_recursion_limit_is_cut_at_the_depth_a_tool_shows() -> None:
    deep: list[object] = []
    for _ in range(sys.getrecursionlimit() * 3):
        deep = [deep]
    connection = FakeConnection([(deep,)])

    cell = run(connection).rows[0][0]

    assert json.dumps(cell) == "[" * MAX_DEPTH + '"nested too deep"' + "]" * MAX_DEPTH


def test_a_server_error_is_a_tool_error_of_its_class_and_first_line() -> None:
    connection = FakeConnection()
    connection.declare_error = errors.UndefinedColumn(
        'column "nope" does not exist\nLINE 1: select nope from lot\n               ^'
    )

    assert refusal_of(connection, "select nope from lot") == (
        'UndefinedColumn: column "nope" does not exist'
    )
    assert connection.events[-1] == "rollback"


def test_a_server_error_that_quotes_a_long_query_is_cut() -> None:
    connection = FakeConnection()
    connection.fetch_error = errors.InvalidTextRepresentation(
        f'invalid input syntax for type integer: "{"x" * 100_000}"'
    )

    message = refusal_of(connection)

    assert message.startswith("InvalidTextRepresentation: invalid input syntax for type integer")
    assert len(message) < 600
    assert "\n" not in message


def test_a_value_psycopg_cannot_read_is_a_tool_error() -> None:
    connection = FakeConnection()
    connection.fetch_error = errors.DataError("date too large (after year 10K): 'infinity'")

    assert refusal_of(connection) == "DataError: date too large (after year 10K): 'infinity'"


def test_a_number_with_more_digits_than_python_reads_is_a_tool_error() -> None:
    connection = FakeConnection()
    with pytest.raises(ValueError) as unread:
        json.loads("1" + "0" * 5000)
    connection.fetch_error = unread.value

    assert refusal_of(connection) == UNREADABLE
    assert connection.events[-1] == "rollback"


def test_a_text_the_driver_cannot_decode_is_a_tool_error() -> None:
    connection = FakeConnection()
    connection.fetch_error = UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "unexpected end of data")

    assert refusal_of(connection) == UNREADABLE


@pytest.mark.parametrize("kind", [ValueError, RecursionError])
@pytest.mark.parametrize("name", ["shown", "dumps"])
def test_a_fault_of_the_tools_own_code_on_a_row_gets_out_as_it_is(
    name: str, kind: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    bug = kind("a bug")

    def broken(value: object) -> object:
        raise bug

    monkeypatch.setattr(sql_tools, name, broken)
    connection = FakeConnection([(1,)])

    with pytest.raises(kind) as caught:
        run(connection)

    assert caught.value is bug
    assert connection.events[-1] == "rollback"


def test_a_value_nested_too_deep_is_a_tool_error() -> None:
    connection = FakeConnection()
    connection.fetch_error = RecursionError("maximum recursion depth exceeded")

    message = refusal_of(connection)

    assert message == "a value in the result holds lists or maps nested too deep"
    assert connection.events[-1] == "rollback"


@pytest.mark.parametrize("flag", ["closed", "broken"])
def test_an_error_that_leaves_the_connection_lost_is_a_service_failure(flag: str) -> None:
    connection = FakeConnection(endless=True)
    connection.fetch_error = errors.AdminShutdown(
        "terminating connection due to administrator command"
    )
    connection.lost_by = flag

    with pytest.raises(ServiceFailure) as caught:
        run(connection)

    assert str(caught.value) == "postgres: the connection was lost"
    assert "rollback" not in connection.events


@pytest.mark.parametrize(
    "statement, why",
    [
        ("select '\ud800'", "sql holds a character no text can hold"),
        ("select 1\x00; select 2", "sql holds a NUL character"),
    ],
)
def test_a_text_that_cannot_be_sent_is_refused_before_any_statement(
    statement: str, why: str
) -> None:
    connection = FakeConnection([(1,)])

    assert refusal_of(connection, statement) == why
    assert connection.events == []


class FakeRead:
    """Stands for `read`: it keeps what it was called with."""

    def __init__(self, result: Rows | Exception) -> None:
        self.result = result
        self.calls: list[tuple[object, object]] = []

    def __call__(self, connection: object, statement: object) -> Rows:
        self.calls.append((connection, statement))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def query_tool(fake: FakeRead, monkeypatch: pytest.MonkeyPatch) -> Tool:
    monkeypatch.setattr(sql_tools, "read", fake)
    return sql_tools.tools(object(), "create table t (n integer);")[1]  # type: ignore[arg-type]  # read is faked, so no connection is used


def test_the_two_specs_are_the_ones_of_the_design() -> None:
    assert SCHEMA.name == "sql_schema"
    assert SCHEMA.description == (
        "Show the tables of the PostgreSQL database. Call it before sql_query."
    )
    assert SCHEMA.parameters == {"type": "object", "properties": {}}
    assert QUERY.name == "sql_query"
    assert QUERY.description == "Run one PostgreSQL SELECT statement and get rows."
    assert QUERY.parameters == {
        "type": "object",
        "properties": {"sql": {"type": "string"}},
        "required": ["sql"],
    }


def test_sql_schema_returns_the_text_it_was_given_with_no_rows() -> None:
    tool = sql_tools.tools(object(), "create table t (n integer);")[0]  # type: ignore[arg-type]  # sql_schema runs no query, so no connection is used

    result = tool.run({})

    assert tool.spec == SCHEMA
    assert result.text == "create table t (n integer);"
    assert (result.rows, result.cut) == (None, False)


def test_sql_schema_takes_no_argument() -> None:
    tool = sql_tools.tools(object(), "x")[0]  # type: ignore[arg-type]  # sql_schema runs no query, so no connection is used

    with pytest.raises(ToolError, match="sql_schema has no argument sql; it takes no arguments"):
        tool.run({"sql": "select 1"})


def test_sql_query_gives_the_text_to_read_and_the_rows_as_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRead(Rows(("n", "d"), [[1, date(2025, 3, 18)], [Decimal("2.5"), None]], False))
    tool = query_tool(fake, monkeypatch)

    result = tool.run({"sql": "select 1"})

    assert [call[1] for call in fake.calls] == ["select 1"]
    assert json.loads(result.text) == {
        "columns": ["n", "d"],
        "rows": [[1, "2025-03-18"], [2.5, None]],
    }
    assert (result.rows, result.cut) == (2, False)


def test_sql_query_says_when_the_read_stopped_at_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRead(Rows(("n",), [[n] for n in range(MAX_ROWS)], True))
    tool = query_tool(fake, monkeypatch)

    result = tool.run({"sql": "select n from t"})

    assert json.loads(result.text)["note"] == "cut at 200 rows; the result has more"
    assert (result.rows, result.cut) == (MAX_ROWS, True)


def test_sql_query_cuts_a_result_at_the_characters_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRead(Rows(("s",), [["x" * 1_000] for _ in range(7)], True))
    tool = query_tool(fake, monkeypatch)

    result = tool.run({"sql": "select s from t"})

    assert len(result.text) <= MAX_CHARS
    assert json.loads(result.text)["note"] == (
        "cut at 5 rows; the result is larger than 6000 characters"
    )
    assert (result.rows, result.cut) == (5, True)


@pytest.mark.parametrize("arguments", [{"sql": 5}, {"sql": None}, {"sql": ["select 1"]}, {}])
def test_sql_query_needs_a_text(
    arguments: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = query_tool(FakeRead(Rows(("n",), [], False)), monkeypatch)

    with pytest.raises(ToolError):
        tool.run(arguments)


def test_sql_query_refuses_an_argument_it_does_not_have(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRead(Rows(("n",), [], False))
    tool = query_tool(fake, monkeypatch)

    with pytest.raises(ToolError, match="sql_query has no argument query"):
        tool.run({"sql": "select 1", "query": "select 2"})

    assert fake.calls == []


def test_a_tool_error_and_a_service_failure_of_read_pass_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = query_tool(FakeRead(ToolError("UndefinedColumn: x")), monkeypatch)
    with pytest.raises(ToolError, match="UndefinedColumn: x"):
        refused.run({"sql": "select x"})

    lost = query_tool(FakeRead(ServiceFailure("postgres", "the connection was lost")), monkeypatch)
    with pytest.raises(ServiceFailure, match="postgres: the connection was lost"):
        lost.run({"sql": "select 1"})
