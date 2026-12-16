"""A baseline from before the agent exists: each local model writes one SQL query for each
development question, and the scorer says whether its rows are the stored answer.

    uv run --env-file tests/stack.env python -m tests.support.sql_baseline \\
        --reply fenced --out fenced.jsonl qwen2.5-coder:7b gemma4:latest

The model gets the schema, the rows of the concept table and the question, and it answers once.
Nothing is sent back to it: no error and no second try, so this is no agent. Its query runs in a
read-only transaction against the seeded Postgres the settings name. The held-out questions are
never asked.

That transaction keeps the query from writing and is no sandbox: the role of the settings is a
superuser on the test stack, so the query can read whatever the server can, and its rows go
into the file of runs. Point the tool at a throwaway stack, and read a file of runs before
committing it.

Each question is asked once for each seed in SEEDS, and the questions of one seed are asked in
turn, so the same prompt is never sent twice in a row. `--reply` picks how the model hands its
query back: `fenced` is a ```sql block in free text and `json` is Ollama's structured output.
Each run is one line of the output file, and one line for each model is printed at the end.
Each model is asked to leave Ollama's memory when its questions are asked. An interrupt ends
the run with the runs written so far and the lines of the models asked.
"""

import argparse
import json
import math
import os
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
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
# The largest stored answer has under a hundredth of this many characters in its values
# (tests/support/test_sql_baseline.py), so a larger result is wrong. Rows are read one at a time
# and the reading stops at the row that takes the result past it. One row can still be as large
# as Postgres lets a row be.
MAX_CHARS = 1_000_000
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
    # None when no query ran to its end, and when the result was larger than MAX_CHARS.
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
    """The query in a model's reply, or None when the reply holds none that can be sent.

    JSON can spell half of a surrogate pair, and Ollama's answer is JSON. A text that holds one
    is no UTF-8, so it can neither go to Postgres nor into the file of runs.
    """
    found = _query(content, reply)
    if found is None:
        return None
    try:
        found.encode()
    except UnicodeEncodeError:
        return None
    return found


def _query(content: str, reply: Reply) -> str | None:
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
    """A value `questions.to_json_rows` can turn into one `json.dumps` can write.

    A number, a text, a date and a null stay as they are. A number no float can hold becomes
    its text: an infinity, a NaN and a numeric beyond the largest float, which as a whole
    number may have more digits than Python agrees to print. So does a type the stored answers
    never hold, an interval or an array. No stored value equals such a text, so the answer is
    scored wrong and the run goes on.
    """
    if isinstance(value, Decimal):
        return value if value.is_finite() and abs(value) <= sys.float_info.max else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if value is None or isinstance(value, bool | int | str | date):
        return value
    return str(value)


def size(row: Sequence[object]) -> int:
    """How many characters the values of a row have as text."""
    return sum(len(str(value)) for value in row)


def read_only_connection(dsn: str) -> psycopg.Connection[Any]:
    """A connection on which every transaction is read-only, so Postgres refuses a write that
    the grammar of a cursor's DECLARE lets through, such as `select lo_create(0)`."""
    connection = pg.connect(dsn)
    connection.read_only = True
    return connection


def run(
    connection: psycopg.Connection[Any], statement: str, dsn: str
) -> tuple[list[list[object]] | None, str]:
    """The rows of the statement, or None and why it failed. The reading stops at the row that
    takes the result past MAX_ROWS rows or past MAX_CHARS characters.

    A server-side cursor reads them, so a result of millions of rows is never copied here, and
    the cursor's DECLARE takes nothing but a query. psycopg sends that DECLARE as one prepared
    statement, and Postgres refuses a prepared statement that holds two commands, so the
    `commit` of `select 1; commit` never runs and nothing leaves the read-only transaction. No
    code here looks for a second statement: the database tests hold Postgres to that refusal.
    The connection is rolled back either way, unless the query ended it: then it is left
    closed, for the caller to see.
    """
    rows: list[list[object]] = []
    chars = 0
    try:
        with connection.cursor() as setting:
            setting.execute(f"set local statement_timeout = '{STATEMENT_TIMEOUT}'".encode())
        with connection.cursor(name="answer") as cursor:
            cursor.execute(statement.encode())
            while len(rows) <= MAX_ROWS and chars <= MAX_CHARS:
                fetched = cursor.fetchmany(1)
                if not fetched:
                    break
                rows += questions.to_json_rows([[json_safe(value) for value in fetched[0]]])
                chars += size(rows[-1])
        return rows, ""
    except psycopg.Error as error:
        return None, pg.detail(error, dsn)
    finally:
        if not connection.closed:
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
    if sum(map(size, rows)) > MAX_CHARS:
        # Its rows are not kept: they would be one line of the file of runs.
        return "wrong_rows", f"more than {MAX_CHARS} characters, {len(stored)} stored", None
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
    result: object = answer.json()
    if not isinstance(result, dict):
        raise ValueError("the answer is JSON and no object")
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
        # A ValueError is an answer from Ollama that is no JSON, or JSON and no object.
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


