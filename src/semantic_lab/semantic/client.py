"""The one module that speaks to Cube's REST API. The caller opens the HTTP client and passes
it in, so this module never learns where the settings come from."""

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

from semantic_lab.domain.text import HIDDEN, flat
from semantic_lab.semantic import token

# One request; a command gives it to httpx.Client. It must be longer than the time Cube holds a
# request before it answers "Continue wait" (13.8 s measured in the spike of 2026-12-17), or a
# slow query ends as a timeout before Cube asks the client to wait.
HTTP_TIMEOUT_SECONDS = 20.0
LOAD_TIMEOUT_SECONDS = 60.0  # how long load keeps asking while Cube says "Continue wait"
PAUSE_SECONDS = 1.0  # between two requests of load while Cube says "Continue wait"

CONTINUE_WAIT = "Continue wait"
HIDDEN_MEMBER_PREFIXES = ("Error: You requested hidden member", "You requested hidden member")
# Cube answers HTTP 400 with these texts when the database behind it fails, so no change to the
# query helps. Each was seen on the test stack: a pool that got no connection, a Cube that never
# reached the database or was refused by it, and a connection lost under a query, twice.
SERVICE_PREFIXES = (
    "Error: ResourceRequest timed out",
    "Error: Unable to connect to the database",
    "Error: terminating connection due to administrator command",
    "Error: Connection terminated unexpectedly",
)
ANNOTATED = ("measures", "dimensions", "timeDimensions")
# Postgres prints a number as digits with an optional fraction, and a float with an exponent.
# Decimal alone would also take spaces, underscores, NaN and infinities.
NUMBER = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?")


class QueryError(Exception):
    """A query Cube refused, as one line."""


class ServiceError(Exception):
    """Cube did not answer as its API promises, as one line with no secret in it."""


@dataclass(frozen=True)
class Result:
    rows: list[dict[str, object]]


