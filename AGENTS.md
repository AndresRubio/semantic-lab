# AGENTS.md

semantic-lab is a learning repository: one invented domain (Cumbre Coffee, an importer and
roaster) modelled four ways, as a taxonomy, an ontology, a knowledge graph in Neo4j and a
semantic layer in Cube Core, with an agent on a local Ollama model that answers questions
over them. Units 1 (the skeleton), 2 (the domain, the seed and the first questions), 3 (the
ontology, the SHACL shapes and the mapping) and 4 (the knowledge graph in Neo4j) are built. The
scorer of unit 7 is built ahead of its unit, with a tool that uses it to measure what a local
model answers in plain SQL before any layer helps it. The design is
`docs/superpowers/specs/2026-11-16-semantic-lab-design.md` and the facts measured against the
running services are in `docs/superpowers/specs/measured-facts.md`. Read `CODING_STANDARDS.md`
before you write code.

## Commands

Run from the repository root. `[writes]` means the command creates or changes files, containers
or volumes. `[read-only]` means it leaves the working tree and the Docker state as they were.

- `cp .env.example .env` [writes]: the owner's first step. `.env` is ignored by git.
- `docker compose up -d` [writes]: starts Postgres, Neo4j and Cube on the development ports
  (5440, 7474, 7687, 4000), bound to 127.0.0.1, with the values from `.env`.
- `uv run --env-file .env python -m semantic_lab.commands.smoke` [read-only]: probes each
  service once and prints one line each. `--no-model` skips Ollama.
- `uv run --env-file .env python -m semantic_lab.commands.seed` [writes]: loads the four
  taxonomies from `ontology/taxonomy/`, generates the dataset and rebuilds the 17 Postgres
  tables in one transaction, then prints each table's row count. `--seed` changes the
  generator's seed and `--taxonomy-dir` the folder of `.ttl` files.
- `uv run --env-file .env python -m semantic_lab.commands.graph` [writes]: rebuilds the graph in
  Neo4j from the Postgres rows and the four taxonomies, so it needs a seeded Postgres and a
  running Neo4j. It runs the three loaders and the two mapping checks over `ontology/` first, the
  Neo4j targets of the mapping included, with no SHACL shapes, and reads the rows from Postgres in
  a read-only transaction. In Neo4j it drops every constraint the schema does not name, of any
  kind, and creates the ten uniqueness constraints that are missing, each in a transaction of its
  own. Then one write transaction deletes every node and
  relationship in the database, loads the graph and counts it. When a count differs from the
  one the rows call for, that transaction rolls back and the old graph stays, with the
  constraints as they already are. The constraints come before the delete, so an old graph that
  holds duplicate values under a constraint the schema newly names makes the rebuild fail until
  that graph is removed. It prints each label and then each relationship type with its count,
  each group sorted by name. `--ontology-dir` changes the folder of the files. It exits 0, 1 when
  a file is refused or Postgres or Neo4j fails, or when the load's counts are off, and 2 on a
  missing setting or a bad argument.
- `uv run --env-file .env python -m semantic_lab.commands.questions` [read-only]: runs the
  reference SQL of each question in `questions/` in a read-only transaction and prints `ok`,
  `DRIFT`, `MISSING` or `ERROR` for each. A question with a `cypher` field, the nine path
  questions, also has its Cypher run in a read transaction once its SQL matches the stored
  answer, so Neo4j has to be up and the graph rebuilt first. A Cypher that disagrees prints
  `DRIFT <id>  cypher` and one that fails prints `ERROR <id>  cypher: <reason>`. It exits 1
  unless all are `ok`, and 2 on a missing setting.
- `uv run --env-file .env python -m semantic_lab.commands.questions --write-expected` [writes]:
  writes `questions/expected/<id>.json` from the database instead of checking it. It reads
  Postgres alone and opens no Neo4j driver, though every setting still has to exist because the
  settings load as a whole.
