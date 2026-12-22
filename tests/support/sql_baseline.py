"""A baseline from before the agent exists: each local model writes one SQL query for each
development question, and the scorer says whether its rows are the stored answer.

    uv run --env-file tests/stack.env python -m tests.support.sql_baseline \\
        --reply fenced --out fenced.jsonl qwen2.5-coder:7b gemma4:latest

The model gets the schema, the rows of the concept table and the question, and it answers once.
Nothing is sent back to it: no error and no second try, so this is no agent. Its query runs in a
read-only transaction against the seeded Postgres the settings name. The held-out questions are
never asked.

The query runs through the agent's own reader, `agent.tools.sql.read`, as the read-only role
of `SEMANTIC_LAB_POSTGRES_READER_DSN`. That role holds a grant on the 17 tables and nothing
else, and the transaction is read-only, so a query can neither write nor read what the server
keeps from that role. Its rows go into the file of runs all the same: read a file of runs
before committing it.

Each question is asked once for each seed in SEEDS, and the questions of one seed are asked in
turn, so the same prompt is never sent twice in a row. `--reply` picks how the model hands its
query back: `fenced` is a ```sql block in free text and `json` is Ollama's structured output.
Each run is one line of the output file, and one line for each model is printed at the end.
Each model is asked to leave Ollama's memory when its questions are asked. An interrupt ends
the run with the runs written so far and the lines of the models asked.
"""

import argparse
import json
import os
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, TextIO

import httpx
import psycopg

from semantic_lab import config, pg, redaction
from semantic_lab.agent.model import ModelFailure
from semantic_lab.agent.ollama import chat as ollama_chat
from semantic_lab.agent.ollama import unload
from semantic_lab.agent.tools import sql as sql_tools
from semantic_lab.agent.tools.base import MAX_CHARS, MAX_ROWS, ServiceFailure, ToolError
from semantic_lab.evals import questions, scorer
from semantic_lab.evals.questions import Question, QuestionError
from semantic_lab.seed import load

Reply = Literal["fenced", "json"]
Outcome = Literal["correct", "wrong_rows", "sql_error", "no_query", "model_error"]

SEEDS = (7, 8, 9)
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
    # None when no query ran to its end, and when the read stopped at MAX_ROWS or MAX_CHARS.
    rows: list[list[object]] | None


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


def run(
    connection: psycopg.Connection[Any], statement: str, budget: float = sql_tools.BUDGET_SECONDS
) -> tuple[sql_tools.Rows | None, str]:
    """What the agent's reader makes of the statement, or None and why it failed.

    Its `ToolError` and its `ServiceFailure` are both the failure of the run, with their text.
    A query that ended the connection leaves it closed, for `ask_models` to see.
    """
    try:
        return sql_tools.read(connection, statement, budget), ""
    except (ToolError, ServiceFailure) as error:
        return None, str(error)


def judge(
    connection: psycopg.Connection[Any],
    question: Question,
    stored: list[list[object]],
    sql: str | None,
) -> tuple[Outcome, str, list[list[object]] | None]:
    """What became of a model's query: the outcome, one line of detail and the rows it gave."""
    if sql is None:
        return "no_query", "", None
    result, detail = run(connection, sql)
    if result is None:
        return "sql_error", detail, None
    if result.more:
        # No stored answer comes near the limits of the read, so a result past them is wrong.
        # Its rows are not kept: they are a part of the result.
        detail = f"more than {MAX_ROWS} rows or {MAX_CHARS} characters, {len(stored)} stored"
        return "wrong_rows", detail, None
    if scorer.is_correct(question, stored, result.rows):
        return "correct", "", result.rows
    return "wrong_rows", f"{len(result.rows)} rows, {len(stored)} stored", result.rows


def chat(
    client: httpx.Client, url: str, model: str, reply: Reply, seed: int, text: str
) -> dict[str, Any]:
    """One request to Ollama's chat endpoint, and its answer as Ollama sent it. `ModelFailure`
    when Ollama cannot be asked or its answer is not a JSON object."""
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
    return ollama_chat(client, url, body)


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
    except ModelFailure as error:
        seconds = time.monotonic() - started
        outcome, detail = "model_error", str(error)
    else:
        seconds = time.monotonic() - started
        sql = extract(_text(_message(body).get("content")), reply)
        outcome, detail, rows = judge(connection, question, stored, sql)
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
    schema, concepts = load.tables_sql(), concept_rows(connection)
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
    except ModelFailure as error:
        return str(error)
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
    dsn = settings.postgres_reader_dsn
    try:
        connection = pg.connect_reader(dsn)
    except pg.ConnectError as error:
        err.write(f"postgres: {error}\n")
        return 1
    try:
        sql_tools.check_connection(connection)
    except ServiceFailure as failure:
        # The setting names a role no query may run as, so every run would be the same error.
        connection.close()
        err.write(f"{failure}\n")
        return 2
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
