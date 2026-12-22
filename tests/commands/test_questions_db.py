import io
import json
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest

from semantic_lab import bolt
from semantic_lab.commands import questions
from semantic_lab.config import Settings
from semantic_lab.graph import query
from tests.support import envfile

ROOT = Path(__file__).resolve().parent.parent.parent
STACK_ENV = ROOT / "tests" / "stack.env"
QUESTIONS = ROOT / "questions"
FRUITY = "hierarchy-kg-fruity-2025"
ORGANIC = "metric-organic-lots-2025"
HELDOUT = "heldout-fine"

pytestmark = pytest.mark.db


def run(*argv: str) -> tuple[int, list[str], str]:
    out, err = io.StringIO(), io.StringIO()
    code = questions.main(list(argv), envfile.read(STACK_ENV), out, err)
    return code, out.getvalue().splitlines(), err.getvalue()


def run_dev(directory: Path) -> tuple[int, list[str], str]:
    """Run a directory made by `questions_dir`, and return only the lines of its dev questions."""
    code, lines, err = run("--questions-dir", str(directory))
    assert lines[-1] == f"ok {HELDOUT}"
    return code, lines[:-1], err


def copy_of_questions(tmp_path: Path) -> Path:
    target = tmp_path / "questions"
    shutil.copytree(QUESTIONS, target)
    return target


def one_question(question_id: str, sql: str, cypher: str | None = None) -> str:
    text = (
        "[[question]]\n"
        f'id = "{question_id}"\nkind = "metric"\ntext = "A test question."\n'
        f'columns = ["n"]\nkey = ["n"]\nordered = false\nsql = "{sql}"\n'
    )
    return text if cypher is None else text + f'cypher = "{cypher}"\n'


def questions_dir(tmp_path: Path, dev: str, expected: dict[str, str]) -> Path:
    """A questions directory with `dev` and one fine heldout question, so that neither file is
    empty, which `questions.load` refuses."""
    directory = tmp_path / "questions"
    (directory / "expected").mkdir(parents=True)
    (directory / "dev.toml").write_text(dev, encoding="utf-8")
    (directory / "heldout.toml").write_text(one_question(HELDOUT, "select 3 as n"), encoding="utf-8")
    for question_id, text in {HELDOUT: '{"rows": [[3]]}', **expected}.items():
        (directory / "expected" / f"{question_id}.json").write_text(text, encoding="utf-8")
    return directory


def test_the_stored_answers_match_the_seeded_database_the_graph_and_cube(
    projected: Settings,
) -> None:
    code, lines, err = run()

    assert code == 0, err
    assert len(lines) == 27
    assert all(line.startswith("ok ") for line in lines)


def test_a_cube_query_that_gives_another_answer_is_drift_of_its_cube(
    projected: Settings, tmp_path: Path
) -> None:
    directory = copy_of_questions(tmp_path)
    path = directory / "dev.toml"
    text = path.read_text(encoding="utf-8")
    not_organic = text.replace(
        'member = "lot_supply.organic_at_harvest", operator = "equals", values = ["true"]',
        'member = "lot_supply.organic_at_harvest", operator = "equals", values = ["false"]',
    )
    assert not_organic != text
    path.write_text(not_organic, encoding="utf-8")

    code, lines, _ = run("--questions-dir", str(directory))

    assert code == 1
    assert f"DRIFT {ORGANIC}  cube" in lines
    assert sum(line.startswith("ok ") for line in lines) == 26