@dataclass(frozen=True)
class Cube:
    """Cube's REST API at `url`. Each request carries a token signed with `secret` for the
    second `clock` gives, and `load` waits through `sleep` while Cube says "Continue wait".
    `monotonic` times that wait, so it ends on time whatever the wall clock of `clock` does."""

    http: httpx.Client
    url: str
    secret: str = field(repr=False)
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic

    def ready(self) -> None:
        """Return when `/readyz` answers HTTP 200. Any other answer, or none, raises
        `ServiceError` with the status or the failure, so a caller can say which it was."""
        response = self._send("readyz", "GET", "/readyz", signed=False)
        if response.status_code != 200:
            raise ServiceError(f"readyz: HTTP {response.status_code}")

    def meta(self) -> list[dict[str, Any]]:
        """The cubes and views of `/v1/meta`, as Cube gives them."""
        response = self._send("meta", "GET", "/cubejs-api/v1/meta")
        body = self._body("meta", response)
        if response.status_code != 200:
            raise self._failure("meta", response, body)
        cubes = body.get("cubes") if isinstance(body, dict) else None
        if not isinstance(cubes, list) or not all(isinstance(cube, dict) for cube in cubes):
            raise ServiceError("meta: no cubes in the response")
        return cubes

    def load(self, query: Mapping[str, object], timeout: float = LOAD_TIMEOUT_SECONDS) -> Result:
        """The rows of `query`, each a map from member to value. A member Cube annotates as a
        number holds a `Decimal` with the digits Cube sent, or None.

        Cube answers a query that runs long with "Continue wait", and the same request sent
        again returns the rows once they are ready. `load` asks again until `timeout` seconds
        have passed by `monotonic`. A query Cube refuses raises `QueryError`; any other failure
        raises `ServiceError`."""
        started = self.monotonic()
        while True:
            response = self._send("load", "POST", "/cubejs-api/v1/load", {"query": dict(query)})
            body = self._body("load", response)
            refusal = _refusal(response.status_code, body)
            if refusal is not None:
                raise QueryError(_line(refusal, self._hidden(response)))
            if response.status_code != 200 or not isinstance(body, dict):
                raise self._failure("load", response, body)
            if body.get("error") == CONTINUE_WAIT:
                if self.monotonic() - started >= timeout:
                    raise ServiceError(
                        f"load: Cube still said {CONTINUE_WAIT} after {timeout:g} s"
                    )
                self.sleep(PAUSE_SECONDS)
                continue
            return Result(self._rows(body, response))

    def _send(
        self, endpoint: str, method: str, path: str, body: object = None, signed: bool = True
    ) -> httpx.Response:
        """One request. Every way it can fail to get an answer raises `ServiceError`.

        The error is raised after the `except` block, so it has no `__context__`: httpx's error
        holds the request, and the request's headers hold the signed token."""
        authorization = token.sign(self.secret, int(self.clock())) if signed else ""
        headers = {"Authorization": authorization} if signed else {}
        try:
            return self.http.request(method, f"{self.url}{path}", headers=headers, json=body)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            what = type(error).__name__
            text = _line(str(error), (self.secret, authorization))
            failure = f"{endpoint}: {what}: {text}" if text else f"{endpoint}: {what}"
        raise ServiceError(failure)

    def _body(self, endpoint: str, response: httpx.Response) -> object:
        """The JSON body, or None when an answer other than HTTP 200 has none. The error is
        raised after the `except` block, so it carries no `__context__` that holds the body."""
        try:
            return response.json()
        except ValueError:
            pass
        if response.status_code == 200:
            raise ServiceError(f"{endpoint}: the response is no JSON")
        return None

    def _failure(self, endpoint: str, response: httpx.Response, body: object) -> ServiceError:
        error = body.get("error") if isinstance(body, dict) else None
        if response.status_code == 200:
            if isinstance(error, str):
                return ServiceError(f"{endpoint}: {_line(error, self._hidden(response))}")
            return ServiceError(f"{endpoint}: no data in the response")
        status = f"{endpoint}: HTTP {response.status_code}"
        if isinstance(error, str) and error.strip():
            return ServiceError(f"{status}: {_line(error, self._hidden(response))}")
        return ServiceError(status)

    def _rows(self, body: dict[str, object], response: httpx.Response) -> list[dict[str, object]]:
        data = body.get("data")
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise self._failure("load", response, body)
        types = _types(body.get("annotation"))
        return [
            {
                member: _number(member, value) if types.get(member) == "number" else value
                for member, value in row.items()
            }
            for row in data
        ]

    def _hidden(self, response: httpx.Response) -> tuple[str, ...]:
        return (self.secret, response.request.headers.get("Authorization", ""))


def _refusal(status: int, body: object) -> str | None:
    """The error text when Cube refused the query itself. Every HTTP 400 with an error text is
    one, save the ones that start with a `SERVICE_PREFIXES` text: Cube gives those when the
    database behind it fails. Cube answers a hidden member, a primary key for one,
    with HTTP 500 and no error type, so that one text counts as well; every other HTTP 500 is
    Cube's own failure."""
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, str):
        return None
    if status == 400 and error.startswith(SERVICE_PREFIXES):
        return None
    if status == 400 or (status == 500 and error.startswith(HIDDEN_MEMBER_PREFIXES)):
        return error
    return None


def _types(annotation: object) -> dict[str, object]:
    """Each annotated member's type, from the sections of the reply's annotation."""
    if not isinstance(annotation, dict):
        raise ServiceError("load: no annotation in the response")
    types: dict[str, object] = {}
    for section in ANNOTATED:
        members = annotation.get(section) or {}
        if not isinstance(members, dict):
            raise ServiceError(f"load: annotation {section} is no map")
        for member, about in members.items():
            types[member] = about.get("type") if isinstance(about, dict) else None
    return types


def _number(member: str, value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not NUMBER.fullmatch(value):
        raise ServiceError(f"load: {member} holds {value!r}, which is no number")
    return Decimal(value)


def _line(text: str, hidden: tuple[str, ...]) -> str:
    """`text` on one line with every hidden value blanked. The blanking comes first, so a
    secret that holds a line break is still found."""
    for value in hidden:
        if value:
            text = text.replace(value, HIDDEN)
    return flat(text).strip()
