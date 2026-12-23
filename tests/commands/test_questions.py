import io
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from semantic_lab import bolt, pg
from semantic_lab.commands import questions
from semantic_lab.graph.query import Result as CypherResult
from semantic_lab.semantic import client
from semantic_lab.semantic.client import Result
from tests.support import envfile

ROOT = Path(__file__).resolve().parent.parent.parent
STACK_ENV = ROOT / "tests" / "stack.env"
PASSWORD = "hunter2-secret"


def down_env() -> dict[str, str]:
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_DSN"] = f"postgresql://lab:{PASSWORD}@127.0.0.1:1/lab"
    return env


def test_a_missing_setting_exits_2() -> None:
    env = {k: v for k, v in envfile.read(STACK_ENV).items() if k != "SEMANTIC_LAB_POSTGRES_DSN"}
    out, err = io.StringIO(), io.StringIO()

    assert questions.main([], env, out, err) == 2
    assert err.getvalue() == "missing setting: SEMANTIC_LAB_POSTGRES_DSN\n"
    assert out.getvalue() == ""


def test_a_questions_directory_without_the_files_exits_1_before_any_connection(
    tmp_path: Path,
) -> None:
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(["--questions-dir", str(tmp_path)], down_env(), out, err)

    assert code == 1
    assert err.getvalue().startswith("questions: ")
    assert len(err.getvalue().splitlines()) == 1
    assert out.getvalue() == ""