- `uv run python -m semantic_lab.commands.ontology` [read-only]: runs four checks and prints one
  line each, always in this order, `ok` or `FAIL`: the taxonomy and the ontology against their
  shapes in `shapes.ttl`, the mapping against the ontology and the row types, and the first 200
  orders exported as RDF against the data shapes. The mapping line also judges the Neo4j target
  of each entry and ends with the number of labels and relationship types they give. The shapes
  run first and report their violations. When a loader then refuses the taxonomy or the
  ontology, its reason is the first problem under that check, as one `loader:` line, and the
  mapping line says `not run`. A `mapping.yaml` the reader refuses, a key written twice for
  example, makes the mapping line `not read` with the reader's reason, whatever the loaders said,
  and the two checks before it still run. The mapping check also holds each column against its property: the column sits on
  a table of the property's domain and holds exactly the Python type the range needs, so an
  integer column under an `xsd:decimal` property is refused. The data line says `not run`
  when the mapping line has problems. A Turtle file that cannot be parsed still stops the
  command with one line on stderr. It reads no setting and opens no connection.
  `--orders` changes the sample (0 or more), `--full` exports every order and takes about two
  minutes, `--seed` changes the generator's seed and `--ontology-dir` the folder of the files. It
  exits 1 unless all four are `ok`, and 2 on a bad argument.
- `scripts/check.sh` [read-only]: ruff, mypy and the offline suite. It records a pass against
  the hash of the working tree, so a second run on an unchanged tree ends at once, and
  `--force` runs the checks again. The record lives in the git directory.
- `uv run pytest -n auto -m "not db and not model"` [read-only]: the offline suite.
- `uv run python -m tests.support.mutate_shapes` [read-only]: takes each rule out of the data
  shapes in turn and names the ones no fault of `tests/support/data_faults.py` notices. Run it
  after a change to the data shapes. It takes about twelve minutes on ten cores, so it is no part
  of the suite. It exits 0 when every rule is caught, 1 when one survives, and 2 when the
  shapes as they are already fail a check.
- `uv run python -m tests.support.mutate_mapping` [read-only]: makes every mechanical edit of
  `ontology/mapping.yaml` that `tests/guards/test_mapping_mutants.py` tries and prints how many
  each check refuses, on the 200 orders the ontology command exports. The test holds the
  verdict, and this run is where the counts in `measured-facts.md` come from. It takes about a
  minute and a half on one core. It exits 0, or 2 when a check refuses the mapping as it is.
- `uv run --env-file tests/stack.env python -m tests.support.sql_baseline --reply fenced --out runs.jsonl MODEL...`
  [writes]: asks each Ollama model named for one SQL query for each development question, once
  for each of the seeds 7, 8 and 9, runs the query in a read-only transaction and scores its
  rows against the stored answer. The model answers once and sees no error, so this is no agent.
  It needs Ollama and a seeded Postgres. The query runs with the role of the settings, a
  superuser on the test stack, and the read-only transaction keeps it from writing but not from
  reading whatever the server can, so run it against a throwaway stack only and read a file
  of runs before committing it. It writes one line for each run to the `--out` file,
  which must not exist, and prints one line for each model at the end. `--reply json` takes the
  query through Ollama's structured output where `fenced` takes it from a ```` ```sql ```` block.
  It never asks the held-out questions, and `--questions-dir` changes the folder of the
  question files. Each model is asked to leave Ollama's memory when its questions are asked.
  A run that is cut short still prints the line of each model asked, marked `cut short`, and
  a run that wrote no line leaves no file. It exits 0, 1 when a model could not be loaded or
  could not be unloaded, Postgres is down, a query ended the connection, the run was
  interrupted, the question files cannot be read or the `--out` file cannot be written,
  and 2 on a bad argument, a model named twice, a missing setting or an `--out` path that
  exists.
  The runs behind the figures in `measured-facts.md` are in `questions/baseline/`. They were
  made on 2026-12-09 over the 8 development questions of that day, and the three models took
  about 40 minutes for both reply forms. The tool now asks the 14 development questions, so a
  new run is no like-for-like repeat of those.
