import json
import traceback
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from semantic_lab.semantic import token
from semantic_lab.semantic.client import (
    LOAD_TIMEOUT_SECONDS,
    Cube,
    QueryError,
    Result,
    ServiceError,
)

SECRET = "cube-secret-value"
START = 1_700_000_000.75
QUERY = {"measures": ["sales.revenue"], "dimensions": ["sales.country"]}

Handler = Callable[[httpx.Request], httpx.Response]


class FakeTime:
    """A clock that moves only when the client sleeps."""

    def __init__(self, now: float = START) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class StoppedWallClock(FakeTime):
    """A wall clock that stands still, as the one the smoke probe gives the client does."""

    def clock(self) -> float:
        return START


def _cube(handler: Handler, time: FakeTime | None = None) -> Cube:
    time = time or FakeTime()
    return Cube(
        httpx.Client(transport=httpx.MockTransport(handler)),
        "http://cube",
        SECRET,
        clock=time.clock,
        sleep=time.sleep,
        monotonic=time.monotonic,
    )


def _rows(data: list[dict[str, object]], annotation: dict[str, object]) -> httpx.Response:
    return httpx.Response(200, json={"data": data, "annotation": annotation})


def _annotation(**types: dict[str, str]) -> dict[str, object]:
    return {
        section: {member: {"type": kind} for member, kind in members.items()}
        for section, members in types.items()
    }


def _assert_safe(error: BaseException, seen: list[httpx.Request]) -> None:
    text = "".join(traceback.format_exception(error))
    assert SECRET not in text
    for request in seen:
        assert request.headers["Authorization"] not in text


def test_load_posts_the_query_with_a_token_signed_for_the_clocks_second() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _rows([], _annotation(measures={}))

    _cube(handler).load(QUERY)

    assert len(seen) == 1
    assert (seen[0].method, seen[0].url.path) == ("POST", "/cubejs-api/v1/load")
    assert json.loads(seen[0].content) == {"query": QUERY}
    assert seen[0].headers["Authorization"] == token.sign(SECRET, 1_700_000_000)


def test_a_number_member_becomes_a_decimal_with_the_digits_of_its_text() -> None:
    reply = _rows(
        [{"origin_sales.kg": "80339.58250", "origin_sales.lots": "96"}],
        _annotation(measures={"origin_sales.kg": "number", "origin_sales.lots": "number"}),
    )

    result = _cube(lambda request: reply).load(QUERY)

    assert result == Result([{"origin_sales.kg": Decimal("80339.58250"), "origin_sales.lots": 96}])
    assert str(result.rows[0]["origin_sales.kg"]) == "80339.58250"
    assert isinstance(result.rows[0]["origin_sales.lots"], Decimal)


def test_a_number_sent_as_a_json_number_becomes_a_decimal_too() -> None:
    reply = _rows([{"sales.lines": 18646}], _annotation(measures={"sales.lines": "number"}))

    row = _cube(lambda request: reply).load(QUERY).rows[0]

    assert row == {"sales.lines": Decimal(18646)}
    assert isinstance(row["sales.lines"], Decimal)


def test_a_null_a_boolean_a_string_and_a_time_stay_as_they_are() -> None:
    row: dict[str, object] = {
        "sales.revenue": None,
        "lots.organic_at_harvest": True,
        "sales.country": "ES",
        "orders.ordered_on.month": "2025-01-01T00:00:00.000",
    }
    reply = _rows(
        [row],
        _annotation(
            measures={"sales.revenue": "number"},
            dimensions={"lots.organic_at_harvest": "boolean", "sales.country": "string"},
            timeDimensions={"orders.ordered_on.month": "time"},
        ),
    )

    assert _cube(lambda request: reply).load(QUERY).rows == [row]


def test_a_query_cube_refuses_raises_query_error_on_one_line() -> None:
    reply = httpx.Response(400, json={"error": "Error: Cube 'nothing' not found\n  for path x"})

    with pytest.raises(QueryError) as raised:
        _cube(lambda request: reply).load(QUERY)

    assert str(raised.value) == "Error: Cube 'nothing' not found for path x"


@pytest.mark.parametrize(
    "error",
    [
        "Error: ResourceRequest timed out (postgres#default)",
        "Error: Unable to connect to the database (postgres#default): "
        'password authentication failed for user "lab"',
        "Error: Unable to connect to the database (postgres#default): "
        'database "lab" does not exist',
        "Error: terminating connection due to administrator command",
        "Error: Connection terminated unexpectedly",
    ],
)
def test_a_database_that_fails_behind_cube_with_http_400_is_a_service_error_and_no_refused_query(
    error: str,
) -> None:
    reply = httpx.Response(400, json={"error": error})

    with pytest.raises(ServiceError) as raised:
        _cube(lambda request: reply).load(QUERY)

    assert str(raised.value) == f"load: HTTP 400: {error}"


HIDDEN_MEMBER = (
    "Error: You requested hidden member: 'lots.code'. Please make it visible using "
    "`public: true`.\nPlease note primaryKey fields are `public: false` by default: "
    "https://cube.dev/docs/schema/reference/joins#parameters-primary-key"
)


