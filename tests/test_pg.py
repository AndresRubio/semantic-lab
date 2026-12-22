from typing import Any

import psycopg
import pytest

from semantic_lab import pg

PASSWORD = "hunter2-secret"
DSN = f"postgresql://lab:{PASSWORD}@127.0.0.1:1/lab"


def test_the_default_timeout_is_5_seconds() -> None:
    assert pg.CONNECT_TIMEOUT_SECONDS == 5


@pytest.mark.parametrize(("asked", "passed"), [(None, 5), (2, 2), (0, 1), (-3, 1)])
def test_connect_passes_a_connect_timeout_of_at_least_one_second(
    monkeypatch: pytest.MonkeyPatch, asked: int | None, passed: int
) -> None:
    seen: list[dict[str, Any]] = []

    def fake(dsn: str, **kwargs: Any) -> str:
        seen.append({"dsn": dsn, **kwargs})
        return "connection"

    monkeypatch.setattr(psycopg, "connect", fake)
    result = pg.connect(DSN) if asked is None else pg.connect(DSN, asked)

    assert result == "connection"
    assert seen == [{"dsn": DSN, "connect_timeout": passed}]


def test_a_closed_port_raises_connect_error_without_the_password() -> None:
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(DSN, timeout=2)

    assert str(raised.value).startswith("OperationalError")
    assert "\n" not in str(raised.value)
    assert PASSWORD not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://lab:pa%zzword@127.0.0.1:1/lab",
        "postgresql://lab:pa ss@127.0.0.1:1/lab",
        "not a dsn hunter2-secret",
        "host=127.0.0.1 port=1 password=hunter2-secret bogus=1",
    ],
)
def test_an_unparsable_dsn_is_named_and_not_quoted(dsn: str) -> None:
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(dsn, timeout=2)

    assert str(raised.value) == "ProgrammingError: invalid DSN"


def test_another_driver_error_has_the_password_blanked(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(dsn: str, **kwargs: Any) -> None:
        raise psycopg.OperationalError(f"password {PASSWORD} refused\nsecond line")

    monkeypatch.setattr(psycopg, "connect", fail)
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(DSN)

    assert str(raised.value) == "OperationalError: password *** refused"


def test_connect_error_is_not_a_driver_error() -> None:
    assert not issubclass(pg.ConnectError, psycopg.Error)


def test_detail_blanks_the_password_of_the_dsn() -> None:
    error = psycopg.errors.UndefinedTable(f"relation of {PASSWORD} does not exist")
    assert pg.detail(error, DSN) == "UndefinedTable: relation of *** does not exist"


def test_detail_of_an_unparsable_dsn_still_gives_the_line() -> None:
    error = psycopg.errors.UndefinedTable("relation does not exist")
    assert pg.detail(error, "not a dsn") == "UndefinedTable: relation does not exist"


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://lab:hunter2@tailXw9@127.0.0.1:1/lab",
        "postgresql://lab_reader:reader-pass@tailXw9@127.0.0.1:1/lab",
    ],
)
def test_a_password_with_an_unescaped_at_sign_leaves_no_part_of_it_in_the_line(dsn: str) -> None:
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(dsn, timeout=2)

    message = str(raised.value)
    assert message.startswith("OperationalError: ")
    assert "tailXw9" not in message
    assert dsn.split(":")[2].split("@")[0] not in message


PORT_TAIL_DSN = "postgresql://u:ab@127.0.0.1:5Secr3t@x/lab"


def test_connect_blanks_a_port_that_holds_the_tail_of_a_password() -> None:
    # The driver refuses this DSN with an OperationalError, so it takes the branch of `connect`
    # that calls `detail`, and its message quotes the port.
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(PORT_TAIL_DSN, timeout=2)

    message = str(raised.value)
    assert message.startswith("OperationalError: ")
    assert "Secr3t" not in message


def test_detail_blanks_a_port_that_holds_the_tail_of_a_password() -> None:
    error = psycopg.OperationalError(
        'connection is bad: invalid integer value "5Secr3t@x" for connection option "port"'
    )

    assert "Secr3t" not in pg.detail(error, PORT_TAIL_DSN)


def test_detail_blanks_a_host_that_holds_an_at_sign() -> None:
    dsn = "postgresql://lab:first@tailXw9@127.0.0.1:1/lab"
    error = psycopg.OperationalError("failed to resolve host 'tailXw9@127.0.0.1': no such name")

    assert pg.detail(error, dsn) == "OperationalError: failed to resolve host '***': no such name"


def test_detail_leaves_a_plain_host_in_the_line() -> None:
    error = psycopg.OperationalError("connection to server at \"127.0.0.1\", port 1 failed")

    assert "127.0.0.1" in pg.detail(error, DSN)


@pytest.mark.parametrize(
    ("message", "refused"),
    [
        (
            'connection failed: connection to server at "127.0.0.1", port 5441 failed: FATAL:  '
            'password authentication failed for user "lab_reader"',
            True,
        ),
        (
            'connection failed: connection to server at "127.0.0.1", port 5441 failed: FATAL:  '
            'role "nobody" does not exist',
            True,
        ),
        ("connection failed: fe_sendauth: no password supplied", True),
        (
            'connection failed: connection to server at "127.0.0.1", port 5441 failed: FATAL:  '
            'database "nothing" does not exist',
            False,
        ),
        ("connection failed: Connection refused", False),
    ],
)
def test_connect_error_says_whether_the_server_refused_the_login(
    monkeypatch: pytest.MonkeyPatch, message: str, refused: bool
) -> None:
    def fail(dsn: str, **kwargs: Any) -> None:
        raise psycopg.OperationalError(message)

    monkeypatch.setattr(psycopg, "connect", fail)
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(DSN)

    assert raised.value.login_refused is refused


def test_a_closed_port_is_no_refused_login() -> None:
    with pytest.raises(pg.ConnectError) as raised:
        pg.connect(DSN, timeout=2)

    assert raised.value.login_refused is False


class FakeConnection:
    read_only: bool | None = None


def test_connect_reader_opens_a_connection_whose_transactions_are_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = FakeConnection()
    monkeypatch.setattr(pg, "connect", lambda dsn: opened)

    assert pg.connect_reader(DSN) is opened
    assert opened.read_only is True


@pytest.mark.parametrize(
    ("refused", "line"),
    [(True, "OperationalError: no; the seed command makes the reader role"),
     (False, "OperationalError: no")],
)
def test_connect_reader_names_the_seed_command_for_a_refused_login_alone(
    monkeypatch: pytest.MonkeyPatch, refused: bool, line: str
) -> None:
    def fail(dsn: str) -> None:
        raise pg.ConnectError("OperationalError: no", login_refused=refused)

    monkeypatch.setattr(pg, "connect", fail)

    with pytest.raises(pg.ConnectError) as raised:
        pg.connect_reader(DSN)

    assert str(raised.value) == line
    assert raised.value.login_refused is refused