- `uv run pytest -m db` [writes]: starts its own stack under the project name
  `semantic-lab-test` on ports 5441, 7475, 7688 and 4001, and removes it with its volumes
  when it ends. It reads `tests/stack.env` and never needs `.env`. Do not add `-n`. Only one `db`
  run can happen on a machine at a time: every checkout uses the project name
  `semantic-lab-test` and the same ports, so a second run's teardown would remove the first
  run's stack.
- `uv run --env-file .env pytest -m model -q` [read-only]: asks the local model for a tool call.
  It needs Ollama running with the model named in `.env`, and no Docker stack.
- `docker compose down` [writes]: stops the development stack and keeps its data.

## Architecture

Packages that exist today have no mark. Packages marked planned come from the design and a
later unit adds each one.

```
src/semantic_lab/
  config.py        the settings and config.load
  pg.py            opens every Postgres connection, with a timeout and an error with no credential
  bolt.py          opens every Neo4j driver, with a timeout and an error with no credential
  probes.py        one probe per service
  redaction.py     one detail line for an exception, with no credential in it
  domain/          records.py (the row types), taxonomy.py (Taxonomy), ontology.py (Ontology),
                   mapping.py (Mapping and its checks), graph.py (GraphSchema and the check of
                   the Neo4j targets), sample.py (first_orders), errors.py: standard library only
  rdf/             taxonomy.py, ontology.py and mapping.py read the files into the domain's types,
                   shacl.py validates a graph against the shapes, export.py turns the rows into RDF
                   through the mapping, turtle.py reads Turtle files
  seed/            the seeded generator, schema.sql (17 tables) and load.py (the rebuild)
  evals/           questions.py (the question files), reference.py (runs a reference query) and
                   scorer.py (says whether an answer is the stored one)
  semantic/        token.py: the signed token Cube expects (the client is planned, unit 5)
  graph/           query.py (read: Cypher in a read transaction with a timeout), statements.py (the
                   Cypher texts, the ten constraints and the counts a load must hold), source.py
                   (the rows read back from Postgres) and project.py (the rebuild)
  commands/        smoke.py, seed.py, questions.py, ontology.py, graph.py
  agent/           planned, unit 6
tests/             mirrors src/, plus guards/ (repository checks), support/ and stack.env
cube/model/cubes/  healthcheck.yml, the one cube that lets the smoke probe see Cube answer
compose.yaml       postgres, neo4j, cube
ontology/taxonomy/ the four SKOS files: geo, process, flavour and category (70 concepts)
ontology/          ontology.ttl (14 classes), shapes.ttl (SHACL) and mapping.yaml (Postgres and Neo4j targets)
questions/         dev.toml (14 questions), heldout.toml (7), expected/, one JSON answer each, and
                   baseline/, the dated runs of the SQL baseline
```

`seed/` holds one module per table group (`supply.py`, `lots.py`, `products.py`,
`batches.py`, `orders.py`, `recalls.py`, `sales.py`), `generate.py` that joins them into a
`Dataset`, `requirements.py` that checks a taxonomy before anything is drawn, and `planted.py`,
`names.py` and `draw.py` for the planted facts, the names and the draws. The generator is pure:
the same seed gives the same rows.

A test for a planned layer sits in that layer's future directory. `tests/agent/` holds the
model tool-call check until `src/semantic_lab/agent/` exists.

## When the generator changes

A change to the generator changes the rows, so it changes the pinned digest in
`tests/seed/test_generate.py`, the stored answers in `questions/expected/` and the counts of the
graph pinned in `tests/graph/test_statements.py` and `tests/graph/test_project_db.py`, and the
three figures of `tests/commands/test_graph_db.py` (24,239 nodes, `Lot` 600 and `CONTAINS`
60,000).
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
the Cypher of the nine path questions against the answers just written. Then read each expected
file and check it is plausible, copy the new digest from the failing test into `PINNED`, and run
the test ladder. The files in `questions/baseline/` are dated
records of what a model answered against the answers of their day, and nothing rewrites them.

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
- Commit on a branch. The message's first line is one plain sentence, and a body may follow
  when the change needs its reasons told. Do not use `--no-verify`.
- A pull request's description lists, under `Parked`, every review finding left unfixed, with
  one line on why. Working notes outside git are deleted after the merge, so a finding written
  only there is lost.