def test_a_cube_query_cube_refuses_is_that_questions_error_and_the_next_one_still_runs(
    projected: Settings, tmp_path: Path
) -> None:
    directory = copy_of_questions(tmp_path)
    path = directory / "dev.toml"
    text = path.read_text(encoding="utf-8")
    # The organic question is the one whose member and measure are the count alone.
    alone = (
        'members = ["lot_supply.lots"]\n\n[question.cube.query]\nmeasures = ["lot_supply.lots"]'
    )
    assert text.count(alone) == 1
    unknown = text.replace(alone, alone.replace("lot_supply.lots", "lot_supply.no_such"))
    path.write_text(unknown, encoding="utf-8")

    code, lines, err = run("--questions-dir", str(directory))

    assert code == 1
    assert err == ""
    error = next(line for line in lines if line.startswith(f"ERROR {ORGANIC}  cube: "))
    assert "no_such" in error
    assert sum(line.startswith("ok ") for line in lines) == 26


def test_drift_is_reported(projected: Settings, tmp_path: Path) -> None:
    directory = copy_of_questions(tmp_path)
    path = directory / "expected" / f"{ORGANIC}.json"
    rows = json.loads(path.read_text(encoding="utf-8"))["rows"]
    rows[0][0] += 1
    path.write_text(json.dumps({"rows": rows}), encoding="utf-8")

    code, lines, _ = run("--questions-dir", str(directory))

    assert code == 1
    assert f"DRIFT {ORGANIC}" in lines
    assert sum(line.startswith("ok ") for line in lines) == 26


def test_a_missing_expected_file_is_reported(projected: Settings, tmp_path: Path) -> None:
    directory = copy_of_questions(tmp_path)
    (directory / "expected" / f"{ORGANIC}.json").unlink()

    code, lines, _ = run("--questions-dir", str(directory))

    assert code == 1
    assert f"MISSING {ORGANIC}" in lines


def test_a_truncated_expected_file_is_an_error_and_not_a_missing_answer(
    projected: Settings, tmp_path: Path
) -> None:
    directory = copy_of_questions(tmp_path)
    path = directory / "expected" / f"{ORGANIC}.json"
    path.write_text(path.read_text(encoding="utf-8")[:-8], encoding="utf-8")

    code, lines, _ = run("--questions-dir", str(directory))

    assert code == 1
    assert len(lines) == 27
    assert not any(line.startswith("MISSING ") for line in lines)
    error = next(line for line in lines if line.startswith(f"ERROR {ORGANIC}  "))
    assert "not valid JSON" in error
    assert sum(line.startswith("ok ") for line in lines) == 26


def test_wrong_columns_are_reported(seeded: Settings, tmp_path: Path) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("wrong-columns", "select 1 as other"),
        {"wrong-columns": '{"rows": [[1]]}'},
    )

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert len(lines) == 1
    assert lines[0].startswith("ERROR wrong-columns  ")
    assert "other" in lines[0]


def test_a_key_that_does_not_identify_a_row_is_that_questions_error(
    seeded: Settings, tmp_path: Path
) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("twice", "select 1 as n union all select 1 as n"),
        {"twice": '{"rows": [[1], [1]]}'},
    )

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert len(lines) == 1
    assert lines[0].startswith("ERROR twice  ")
    assert "does not identify a row" in lines[0]


def test_a_failing_query_is_that_questions_error_and_the_next_one_still_runs(
    seeded: Settings, tmp_path: Path
) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("broken", "select n from no_such_table")
        + "\n"
        + one_question("fine", "select 2 as n"),
        {"fine": '{"rows": [[2]]}'},
    )

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert len(lines) == 2
    assert lines[0].startswith("ERROR broken  ")
    assert "no_such_table" in lines[0]
    assert lines[1] == "ok fine"


def test_a_reference_query_cannot_write(seeded: Settings, tmp_path: Path) -> None:
    sql = "with gone as (delete from quality_incident returning 1) select count(*) as n from gone"
    directory = questions_dir(tmp_path, one_question("writer", sql), {})

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert lines[0].startswith("ERROR writer  ")
    with psycopg.connect(seeded.postgres_dsn) as connection:
        row = connection.execute("select count(*) from quality_incident").fetchone()
    assert row == (2,)


