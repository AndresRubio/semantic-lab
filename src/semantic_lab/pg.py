"""The one way to open a Postgres connection: with a timeout, and with an error line that holds
no credential."""

import re
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict

from semantic_lab import redaction

CONNECT_TIMEOUT_SECONDS = 5
# The texts of a refused login: a wrong password (Postgres gives it for a missing role too, under
# SCRAM), a role that does not exist and a password the server asked for that the DSN lacks.
LOGIN_REFUSED = re.compile(
    r'password authentication failed|role ".*" does not exist|no password supplied'
)

READER_HINT = "the seed command makes the reader role"


class ConnectError(Exception):
    """Why a connection could not be opened, as one line that holds no credential.
    `login_refused` says the server refused the role or its password."""

    def __init__(self, detail: str, login_refused: bool = False) -> None:
        super().__init__(detail)
        self.login_refused = login_refused


def connect(dsn: str, timeout: int = CONNECT_TIMEOUT_SECONDS) -> psycopg.Connection[Any]:
    """Open a connection or raise `ConnectError`.

    Only this step can fail on an address the driver cannot parse, and that failure is a
    `ProgrammingError` whose message quotes the address, so its detail quotes nothing. Any other
    driver error has the DSN's password blanked. The cause is dropped from the chain for the same
    reason: a traceback would print the quoted address.

    The driver gives no SQLSTATE for a connection that failed, so a refused login is told by the
    message's text, which holds the role's name and never the password.
    """
    try:
        # libpq reads a timeout of 0 as no timeout, so the least that is passed is 1 second.
        return psycopg.connect(dsn, connect_timeout=max(1, timeout))
    except psycopg.ProgrammingError as error:
        raise ConnectError(redaction.unparsable_detail(error, "DSN")) from None
    except psycopg.Error as error:
        refused = LOGIN_REFUSED.search(str(error)) is not None
        raise ConnectError(detail(error, dsn), login_refused=refused) from None


def connect_reader(dsn: str) -> psycopg.Connection[Any]:
    """A connection as the role a model's SQL runs as, with every transaction read-only. When the
    server refuses that role, the `ConnectError` ends with the command that makes it."""
    try:
        connection = connect(dsn)
    except ConnectError as error:
        if not error.login_refused:
            raise
        raise ConnectError(f"{error}; {READER_HINT}", login_refused=True) from None
    connection.read_only = True
    return connection


def detail(error: Exception, dsn: str) -> str:
    """The detail line of an error raised after the connection was open, with the DSN's password
    blanked.

    A password that holds an `@` the DSN does not escape ends at that `@`, and the driver reads
    the rest of it as the start of the host, or of the port when a `:` came before it. So every
    parsed value that holds an `@` is blanked too, the longest first so a shorter one cannot
    leave a tail. Such a value cannot sit inside the password, and the password can sit inside
    it, so these go before the password."""
    return redaction.detail(error, [*_values_with_at(dsn), redaction.dsn_password(dsn)])


def _values_with_at(dsn: str) -> list[str]:
    """Each parsed value of the DSN that holds an `@`, and each part of a comma list of them
    that does, longest first."""
    try:
        values = [str(value) for value in conninfo_to_dict(dsn).values()]
    except psycopg.ProgrammingError:
        return []
    found = {
        part
        for value in values
        if "@" in value
        for part in (value, *value.split(","))
        if "@" in part
    }
    return sorted(found, key=len, reverse=True)
