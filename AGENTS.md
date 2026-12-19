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

- `cp .env.example .env` [writes]: the owner's first step. `.env` is ignored by git. A `.env`
  copied before unit 6 lacks the line `SEMANTIC_LAB_POSTGRES_READER_DSN`, and every command that
  loads the settings stops with `missing setting` until the owner adds it from `.env.example`.
- `docker compose up -d` [writes]: starts Postgres, Neo4j and Cube on the development ports
  (5440, 7474, 7687, 4000), bound to 127.0.0.1, with the values from `.env`.
- `uv run --env-file .env python -m semantic_lab.commands.smoke` [read-only]: probes each
  service once and prints one line each. `--no-model` skips Ollama.
- `uv run --env-file .env python -m semantic_lab.commands.seed` [writes]: loads the four
  taxonomies from `ontology/taxonomy/`, generates the dataset and rebuilds the 17 Postgres
  tables in one transaction, then prints each table's row count. `--seed` changes the
  generator's seed and `--taxonomy-dir` the folder of `.ttl` files. In the same transaction it
  makes the read-only role that `SEMANTIC_LAB_POSTGRES_READER_DSN` names, when it is missing,
  sets its password and grants it `select` on the 17 tables: see "The reader role". It exits 1
  with one `reader:` line, and changes nothing, when that DSN names the user that rebuilds, a
  superuser, a role that belongs to another role or a reserved name (`public`, `none` or one
  that starts `pg_`).
- `uv run --env-file .env python -m semantic_lab.commands.graph` [writes]: rebuilds the graph in
  Neo4j from the Postgres rows and the four taxonomies, so it needs a seeded Postgres and a
  running Neo4j. It runs the three loaders, the reader of the Cube model in `cube/model/` and the
  three mapping checks first, the Neo4j and the Cube targets of the mapping included, with no
  SHACL shapes, and reads the rows from Postgres in a read-only transaction. In Neo4j it drops
  every constraint the schema does not name, of any kind, and creates the ten uniqueness
  constraints that are missing, each in a transaction of its own. Then one write transaction
  deletes every node and relationship in the database, loads the graph and counts it. When a
  count differs from the one the rows call for, that transaction rolls back and the old graph
  stays, with the constraints as they already are. The constraints come before the delete, so an
  old graph that holds duplicate values under a constraint the schema newly names makes the
  rebuild fail until that graph is removed. It prints each label and then each relationship type
  with its count, each group sorted by name. `--ontology-dir` changes the folder of the files and `--cube-dir` the
  folder of the Cube model. A Cube model the reader refuses prints `cube model: <reason>`. It
  exits 0, 1 when a file or the Cube model is refused, when Postgres or Neo4j fails, or when the
  load's counts are off, and 2 on a missing setting or a bad argument.
- `uv run --env-file .env python -m semantic_lab.commands.ask --profile PROFILE "QUESTION"`
  [writes]: puts one question to one Ollama model under one of six profiles of tools and prints
  each tool call as it happens. It needs Ollama and the stores of the profile: `sql` needs the
  seeded Postgres and its reader role, `cube` Cube, `graph` the rebuilt graph in Neo4j, and
  `cube+taxonomy`, `full` and `full+sql` the stores of their parts (`full` is the taxonomy, Cube
  and the graph, and `full+sql` adds the SQL tools). A profile opens only its own stores, and
  every setting still has to exist because the settings load as a whole. `--profile` is
  required. `--model` names the Ollama model and defaults to `SEMANTIC_LAB_MODEL`.
  `--columns a,b` names the columns of the answer in order, which the model is told and the
  answer's width is held to. `--max-steps` sets the most tool calls of a run and defaults to 10.
  `--ontology-dir` changes the folder of the taxonomies, the ontology and the mapping. The
  question is typed as it is. The run blanks every password and secret of the settings wherever
  it appears, so before it opens anything the command refuses a setting whose secret is shorter
  than 8 characters, with one line that names the setting and none of its value. An empty DSN
  password holds no secret and passes. A reader role the server refuses, for a wrong password or
  a role that does not exist, gets one line that ends with the hint that the seed command makes
  the role, and any other failure to connect gets the line alone. The SQL tools refuse a
  connection whose role is a superuser, so a reader DSN that names one, such as the owner `lab`
  that the Postgres container makes, ends the run as `service_error` at the first `sql_query`.
  Each call prints one line, such as `1  cube_meta {}  ok  4584 chars  model 1.2s  tool 0.1s`,
  with a count such as `5 rows` in place of the characters when the result has rows, followed by
  `, cut` when a tool cut it. A run that ends in an answer prints
  `answered in 3 steps, 17.2s`, one JSON line for each row, the model's one-sentence
  explanation and the trace path. Any other outcome (`step_limit`, `no_call`,
  `repeated_call`, `context_full`, `model_error` or `service_error`) prints
  `<outcome>: <detail>` on stderr and the trace path on stdout. The trace is one JSON line for
  each event, `start`, one `call` for each step and `end`, in a new file, `traces/<time>-<profile>.jsonl`
  unless `--trace` names another. A path that exists is refused, `traces/` is ignored by git, and
  a trace holds the size of each tool result, never the rows a tool returned, and no credential. The command
  leaves the model in Ollama's memory until Ollama's own keep-alive ends. It exits 0 for an
  answer and 1 for every other outcome, for a store, a file or Ollama that fails before the run
  with one line on stderr, for an exception no tool or model expected and for an interrupt, and
  2 for a bad argument, a missing setting, a secret shorter than 8 characters or a trace path
  that exists.
