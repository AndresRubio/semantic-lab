import io
import json
from pathlib import Path

import httpx
import pytest

from psycopg.conninfo import make_conninfo

from semantic_lab.commands import ask
from semantic_lab.config import Settings
from semantic_lab.evals import questions, scorer
from semantic_lab.semantic import client
from tests.support import envfile
from tests.support.paths import ROOT
from tests.support.scripted import ScriptedModel, call

STACK_ENV = ROOT / "tests" / "stack.env"
QUESTIONS = ROOT / "questions"
FRUITY = "hierarchy-kg-fruity-2025"
SHIPPED = "path-lots-shipped-with-lot-0417"

pytestmark = pytest.mark.db


def question(question_id: str) -> questions.Question:
    found = [q for q in questions.load(QUESTIONS / "dev.toml") if q.id == question_id]
    assert len(found) == 1
    return found[0]


def test_a_run_under_full_sql_reaches_every_store(
    projected: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cypher = question(SHIPPED).cypher
    assert cypher is not None
    script = ScriptedModel(
        [
            call("taxonomy_search", text="fruity"),
            call("cube_meta"),
            call(
                "cube_query",
                measures=["sales.kg"],
                filters=[
                    {"member": "sales.flavour_key", "operator": "equals", "values": ["flavour.fruity"]}
                ],
                time={"dimension": "sales.ordered_on", "date_range": ["2025-01-01", "2025-12-31"]},
            ),
            call("graph_schema"),
            call("graph_query", cypher=cypher),
            call("sql_schema"),
            call("sql_query", sql="select count(*) from lot"),
            call("final_answer", rows=[[168996]], explanation="The kilograms of 2025."),
        ]
    )

    def model(*, http: httpx.Client, url: str, name: str) -> ScriptedModel:
        script.name = name
        return script

    monkeypatch.setattr(ask, "Ollama", model)
    # Cube answers a query on cold data with "Continue wait" until it is ready.
    with httpx.Client(timeout=client.HTTP_TIMEOUT_SECONDS) as http:
        client.Cube(http, projected.cube_url, projected.cube_secret).load({"measures": ["sales.kg"]})
    trace = tmp_path / "run.jsonl"
    out, err = io.StringIO(), io.StringIO()
    argv = [
        "--profile", "full+sql", "--ontology-dir", str(ROOT / "ontology"), "--trace", str(trace),
        question(FRUITY).text,
    ]

    code = ask.main(argv, envfile.read(STACK_ENV), out, err)

    assert (code, err.getvalue()) == (0, "")
    lines = out.getvalue().splitlines()
    calls = lines[:8]
    assert [line.split("  ")[0] for line in calls] == [str(step) for step in range(1, 9)]
    assert all("  ok  " in line and "  error: " not in line for line in calls)
    assert lines[8].startswith("answered in 8 steps, ")
    assert lines[9:] == ["[168996]", "explanation: The kilograms of 2025.", f"trace: {trace}"]
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert len(events) == 10
    rows = {event["tool"]: event["rows"] for event in events if event["event"] == "call"}
    assert (rows["cube_query"], rows["graph_query"], rows["sql_query"]) == (1, 6, 1)
    expected = questions.read_expected(QUESTIONS / "expected", FRUITY)
    assert events[-1]["outcome"] == "answered"
    assert scorer.is_correct(question(FRUITY), expected, events[-1]["rows"])


@pytest.mark.parametrize(
    "changes",
    [{"password": "not-the-reader-password"}, {"user": "nobody_here", "password": "nobody-pass-1"}],
)
def test_a_reader_the_server_refuses_names_the_seed_command(
    seeded: Settings, tmp_path: Path, changes: dict[str, str]
) -> None:
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = make_conninfo(seeded.postgres_reader_dsn, **changes)
    out, err = io.StringIO(), io.StringIO()
    argv = ["--profile", "sql", "--trace", str(tmp_path / "t.jsonl"), "How many lots?"]

    code = ask.main(argv, env, out, err)

    assert (code, out.getvalue()) == (1, "")
    assert err.getvalue().startswith("postgres: OperationalError: ")
    assert err.getvalue().endswith("; the seed command makes the reader role\n")
    assert changes["password"] not in err.getvalue()


def test_a_reader_setting_that_names_the_owner_exits_2_before_the_run(
    seeded: Settings, tmp_path: Path
) -> None:
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = seeded.postgres_dsn
    trace = tmp_path / "t.jsonl"
    out, err = io.StringIO(), io.StringIO()

    code = ask.main(["--profile", "sql", "--trace", str(trace), "How many lots?"], env, out, err)

    assert (code, out.getvalue()) == (2, "")
    assert err.getvalue() == "postgres: the connection's role is a superuser\n"
    assert not trace.exists()
