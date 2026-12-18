# The commands

Every command of the lab except the three checks, which are in `AGENTS.md` under Commands with
what the tags `[writes]` and `[read-only]` mean. Run each one from the repository root.

## The stack

- `cp .env.example .env` [writes]: the owner's first step. `.env` is ignored by git.
- `docker compose up -d` [writes]: starts Postgres, Neo4j and Cube on the development ports
  (5440, 7474, 7687, 4000), bound to 127.0.0.1, with the values from `.env`.
- `uv run --env-file .env python -m semantic_lab.commands.smoke` [read-only]: probes each
  service once and prints one line each. `--no-model` skips Ollama.
- `docker compose down` [writes]: stops the development stack and keeps its data.

## The data and the questions

- `uv run --env-file .env python -m semantic_lab.commands.seed` [writes]: loads the four
  taxonomies from `ontology/taxonomy/`, generates the dataset and rebuilds the 17 Postgres
  tables in one transaction, then prints each table's row count. `--seed` changes the
  generator's seed and `--taxonomy-dir` the folder of `.ttl` files.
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

## The ontology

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

## Checks the suite leaves out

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

## Local models

- `uv run --env-file .env pytest -m model -q` [read-only]: asks the local model for a tool call.
  It needs Ollama running with the model named in `.env`, and no Docker stack.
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
  about 40 minutes for both reply forms. The tool now asks the 18 development questions, so a
  new run is no like-for-like repeat of those.

## The instructions themselves

- `uv run python -m tests.support.instructions.compare --before COMMIT --model MODEL --max-usd USD --out runs.jsonl`
  [writes]: gives a headless Claude Code session the same five tasks with the `AGENTS.md` of
  `COMMIT`, with today's and with none, and counts what each one gets right. Only the owner
  launches it: 75 sessions by default, for hours, on the owner's Claude plan or bill. It writes one
  line for each run to the `--out` file and prints a summary at the end. `--runs` sets how often
  each task runs (5), `--task` and `--variant` pick some of them, `--effort` sets the effort
  (medium) and `--resume` goes on with a file that was cut short. It needs a committed tree
  and macOS. It exits 0, 1 when it stopped before the last run, and 2 when it refused to start.
