"""The questions command: check each stored answer against the seeded database, the graph and
the semantic layer, or rewrite them from the database."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

import httpx
import neo4j
import psycopg
from neo4j.exceptions import DriverError, Neo4jError

from semantic_lab import bolt, config, pg, redaction
from semantic_lab.domain.values import to_json_rows
from semantic_lab.evals import questions, reference, scorer
from semantic_lab.evals.questions import CubeReference, MissingAnswer, Question, QuestionError
from semantic_lab.graph import query
from semantic_lab.semantic import client

FILES = ("dev.toml", "heldout.toml")


def _render(rows: list[list[object]]) -> str:
    lines = ",\n".join(f"    {json.dumps(row, ensure_ascii=False)}" for row in rows)
    return f'{{\n  "rows": [\n{lines}\n  ]\n}}\n'


def _write_expected(directory: Path, question: Question, rows: list[list[object]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{question.id}.json").write_text(_render(rows), encoding="utf-8")


def _check(
    connection: psycopg.Connection[Any],
    driver: neo4j.Driver | None,
    cube: client.Cube | None,
    question: Question,
    directory: Path,
    write: bool,
    dsn: str,
    out: TextIO,
) -> bool:
    """Run one question and print its line. A query that fails is this question's error and
    nothing else: the connection is rolled back so the next question starts clean. The Cypher
    runs only when the SQL gave the stored answer, and only when a driver is given. The Cube
    query runs only when the SQL and any Cypher gave it, and only when a Cube is given."""
    try:
        rows = to_json_rows(reference.run_sql(connection, question))
        if write:
            _write_expected(directory, question, rows)
            out.write(f"wrote {question.id}\n")
            return True
        try:
            expected = questions.read_expected(directory, question.id)
        except MissingAnswer:
            out.write(f"MISSING {question.id}\n")
            return False
    except QuestionError as error:
        connection.rollback()
        out.write(f"ERROR {question.id}  {error}\n")
        return False
    except psycopg.Error as error:
        connection.rollback()
        out.write(f"ERROR {question.id}  {pg.detail(error, dsn)}\n")
        return False
    connection.rollback()
    if rows != expected:
        out.write(f"DRIFT {question.id}\n")
        return False
    problem = None
    if driver is not None and question.cypher is not None:
        problem = _cypher_problem(driver, question, question.cypher, expected)
    if problem is None and cube is not None and question.cube is not None:
        problem = _cube_problem(cube, question, question.cube, expected)
    if problem is not None:
        out.write(f"{problem}\n")
        return False
    out.write(f"ok {question.id}\n")
    return True


def _cypher_problem(
    driver: neo4j.Driver, question: Question, cypher: str, expected: list[list[object]]
) -> str | None:
    """The question's line when its Cypher does not give the stored answer, else None. A
    failure of Neo4j is no question's fault, so it goes up to the caller."""
    try:
        result = query.read(driver, cypher)
        rows = to_json_rows(reference.arrange(question, result.columns, result.rows))
    except (query.QueryError, QuestionError) as error:
        return f"ERROR {question.id}  cypher: {error}"
    if scorer.is_correct(question, expected, rows):
        return None
    return f"DRIFT {question.id}  cypher"


def _cube_problem(
    cube: client.Cube,
    question: Question,
    cube_reference: CubeReference,
    expected: list[list[object]],
) -> str | None:
    """The question's line when its Cube query does not give the stored answer, else None. The
    rows are rounded as the reference SQL rounds and compared as the SQL's are. A Cube that
    fails is no question's fault, so its `ServiceError` goes up to the caller."""
    try:
        result = cube.load(cube_reference.query)
        rows = to_json_rows(reference.from_cube(question, result.rows))
    except (client.QueryError, QuestionError) as error:
        return f"ERROR {question.id}  cube: {error}"
    if rows != expected:
        return f"DRIFT {question.id}  cube"
    return None


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(
        prog="questions",
        description=(
            "Check the stored answers of the evaluation questions against Postgres and, for a "
            "question with a Cypher, against Neo4j, and for a question with a Cube query, "
            "against Cube."
        ),
    )
    parser.add_argument(
        "--questions-dir", type=Path, default=Path("questions"), help="dev.toml, heldout.toml, expected/"
    )
    parser.add_argument(
        "--write-expected",
        action="store_true",
        help="write each stored answer from the database instead of checking it",
    )
    args = parser.parse_args(argv)
    try:
        settings = config.load(env)
    except config.MissingSetting as missing:
        err.write(f"missing setting: {missing.name}\n")
        return 2
    try:
        every = tuple(q for name in FILES for q in questions.load(args.questions_dir / name))
        ids = [question.id for question in every]
        if len(ids) != len(set(ids)):
            raise QuestionError("a question id appears in both files")
    except QuestionError as error:
        err.write(f"questions: {error}\n")
        return 1
    dsn = settings.postgres_dsn
    expected_dir = args.questions_dir / "expected"
    try:
        connection = pg.connect(dsn)
    except pg.ConnectError as error:
        err.write(f"postgres: {error}\n")
        return 1
    # Stored answers are written from SQL alone, so writing them needs no graph.
    driver: neo4j.Driver | None = None
    password = settings.neo4j_password
    if not args.write_expected and any(question.cypher for question in every):
        try:
            driver = bolt.connect(settings.neo4j_uri, settings.neo4j_user, password)
        except bolt.ConnectError as error:
            connection.close()
            err.write(f"neo4j: {error}\n")
            return 1
    # Stored answers need no Cube either, and the client opens no connection until it is used.
    http: httpx.Client | None = None
    cube: client.Cube | None = None
    if not args.write_expected and any(question.cube for question in every):
        http = httpx.Client(timeout=client.HTTP_TIMEOUT_SECONDS)
        cube = client.Cube(http, settings.cube_url, settings.cube_secret)
    try:
        with connection:
            # A reference query reads only. The server refuses a write in a read-only transaction.
            connection.read_only = True
            results = [
                _check(
                    connection, driver, cube, question, expected_dir, args.write_expected, dsn, out
                )
                for question in every
            ]
    except psycopg.Error as error:
        # The connection itself failed in the middle of the run, not one question's query.
        err.write(f"postgres: {pg.detail(error, dsn)}\n")
        return 1
    except (DriverError, Neo4jError) as error:
        # Neo4j failed in the middle of the run, not one question's query.
        err.write(f"neo4j: {bolt.detail(error, password)}\n")
        return 1
    except client.ServiceError as error:
        # Cube did not answer as its API promises, which is no one question's fault.
        err.write(f"cube: {redaction.detail(error, [settings.cube_secret])}\n")
        return 1
    except OSError as error:
        # Only writing a stored answer touches a file once the connection is open.
        err.write(f"questions: {redaction.detail(error)}\n")
        return 1
    finally:
        if driver is not None:
            driver.close()
        if http is not None:
            http.close()
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