def test_write_expected_rewrites_the_stored_answers_byte_for_byte(
    projected: Settings, tmp_path: Path
) -> None:
    directory = copy_of_questions(tmp_path)
    for stale in (directory / "expected").glob("*.json"):
        stale.unlink()

    code, _, err = run("--questions-dir", str(directory), "--write-expected")

    assert code == 0, err
    stored = sorted((QUESTIONS / "expected").glob("*.json"))
    assert len(stored) == 27
    for path in stored:
        assert (directory / "expected" / path.name).read_text() == path.read_text()


SHIPPED = "path-lots-shipped-with-lot-0417"


def test_a_cypher_that_gives_another_answer_is_drift_of_its_cypher(
    projected: Settings, tmp_path: Path
) -> None:
    directory = copy_of_questions(tmp_path)
    path = directory / "dev.toml"
    text = path.read_text(encoding="utf-8")
    one_row_fewer = text.replace(
        "WHERE other.code <> 'L-0417'\n", "WHERE other.code <> 'L-0417' AND other.code <> 'L-0067'\n"
    )
    assert one_row_fewer != text
    path.write_text(one_row_fewer, encoding="utf-8")

    code, lines, _ = run("--questions-dir", str(directory))

    assert code == 1
    assert f"DRIFT {SHIPPED}  cypher" in lines
    assert sum(line.startswith("ok ") for line in lines) == 26


def test_a_cypher_with_other_columns_is_that_questions_error_and_the_next_one_still_runs(
    projected: Settings, tmp_path: Path
) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("renamed", "select 1 as n", "RETURN 1 AS other")
        + "\n"
        + one_question("fine", "select 2 as n", "RETURN 2 AS n"),
        {"renamed": '{"rows": [[1]]}', "fine": '{"rows": [[2]]}'},
    )

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert len(lines) == 2
    assert lines[0].startswith("ERROR renamed  cypher: ")
    assert "['other']" in lines[0]
    assert "['n']" in lines[0]
    assert lines[1] == "ok fine"


def test_a_cypher_neo4j_files_under_its_database_errors_is_that_questions_error(
    projected: Settings, tmp_path: Path
) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("quarters", "select 1 as n", "RETURN date.truncate('quarters', date()) AS n")
        + "\n"
        + one_question("fine", "select 2 as n", "RETURN 2 AS n"),
        {"quarters": '{"rows": [[1]]}', "fine": '{"rows": [[2]]}'},
    )

    code, lines, err = run_dev(directory)

    assert (code, err) == (1, "")
    assert len(lines) == 2
    assert lines[0].startswith("ERROR quarters  cypher: DatabaseError: ")
    assert lines[1] == "ok fine"


def test_a_cypher_cannot_write(projected: Settings, tmp_path: Path) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("writer", "select 1 as n", "CREATE (:Probe) RETURN 1 AS n"),
        {"writer": '{"rows": [[1]]}'},
    )

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert lines[0].startswith("ERROR writer  cypher: ")
    driver = bolt.connect(projected.neo4j_uri, projected.neo4j_user, projected.neo4j_password)
    try:
        assert query.read(driver, "MATCH (n:Probe) RETURN count(n) AS n").rows == [[0]]
    finally:
        driver.close()


def test_a_question_whose_sql_drifts_never_runs_its_cypher(
    projected: Settings, tmp_path: Path
) -> None:
    directory = questions_dir(
        tmp_path,
        one_question("drifted", "select 1 as n", "RETURN 2 AS n"),
        {"drifted": '{"rows": [[2]]}'},
    )

    code, lines, _ = run_dev(directory)

    assert code == 1
    assert lines == ["DRIFT drifted"]


