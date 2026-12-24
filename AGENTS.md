# AGENTS.md

semantic-lab is a learning repository: one invented domain (Cumbre Coffee, an importer and
roaster) modelled four ways, as a taxonomy, an ontology, a knowledge graph in Neo4j and a
semantic layer in Cube Core, with an agent on a local Ollama model that answers questions
over them. Units 1 (the skeleton), 2 (the domain, the seed and the first questions), 3 (the
ontology, the SHACL shapes and the mapping), 4 (the knowledge graph in Neo4j), 5 (the semantic
layer in Cube Core) and 6 (the agent and its `ask` command) are built. The evaluation of unit 7
is not: its scorer is built ahead of its unit, with a tool that uses it to measure what a local
model answers in plain SQL before any layer helps it.
The design is `docs/superpowers/specs/2026-11-16-semantic-lab-design.md` and the facts measured
against the running services are in `docs/superpowers/specs/measured-facts.md`. Read
`CODING_STANDARDS.md` before you write code.

## Commands

Run from the repository root. `[writes]` means the command creates or changes files, containers
or volumes. `[read-only]` means it leaves the working tree and the Docker state as they were.

- `scripts/check.sh` [read-only]: ruff, mypy and the offline suite. It records a pass against
  the hash of the working tree, so a second run on an unchanged tree ends at once, and
  `--force` runs the checks again. The record lives in the git directory.
- `uv run pytest -n auto -m "not db and not model"` [read-only]: the offline suite.
- `uv run pytest -m db` [writes]: starts its own stack under the project name
  `semantic-lab-test` on ports 5441, 7475, 7688 and 4001, and removes it with its volumes
  when it ends. It reads `tests/stack.env` and never needs `.env`. Do not add `-n`. Only one `db`
  run can happen on a machine at a time: every checkout uses the project name
  `semantic-lab-test` and the same ports, so a second run's teardown would remove the first
  run's stack.

Every other command is in `docs/superpowers/specs/commands.md`, with its options, its exit codes,
what it writes and how long it takes. Read its entry there before you run a command or tell
someone to run it. Read "Checks the suite leaves out" there after you change a data shape in
`ontology/shapes.ttl` or anything in `ontology/mapping.yaml`, and "The reader role" there before
you change the role the SQL tool connects as or what the seed grants it.

## Architecture

Every package in the tree below exists.

```
src/semantic_lab/
  config.py        the settings and config.load, the reader's DSN included
  pg.py            opens every Postgres connection, the reader's read-only one included, with a
                   timeout and an error with no credential
  bolt.py          opens every Neo4j driver, with a timeout, no notifications from the server,
                   no log line of the driver on stderr and an error with no credential
  probes.py        one probe per service
  redaction.py     one detail line for an exception, with no credential in it
  domain/          records.py (the row types), taxonomy.py (Taxonomy), ontology.py (Ontology),
                   mapping.py (Mapping and its checks), graph.py (GraphSchema and the check of
                   the Neo4j targets), semantic.py (SemanticModel and the check of the Cube
                   targets), checks.py (mapping_problems, the three mapping checks in their
                   order), values.py (the JSON form of a value, shared by the tools and the stored
                   answers), text.py (one line of a text, half of a surrogate pair, `dumps` and the
                   mark of a hidden secret), sample.py (first_orders), errors.py: standard library
                   only
  rdf/             taxonomy.py, ontology.py and mapping.py read the files into the domain's types,
                   shacl.py validates a graph against the shapes, export.py turns the rows into RDF
                   through the mapping, turtle.py reads Turtle files
  seed/            the seeded generator, schema.sql (17 tables) and load.py (the rebuild, the reader
                   role it admits and the text of the tables the SQL tool shows)
  evals/           questions.py (the question files), reference.py (runs a reference query and
                   turns the rows of a Cube query into the question's columns) and scorer.py
                   (says whether an answer is the stored one)
  semantic/        client.py (Cube: the one module that speaks to Cube's API), model.py (reads
                   cube/model/ into a SemanticModel) and token.py (the signed token Cube expects)
  graph/           query.py (read: Cypher in a read transaction with a timeout and a row limit,
                   after the refusal of CALL, LOAD, SHOW, TERMINATE and `\u`, and a query the
                   timeout stopped said as `the query ran past <timeout> s`; a query's own fault
                   is a `QueryError` and a failure of the server passes through), statements.py (the
                   Cypher texts, the ten constraints and the counts a load must hold), source.py
                   (the rows read back from Postgres) and project.py (the rebuild)
  agent/           model.py (the model interface: it is asked for its next tool call), loop.py (the
                   conversation, the step limit and the events), answer.py (the check of
                   `final_answer`, which reads a number written as text as the number and counts
                   it for the trace), prompt.py (the system text), trace.py (the events as strict
                   JSON lines), ollama.py (the one provider, through Ollama's structured output),
                   profiles.py (the six sets of tools) and tools/, one module for each store:
                   taxonomy.py, cube.py, graph.py and sql.py, with base.py (the tool type, its two
                   failures, and the cut of a result and of a store's error text)
  commands/        smoke.py, seed.py, questions.py, ontology.py, graph.py, ask.py, and resources.py,
                   which opens the settings, the files and the stores for them or refuses with
                   the one line to print
tests/             mirrors src/, plus guards/ (repository checks), support/ (scripted.py, a model
                   that replays a script, the baseline and the mutation tools) and stack.env
cube/model/        cubes/, ten cubes over the tables, and views/, the four views the reference
                   Cube queries ask: sales, order_totals, origin_sales and lot_supply
compose.yaml       postgres, neo4j, cube
ontology/taxonomy/ the four SKOS files: geo, process, flavour and category (70 concepts)
ontology/          ontology.ttl (14 classes), shapes.ttl (SHACL) and mapping.yaml (Postgres, Neo4j
                   and Cube targets)
questions/         dev.toml (18 questions), heldout.toml (9), expected/, one JSON answer each, and
                   baseline/, the dated runs of the SQL baseline
```

