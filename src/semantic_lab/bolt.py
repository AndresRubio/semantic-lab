"""The one way to open a Neo4j driver: with a timeout, and with an error line that holds no
credential."""

import logging

import neo4j
from neo4j.exceptions import ConfigurationError

from semantic_lab import redaction

CONNECT_TIMEOUT_SECONDS = 5

# The driver logs a lost connection as well as raising it. With no handler for a log line Python
# prints it on stderr, beside the one line in which a command reports the error. This handler takes
# the line and drops it, and a handler that somebody sets up still gets it.
logging.getLogger("neo4j").addHandler(logging.NullHandler())


class ConnectError(Exception):
    """Why a driver could not be opened, as one line that holds no credential."""


def connect(
    uri: str, user: str, password: str, timeout: float = CONNECT_TIMEOUT_SECONDS
) -> neo4j.Driver:
    """A driver that has answered once, or raise `ConnectError`. The caller closes it.

    The server is told to send no notifications, such as the one for a relationship type the
    graph does not have. No command reads one.

    An address the driver cannot parse fails with a message that quotes it, so that detail
    quotes nothing. The cause is dropped from the chain for the same reason.
    """
    try:
        driver = neo4j.GraphDatabase.driver(
            uri,
            auth=(user, password),
            connection_timeout=timeout,
            max_transaction_retry_time=0,
            notifications_min_severity=neo4j.NotificationMinimumSeverity.OFF,
        )
    except (ConfigurationError, ValueError) as error:
        raise ConnectError(redaction.unparsable_detail(error, "URI")) from None
    except Exception as error:
        raise ConnectError(detail(error, password)) from None
    try:
        driver.verify_connectivity()
    except Exception as error:
        driver.close()
        raise ConnectError(detail(error, password)) from None
    return driver


def detail(error: Exception, password: str) -> str:
    """The detail line of an error, with the password blanked."""
    return redaction.detail(error, [password])
