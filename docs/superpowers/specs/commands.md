# The commands

Every command of the lab except the three checks, which are in `AGENTS.md` under Commands with
what the tags `[writes]` and `[read-only]` mean. Run each one from the repository root.

## The stack

- `cp .env.example .env` [writes]: the owner's first step. `.env` is ignored by git. A `.env`
  copied before unit 6 lacks the line `SEMANTIC_LAB_POSTGRES_READER_DSN`, and every command that
  loads the settings stops with `missing setting` until the owner adds it from `.env.example`.
- `docker compose up -d` [writes]: starts Postgres, Neo4j and Cube on the development ports
  (5440, 7474, 7687, 4000), bound to 127.0.0.1, with the values from `.env`.
- `uv run --env-file .env python -m semantic_lab.commands.smoke` [read-only]: probes each
  service once and prints one line each. `--no-model` skips Ollama.
- `docker compose down` [writes]: stops the development stack and keeps its data.

## The data and the questions

- `uv run --env-file .env python -m semantic_lab.commands.seed` [writes]: loads the four
  taxonomies from `ontology/taxonomy/`, generates the dataset and rebuilds the 17 Postgres
  tables in one transaction, then prints each table's row count. `--seed` changes the
  generator's seed and `--taxonomy-dir` the folder of `.ttl` files. In the same transaction it
  makes the read-only role that `SEMANTIC_LAB_POSTGRES_READER_DSN` names, when it is missing,
  sets its password and grants it `select` on the 17 tables: see "The reader role". It exits 1
  with one `reader:` line, and changes nothing, when that DSN names the user that rebuilds, a
  superuser, a role that belongs to another role, a role that holds a right outside the 17
  tables or a reserved name (`public`, `none` or one that starts `pg_`), and when the reader
  holds a right the owner cannot take away.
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
  `DRIFT <id>  cypher` and one that fails prints `ERROR <id>  cypher: <reason>`. A Neo4j that
  fails itself, because it is gone or no longer takes the login, ends the run with one
  `neo4j: <reason>` line on stderr and exit 1. A date before year 1 or after 9999 in a Cypher's
  result, which the driver cannot read, is no such failure: it is that question's
  `ERROR <id>  cypher: <reason>` line, and the command goes on to the next question.
  A question with a `[question.cube]` table, the 18 metric, hierarchy and mixed questions, also
  has its Cube query sent to Cube once its SQL, and its Cypher where it has one, match the stored answer, so Cube has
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

## The reader role

`sql_query` and the SQL baseline connect as a Postgres role that can only read. The seed command
makes it in the transaction that rebuilds the tables, because a rebuild drops the tables and a
plain grant goes with them. The role's name and password come from
`SEMANTIC_LAB_POSTGRES_READER_DSN`, the setting that is also the address the tools connect to.
The rebuild sets the password as a SCRAM verifier, so no statement holds it. A role that exists
already loses its own settings, the server-wide ones and the ones for the current database, and
any database creation, role creation, replication and row-security bypass it was given. For an
owner that is no superuser, a setting only a superuser may set stays, and it can take away only
the rights it holds itself: for another one the rebuild stops with
`reader: the reader holds a right the owner cannot take away`. It is no member of
`pg_read_all_data`, because that role reads `pg_authid`. It holds `select` on the 17 tables and
nothing else the rebuild gives.

