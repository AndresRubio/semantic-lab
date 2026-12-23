"""The questions command: check each stored answer against the seeded database, the graph and
the semantic layer, or rewrite them from the database."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any, TextIO

import neo4j
import psycopg

from semantic_lab import pg, redaction
from semantic_lab.commands import resources
from semantic_lab.commands.resources import Refused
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
        clean = _run(args.questions_dir, args.write_expected, env, out)
    except Refused as refused:
        err.write(f"{refused}\n")
        return refused.code
    return 0 if clean else 1


def _run(directory: Path, write: bool, env: Mapping[str, str], out: TextIO) -> bool:
    """Check or write every question, and say whether each one is as it should be. Stored
    answers are written from SQL alone, so writing them opens neither Neo4j nor Cube."""
    settings = resources.settings(env)
    every = _every_question(directory)
    dsn = settings.postgres_dsn
    with ExitStack() as stack:
        connection = stack.enter_context(resources.postgres(dsn))
        # A reference query reads only. The server refuses a write in a read-only transaction.
        connection.read_only = True
        driver = None
        if not write and any(question.cypher for question in every):
            driver = stack.enter_context(resources.graph_driver(settings))
        cube = None
        if not write and any(question.cube for question in every):
            cube = stack.enter_context(resources.cube(settings))
        expected = directory / "expected"
        try:
            results = [
                _check(connection, driver, cube, question, expected, write, dsn, out)
                for question in every
            ]
        except OSError as error:
            # Only writing a stored answer touches a file once the stores are open.
            raise Refused(f"questions: {redaction.detail(error)}") from None
    return all(results)


def _every_question(directory: Path) -> tuple[Question, ...]:
    try:
        every = tuple(q for name in FILES for q in questions.load(directory / name))
        if len({question.id for question in every}) != len(every):
            raise QuestionError("a question id appears in both files")
    except QuestionError as error:
        raise Refused(f"questions: {error}") from None
    return every


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
