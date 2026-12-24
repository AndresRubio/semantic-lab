import io
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import neo4j
import pytest

from semantic_lab import bolt, config, pg
from semantic_lab.agent.model import ModelFailure, Reply
from semantic_lab.commands import ask
from semantic_lab.semantic import client
from semantic_lab.semantic.client import QueryError, Result, ServiceError
from tests.support import envfile
from tests.support.scripted import ScriptedModel, call

ROOT = Path(__file__).resolve().parent.parent.parent
STACK_ENV = ROOT / "tests" / "stack.env"
QUESTION = "What was the revenue of each quarter of 2025?"
FINAL = call("final_answer", rows=[["2025-Q1", 2382767.28]], explanation="By quarter.")
SECONDS = r"\d+\.\ds"
# The real functions, kept before the fixture replaces them with ones that fail the test.
REAL_PG_CONNECT = pg.connect
REAL_BOLT_CONNECT = bolt.connect


def stack_env() -> dict[str, str]:
    return envfile.read(STACK_ENV)


def every_secret(env: Mapping[str, str]) -> list[str]:
    return [
        env["SEMANTIC_LAB_POSTGRES_PASSWORD"],
        "lab-local-reader-test",
        env["SEMANTIC_LAB_NEO4J_PASSWORD"],
        env["SEMANTIC_LAB_CUBE_SECRET"],
    ]


def sales_view() -> dict[str, object]:
    return {
        "name": "sales",
        "type": "view",
        "description": "The order lines.",
        "measures": [{"name": "sales.revenue", "type": "number", "description": "Euros."}],
        "dimensions": [{"name": "sales.quarter", "type": "string", "description": "2025-Q1."}],
    }


@dataclass
class FakeCube:
    """Stands for `client.Cube`: it answers /meta with one view and each query with `load`."""

    http: httpx.Client
    url: str
    secret: str
    meta_error: Exception | None = None
    load_answer: Result | Exception = field(
        default_factory=lambda: Result([{"sales.quarter": "2025-Q1", "sales.revenue": Decimal("1.5")}])
    )

    def meta(self) -> list[dict[str, Any]]:
        if self.meta_error is not None:
            raise self.meta_error
        return [sales_view()]

    def load(self, query: Mapping[str, object]) -> Result:
        if isinstance(self.load_answer, Exception):
            raise self.load_answer
        return self.load_answer


@dataclass
class Wiring:
    """What the command built in a test: the Cubes it made and the models it asked."""

    replies: list[Reply | BaseException]
    meta_error: Exception | None = None
    load_answer: Result | Exception | None = None
    cubes: list[FakeCube] = field(default_factory=list)
    models: list[ScriptedModel] = field(default_factory=list)

    def cube(self, http: httpx.Client, url: str, secret: str) -> FakeCube:
        made = FakeCube(http, url, secret, meta_error=self.meta_error)
        if self.load_answer is not None:
            made.load_answer = self.load_answer
        self.cubes.append(made)
        return made

    def model(self, *, http: httpx.Client, url: str, name: str) -> ScriptedModel:
        made = ScriptedModel(self.replies, name=name)
        self.models.append(made)
        return made


def no_connection(*args: object, **kwargs: object) -> None:
    raise AssertionError("a connection was opened")


@pytest.fixture
def wiring(monkeypatch: pytest.MonkeyPatch) -> Wiring:
    made = Wiring(replies=[])
    monkeypatch.setattr(client, "Cube", made.cube)
    monkeypatch.setattr(ask, "Ollama", made.model)
    monkeypatch.setattr(pg, "connect", no_connection)
    monkeypatch.setattr(bolt, "connect", no_connection)
    return made


def run(
    *argv: str, env: Mapping[str, str] | None = None
) -> tuple[int, list[str], str]:
    out, err = io.StringIO(), io.StringIO()
    code = ask.main(list(argv), stack_env() if env is None else env, out, err)
    return code, out.getvalue().splitlines(), err.getvalue()