By Postgres defaults the role can still connect to the other databases of the server, execute
the functions granted to `public` and read the catalogs, where it sees the names of the roles
and no password hash. A right given to the role itself outside the 17 tables is refused: a grant
on any other object, or the ownership of one, in any database of the server makes the rebuild
stop with `reader: the reader holds a right outside the 17 tables`. Two databases on one server
therefore need two reader roles. When the statement that makes or alters the role fails, the
rebuild keeps it out of the server's log only as far as `log_min_error_statement` goes, because
the verifier is in it: a server with `log_statement` set still logs it. Setting
`log_min_error_statement` takes a superuser or a role that was granted `set` on it, and with
any other owner the log holds the statement. Outside a read-only transaction the role can also
change its own password and settings, create temporary tables and create large objects, so the
SQL tool keeps every statement in a read-only transaction and refuses a connection that is not
read-only. It also refuses a connection whose role is a superuser, which a read-only
transaction does not keep from the password hashes and the server's files. Postgres reports
`is_superuser` when the connection opens, so that check sends no statement.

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
  connection whose role is a superuser, so under `sql` and `full+sql` a reader DSN that names one,
  such as the owner `lab` that the Postgres container makes, ends the command before the model is
  asked, with `postgres: the connection's role is a superuser`.
  Each call prints one line, such as `1  cube_meta {}  ok  4584 chars  model 1.2s  tool 0.1s`,
  with a count such as `5 rows` in place of the characters when the result has rows, followed by
  `, cut` when a tool cut it. A run that ends in an answer prints
  `answered in 3 steps, 17.2s`, one JSON line for each row, the model's one-sentence
  explanation and the trace path. Any other outcome (`step_limit`, `no_call`,
  `repeated_call`, `context_full`, `model_error` or `service_error`) prints
  `<outcome>: <detail>` on stderr and the trace path on stdout. The trace is one JSON line for
  each event, `start`, one `call` for each step and `end`, in a new file, `traces/<time>-<profile>.jsonl`
  unless `--trace` names another. A path that exists is refused, `traces/` is ignored by git, and
  a trace holds the size of each tool result, never the rows a tool returned, and no credential.
  A value of the final answer that is a number written as text, such as `"96"`, is read as that
  number, and the `call` line of that `final_answer` counts such values in `read_from_text`,
  which is null for every other call. A text that holds a secret is blanked first, so it is
  shown with `***` and read as no number. The command
  leaves the model in Ollama's memory until Ollama's own keep-alive ends. It exits 0 for an
  answer and 1 for every other outcome, for a store, a file or Ollama that fails before the run
  with one line on stderr, for an exception no tool or model expected and for an interrupt, and
  2 for a bad argument, a missing setting, a secret shorter than 8 characters, a reader DSN whose
  role is a superuser under a profile with the SQL tools or a trace path that exists.
- `uv run --env-file .env pytest -m model -q` [read-only]: asks the local model for its first
  tool call of a question, through the agent's own request, and unloads the model afterwards.
  It needs Ollama running with the model named in `.env`, and no Docker stack.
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
  is a `wrong_rows` run with no rows. A reader DSN whose role is a superuser ends the command before
  any model is asked, with `postgres: the connection's role is a superuser`, and a role the server
  refuses ends it with the same hint about the seed command as in `ask`. It writes one line for each
  run to the `--out` file, which must not exist, and prints one line for each model at the end.
  `--reply json` takes the query through Ollama's structured output where `fenced` takes it from
  a ```` ```sql ```` block.
  It never asks the held-out questions, and `--questions-dir` changes the folder of the
  question files. Each model is asked to leave Ollama's memory when its questions are asked.
  A run that is cut short still prints the line of each model asked, marked `cut short`, and
  a run that wrote no line leaves no file. It exits 0, 1 when a model could not be loaded or
  could not be unloaded, Postgres is down, a query ended the connection, the run was
  interrupted, the question files cannot be read or the `--out` file cannot be written,
  and 2 on a bad argument, a model named twice, a missing setting, a reader DSN whose role is a
  superuser or an `--out` path that exists.
  The runs behind the figures in `measured-facts.md` are in `questions/baseline/`. They were
  made on 2026-12-09 over the 8 development questions of that day, and the three models took
  about 40 minutes for both reply forms. The tool now asks the 18 development questions, so a
  new run is no like-for-like repeat of those. The text of `metric-organic-lots-2025` was also
  reworded on 2026-12-17, so a new run's prompt for that question differs from the record's.
  The files there are dated records, and nothing rewrites them.

## The instructions themselves

- `uv run python -m tests.support.instructions.compare --before COMMIT --model MODEL --max-usd USD --out runs.jsonl`
  [writes]: gives a headless Claude Code session the same five tasks with the `AGENTS.md` of
  `COMMIT`, with today's and with none, and counts what each one gets right. Only the owner
  launches it: 75 sessions by default, for hours, on the owner's Claude plan or bill. It writes one
  line for each run to the `--out` file and prints a summary at the end. `--runs` sets how often
  each task runs (5), `--task` and `--variant` pick some of them, `--effort` sets the effort
  (medium) and `--resume` goes on with a file that was cut short. It needs a committed tree
  and macOS. It exits 0, 1 when it stopped before the last run, and 2 when it refused to start.