@pytest.mark.parametrize("error", [HIDDEN_MEMBER, HIDDEN_MEMBER.removeprefix("Error: ")])
def test_a_hidden_member_cube_answers_with_http_500_is_a_refused_query(error: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(500, json={"error": error})

    with pytest.raises(QueryError) as raised:
        _cube(handler).load({"dimensions": ["lots.code"]})

    assert "\n" not in str(raised.value)
    assert "hidden member: 'lots.code'" in str(raised.value)
    _assert_safe(raised.value, seen)


def test_a_hidden_member_error_that_echoes_the_secret_and_the_token_has_both_blanked() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        header = request.headers["Authorization"]
        return httpx.Response(
            500, json={"error": f"You requested hidden member: 'a.b' {SECRET} {header}"}
        )

    with pytest.raises(QueryError) as raised:
        _cube(handler).load(QUERY)

    assert str(raised.value) == "You requested hidden member: 'a.b' *** ***"
    _assert_safe(raised.value, seen)


@pytest.mark.parametrize(
    "error",
    ["Compile errors:\norders: bad sql", "TypeError: array?.some is not a function"],
)
def test_any_other_http_500_stays_a_service_error(error: str) -> None:
    with pytest.raises(ServiceError):
        _cube(_reply(httpx.Response(500, json={"error": error}))).load(QUERY)


def test_continue_wait_is_asked_again_with_a_fresh_token_and_the_later_rows_come_back() -> None:
    seen: list[httpx.Request] = []
    replies = [
        httpx.Response(200, json={"error": "Continue wait"}),
        _rows([{"sales.revenue": "1.50"}], _annotation(measures={"sales.revenue": "number"})),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return replies[len(seen) - 1]

    time = FakeTime()
    result = _cube(handler, time).load(QUERY)

    assert result.rows == [{"sales.revenue": Decimal("1.50")}]
    assert len(seen) == 2
    assert len(time.sleeps) == 1
    signed_at = [int(START), int(START + time.sleeps[0])]
    assert [request.headers["Authorization"] for request in seen] == [
        token.sign(SECRET, second) for second in signed_at
    ]


def test_a_cube_that_never_stops_saying_continue_wait_raises_once_the_timeout_has_passed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"error": "Continue wait"})

    time = FakeTime()
    with pytest.raises(ServiceError) as raised:
        _cube(handler, time).load(QUERY, timeout=5.0)

    assert str(raised.value) == "load: Cube still said Continue wait after 5 s"
    assert time.now - START >= 5.0
    assert time.now - START < 5.0 + max(time.sleeps)
    assert len(seen) == len(time.sleeps) + 1


def test_the_wait_ends_on_time_when_the_wall_clock_stands_still() -> None:
    time = StoppedWallClock()
    with pytest.raises(ServiceError) as raised:
        _cube(lambda request: httpx.Response(200, json={"error": "Continue wait"}), time).load(
            QUERY, timeout=5.0
        )

    assert str(raised.value) == "load: Cube still said Continue wait after 5 s"
    assert sum(time.sleeps) < 5.0 + max(time.sleeps)


def test_load_waits_for_the_load_timeout_unless_told_otherwise() -> None:
    time = FakeTime()
    with pytest.raises(ServiceError):
        _cube(lambda request: httpx.Response(200, json={"error": "Continue wait"}), time).load(
            QUERY
        )

    assert time.now - START >= LOAD_TIMEOUT_SECONDS


def _raise(error: type[httpx.TransportError], text: str) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error(text, request=request)

    return handler


def _reply(response: httpx.Response) -> Handler:
    return lambda request: response


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (_reply(httpx.Response(403, json={"error": "Invalid token"})), "load: HTTP 403: Invalid token"),
        (_reply(httpx.Response(403)), "load: HTTP 403"),
        (
            _reply(
                httpx.Response(500, json={"error": "Error: Compile errors:\norders: bad sql"})
            ),
            "load: HTTP 500: Error: Compile errors: orders: bad sql",
        ),
        (_reply(httpx.Response(400, text="Bad Request")), "load: HTTP 400"),
        (_reply(httpx.Response(200, text="<html>not json</html>")), "load: the response is no JSON"),
        (_reply(httpx.Response(200, json=["a list"])), "load: no data in the response"),
        (_reply(httpx.Response(200, json={"annotation": {}})), "load: no data in the response"),
        (
            _reply(httpx.Response(200, json={"error": "Something broke"})),
            "load: Something broke",
        ),
        (
            _reply(httpx.Response(200, json={"data": [{"sales.revenue": "1"}]})),
            "load: no annotation in the response",
        ),
        (_raise(httpx.ConnectError, "[Errno 61] Connection refused"),
         "load: ConnectError: [Errno 61] Connection refused"),
        (_raise(httpx.ReadTimeout, "timed out"), "load: ReadTimeout: timed out"),
        (_raise(httpx.ConnectError, ""), "load: ConnectError"),
    ],
)
def test_an_answer_outside_the_api_raises_service_error_as_one_line(
    handler: Handler, message: str
) -> None:
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    with pytest.raises(ServiceError) as raised:
        _cube(recording).load(QUERY)

    assert str(raised.value) == message
    _assert_safe(raised.value, seen)