- `uv run --env-file .env python -m semantic_lab.commands.questions` [read-only]: runs the
  reference SQL of each question in `questions/` in a read-only transaction and prints `ok`,
  `DRIFT`, `MISSING` or `ERROR` for each. A question with a `cypher` field, the nine path
  questions, also has its Cypher run in a read transaction once its SQL matches the stored
  answer, so Neo4j has to be up and the graph rebuilt first. A Cypher that disagrees prints
  `DRIFT <id>  cypher` and one that fails prints `ERROR <id>  cypher: <reason>`. A question with
  a `[question.cube]` table, the 18 metric, hierarchy and mixed questions, also has its Cube query
  sent to Cube once its SQL, and its Cypher where it has one, match the stored answer, so Cube has
  to be up. Its rows are rounded half up to the places the table gives and compared with the
  stored answer as the SQL's rows are. A Cube query that disagrees prints `DRIFT <id>  cube`, and
  one Cube refuses prints `ERROR <id>  cube: <reason>` and the next question still runs. A Cube
  that does not answer as its API promises ends the run with `cube: ServiceError: <reason>` on
  stderr and exit 1. Cube keeps the result of a query it has answered, so right after a reseed it
  can serve an answer about 25 s old: see "When the generator changes". It exits 1 unless all
  are `ok`, and 2 on a missing setting.
- `uv run --env-file .env python -m semantic_lab.commands.questions --write-expected` [writes]:
  writes `questions/expected/<id>.json` from the database instead of checking it. It reads
  Postgres alone and opens no Neo4j driver and no HTTP client for Cube, though every setting
  still has to exist because the settings load as a whole.
