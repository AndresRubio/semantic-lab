"""The ask command: put one question to one model under one profile of tools, print each tool call
as it happens, and write the run's trace to a new file."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from typing import TextIO
from urllib.parse import quote, urlsplit

import httpx

from semantic_lab import bolt, config, pg, redaction
from semantic_lab.agent import answer, loop, ollama, profiles, trace
from semantic_lab.agent.ollama import Ollama
from semantic_lab.agent.profiles import PROFILES, Stores
from semantic_lab.agent.tools import sql as sql_tools
from semantic_lab.agent.tools.base import ServiceFailure, one_line
from semantic_lab.agent.trace import Event
from semantic_lab.domain.errors import MappingError, OntologyError, TaxonomyError
from semantic_lab.domain.graph import graph_schema
from semantic_lab.domain.text import dumps, escaped, flat
from semantic_lab.rdf.mapping import load_mapping
from semantic_lab.rdf.ontology import ontology_graph, ontology_of
from semantic_lab.rdf.taxonomy import load_taxonomy
from semantic_lab.seed import load
from semantic_lab.semantic import client
from semantic_lab.semantic.client import Cube

TRACES = Path("traces")
ARGUMENT_CHARS = 200
# The run blanks each secret wherever it appears, so a short one such as `sql` would blank the
# word in the prompt, the profile's name and the cells of an answer.
MIN_SECRET_CHARS = 8


class _Refused(Exception):
    """A store or a file the profile needs that cannot be used, as the one line to print. `code`
    is what the command exits with: 2 when a setting is what is wrong."""

    def __init__(self, line: str, code: int = 1) -> None:
        super().__init__(line)
        self.code = code


def main(argv: Sequence[str], env: Mapping[str, str], out: TextIO, err: TextIO) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = config.load(env)
    except config.MissingSetting as missing:
        err.write(f"missing setting: {missing.name}\n")
        return 2
    short = short_secret(settings)
    if short is not None:
        err.write(
            f"{short}: its secret is shorter than {MIN_SECRET_CHARS} characters, and the run "
            "would blank every word that holds it\n"
        )
        return 2
    path: Path = args.trace or TRACES / f"{datetime.now():%Y%m%d-%H%M%S}-{args.profile}.jsonl"
    if path.exists() or path.is_symlink():
        err.write(f"trace: {path} exists, and a run writes a new file only\n")
        return 2
    hidden = secrets(settings)
    opened: Path | None = None
    try:
        with ExitStack() as stack:
            try:
                stores = _open(args.profile, args.ontology_dir, settings, stack)
                tools = profiles.build(args.profile, stores)
            except _Refused as refused:
                err.write(f"{_printable(redaction.blanked(str(refused), hidden))}\n")
                return refused.code
            except ServiceFailure as failure:
                err.write(f"{_printable(redaction.blanked(str(failure), hidden))}\n")
                return 1
            model = Ollama(
                http=stack.enter_context(httpx.Client(timeout=ollama.HTTP_TIMEOUT_SECONDS)),
                url=settings.ollama_url,
                name=args.model or settings.model,
            )
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                file = stack.enter_context(path.open("x", encoding="utf-8"))
            except FileExistsError:
                err.write(f"trace: {path} exists, and a run writes a new file only\n")
                return 2
            except OSError as error:
                err.write(f"trace: {redaction.detail(error)}\n")
                return 1
            opened = path

            def emit(event: Event) -> None:
                file.write(f"{trace.line(event)}\n")
                file.flush()
                if event["event"] == "call":
                    out.write(f"{_call_line(event)}\n")
                    out.flush()

            try:
                run = loop.run(
                    model,
                    args.profile,
                    tools,
                    args.question,
                    columns=args.columns,
                    step_limit=args.max_steps,
                    emit=emit,
                    secrets=hidden,
                )
            except Exception as error:  # the loop closed the trace, and the message may hold anything
                err.write(f"error: {_printable(redaction.detail(error, hidden))}\n")
                out.write(f"trace: {path}\n")
                return 1
    except KeyboardInterrupt:
        err.write("interrupted\n")
        if opened is not None:
            out.write(f"trace: {opened}\n")
        return 1
    if run.outcome != "answered":
        err.write(f"{run.outcome}: {_printable(run.detail)}\n")
        out.write(f"trace: {path}\n")
        return 1
    noun = "step" if run.steps == 1 else "steps"
    out.write(f"answered in {run.steps} {noun}, {run.seconds:.1f}s\n")
    for row in run.rows or []:
        out.write(f"{dumps(row)}\n")
    out.write(f"explanation: {_printable(run.explanation or '')}\n")
    out.write(f"trace: {path}\n")
    return 0


def secrets(settings: config.Settings) -> tuple[str, ...]:
    """Every credential of the settings in each form a text can hold it: both Postgres DSNs whole,
    the password of each as the driver reads it, as the DSN writes it and percent-encoded with
    upper-case escapes, the Neo4j password and Cube's secret."""
    found = [settings.postgres_dsn, settings.postgres_reader_dsn]
    for dsn in (settings.postgres_dsn, settings.postgres_reader_dsn):
        password = redaction.dsn_password(dsn)
        found += [password, quote(password, safe=""), _written_password(dsn)]
    found += [settings.neo4j_password, settings.cube_secret]
    return tuple(dict.fromkeys(secret for secret in found if secret))