@pytest.mark.parametrize("value", ["abc", "", " 1", "1_000", "NaN", "Infinity", "1.", True, [1]])
def test_a_number_that_is_no_number_raises_service_error(value: object) -> None:
    reply = _rows([{"sales.revenue": value}], _annotation(measures={"sales.revenue": "number"}))

    with pytest.raises(ServiceError) as raised:
        _cube(lambda request: reply).load(QUERY)

    assert str(raised.value) == f"load: sales.revenue holds {value!r}, which is no number"


@pytest.mark.parametrize("text", ["-3", "0.5", "1e-07", "963.5182787797817858"])
def test_a_number_in_any_form_postgres_prints_is_read(text: str) -> None:
    reply = _rows([{"sales.revenue": text}], _annotation(measures={"sales.revenue": "number"}))

    assert _cube(lambda request: reply).load(QUERY).rows == [{"sales.revenue": Decimal(text)}]


def test_an_error_text_that_holds_the_token_or_the_secret_has_both_blanked() -> None:
    seen: list[httpx.Request] = []

    def leaky(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        header = request.headers["Authorization"]
        raise httpx.ConnectError(f"refused, Authorization: {header}, key {SECRET}", request=request)

    with pytest.raises(ServiceError) as raised:
        _cube(leaky).load(QUERY)

    assert str(raised.value) == "load: ConnectError: refused, Authorization: ***, key ***"
    _assert_safe(raised.value, seen)


@pytest.mark.parametrize(
    "handler",
    [
        _raise(httpx.ConnectError, "[Errno 61] Connection refused"),
        _reply(httpx.Response(200, text="<html>not json</html>")),
    ],
)
def test_a_service_error_carries_no_error_it_was_made_from(handler: Handler) -> None:
    # httpx's error holds the request, whose Authorization header is the signed token.
    with pytest.raises(ServiceError) as raised:
        _cube(handler).load(QUERY)

    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_a_body_that_echoes_the_token_has_it_blanked() -> None:
    seen: list[httpx.Request] = []

    def echo(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(403, json={"error": f"Invalid token {request.headers['Authorization']}"})

    with pytest.raises(ServiceError) as raised:
        _cube(echo).meta()

    assert str(raised.value) == "meta: HTTP 403: Invalid token ***"
    _assert_safe(raised.value, seen)


def test_a_refused_query_that_echoes_the_secret_has_it_blanked() -> None:
    reply = httpx.Response(400, json={"error": f"bad member {SECRET}"})

    with pytest.raises(QueryError) as raised:
        _cube(lambda request: reply).load(QUERY)

    assert str(raised.value) == "bad member ***"


def test_the_secret_stays_out_of_the_repr() -> None:
    assert SECRET not in repr(_cube(_reply(httpx.Response(200))))


def test_meta_returns_the_list_under_cubes_with_a_signed_token() -> None:
    seen: list[httpx.Request] = []
    cubes = [{"name": "sales", "type": "view"}, {"name": "orders", "type": "cube"}]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"cubes": cubes})

    assert _cube(handler).meta() == cubes
    assert [(request.method, request.url.path) for request in seen] == [
        ("GET", "/cubejs-api/v1/meta")
    ]
    assert seen[0].headers["Authorization"] == token.sign(SECRET, 1_700_000_000)


@pytest.mark.parametrize(
    "body", [{"error": "x"}, {"cubes": "sales"}, {"cubes": ["sales"]}, ["cubes"]]
)
def test_meta_without_a_list_of_cubes_raises_service_error(body: object) -> None:
    with pytest.raises(ServiceError) as raised:
        _cube(_reply(httpx.Response(200, json=body))).meta()

    assert str(raised.value) == "meta: no cubes in the response"


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(403), "meta: HTTP 403"),
        (httpx.Response(500, json={"error": "Error: Compile errors:\nx"}), "meta: HTTP 500: Error: Compile errors: x"),
        (httpx.Response(200, text="not json"), "meta: the response is no JSON"),
    ],
)
def test_meta_turns_a_failed_answer_into_service_error(
    response: httpx.Response, message: str
) -> None:
    with pytest.raises(ServiceError) as raised:
        _cube(_reply(response)).meta()

    assert str(raised.value) == message


def test_ready_returns_when_readyz_answers_200_and_sends_no_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"health": "HEALTH"})

    _cube(handler).ready()

    assert [(request.method, request.url.path) for request in seen] == [("GET", "/readyz")]
    assert "Authorization" not in seen[0].headers


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (_reply(httpx.Response(503)), "readyz: HTTP 503"),
        (_reply(httpx.Response(500, json={"health": "DOWN"})), "readyz: HTTP 500"),
        (_raise(httpx.ConnectError, f"refused for {SECRET}"), "readyz: ConnectError: refused for ***"),
    ],
)
def test_ready_raises_service_error_for_any_other_answer_or_none(
    handler: Handler, message: str
) -> None:
    with pytest.raises(ServiceError) as raised:
        _cube(handler).ready()

    assert str(raised.value) == message
