import logging
import subprocess
import sys
from typing import Any

import neo4j
import pytest

from semantic_lab import bolt

PASSWORD = "hunter2-secret"
URI = "bolt://127.0.0.1:1"


def test_the_default_timeout_is_5_seconds() -> None:
    assert bolt.CONNECT_TIMEOUT_SECONDS == 5


def test_connect_builds_the_driver_with_the_timeout_no_retry_and_no_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    class FakeDriver:
        def verify_connectivity(self) -> None:
            seen.append({"verified": True})

    def fake(uri: str, **kwargs: Any) -> FakeDriver:
        seen.append({"uri": uri, **kwargs})
        return FakeDriver()

    monkeypatch.setattr(neo4j.GraphDatabase, "driver", fake)
    bolt.connect(URI, "neo4j", PASSWORD, timeout=2)

    assert seen == [
        {
            "uri": URI,
            "auth": ("neo4j", PASSWORD),
            "connection_timeout": 2,
            "max_transaction_retry_time": 0,
            "notifications_min_severity": neo4j.NotificationMinimumSeverity.OFF,
        },
        {"verified": True},
    ]


def test_a_closed_port_raises_connect_error_without_the_password() -> None:
    with pytest.raises(bolt.ConnectError) as raised:
        bolt.connect(URI, "neo4j", PASSWORD, timeout=2)

    assert "\n" not in str(raised.value)
    assert PASSWORD not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


@pytest.mark.parametrize(
    "uri",
    [
        "bolt://neo4j:hunter2-secret@127.0.0.1:1",
        "nonsense://hunter2-secret",
        "hunter2-secret",
        "bolt://[hunter2-secret",
    ],
)
def test_an_unparsable_uri_is_named_and_not_quoted(uri: str) -> None:
    with pytest.raises(bolt.ConnectError) as raised:
        bolt.connect(uri, "neo4j", PASSWORD, timeout=2)

    assert PASSWORD not in str(raised.value)
    assert str(raised.value).endswith("invalid URI")


def test_a_failed_check_closes_the_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []

    class FakeDriver:
        def verify_connectivity(self) -> None:
            raise RuntimeError(f"password {PASSWORD} refused")

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(
        neo4j.GraphDatabase, "driver", lambda uri, **kwargs: FakeDriver()
    )
    with pytest.raises(bolt.ConnectError) as raised:
        bolt.connect(URI, "neo4j", PASSWORD)

    assert str(raised.value) == "RuntimeError: password *** refused"
    assert closed == [True]


def test_detail_blanks_the_password() -> None:
    assert (
        bolt.detail(RuntimeError(f"bad {PASSWORD}"), PASSWORD)
        == "RuntimeError: bad ***"
    )


def test_a_line_the_driver_logs_prints_nothing_and_still_reaches_a_handler_that_is_set_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # pytest installs a handler, so what a command would print shows in a process of its own.
    script = (
        "import logging\n"
        "from semantic_lab import bolt\n"
        "logging.getLogger('neo4j.io').error('a lost connection')\n"
        "logging.getLogger('another').error('another library')\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )

    logging.getLogger("neo4j.io").error("a lost connection")

    assert (ran.stderr, ran.returncode) == ("another library\n", 0)
    assert caplog.messages == ["a lost connection"]