def short_secret(settings: config.Settings) -> str | None:
    """The name of the first setting whose secret is shorter than `MIN_SECRET_CHARS`, or None.
    A DSN with no password holds no secret, so it passes."""
    held = (
        ("SEMANTIC_LAB_POSTGRES_DSN", redaction.dsn_password(settings.postgres_dsn)),
        ("SEMANTIC_LAB_POSTGRES_READER_DSN", redaction.dsn_password(settings.postgres_reader_dsn)),
        ("SEMANTIC_LAB_NEO4J_PASSWORD", settings.neo4j_password),
        ("SEMANTIC_LAB_CUBE_SECRET", settings.cube_secret),
    )
    for name, secret in held:
        if secret and len(secret) < MIN_SECRET_CHARS:
            return name
    return None


def _written_password(dsn: str) -> str:
    """The password of a URL DSN as it is written there, with its percent escapes, or ""."""
    if "://" not in dsn:
        return ""
    try:
        return urlsplit(dsn).password or ""
    except ValueError:
        return ""


def _open(profile: str, directory: Path, settings: config.Settings, stack: ExitStack) -> Stores:
    """The stores of the profile's groups, each opened once and closed by `stack`. The files are
    read first, so a broken file ends the command before any service is asked."""
    groups = PROFILES[profile]
    taxonomy = None
    if "taxonomy" in groups:
        try:
            taxonomy = load_taxonomy(directory / "taxonomy")
        except TaxonomyError as error:
            raise _Refused(f"taxonomy: {flat(str(error)).strip()}") from None
    schema = None
    if "graph" in groups:
        try:
            ontology = ontology_of(ontology_graph(directory / "ontology.ttl"))
        except OntologyError as error:
            raise _Refused(f"ontology: {flat(str(error)).strip()}") from None
        try:
            schema = graph_schema(load_mapping(directory / "mapping.yaml"), ontology)
        except MappingError as error:
            raise _Refused(f"mapping: {flat(str(error)).strip()}") from None
    cube = None
    if "cube" in groups:
        http = stack.enter_context(httpx.Client(timeout=client.HTTP_TIMEOUT_SECONDS))
        cube = Cube(http, settings.cube_url, settings.cube_secret)
    driver = None
    if "graph" in groups:
        try:
            driver = bolt.connect(settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password)
        except bolt.ConnectError as error:
            raise _Refused(f"neo4j: {error}") from None
        stack.callback(driver.close)
    connection = None
    tables = None
    if "sql" in groups:
        try:
            connection = pg.connect_reader(settings.postgres_reader_dsn)
        except pg.ConnectError as error:
            raise _Refused(f"postgres: {error}") from None
        stack.callback(connection.close)
        try:
            sql_tools.check_connection(connection)
        except ServiceFailure as failure:  # no query may run as the role the setting names
            raise _Refused(str(failure), code=2) from None
        tables = load.tables_sql()
    return Stores(
        taxonomy=taxonomy,
        cube=cube,
        driver=driver,
        graph_schema=schema,
        connection=connection,
        sql_schema=tables,
    )


def _call_line(event: Event) -> str:
    """`1  cube_meta {}  ok  4584 chars  model 1.2s  tool 0.1s`, from one `call` event."""
    tool = str(event["tool"])
    head = f"{event['step']}  {_printable(one_line(tool))} {_arguments(event['arguments'])}"
    if event["ok"] is not True:
        status = f"error: {_printable(str(event['error']))}"
    elif tool == answer.SPEC.name:
        status = "ok"
    elif isinstance(event["rows"], int):
        status = f"ok  {event['rows']} rows{', cut' if event['cut'] else ''}"
    else:
        status = f"ok  {event['chars']} chars"
    times = f"model {_seconds(event['model_seconds'])}  tool {_seconds(event['seconds'])}"
    return f"{head}  {status}  {times}"


def _arguments(arguments: object) -> str:
    written = dumps(arguments)
    if len(written) <= ARGUMENT_CHARS:
        return written
    return f"{written[:ARGUMENT_CHARS]}..."


def _seconds(value: object) -> str:
    return f"{value:.1f}s" if isinstance(value, int | float) else "?s"


def _printable(text: str) -> str:
    """The text on one line that any stream can print: runs of whitespace become one space, and
    a character UTF-8 cannot hold is written as its escape."""
    return escaped(flat(text).strip())


def _positive(value: str) -> int:
    """An argparse type: a whole number, 1 or more."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number, got {value}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {value}")
    return number


def _columns(value: str) -> list[str]:
    """An argparse type: names split at commas, none of them empty."""
    names = [name.strip() for name in value.split(",")]
    if not all(names):
        raise argparse.ArgumentTypeError(f"a column name is empty in {value!r}")
    return names


def _question(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("the question is empty")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ask",
        description="Ask one model one question under one profile of tools.",
    )
    parser.add_argument("--profile", required=True, choices=list(PROFILES), help="the tools")
    parser.add_argument("--model", help="the Ollama model; SEMANTIC_LAB_MODEL by default")
    parser.add_argument(
        "--columns", type=_columns, help="the columns of the answer, in order, as a,b"
    )
    parser.add_argument(
        "--max-steps", type=_positive, default=loop.STEP_LIMIT, help="the most calls of a run"
    )
    parser.add_argument(
        "--trace", type=Path, help="a new file for the trace; traces/<time>-<profile>.jsonl by default"
    )
    parser.add_argument(
        "--ontology-dir", type=Path, default=Path("ontology"), help="the folder of the files"
    )
    parser.add_argument("question", type=_question, help="the question, as typed")
    return parser


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, sys.stdout, sys.stderr))