def events(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    loaded = [json.loads(line) for line in lines]
    assert all(isinstance(event, dict) for event in loaded)
    return loaded


def test_a_run_under_cube_taxonomy_prints_each_call_and_the_answer(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.replies += [call("taxonomy_search", text="fruity"), call("cube_meta"), FINAL]
    trace = tmp_path / "run.jsonl"

    code, lines, err = run("--profile", "cube+taxonomy", "--trace", str(trace), QUESTION)

    assert (code, err) == (0, "")
    assert re.fullmatch(
        rf'1  taxonomy_search {{"text": "fruity"}}  ok  \d+ rows  model 0\.5s  tool {SECONDS}',
        lines[0],
    )
    assert re.fullmatch(rf"2  cube_meta {{}}  ok  \d+ chars  model 0\.5s  tool {SECONDS}", lines[1])
    assert re.fullmatch(
        r'3  final_answer {"rows": \[\["2025-Q1", 2382767.28\]\], "explanation": "By quarter."}'
        rf"  ok  model 0\.5s  tool {SECONDS}",
        lines[2],
    )
    assert re.fullmatch(rf"answered in 3 steps, {SECONDS}", lines[3])
    assert lines[4:] == [
        '["2025-Q1", 2382767.28]',
        "explanation: By quarter.",
        f"trace: {trace}",
    ]
    written = events(trace)
    assert len(written) == 5
    assert (written[0]["event"], written[-1]["event"]) == ("start", "end")
    assert written[0]["tools"] == ["taxonomy_search", "cube_meta", "cube_query", "final_answer"]
    assert written[-1]["outcome"] == "answered"


def test_the_cube_gets_the_settings_and_the_model_gets_the_setting(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.replies += [FINAL]

    code, _, _ = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    env = stack_env()
    assert code == 0
    assert [(cube.url, cube.secret) for cube in wiring.cubes] == [
        (env["SEMANTIC_LAB_CUBE_URL"], env["SEMANTIC_LAB_CUBE_SECRET"])
    ]
    assert [model.name for model in wiring.models] == [env["SEMANTIC_LAB_MODEL"]]
    assert events(tmp_path / "t.jsonl")[0]["model"] == env["SEMANTIC_LAB_MODEL"]


def test_model_names_the_model_of_the_run(wiring: Wiring, tmp_path: Path) -> None:
    wiring.replies += [FINAL]
    trace = tmp_path / "t.jsonl"

    code, _, _ = run("--profile", "cube", "--model", "other", "--trace", str(trace), QUESTION)

    assert code == 0
    assert events(trace)[0]["model"] == "other"


def test_columns_reach_the_loop_as_names(wiring: Wiring, tmp_path: Path) -> None:
    wiring.replies += [FINAL]
    trace = tmp_path / "t.jsonl"

    code, _, _ = run(
        "--profile", "cube", "--columns", "quarter,revenue", "--trace", str(trace), QUESTION
    )

    assert code == 0
    assert events(trace)[0]["columns"] == ["quarter", "revenue"]
    question = wiring.models[0].seen[0][1]
    assert question.endswith("\nColumns of the answer, in order: quarter, revenue.")


def test_no_columns_is_null_in_the_trace(wiring: Wiring, tmp_path: Path) -> None:
    wiring.replies += [FINAL]
    trace = tmp_path / "t.jsonl"

    run("--profile", "cube", "--trace", str(trace), QUESTION)

    assert events(trace)[0]["columns"] is None
    assert wiring.models[0].seen[0][1] == QUESTION


def test_the_step_limit_exits_1_with_its_detail_on_stderr(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.replies += [call("cube_meta"), call("cube_query", measures=["sales.revenue"])]
    trace = tmp_path / "t.jsonl"

    code, lines, err = run("--profile", "cube", "--max-steps", "2", "--trace", str(trace), QUESTION)

    assert code == 1
    assert err == "step_limit: no answer after 2 steps\n"
    assert re.fullmatch(rf"2  cube_query .*  ok  1 rows  model 0\.5s  tool {SECONDS}", lines[1])
    assert lines[2:] == [f"trace: {trace}"]
    assert events(trace)[-1]["outcome"] == "step_limit"


def test_a_refused_call_prints_its_error(wiring: Wiring, tmp_path: Path) -> None:
    wiring.replies += [call("cube_query", measures=["sales.nothing"]), FINAL]

    code, lines, _ = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    assert code == 0
    assert re.fullmatch(
        rf'1  cube_query {{"measures": \["sales.nothing"\]}}  error: sales.nothing is no member '
        rf"cube_meta lists; .*  model 0\.5s  tool {SECONDS}",
        lines[0],
    )


def test_long_arguments_are_cut_at_200_characters(wiring: Wiring, tmp_path: Path) -> None:
    wiring.replies += [call("taxonomy_search", text="x" * 500), FINAL]

    code, lines, _ = run(
        "--profile", "cube+taxonomy", "--trace", str(tmp_path / "t.jsonl"), QUESTION
    )

    assert code == 0
    shown = lines[0].removeprefix("1  taxonomy_search ").split("  ok")[0]
    assert shown == '{"text": "' + "x" * 190 + "..."
    assert len(shown) == 203


@pytest.mark.parametrize(
    "argv",
    [
        ["--profile", "nothing", QUESTION],
        ["--profile", "cube", "--max-steps", "0", QUESTION],
        ["--profile", "cube", "--max-steps", "two", QUESTION],
        ["--profile", "cube"],
        [QUESTION],
        ["--profile", "cube", "--columns", "quarter,,revenue", QUESTION],
    ],
)
def test_a_bad_argument_exits_2_before_anything_is_opened(
    wiring: Wiring, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(*argv)

    assert stopped.value.code == 2
    assert "usage: ask" in capsys.readouterr().err
    assert (wiring.cubes, wiring.models) == ([], [])


def test_a_trace_path_that_exists_exits_2_before_anything_is_opened(
    wiring: Wiring, tmp_path: Path
) -> None:
    trace = tmp_path / "t.jsonl"
    trace.write_text("an earlier run\n", encoding="utf-8")

    code, lines, err = run("--profile", "cube", "--trace", str(trace), QUESTION)

    assert (code, lines) == (2, [])
    assert err == f"trace: {trace} exists, and a run writes a new file only\n"
    assert (wiring.cubes, wiring.models) == ([], [])
    assert trace.read_text(encoding="utf-8") == "an earlier run\n"


def test_a_missing_setting_exits_2(wiring: Wiring, tmp_path: Path) -> None:
    env = {k: v for k, v in stack_env().items() if k != "SEMANTIC_LAB_CUBE_SECRET"}

    code, lines, err = run(
        "--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION, env=env
    )

    assert (code, lines) == (2, [])
    assert err == "missing setting: SEMANTIC_LAB_CUBE_SECRET\n"
    assert not (tmp_path / "t.jsonl").exists()


@pytest.mark.parametrize(
    ("name", "value", "secret"),
    [
        ("SEMANTIC_LAB_POSTGRES_DSN", "postgresql://lab:sql@127.0.0.1:5441/lab", "sql"),
        (
            "SEMANTIC_LAB_POSTGRES_READER_DSN",
            "host=127.0.0.1 port=5441 dbname=lab user=lab_reader password=cafe",
            "cafe",
        ),
        ("SEMANTIC_LAB_POSTGRES_READER_DSN", "postgresql://r:a%40b@127.0.0.1:5441/lab", "a@b"),
        ("SEMANTIC_LAB_NEO4J_PASSWORD", "graph12", "graph12"),
        ("SEMANTIC_LAB_CUBE_SECRET", "cube", "cube"),
    ],
)
def test_a_secret_shorter_than_8_characters_exits_2_before_anything_is_opened(
    wiring: Wiring, tmp_path: Path, name: str, value: str, secret: str
) -> None:
    env = stack_env()
    env[name] = value

    code, lines, err = run(
        "--profile", "full+sql", "--trace", str(tmp_path / "t.jsonl"), QUESTION, env=env
    )

    assert (code, lines) == (2, [])
    assert err == (
        f"{name}: its secret is shorter than 8 characters, and the run would blank every "
        "word that holds it\n"
    )
    assert secret not in err.removeprefix(name)
    assert (wiring.cubes, wiring.models) == ([], [])
    assert not (tmp_path / "t.jsonl").exists()


def test_a_secret_of_8_characters_and_a_dsn_with_no_password_are_accepted(
    wiring: Wiring, tmp_path: Path
) -> None:
    env = stack_env()
    env["SEMANTIC_LAB_CUBE_SECRET"] = "x" * 8
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = "postgresql://lab_reader@127.0.0.1:5441/lab"
    wiring.replies += [FINAL]

    code, _, _ = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION, env=env)

    assert code == 0


def test_every_secret_of_the_test_stack_is_long_enough() -> None:
    assert ask.short_secret(config.load(stack_env())) is None


def test_the_default_trace_is_a_new_file_under_traces(
    wiring: Wiring, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiring.replies += [FINAL]
    monkeypatch.chdir(tmp_path)

    code, lines, _ = run(
        "--profile", "cube+taxonomy", "--ontology-dir", str(ROOT / "ontology"), QUESTION
    )

    assert code == 0
    found = list((tmp_path / "traces").iterdir())
    assert len(found) == 1
    assert re.fullmatch(r"\d{8}-\d{6}-cube\+taxonomy\.jsonl", found[0].name)
    assert lines[-1] == f"trace: {Path('traces') / found[0].name}"


def test_a_reader_on_a_closed_port_is_one_line_with_no_hint_about_the_seed_command(
    monkeypatch: pytest.MonkeyPatch, wiring: Wiring, tmp_path: Path
) -> None:
    monkeypatch.setattr(pg, "connect", REAL_PG_CONNECT)
    env = stack_env()
    password = "reader-secret-on-port-1"
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = f"postgresql://lab_reader:{password}@127.0.0.1:1/lab"

    code, lines, err = run(
        "--profile", "sql", "--trace", str(tmp_path / "t.jsonl"), QUESTION, env=env
    )

    assert (code, lines) == (1, [])
    assert len(err.splitlines()) == 1
    assert err.startswith("postgres: ")
    assert "seed command" not in err
    assert password not in err
    assert wiring.models == []
    assert not (tmp_path / "t.jsonl").exists()


def test_a_reader_the_server_refuses_names_the_seed_command(
    monkeypatch: pytest.MonkeyPatch, wiring: Wiring, tmp_path: Path
) -> None:
    def refuse(dsn: str) -> None:
        raise pg.ConnectError("OperationalError: password authentication failed", login_refused=True)

    monkeypatch.setattr(pg, "connect", refuse)

    code, lines, err = run("--profile", "sql", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    assert (code, lines) == (1, [])
    assert err == (
        "postgres: OperationalError: password authentication failed; "
        "the seed command makes the reader role\n"
    )


class _AsSuperuser:
    """A connection the server gave to a superuser, as `check_connection` reads it."""

    autocommit = False
    closed = False
    broken = False
    read_only: bool | None = None

    def __init__(self) -> None:
        self.info = self

    def parameter_status(self, name: str) -> str | None:
        return "on" if name == "is_superuser" else None

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("profile", ["sql", "full+sql"])
def test_a_reader_that_is_a_superuser_exits_2_before_the_model_is_asked(
    monkeypatch: pytest.MonkeyPatch, wiring: Wiring, tmp_path: Path, profile: str
) -> None:
    opened = _AsSuperuser()
    monkeypatch.setattr(pg, "connect", lambda dsn: opened)
    monkeypatch.setattr(
        bolt, "connect", lambda *args: neo4j.GraphDatabase.driver("bolt://127.0.0.1:1")
    )
    trace = tmp_path / "t.jsonl"

    code, lines, err = run(
        "--profile", profile, "--ontology-dir", str(ROOT / "ontology"), "--trace", str(trace),
        QUESTION,
    )

    assert (code, lines, err) == (2, [], "postgres: the connection's role is a superuser\n")
    assert wiring.models == []
    assert opened.closed
    assert not trace.exists()


def test_a_reader_password_with_an_unescaped_at_sign_leaves_no_part_of_it_in_the_line(
    monkeypatch: pytest.MonkeyPatch, wiring: Wiring, tmp_path: Path
) -> None:
    monkeypatch.setattr(pg, "connect", REAL_PG_CONNECT)
    env = stack_env()
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = (
        "postgresql://lab_reader:reader-head@tailXw9@127.0.0.1:1/lab"
    )

    code, _, err = run("--profile", "sql", "--trace", str(tmp_path / "t.jsonl"), QUESTION, env=env)

    assert code == 1
    assert err.startswith("postgres: OperationalError: ")
    assert "reader-head" not in err
    assert "tailXw9" not in err


def test_neo4j_that_cannot_connect_ends_before_the_model_is_asked(
    monkeypatch: pytest.MonkeyPatch, wiring: Wiring, tmp_path: Path
) -> None:
    monkeypatch.setattr(bolt, "connect", REAL_BOLT_CONNECT)
    env = stack_env()
    env["SEMANTIC_LAB_NEO4J_URI"] = "bolt://127.0.0.1:1"

    code, lines, err = run(
        "--profile", "graph", "--trace", str(tmp_path / "t.jsonl"), QUESTION, env=env
    )

    assert (code, lines) == (1, [])
    assert len(err.splitlines()) == 1
    assert err.startswith("neo4j: ")
    assert env["SEMANTIC_LAB_NEO4J_PASSWORD"] not in err
    assert wiring.models == []


def test_the_cube_profile_opens_no_postgres_and_no_driver(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.replies += [call("cube_meta"), FINAL]

    code, _, err = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    assert (code, err) == (0, "")


def test_the_driver_and_the_http_client_of_cube_are_open_for_the_run_and_closed_after_it(
    monkeypatch: pytest.MonkeyPatch, wiring: Wiring, tmp_path: Path
) -> None:
    class Driver:
        closed = False

        def close(self) -> None:
            self.closed = True

    driver = Driver()
    closed_at_the_start: list[bool] = []

    def model(**options: Any) -> ScriptedModel:
        closed_at_the_start.extend([driver.closed, wiring.cubes[0].http.is_closed])
        return wiring.model(**options)

    monkeypatch.setattr(bolt, "connect", lambda *args: driver)
    monkeypatch.setattr(ask, "Ollama", model)
    wiring.replies += [FINAL]

    code, _, err = run(
        "--profile", "full", "--ontology-dir", str(ROOT / "ontology"),
        "--trace", str(tmp_path / "t.jsonl"), QUESTION,
    )

    assert (code, err) == (0, "")
    assert closed_at_the_start == [False, False]
    assert driver.closed
    assert [cube.http.is_closed for cube in wiring.cubes] == [True]


def test_a_cube_that_fails_on_meta_ends_before_the_model_is_asked(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.meta_error = ServiceError("meta: HTTP 500")

    code, lines, err = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    assert (code, lines) == (1, [])
    assert err == "cube: meta: HTTP 500\n"
    assert wiring.models == []
    assert not (tmp_path / "t.jsonl").exists()


@pytest.mark.parametrize(
    ("folder", "write", "prefix"),
    [
        ("taxonomy", ("taxonomy/geo.ttl", "not turtle at all ("), "taxonomy: "),
        ("ontology", ("ontology.ttl", "not turtle at all ("), "ontology: "),
        ("mapping", ("mapping.yaml", "a: [1"), "mapping: "),
    ],
)
def test_a_broken_ontology_file_is_one_line(
    wiring: Wiring, tmp_path: Path, folder: str, write: tuple[str, str], prefix: str
) -> None:
    copy = tmp_path / "ontology"
    shutil.copytree(ROOT / "ontology", copy)
    (copy / write[0]).write_text(write[1], encoding="utf-8")

    code, lines, err = run(
        "--profile", "full", "--ontology-dir", str(copy), "--trace", str(tmp_path / "t.jsonl"),
        QUESTION,
    )

    assert (code, lines) == (1, [])
    assert err.startswith(prefix)
    assert len(err.splitlines()) == 1
    assert wiring.cubes == []


def test_a_mapping_with_a_bad_neo4j_target_is_one_line(wiring: Wiring, tmp_path: Path) -> None:
    copy = tmp_path / "ontology"
    shutil.copytree(ROOT / "ontology", copy)
    mapping = copy / "mapping.yaml"
    text = mapping.read_text(encoding="utf-8")
    assert "neo4j: {label: Lot}" in text
    mapping.write_text(
        text.replace("neo4j: {label: Lot}", 'neo4j: {label: "Lot Node"}'), encoding="utf-8"
    )

    code, lines, err = run(
        "--profile", "graph", "--ontology-dir", str(copy), "--trace", str(tmp_path / "t.jsonl"),
        QUESTION,
    )

    assert (code, lines) == (1, [])
    assert err.startswith("mapping: ")
    assert "'Lot Node' is no plain name" in err
    assert len(err.splitlines()) == 1


def test_an_interrupt_prints_interrupted_and_keeps_the_trace(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.replies += [call("cube_meta"), KeyboardInterrupt()]
    trace = tmp_path / "t.jsonl"

    code, lines, err = run("--profile", "cube", "--trace", str(trace), QUESTION)

    assert code == 1
    assert err == "interrupted\n"
    assert lines[-1] == f"trace: {trace}"
    assert [event["event"] for event in events(trace)] == ["start", "call"]


def test_an_unexpected_exception_is_one_line_with_no_secret(
    wiring: Wiring, tmp_path: Path
) -> None:
    env = stack_env()
    secret = env["SEMANTIC_LAB_CUBE_SECRET"]
    wiring.replies += [RuntimeError(f"boom with {secret}\nsecond line")]
    trace = tmp_path / "t.jsonl"

    code, lines, err = run("--profile", "cube", "--trace", str(trace), QUESTION)

    assert code == 1
    assert err == "error: RuntimeError: boom with ***\n"
    assert lines == [f"trace: {trace}"]
    assert events(trace)[-1]["detail"] == f"{env['SEMANTIC_LAB_MODEL']}: failed with RuntimeError"


def test_a_failure_of_the_model_exits_1_with_its_detail(
    wiring: Wiring, tmp_path: Path
) -> None:
    wiring.replies += [ModelFailure("ollama: HTTP 404: model 'nothing' not found")]

    code, lines, err = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    assert code == 1
    assert err == "model_error: ollama: HTTP 404: model 'nothing' not found\n"
    assert len(lines) == 1


def test_the_cube_secret_in_a_tool_error_reaches_neither_the_output_nor_the_trace(
    wiring: Wiring, tmp_path: Path
) -> None:
    env = stack_env()
    secret = env["SEMANTIC_LAB_CUBE_SECRET"]
    wiring.load_answer = QueryError(f"Error: refused, the secret is {secret}")
    wiring.replies += [call("cube_query", measures=["sales.revenue"]), FINAL]
    trace = tmp_path / "t.jsonl"

    code, lines, err = run("--profile", "cube", "--trace", str(trace), QUESTION)

    assert code == 0
    assert "the secret is ***" in lines[0]
    for text in ("\n".join(lines), err, trace.read_text(encoding="utf-8")):
        for each in every_secret(env):
            assert each not in text


def test_a_percent_encoded_password_is_blanked_in_every_form(
    wiring: Wiring, tmp_path: Path
) -> None:
    env = stack_env()
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = (
        "postgresql://lab_reader:p%40ss%2fw0rd-x@127.0.0.1:5441/lab"
    )
    forms = ["p@ss/w0rd-x", "p%40ss%2fw0rd-x", "p%40ss%2Fw0rd-x"]
    wiring.load_answer = QueryError(f"Error: {' '.join(forms)}")
    wiring.replies += [call("cube_query", measures=["sales.revenue"]), FINAL]
    trace = tmp_path / "t.jsonl"

    code, lines, _ = run("--profile", "cube", "--trace", str(trace), QUESTION, env=env)

    assert code == 0
    assert "Error: *** *** ***" in lines[0]
    for form in forms:
        assert form not in trace.read_text(encoding="utf-8")


def test_the_secrets_are_every_password_in_every_form_it_can_take() -> None:
    env = stack_env()
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = "postgresql://lab_reader:a%40b@127.0.0.1:5441/lab"
    settings = config.load(env)

    found = set(ask.secrets(settings))

    assert found >= {
        env["SEMANTIC_LAB_POSTGRES_DSN"],
        env["SEMANTIC_LAB_POSTGRES_READER_DSN"],
        env["SEMANTIC_LAB_POSTGRES_PASSWORD"],
        "a@b",
        "a%40b",
        env["SEMANTIC_LAB_NEO4J_PASSWORD"],
        env["SEMANTIC_LAB_CUBE_SECRET"],
    }
    assert "" not in found


def test_a_key_value_dsn_gives_its_password() -> None:
    env = stack_env()
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = (
        "host=127.0.0.1 port=5441 dbname=lab user=lab_reader password='with space'"
    )

    found = ask.secrets(config.load(env))

    assert "with space" in found


def test_a_call_line_holds_no_character_a_stream_cannot_print(
    wiring: Wiring, tmp_path: Path
) -> None:
    lone = "\ud800"
    wiring.replies += [
        call("final_answer", rows=[[f"a{lone}b"]], explanation=f"Line one\nline {lone} two."),
    ]

    code, lines, _ = run("--profile", "cube", "--trace", str(tmp_path / "t.jsonl"), QUESTION)

    assert code == 0
    assert lone not in "\n".join(lines)
    assert lines[-3] == '["a\\ud800b"]'
    assert lines[-2] == "explanation: Line one line \\ud800 two."
