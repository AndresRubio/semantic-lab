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
- `uv run --env-file .env python -m semantic_lab.commands.questions` [read-only]: runs the
  reference SQL of each question in `questions/` in a read-only transaction and prints `ok`,
  `DRIFT`, `MISSING` or `ERROR` for each. It exits 1 unless all are `ok`.
- `uv run --env-file .env python -m semantic_lab.commands.questions --write-expected` [writes]:
  writes `questions/expected/<id>.json` from the database instead of checking it.

## The ontology

- `uv run python -m semantic_lab.commands.ontology` [read-only]: runs four checks and prints one
  line each, always in this order, `ok` or `FAIL`: the taxonomy and the ontology against their
  shapes in `shapes.ttl`, the mapping against the ontology and the row types, and the first 200
  orders exported as RDF against the data shapes. The shapes run first and report their
  violations. When a loader then refuses the taxonomy or the ontology, its reason is the first
  problem under that check, as one `loader:` line, and the mapping line says `not run`. A
  `mapping.yaml` the reader refuses, a key written twice for example, makes the mapping line
  `not read` with the reader's reason, whatever the loaders said, and the two checks before it
  still run. The mapping check also holds each column against its property: the column sits on
  a table of the property's domain and holds exactly the Python type the range needs, so an
  integer column under an `xsd:decimal` property is refused. The data line says `not run`
  when the mapping line has problems. A Turtle file that cannot be parsed still stops the
  command with one line on stderr. It reads no setting and opens no connection.
  `--orders` changes the sample (0 or more), `--full` exports every order and takes about two
  minutes, `--seed` changes the generator's seed and `--ontology-dir` the folder of the files. It
  exits 1 unless all four are `ok`, and 2 on a bad argument.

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
  The runs behind the figures in `measured-facts.md` are in `questions/baseline/`, and the three
  models there took about 40 minutes for both reply forms.

## The instructions themselves

- `uv run python -m tests.support.instructions.compare --before COMMIT --model MODEL --max-usd USD --out runs.jsonl`
  [writes]: gives a headless Claude Code session the same five tasks with the `AGENTS.md` of
  `COMMIT`, with today's and with none, and counts what each one gets right. Only the owner
  launches it: 75 sessions by default, for hours, on the owner's Claude plan or bill. It writes one
  line for each run to the `--out` file and prints a summary at the end. `--runs` sets how often
  each task runs (5), `--task` and `--variant` pick some of them, `--effort` sets the effort
  (medium) and `--resume` goes on with a file that was cut short. It needs a committed tree
  and macOS. It exits 0, 1 when it stopped before the last run, and 2 when it refused to start.
