"""A baseline from before the agent exists: each local model writes one SQL query for each
development question, and the scorer says whether its rows are the stored answer.

    uv run --env-file tests/stack.env python -m tests.support.sql_baseline \\
        --reply fenced --out fenced.jsonl qwen2.5-coder:7b gemma4:latest

The model gets the schema, the rows of the concept table and the question, and it answers once.
Nothing is sent back to it: no error and no second try, so this is no agent. Its query runs in a
read-only transaction against the seeded Postgres the settings name. The held-out questions are
never asked.

Each question is asked once for each seed in SEEDS, and the questions of one seed are asked in
turn, so the same prompt is never sent twice in a row. `--reply` picks how the model hands its
query back: `fenced` is a ```sql block in free text and `json` is Ollama's structured output.
Each run is one line of the output file, and one line for each model is printed at the end.
"""

import argparse
import json
import os
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, TextIO

import httpx
import psycopg

from semantic_lab import config, pg, redaction
from semantic_lab.evals import questions, scorer
from semantic_lab.evals.questions import Question, QuestionError

Reply = Literal["fenced", "json"]
Outcome = Literal["correct", "wrong_rows", "sql_error", "no_query", "model_error"]

SEEDS = (7, 8, 9)
# No stored answer has more rows than this (tests/guards/test_questions.py), so a longer result
# is wrong, and reading one row more is enough to know it.
MAX_ROWS = 200
STATEMENT_TIMEOUT = "30s"
HTTP_TIMEOUT_SECONDS = 900
# The longest prompt is about 2,400 tokens, so 5,500 of output still fit the 8,192 of context.
# With a cap of 2,048, gemma4 was cut off in the middle of its reasoning in 4 of 24 runs.
OPTIONS = {"temperature": 0, "num_ctx": 8192, "num_predict": 5500}
WARM_UP = "Question: what is 1 + 1?"
QUESTIONS_FILE = "dev.toml"