- `uv run python -m semantic_lab.commands.ontology` [read-only]: runs four checks and prints one
  line each, always in this order, `ok` or `FAIL`: the taxonomy and the ontology against their
  shapes in `shapes.ttl`, the mapping against the ontology and the row types, and the first 200
  orders exported as RDF against the data shapes. The mapping line also judges the Neo4j target
  and the Cube members of each entry, against the Cube model in `cube/model/`, and ends with the
  number of labels and relationship types the Neo4j targets give and the number of members the
  Cube model has. The shapes run first and report their violations. When a loader then refuses
  the taxonomy or the ontology, its reason is the first problem under that check, as one
  `loader:` line, and the mapping line says `not run`. A `mapping.yaml` or a Cube model the
  reader refuses, a key written twice for example, makes the mapping line `not read` with the
  reader's reason, whatever the loaders said, and the two checks before it still run. The mapping
  check also holds each column against its property: the column sits on a table of the
  property's domain and holds exactly the Python type the range needs, so an integer column under
  an `xsd:decimal` property is refused. Its Cube part refuses a member whose `meta.iri` is missing
  or names no ontology term, a member the entry of its term does not list, and a member of a kind
  its term cannot take: a class takes count measures and primary keys, an object property takes
  dimensions, and a datatype property takes the other measures and the dimensions that are no
  primary key. The data line says `not run` when the mapping line has problems. A Turtle file
  that cannot be parsed still stops the command with one line on stderr. It reads no setting and
  opens no connection. `--orders` changes the sample (0 or more), `--full` exports every order
  and takes about two minutes, `--seed` changes the generator's seed, `--ontology-dir` the folder
  of the files and `--cube-dir` the folder of the Cube model. It exits 1 unless all four are
  `ok`, and 2 on a bad argument.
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
  It needs Ollama and a seeded Postgres with its reader role. The request goes through
  `agent.ollama.chat` and the query through the `sql_query` code of the agent, as the reader
  role of `SEMANTIC_LAB_POSTGRES_READER_DSN` in a read-only transaction. That role is refused
  the password hashes and the server's files and writes nothing, and it reads the 17 tables
  whole, so a file of runs holds rows of the data: run it against a throwaway stack only and
  read a file of runs before committing it. A result of more than 200 rows or 6,000 characters
  is a `wrong_rows` run with no rows. A reader DSN whose role is a superuser makes every run an
  `sql_error` with `postgres: the connection's role is a superuser`. It writes one line for each
  run to the `--out` file, which must not exist, and prints one line for each model at the end.
  `--reply json` takes the query through Ollama's structured output where `fenced` takes it from
  a ```` ```sql ```` block.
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
  about 40 minutes for both reply forms. The tool now asks the 18 development questions, so a
  new run is no like-for-like repeat of those. The text of `metric-organic-lots-2025` was also
  reworded on 2026-12-17, so a new run's prompt for that question differs from the record's.
  The files there are dated records, and nothing rewrites them.
- `uv run pytest -m db` [writes]: starts its own stack under the project name
  `semantic-lab-test` on ports 5441, 7475, 7688 and 4001, and removes it with its volumes
  when it ends. It reads `tests/stack.env` and never needs `.env`. Do not add `-n`. Only one `db`
  run can happen on a machine at a time: every checkout uses the project name
  `semantic-lab-test` and the same ports, so a second run's teardown would remove the first
  run's stack.
- `uv run --env-file .env pytest -m model -q` [read-only]: asks the local model for its first
  tool call of a question, through the agent's own request, and unloads the model afterwards.
  It needs Ollama running with the model named in `.env`, and no Docker stack.
- `docker compose down` [writes]: stops the development stack and keeps its data.

## The reader role

`sql_query` and the SQL baseline connect as a Postgres role that can only read. The seed command
makes it in the transaction that rebuilds the tables, because a rebuild drops the tables and a
plain grant goes with them. The role's name and password come from
`SEMANTIC_LAB_POSTGRES_READER_DSN`, the setting that is also the address the tools connect to.
The rebuild sets the password as a SCRAM verifier, so no statement holds it, and states the
role without superuser, database creation, role creation, replication and row-security bypass
on every run, with its own settings reset. It is no member of `pg_read_all_data`, because that
role reads `pg_authid`. It holds `select` on the 17 tables and nothing else the rebuild gives.

By Postgres defaults the role can still connect to the other databases of the server, execute
the functions granted to `public` and read the catalogs, where it sees the names of the roles
and no password hash. A grant someone adds by hand outside the 17 tables stays, because the
rebuild does not revoke it. Outside a read-only transaction the role can also change its own
password and settings, create temporary tables and create large objects, so the SQL tool keeps
every statement in a read-only transaction and refuses a connection that is not read-only. It
also refuses a connection whose role is a superuser, which a read-only transaction does not
keep from the password hashes and the server's files. Postgres reports `is_superuser` when the
connection opens, so that check sends no statement.

## Architecture

Every package in the tree below exists.

```
src/semantic_lab/
  config.py        the settings and config.load, the reader's DSN included
  pg.py            opens every Postgres connection, with a timeout and an error with no credential
  bolt.py          opens every Neo4j driver, with a timeout and an error with no credential
  probes.py        one probe per service
  redaction.py     one detail line for an exception, with no credential in it
  domain/          records.py (the row types), taxonomy.py (Taxonomy), ontology.py (Ontology),
                   mapping.py (Mapping and its checks), graph.py (GraphSchema and the check of
                   the Neo4j targets), semantic.py (SemanticModel and the check of the Cube
                   targets), checks.py (mapping_problems, the three mapping checks in their
                   order), values.py (the JSON form of a value, shared by the tools and the stored
                   answers), sample.py (first_orders), errors.py: standard library only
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
                   timeout stopped said as `the query ran past <timeout> s`), statements.py (the
                   Cypher texts, the ten constraints and the counts a load must hold), source.py
                   (the rows read back from Postgres) and project.py (the rebuild)
  agent/           model.py (the model interface: it is asked for its next tool call), loop.py (the
                   conversation, the step limit and the events), answer.py (the check of
                   `final_answer`), prompt.py (the system text), trace.py (the events as strict
                   JSON lines), ollama.py (the one provider, through Ollama's structured output),
                   profiles.py (the six sets of tools) and tools/, one module for each store:
                   taxonomy.py, cube.py, graph.py and sql.py, with base.py (the tool type, its two
                   failures, the cut of a result and of a store's error text, and the check for
                   half of a surrogate pair)
  commands/        smoke.py, seed.py, questions.py, ontology.py, graph.py, ask.py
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
characters, whichever comes first, and says so in the result. `agent/` imports `domain/`,
`graph/` and `semantic/` only, and the command opens every connection and passes it in.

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