`seed/` holds one module per table group (`supply.py`, `lots.py`, `products.py`,
`batches.py`, `orders.py`, `recalls.py`, `sales.py`), `generate.py` that joins them into a
`Dataset`, `requirements.py` that checks a taxonomy before anything is drawn, and `planted.py`,
`names.py` and `draw.py` for the planted facts, the names and the draws. The generator is pure:
the same seed gives the same rows.

A tool receives its connection from the command, cuts its result at 200 rows or 6,000
characters, whichever comes first, and says so in the result. The largest number a result shows
and an answer may hold is the largest float, `LARGEST_NUMBER` in `domain/values.py`, and a result
gives a larger one as the text of its digits. `agent/` imports `domain/`,
`graph/` and `semantic/` only, and the command opens every connection and passes it in. A model can
end its own Postgres connection with `pg_terminate_backend`, and the run then ends as
`service_error`, as it does for any lost connection. The memory one huge cell takes is not bounded,
because the driver loads a value whole before the tool can cut it.

## When the generator changes

A change to the generator changes the rows, so it changes the pinned digest in
`tests/seed/test_generate.py`, the stored answers in `questions/expected/` and the counts of the
graph pinned in `tests/graph/test_statements.py` and `tests/graph/test_project_db.py`, and the
three figures of `tests/commands/test_graph_db.py` (24,239 nodes, `Lot` 600 and `CONTAINS`
60,000). It also changes three figures the Cube tests pin: 20,000 orders in
`tests/semantic/test_client_db.py`, and 118 lots of 2025 that were not organic and 18,646 order
lines of fruity coffees in `tests/semantic/test_model_db.py`.
`tests/evals/test_reference_answers.py` recomputes every stored answer in plain Python from the
in-memory dataset, so it fails until the answers are produced again. A change to the concepts of
a taxonomy (a leaf, a region or a process added, removed or renamed by key) changes the digest and
the answers as well, because the generator draws from them. A change to an alternative label does
not. Moving to another Python minor version can change them in the same way, because the draw
sequence of `random` is not promised across minor versions. Produce the answers against the test
stack, never the development stack, one command per call:

```bash
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d
uv run --env-file tests/stack.env python -m semantic_lab.commands.smoke --no-model   # repeat until three ok lines
uv run --env-file tests/stack.env python -m semantic_lab.commands.seed
uv run --env-file tests/stack.env python -m semantic_lab.commands.questions --write-expected
uv run --env-file tests/stack.env python -m semantic_lab.commands.graph
uv run --env-file tests/stack.env python -m semantic_lab.commands.questions
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env down -v
```

The `graph` command rebuilds the graph from the new rows, and the last `questions` run checks
the Cypher of the nine path questions and the Cube queries of the other 18 against the answers
just written. Cube keeps the result of a query it has answered and served the old result for
about 25 s after a write (see the measured facts). When the stack had already answered the
questions before the reseed, wait half a minute before the last `questions` run, or restart
Cube with `docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env restart cube`
and repeat the smoke command until three ok lines. Then read each expected file and check it is
plausible, copy the new digest from the failing test into `PINNED`, and run the test ladder. The
files in `questions/baseline/` are dated records of what a model answered against the answers of
their day, and nothing rewrites them.

## Test ladder

Work up the ladder as the change grows:

1. The test file that mirrors the file you changed.
2. The tests of its package.
3. `scripts/check.sh`.
4. Before a pull request, `uv run pytest -n auto -m "not db and not model"` and
   `uv run pytest -m db`.

CI runs one check the ladder leaves out: its `full` job runs the ontology command with `--full`
on every pull request, because the suite validates only the first 200 orders.

The test stack and the development stack together need about twice the memory of one
(about 1.7 GiB for the development stack with no data loaded, and Neo4j alone at 1.507 GiB
after the first load of the graph and 1.705 GiB after three more rebuilds; see the measured
facts), so stop the development stack with
`docker compose down` first if the machine is tight.
Other containers on this Mac, such as the two Postgres ones on 5433 and 5434, are not ours:
leave them.

## Rules that bind every change

- Python 3.13, managed with `uv`. Never `pip`.
- Every address, port and credential comes from the environment. No default lives in code.
- A tool sorts each failure into one of two classes: `ToolError` for what the model can act on,
  which goes back to it as the tool's result, and `ServiceFailure` for a store that does not
  answer, which ends the run as `service_error`. A tool never lets a credential into either
  text.
- Commit on a branch. The message's first line is one plain sentence, and a body may follow
  when the change needs its reasons told. Do not use `--no-verify`.
- A pull request's description lists, under `Parked`, every review finding left unfixed, with
  one line on why. Working notes outside git are deleted after the merge, so a finding written
  only there is lost.