def test_postgres_down_exits_1_with_one_line_and_no_password() -> None:
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(["--questions-dir", str(ROOT / "questions")], down_env(), out, err)

    assert code == 1
    assert err.getvalue().startswith("postgres: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "Traceback" not in err.getvalue()
    assert PASSWORD not in out.getvalue() + err.getvalue()
    assert out.getvalue() == ""


def test_an_unparsable_dsn_is_not_quoted() -> None:
    env = down_env()
    env["SEMANTIC_LAB_POSTGRES_DSN"] = "postgresql://lab:pa%zzword@127.0.0.1:1/lab"
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(["--questions-dir", str(ROOT / "questions")], env, out, err)

    assert code == 1
    assert err.getvalue() == "postgres: ProgrammingError: invalid DSN\n"


class FakeConnection:
    read_only = False

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_a_write_failure_is_reported_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in questions.FILES:
        shutil.copy(ROOT / "questions" / name, tmp_path / name)
    (tmp_path / "expected").write_text("a file where the directory should be", encoding="utf-8")
    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(questions.reference, "run_sql", lambda connection, question: [[1]])
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(
        ["--questions-dir", str(tmp_path), "--write-expected"], down_env(), out, err
    )

    assert code == 1
    assert err.getvalue().startswith("questions: FileExistsError: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "Traceback" not in err.getvalue()


CYPHER_QUESTION = """
[[question]]
id = "path-one"
kind = "path"
text = "A test question."
columns = ["n"]
key = ["n"]
ordered = false
sql = "select 1 as n"
cypher = "RETURN 1 AS n"
"""


def cypher_questions_dir(tmp_path: Path) -> Path:
    (tmp_path / "expected").mkdir()
    for name, question_id in zip(questions.FILES, ("path-one", "path-two"), strict=True):
        text = CYPHER_QUESTION.replace("path-one", question_id)
        (tmp_path / name).write_text(text, encoding="utf-8")
        (tmp_path / "expected" / f"{question_id}.json").write_text(
            '{"rows": [[1]]}', encoding="utf-8"
        )
    return tmp_path


def neo4j_down_env() -> dict[str, str]:
    env = down_env()
    env["SEMANTIC_LAB_NEO4J_URI"] = "bolt://127.0.0.1:1"
    env["SEMANTIC_LAB_NEO4J_PASSWORD"] = PASSWORD
    return env


def test_with_a_cypher_question_and_both_stores_down_postgres_fails_first(
    tmp_path: Path,
) -> None:
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(
        ["--questions-dir", str(cypher_questions_dir(tmp_path))], neo4j_down_env(), out, err
    )

    assert code == 1
    assert err.getvalue().startswith("postgres: ")
    assert len(err.getvalue().splitlines()) == 1
    assert out.getvalue() == ""


def test_neo4j_down_exits_1_with_one_line_and_no_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(questions.reference, "run_sql", lambda connection, question: [[1]])
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(
        ["--questions-dir", str(cypher_questions_dir(tmp_path))], neo4j_down_env(), out, err
    )

    assert code == 1
    assert err.getvalue().startswith("neo4j: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "Traceback" not in err.getvalue()
    assert PASSWORD not in out.getvalue() + err.getvalue()
    assert out.getvalue() == ""


class RecordingDriver:
    closed = False

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    "error",
    [
        ServiceUnavailable(f"lost the server at neo4j:{PASSWORD}@127.0.0.1\nsecond {PASSWORD}"),
        Neo4jError._hydrate_neo4j(
            code="Neo.ClientError.Security.Unauthorized", message=f"refused {PASSWORD}\nsecond"
        ),
    ],
    ids=["lost", "unauthorized"],
)
def test_a_driver_error_in_the_middle_of_the_run_is_one_neo4j_line_and_closes_the_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    driver = RecordingDriver()

    def lose_the_server(*args: object, **kwargs: object) -> Any:
        raise error

    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(questions.reference, "run_sql", lambda connection, question: [[1]])
    monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: driver)
    monkeypatch.setattr(questions.query, "read", lose_the_server)
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(
        ["--questions-dir", str(cypher_questions_dir(tmp_path))], neo4j_down_env(), out, err
    )

    assert code == 1
    assert err.getvalue().startswith("neo4j: ")
    assert len(err.getvalue().splitlines()) == 1
    assert PASSWORD not in out.getvalue() + err.getvalue()
    assert driver.closed


CUBE_SECRET = "cube-secret-never-printed"
CUBE_QUESTION = """
[[question]]
id = "metric-one"
kind = "metric"
text = "A test question."
columns = ["n"]
key = ["n"]
ordered = false
sql = "select 1 as n"

[question.cube]
members = ["view.n"]

[question.cube.query]
measures = ["view.n"]
"""


def cube_questions_dir(tmp_path: Path, dev: str, heldout: str | None = None) -> Path:
    """`dev` and `heldout` hold questions whose stored answer is [[1]]."""
    (tmp_path / "expected").mkdir()
    texts = (dev, heldout or CUBE_QUESTION.replace("metric-one", "metric-two"))
    for name, text in zip(questions.FILES, texts, strict=True):
        (tmp_path / name).write_text(text, encoding="utf-8")
        for loaded in questions.questions.load(tmp_path / name):
            (tmp_path / "expected" / f"{loaded.id}.json").write_text(
                '{"rows": [[1]]}', encoding="utf-8"
            )
    return tmp_path


def cube_env() -> dict[str, str]:
    env = neo4j_down_env()
    env["SEMANTIC_LAB_CUBE_SECRET"] = CUBE_SECRET
    return env


class RecordingHttp:
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeCube:
    """Answers each query with the next of `answers`: a value of `n`, or an error to raise."""

    def __init__(self, log: list[str], *answers: object) -> None:
        self.log = log
        self.answers = list(answers)
        self.built: list[tuple[object, str, str]] = []

    def __call__(self, http: object, url: str, secret: str) -> "FakeCube":
        self.built.append((http, url, secret))
        return self

    def load(self, query: dict[str, object]) -> Result:
        self.log.append(f"cube {query['measures']}")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Result([{"view.n": answer}])


class Stores:
    """The fakes of one run: Postgres answers [[1]] unless told otherwise, and every call to a
    store is logged in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, cube: FakeCube, sql: object = 1) -> None:
        self.log = cube.log
        self.http: list[RecordingHttp] = []
        self.cube = cube

        def run_sql(connection: object, question: Any) -> list[list[object]]:
            self.log.append(f"sql {question.id}")
            return [[sql]]

        def read(driver: object, cypher: str) -> CypherResult:
            self.log.append("cypher")
            return CypherResult(("n",), [[1]] if "RETURN 1" in cypher else [[2]])

        def open_http(timeout: float) -> RecordingHttp:
            self.http.append(RecordingHttp(timeout))
            return self.http[-1]

        monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
        monkeypatch.setattr(questions.reference, "run_sql", run_sql)
        monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: RecordingDriver())
        monkeypatch.setattr(questions.query, "read", read)
        monkeypatch.setattr(httpx, "Client", open_http)
        monkeypatch.setattr(client, "Cube", cube)


def run_cube(directory: Path, *argv: str) -> tuple[int, list[str], str]:
    out, err = io.StringIO(), io.StringIO()
    code = questions.main(["--questions-dir", str(directory), *argv], cube_env(), out, err)
    return code, out.getvalue().splitlines(), err.getvalue()


def test_a_question_whose_cube_rows_are_the_stored_ones_is_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([], Decimal("1"), Decimal("1")))

    code, lines, err = run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))

    assert (code, lines, err) == (0, ["ok metric-one", "ok metric-two"], "")
    assert stores.log == [
        "sql metric-one", "cube ['view.n']", "sql metric-two", "cube ['view.n']"
    ]


def test_the_cube_is_built_once_with_the_settings_and_its_http_client_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([], Decimal("1"), Decimal("1")))

    run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))

    assert len(stores.http) == 1
    assert stores.http[0].timeout == client.HTTP_TIMEOUT_SECONDS
    assert stores.http[0].closed
    assert stores.cube.built == [(stores.http[0], "http://127.0.0.1:4001", CUBE_SECRET)]


def test_cube_rows_that_differ_are_drift_of_the_cube(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Stores(monkeypatch, FakeCube([], Decimal("2"), Decimal("1")))

    code, lines, _ = run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))

    assert code == 1
    assert lines == ["DRIFT metric-one  cube", "ok metric-two"]


def test_a_query_cube_refuses_is_that_questions_error_and_the_next_one_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cube's text for a member it does not know, which it sends as HTTP 400.
    refused = client.QueryError("'n' not found for path 'view.n'")
    Stores(monkeypatch, FakeCube([], refused, Decimal("1")))

    code, lines, err = run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))

    assert code == 1
    assert lines == [
        "ERROR metric-one  cube: 'n' not found for path 'view.n'",
        "ok metric-two",
    ]
    assert err == ""


def test_a_cube_result_without_a_member_is_that_questions_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The query asks for view.m and the fake Cube's rows hold view.n alone.
    Stores(monkeypatch, FakeCube([], Decimal("1"), Decimal("1")))
    dev = CUBE_QUESTION.replace('"view.n"', '"view.m"')

    code, lines, _ = run_cube(cube_questions_dir(tmp_path, dev))

    assert code == 1
    assert lines[0].startswith("ERROR metric-one  cube: ")
    assert "view.m" in lines[0]
    assert lines[1] == "ok metric-two"


def test_a_cube_that_fails_ends_the_run_with_one_line_and_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = client.ServiceError(f"load: HTTP 403: bad token {CUBE_SECRET}")
    stores = Stores(monkeypatch, FakeCube([], failed, Decimal("1")))

    code, lines, err = run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))

    assert code == 1
    assert lines == []
    assert err.startswith("cube: ")
    assert "HTTP 403" in err
    assert len(err.splitlines()) == 1
    assert CUBE_SECRET not in err
    assert stores.log == ["sql metric-one", "cube ['view.n']"]
    assert stores.http[0].closed


def test_a_reference_query_runs_in_a_read_only_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: list[bool] = []

    def run_sql(connection: FakeConnection, question: Any) -> list[list[object]]:
        modes.append(connection.read_only)
        return [[1]]

    Stores(monkeypatch, FakeCube([], Decimal("1"), Decimal("1")))
    monkeypatch.setattr(questions.reference, "run_sql", run_sql)

    assert run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))[0] == 0
    assert modes == [True, True]


def test_a_question_whose_sql_drifts_never_asks_cube(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([]), sql=2)

    code, lines, _ = run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION))

    assert code == 1
    assert lines == ["DRIFT metric-one", "DRIFT metric-two"]
    assert stores.log == ["sql metric-one", "sql metric-two"]


MIXED_QUESTION = CUBE_QUESTION.replace('kind = "metric"', 'kind = "mixed"').replace(
    'sql = "select 1 as n"', 'sql = "select 1 as n"\ncypher = "RETURN 1 AS n"'
)


def test_cube_is_asked_after_the_cypher_matched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([], Decimal("1"), Decimal("1")))

    code, lines, _ = run_cube(cube_questions_dir(tmp_path, MIXED_QUESTION))

    assert (code, lines) == (0, ["ok metric-one", "ok metric-two"])
    assert stores.log[:3] == ["sql metric-one", "cypher", "cube ['view.n']"]


def test_a_question_whose_cypher_drifts_never_asks_cube(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([], Decimal("1")))
    dev = MIXED_QUESTION.replace("RETURN 1 AS n", "RETURN 2 AS n")

    code, lines, _ = run_cube(cube_questions_dir(tmp_path, dev))

    assert code == 1
    assert lines == ["DRIFT metric-one  cypher", "ok metric-two"]
    assert stores.log == ["sql metric-one", "cypher", "sql metric-two", "cube ['view.n']"]


def test_write_expected_opens_no_http_client_and_asks_no_cube(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([]))

    code, lines, _ = run_cube(cube_questions_dir(tmp_path, CUBE_QUESTION), "--write-expected")

    assert (code, lines) == (0, ["wrote metric-one", "wrote metric-two"])
    assert stores.http == []
    assert stores.cube.built == []


def test_questions_with_no_cube_reference_open_no_http_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = Stores(monkeypatch, FakeCube([]))
    plain = CUBE_QUESTION.split("[question.cube]")[0]

    code, lines, _ = run_cube(
        cube_questions_dir(tmp_path, plain, plain.replace("metric-one", "metric-two"))
    )

    assert (code, lines) == (0, ["ok metric-one", "ok metric-two"])
    assert stores.http == []