TASK = (
    "You write PostgreSQL. You are given a database schema, the rows of its concept table and "
    "a question. Write one SELECT statement that answers the question. The result must have "
    "exactly the columns named in the question's last line, in that order."
)
SYSTEM: dict[Reply, str] = {
    "fenced": TASK + " Reply with the statement in one ```sql fenced block and nothing else.",
    "json": TASK,
}
JSON_FORMAT = {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}
FENCE = re.compile(r"```(?:sql|postgresql)?[ \t]*\n(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class Run:
    """One question asked of one model once: a line of the output file."""

    model: str
    reply: Reply
    seed: int
    question: str
    kind: str
    outcome: Outcome
    detail: str
    # The model's time alone. The query's own time is no part of it.
    seconds: float
    prompt_tokens: int | None
    output_tokens: int | None
    done_reason: str | None
    thinking_chars: int
    sql: str | None
    rows: list[list[object]] | None


def schema_text() -> str:
    """The schema the seed creates, from its first `create table` on: the drop statement that
    stands before it is no part of what a model needs."""
    text = files("semantic_lab.seed").joinpath("schema.sql").read_text(encoding="utf-8")
    return text[text.index("create table") :]


def concept_rows(connection: psycopg.Connection[Any]) -> str:
    """The concept table as text, one concept a line under a header line."""
    with connection.cursor() as cursor:
        cursor.execute("select key, scheme, label_en, parent_key from concept order by scheme, key")
        rows = cursor.fetchall()
    connection.rollback()
    lines = ["key | scheme | label_en | parent_key"]
    lines += [" | ".join("" if value is None else str(value) for value in row) for row in rows]
    return "\n".join(lines)


def prompt(question: Question, schema: str, concepts: str) -> str:
    return (
        f"Schema:\n{schema}\n\nRows of the concept table:\n{concepts}\n\n"
        f"Question: {question.text}\n"
        f"Columns of the result, in order: {', '.join(question.columns)}."
        + (" The order of the rows matters." if question.ordered else "")
    )


def extract(content: str, reply: Reply) -> str | None:
    """The query in a model's reply, or None when the reply holds none."""
    if reply == "json":
        try:
            sql = json.loads(content)["sql"]
        except (KeyError, ValueError, TypeError):
            return None
        return sql if isinstance(sql, str) and sql.strip() else None
    fenced = FENCE.search(content)
    if fenced:
        return fenced.group(1).strip() or None
    bare = content.strip()
    return bare if bare.lower().startswith(("select", "with")) else None


def json_safe(value: object) -> object:
    """A value `json.dumps` can write. A type the stored answers never hold, an interval or an
    array, becomes its text, which no stored value equals: the answer is scored wrong and the
    run goes on."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def run(
    connection: psycopg.Connection[Any], statement: str, dsn: str
) -> tuple[list[list[object]] | None, str]:
    """The first MAX_ROWS + 1 rows of the statement, or None and why it failed.

    A server-side cursor reads them, so a result of millions of rows is never copied here, and
    the cursor's DECLARE takes nothing but a query. psycopg sends that DECLARE as one prepared
    statement, and Postgres refuses a prepared statement that holds two commands, so the
    `commit` of `select 1; commit` never runs and nothing leaves the read-only transaction. No
    code here looks for a second statement: the database tests hold Postgres to that refusal.
    The connection is rolled back either way.
    """
    try:
        with connection.cursor() as setting:
            setting.execute(f"set local statement_timeout = '{STATEMENT_TIMEOUT}'".encode())
        with connection.cursor(name="answer") as cursor:
            cursor.execute(statement.encode())
            fetched = cursor.fetchmany(MAX_ROWS + 1)
        return [[json_safe(value) for value in row] for row in questions.to_json_rows(fetched)], ""
    except psycopg.Error as error:
        return None, pg.detail(error, dsn)
    finally:
        connection.rollback()


def judge(
    connection: psycopg.Connection[Any],
    question: Question,
    stored: list[list[object]],
    sql: str | None,
    dsn: str,
) -> tuple[Outcome, str, list[list[object]] | None]:
    """What became of a model's query: the outcome, one line of detail and the rows it gave."""
    if sql is None:
        return "no_query", "", None
    rows, detail = run(connection, sql, dsn)
    if rows is None:
        return "sql_error", detail, None
    if len(rows) > MAX_ROWS:
        return "wrong_rows", f"more than {MAX_ROWS} rows, {len(stored)} stored", rows
    if scorer.is_correct(question, stored, rows):
        return "correct", "", rows
    return "wrong_rows", f"{len(rows)} rows, {len(stored)} stored", rows


def chat(
    client: httpx.Client, url: str, model: str, reply: Reply, seed: int, text: str
) -> dict[str, Any]:
    """One request to Ollama's chat endpoint, and its answer as Ollama sent it."""
    body: dict[str, Any] = {
        "model": model,
        "stream": False,
        "messages": [
            {"role": "system", "content": SYSTEM[reply]},
            {"role": "user", "content": text},
        ],
        "options": {**OPTIONS, "seed": seed},
    }
    if reply == "json":
        body["format"] = JSON_FORMAT
    answer = client.post(f"{url}/api/chat", json=body)
    answer.raise_for_status()
    result: dict[str, Any] = answer.json()
    return result


def unload(client: httpx.Client, url: str, model: str) -> str | None:
    """Ask Ollama to drop a model from memory, so the next one does not load beside it.
    Returns why it could not, or None when Ollama took the request."""
    try:
        answer = client.post(f"{url}/api/generate", json={"model": model, "keep_alive": 0})
        answer.raise_for_status()
    except httpx.HTTPError as error:
        return redaction.detail(error)
    return None


def ask(
    client: httpx.Client,
    connection: psycopg.Connection[Any],
    settings: config.Settings,
    model: str,
    reply: Reply,
    seed: int,
    question: Question,
    stored: list[list[object]],
    text: str,
) -> Run:
    """Ask one question once and judge the query that comes back."""
    body: dict[str, Any] = {}
    sql: str | None = None
    rows: list[list[object]] | None = None
    outcome: Outcome
    started = time.monotonic()
    try:
        body = chat(client, settings.ollama_url, model, reply, seed, text)
    except (httpx.HTTPError, ValueError) as error:
        # A ValueError is an answer from Ollama that is no JSON.
        seconds = time.monotonic() - started
        outcome, detail = "model_error", redaction.detail(error)
    else:
        seconds = time.monotonic() - started
        sql = extract(_text(_message(body).get("content")), reply)
        outcome, detail, rows = judge(connection, question, stored, sql, settings.postgres_dsn)
    return Run(
        model=model,
        reply=reply,
        seed=seed,
        question=question.id,
        kind=question.kind,
        outcome=outcome,
        detail=detail,
        seconds=round(seconds, 1),
        prompt_tokens=body.get("prompt_eval_count"),
        output_tokens=body.get("eval_count"),
        done_reason=body.get("done_reason"),
        thinking_chars=len(_text(_message(body).get("thinking"))),
        sql=sql,
        rows=rows,
    )


def _message(body: dict[str, Any]) -> dict[str, Any]:
    message = body.get("message")
    return message if isinstance(message, dict) else {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def summary(runs: Sequence[Run]) -> list[str]:
    """One line for each model, in the order the models were asked: how many questions it got
    right with every seed, the median of its seconds and its runs by outcome."""
    lines = []
    for model in dict.fromkeys(run.model for run in runs):
        mine = [run for run in runs if run.model == model]
        asked = dict.fromkeys(run.question for run in mine)
        right = sum(
            all(run.outcome == "correct" for run in mine if run.question == question)
            for question in asked
        )
        outcomes = Counter(run.outcome for run in mine)
        counts = ", ".join(f"{name} {outcomes[name]}" for name in sorted(outcomes))
        median = statistics.median(run.seconds for run in mine)
        lines.append(
            f"{model}  {right} of {len(asked)} right with every seed  "
            f"median {median:.1f} s  {counts}"
        )
    return lines


def ask_models(
    client: httpx.Client,
    connection: psycopg.Connection[Any],
    settings: config.Settings,
    models: Sequence[str],
    reply: Reply,
    every: Sequence[Question],
    stored: Mapping[str, list[list[object]]],
    file: TextIO,
    out: TextIO,
    err: TextIO,
) -> tuple[list[Run], bool]:
    """Ask every model every question with every seed, writing each run to `file` and a line
    about it to `out` as it ends. Returns the runs and whether the run was clean: every model
    could be asked, and each one left memory before the next one loaded."""
    schema, concepts = schema_text(), concept_rows(connection)
    prompts = {question.id: prompt(question, schema, concepts) for question in every}
    runs: list[Run] = []
    clean = True
    previous: str | None = None
    loaded = False
    for model in models:
        if previous is not None:
            kept = unload(client, settings.ollama_url, previous)
            # A model that never loaded is asked to leave all the same, in case its loading
            # only timed out. Ollama answers 404 for one it does not have, and the model was
            # named when it could not be asked, so only a model that did load is named here.
            if kept is not None and loaded:
                # The next model loads beside it, so its seconds are no longer its own.
                err.write(f"{previous}: not unloaded: {kept}\n")
                clean = False
        previous, loaded = model, False
        try:
            # Loads the model with the options of the real calls, outside any timing.
            chat(client, settings.ollama_url, model, reply, SEEDS[0], WARM_UP)
        except (httpx.HTTPError, ValueError) as error:
            err.write(f"{model}: not asked: {redaction.detail(error)}\n")
            clean = False
            continue
        loaded = True
        for seed in SEEDS:
            for question in every:
                done = ask(
                    client,
                    connection,
                    settings,
                    model,
                    reply,
                    seed,
                    question,
                    stored[question.id],
                    prompts[question.id],
                )
                runs.append(done)
                file.write(json.dumps(asdict(done), ensure_ascii=False) + "\n")
                file.flush()
                line = f"{model}  seed {seed}  {question.id}  {done.outcome}  {done.seconds}s"
                out.write(f"{line}  {done.detail}".rstrip() + "\n")
                out.flush()
    return runs, clean


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(
        prog="sql_baseline",
        description="Ask local models for one SQL query for each development question.",
    )
    parser.add_argument(
        "--reply", choices=sorted(SYSTEM), required=True, help="how a model hands its query back"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="the file of runs to write, which must not exist"
    )
    parser.add_argument(
        "--questions-dir", type=Path, default=Path("questions"), help="dev.toml and expected/"
    )
    parser.add_argument("models", nargs="+", help="the Ollama models to ask, in this order")
    args = parser.parse_args(argv)
    try:
        settings = config.load(env)
    except config.MissingSetting as missing:
        err.write(f"missing setting: {missing.name}\n")
        return 2
    if args.out.exists():
        err.write(f"out: {args.out} exists, and a run never adds to a file\n")
        return 2
    try:
        every = questions.load(args.questions_dir / QUESTIONS_FILE)
        expected = args.questions_dir / "expected"
        stored = {question.id: questions.read_expected(expected, question.id) for question in every}
    except QuestionError as error:
        err.write(f"questions: {error}\n")
        return 1
    dsn = settings.postgres_dsn
    try:
        connection = pg.connect(dsn)
    except pg.ConnectError as error:
        err.write(f"postgres: {error}\n")
        return 1
    try:
        with connection, httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as client:
            # The server refuses a write in a read-only transaction.
            connection.read_only = True
            # "x" refuses a file that exists, so a second run never adds its lines to a first.
            with args.out.open("x", encoding="utf-8") as file:
                runs, clean = ask_models(
                    client, connection, settings, args.models, args.reply, every, stored,
                    file, out, err,
                )
    except psycopg.Error as error:
        # The connection itself failed, not one model's query: `run` reports those.
        err.write(f"postgres: {pg.detail(error, dsn)}\n")
        return 1
    except OSError as error:
        err.write(f"out: {redaction.detail(error)}\n")
        return 1
    for line in summary(runs):
        out.write(line + "\n")
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