def test_write_expected_needs_no_neo4j_and_no_cube(projected: Settings, tmp_path: Path) -> None:
    directory = copy_of_questions(tmp_path)
    for stale in (directory / "expected").glob("*.json"):
        stale.unlink()
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_NEO4J_URI"] = "bolt://127.0.0.1:1"
    env["SEMANTIC_LAB_CUBE_URL"] = "http://127.0.0.1:1"
    out, err = io.StringIO(), io.StringIO()

    code = questions.main(["--questions-dir", str(directory), "--write-expected"], env, out, err)

    assert code == 0, err.getvalue()
    assert err.getvalue() == ""
    written = sorted(path.name for path in (directory / "expected").glob("*.json"))
    assert written == sorted(path.name for path in (QUESTIONS / "expected").glob("*.json"))
    assert len(written) == 27


def scalar(connection: psycopg.Connection[Any], sql: str) -> Decimal:
    row = connection.execute(sql).fetchone()
    assert row is not None
    return Decimal(row[0])


def test_the_fruity_question_counts_each_line_once(seeded: Settings) -> None:
    stored = json.loads((QUESTIONS / "expected" / f"{FRUITY}.json").read_text())["rows"]
    with psycopg.connect(seeded.postgres_dsn) as connection:
        direct = scalar(
            connection,
            """
            select sum(ol.kg)
            from order_line ol join sales_order o on o.code = ol.order_code
            where o.ordered_on >= date '2025-01-01' and o.ordered_on < date '2026-01-01'
              and ol.product_code in (
                select pf.product_code from product_flavour pf
                join concept f on f.key = pf.flavour_key
                where f.key = 'flavour.fruity'
                   or f.parent_key = 'flavour.fruity'
                   or f.parent_key in (select key from concept where parent_key = 'flavour.fruity')
              )
            """,
        )
        fanned = scalar(
            connection,
            """
            select sum(ol.kg)
            from order_line ol join sales_order o on o.code = ol.order_code
            join product_flavour pf on pf.product_code = ol.product_code
            join concept_closure cc on cc.descendant_key = pf.flavour_key
            where o.ordered_on >= date '2025-01-01' and o.ordered_on < date '2026-01-01'
              and cc.ancestor_key = 'flavour.fruity'
            """,
        )

    assert len(stored) == 1
    assert Decimal(str(stored[0][0])) == direct.quantize(Decimal("0.001"))
    assert fanned > direct


@pytest.fixture
def address_that_drops_a_match(projected: Settings) -> Iterator[str]:
    """The URI of a port that passes everything on to Neo4j and closes both ends of a connection
    when a MATCH comes through, as a server that dies under a query does."""
    target = urlsplit(projected.neo4j_uri)
    assert target.hostname is not None and target.port is not None
    address = (target.hostname, target.port)
    listener = socket.create_server(("127.0.0.1", 0))

    def pass_on(source: socket.socket, sink: socket.socket) -> None:
        try:
            while (data := source.recv(65536)) and b"MATCH" not in data:
                sink.sendall(data)
        except OSError:  # the other direction closed both ends
            pass
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def serve() -> None:
        while True:
            try:
                client, _ = listener.accept()
            except OSError:  # the test is over
                return
            server = socket.create_connection(address)
            for ends in ((client, server), (server, client)):
                threading.Thread(target=pass_on, args=ends, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield f"bolt://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        listener.close()


def test_a_neo4j_connection_lost_during_the_run_prints_the_commands_own_line_and_no_other(
    address_that_drops_a_match: str,
) -> None:
    # The driver logs a lost connection, and Python prints a log line no handler takes on stderr.
    # pytest installs a handler, so the command runs in a process of its own.
    ran = subprocess.run(
        [sys.executable, "-m", "semantic_lab.commands.questions"],
        cwd=ROOT,
        env={**envfile.read(STACK_ENV), "SEMANTIC_LAB_NEO4J_URI": address_that_drops_a_match},
        capture_output=True,
        text=True,
        check=False,
    )

    assert ran.returncode == 1
    assert len(ran.stderr.splitlines()) == 1, ran.stderr
    assert ran.stderr.startswith("neo4j: ServiceUnavailable: ")