def summary(runs: Sequence[Run], full: int) -> list[str]:
    """One line for each model, in the order the models were asked: how many questions it got
    right with every seed, the median of its seconds and its runs by outcome. `full` is how
    many runs a model has when every question was asked with every seed, and the line of a
    model with fewer says so, since its count of questions is no score."""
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
        short = f"  cut short at {len(mine)} of {full} runs" if len(mine) < full else ""
        lines.append(
            f"{model}  {right} of {len(asked)} right with every seed  "
            f"median {median:.1f} s  {counts}{short}"
        )
    return lines


@contextmanager
def new_file(path: Path) -> Iterator[TextIO]:
    """A file that did not exist, open for writing. "x" refuses one that exists, so a second
    run never adds its lines to a first. A file nothing was written to is removed again, so a
    run that asked no model leaves nothing in the way of the next one. A file that was taken
    away during the run is no file to remove, and the error of the run is the one that shows."""
    file = path.open("x", encoding="utf-8")
    try:
        yield file
    finally:
        file.close()
        with suppress(FileNotFoundError):
            if path.stat().st_size == 0:
                path.unlink()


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
    could be asked every question, and each one left memory when its questions were asked.

    The run ends early when the connection to Postgres is lost and when the user interrupts
    it. The runs written by then are returned, and the model at work is asked to leave."""
    schema, concepts = schema_text(), concept_rows(connection)
    prompts = {question.id: prompt(question, schema, concepts) for question in every}
    runs: list[Run] = []
    clean = True
    for model in models:
        loaded = False
        try:
            refused = warm_up(client, settings.ollama_url, model, reply)
            if refused is not None:
                err.write(f"{model}: not asked: {refused}\n")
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
                    if connection.closed:
                        # The query ended the connection, or Postgres went away. Every later
                        # query would fail on it and be counted against its model, so the run
                        # ends here.
                        where = f"{model}, seed {seed}, {question.id}"
                        err.write(f"postgres: the connection was lost at {where}\n")
                        return runs, False
        except KeyboardInterrupt:
            err.write(f"interrupted at {model}, with {len(runs)} runs written\n")
            return runs, False
        finally:
            # The model leaves before the next one loads, and the last one leaves as well. One
            # that never loaded is asked to leave all the same, in case its loading only timed
            # out or was interrupted. Ollama answers 404 for a model it does not have, and
            # that model was named when it could not be asked, so only one that did load is
            # named here.
            kept = unload(client, settings.ollama_url, model)
            if kept is not None and loaded:
                # The next model loads beside it, so its seconds are no longer its own.
                err.write(f"{model}: not unloaded: {kept}\n")
                clean = False
    return runs, clean


def warm_up(client: httpx.Client, url: str, model: str, reply: Reply) -> str | None:
    """Load a model with the options of the real calls, outside any timing. Returns why it
    could not be asked, or None when it answered."""
    try:
        chat(client, url, model, reply, SEEDS[0], WARM_UP)
    except (httpx.HTTPError, ValueError) as error:
        return redaction.detail(error)
    return None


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
    twice = [model for model, times in Counter(args.models).items() if times > 1]
    if twice:
        # Its runs would be one line of the summary, with twice the runs of a model.
        err.write(f"models: {twice[0]} is named twice\n")
        return 2
    if args.out.exists():
        err.write(f"out: {args.out} exists, and a run writes a new file only\n")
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
        connection = read_only_connection(dsn)
    except pg.ConnectError as error:
        err.write(f"postgres: {error}\n")
        return 1
    try:
        with (
            connection,
            httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as client,
            new_file(args.out) as file,
        ):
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
    for line in summary(runs, len(SEEDS) * len(every)):
        out.write(line + "\n")
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
