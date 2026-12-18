# Measured facts

Measured on 2026-11-16, on the owner's Mac (M1 Pro, 16 GB, Docker with 7.748 GiB assigned).
The design lists these as "to confirm in unit 1". Each entry says what was run.

## Images

These pulled and ran: `postgres:17.12`, `neo4j:2026.10.2-community` and `cubejs/cube:v1.8.26`.

## Cube's licence

`gh api repos/cube-js/cube/license -q .license.spdx_id` prints `NOASSERTION`, where the design
expected Apache 2.0. The licence file says the repository is covered by one of two licences,
Apache 2.0 or MIT, and that Apache 2.0 is the default unless a file header or a package
`LICENSE` names another. GitHub cannot reduce that to one identifier, which is why it reports
none.

## Cube's metadata endpoint

The endpoint returns each member's `meta`. `tests/semantic/test_cube_meta_db.py` held this
against `cubejs/cube:v1.8.26` until unit 5 removed it, and
`test_meta_returns_each_members_meta` in `tests/semantic/test_client_db.py` now holds the same
fact through the client.

## Neo4j Community and writes

Neo4j Community refuses a write in a read transaction. On 2026-11-16 a test of the raw driver
showed it: the driver raised `ClientError` and no node was created. That file was removed when
`graph/query.read` arrived, and
`tests/graph/test_query_db.py::test_a_write_in_a_read_transaction_fails` now holds the same fact
against `neo4j:2026.10.2-community`: a `CREATE` sent through `read` raises `QueryError` and
leaves no node.

A read transaction refuses schema and user commands too, on the same image. On 2026-12-16 each of
these through `read` raised `QueryError`, and the driver's own error had the code
`Neo.ClientError.Statement.AccessMode`:

| Command | Message after `ClientError: ` |
|---|---|
| `CREATE CONSTRAINT probe_x FOR (n:Probe) REQUIRE n.x IS UNIQUE` | `Writing in read access mode not allowed. Attempted write to neo4j` |
| `CREATE INDEX probe_i FOR (n:Probe) ON (n.y)` | `Writing in read access mode not allowed. Attempted write to neo4j` |
| `CREATE USER ... SET PASSWORD ...` | `Writing in read access mode not allowed. Attempted write to system` |

- The refusal comes from the access mode. The same three commands ran in a write transaction on
  the same stack, `CREATE USER` included, which Community let through, and each was dropped
  afterwards. A throwaway run on 2026-12-16 also saw `CREATE DATABASE`, `ALTER USER` and
  `DROP USER` refused in a read transaction with the same code and the message ending in
  `Attempted write to system`. No test holds those three.
- `DROP CONSTRAINT` on a constraint made for the test was refused in a read transaction with
  `Writing in read access mode not allowed`, and the constraint was still there afterwards.
- `SHOW CONSTRAINTS`, `SHOW INDEXES` and `SHOW USERS` ran in a read transaction. `SHOW USERS`
  listed the user names, `neo4j` alone on a fresh stack. No test holds which names it listed.
- Tests in `tests/graph/test_query_db.py` hold the first table and the drop:
  `test_a_schema_or_user_command_in_a_read_transaction_is_refused_for_the_access_mode`,
  `test_dropping_a_constraint_in_a_read_transaction_is_refused_and_it_stays` and
  `test_the_refused_commands_are_valid_in_a_write_transaction`. Each drops what it made in a
  `finally` and compares `SHOW CONSTRAINTS`, `SHOW INDEXES` and `SHOW USERS` with the lists
  from before it began.

## Cube Store

The design did not expect this one. With `CUBEJS_DEV_MODE=false`, Cube failed `/readyz` and
asked for Cube Store. The Cube documentation gives `cubestore` as the production default of
`CUBEJS_CACHE_AND_QUEUE_DRIVER`. `compose.yaml` sets it to `memory`, so the stack stays at three
containers. Unit 5 ran its queries on `memory` and kept it. What that costs is under "The
semantic layer (unit 5)": Cube keeps results in its own memory and served a cached one for
about 25 s after the rows changed.

## Memory

Read with `docker stats --no-stream` about ten seconds after `docker compose up -d`, with the
development values and no data loaded:

| Container | Memory |
|---|---|
| Cube | 415.6 MiB on the first reading, 308.6 MiB on a second |
| Neo4j | 1.29 GiB |
| Postgres | 48 MiB |

The total is about 1.7 GiB, under the design's estimate of near 3 GB. It will grow once data
is loaded.

## Smoke command

Against that stack the smoke command printed four `ok` lines: postgres, neo4j, cube (with one
cube) and ollama (with the model present). Unit 5 replaced that one cube with the real model,
and on 2026-12-17 the cube line read `10 cubes, 4 views` on the test stack.

## Tool calls from the local model

`tests/agent/test_tool_call_model.py` asks `qwen2.5-coder:7b` through `/api/chat` (Ollama
0.40.16, temperature 0, seed 7) for "Revenue by origin country for 2025, by quarter." with the
`cube_query` tool. It failed on all three runs with the same reply. The model put its call in
`message.content` as JSON text and left `message.tool_calls` empty:

```json
{"role": "assistant", "content": "{\"name\": \"cube_query\", \"arguments\": {\"dimensions\": [\"origin_country\"], \"measures\": [\"revenue\"], \"time\": {\"dimension\": \"quarter\", \"granularity\": \"quarter\", \"date_range\": [\"2025\"]}}}"}
```

The agent loop reads only `tool_calls`, so this reply counts as no call. The member names it
chose (`revenue`, `origin_country`) are its own guesses, since the test's tool description names
no members. Unit 6 has to decide whether to
parse tool calls out of `content`, to try `gemma4`, or to change the tool description. The
test stays as written until then.

## The seed (unit 2)

Measured on 2026-11-16 on the same Mac, on the test stack (`semantic-lab-test`, ports 5441,
7475, 7688 and 4001), never the development stack. The stack was started with
`docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d`. The
smoke command printed three `ok` lines on its first run, and the seed ran once against the
fresh Postgres. The numbers below were measured again on 2026-11-17, after the roast batches
were made to follow demand and the farm names made unique.

- Seed time: `time uv run --env-file tests/stack.env python -m semantic_lab.commands.seed`
  took 2.24 s of wall time (0.70 s of user time). It generates the dataset, drops and creates
  the 17 tables and copies the rows in one transaction. The Mac was still under load from other
  projects' containers (load average about 10), so the wall time includes some waiting for a CPU.
  An earlier run the same day, at a load average above 27, took 7.79 s.
- Database size: `select pg_size_pretty(pg_database_size(current_database()))`, run through
  `exec -T postgres psql` after the seed, printed `19 MB`.
- Postgres memory: `docker stats --no-stream` right after the seed showed the Postgres
  container at 36.59 MiB, against 48 MiB in the table above with no data loaded. The two
  readings were taken on different stacks and moments, so they say only that loading the seed
  did not make Postgres grow past tens of megabytes. In the same reading Neo4j was at
  1.329 GiB and Cube at 163 MiB.

Row counts of the dataset for the default seed (20240101), read with `generate(taxonomy,
DEFAULT_SEED)` and equal to the seed command's output:

| Table | Rows |
|---|---|
| `cooperative` | 15 |
| `cooperative_certification` | 12 |
| `farm` | 120 |
| `shipment` | 80 |
| `lot` | 600 |
| `lot_farm` | 1,194 |
| `product` | 40 |
| `product_flavour` | 81 |
| `roast_batch` | 3,000 |
| `roast_batch_lot` | 4,527 |
| `customer` | 300 |
| `sales_order` | 20,000 |
| `order_line` | 60,000 |
| `quality_incident` | 2 |
| `concept` | 70 |
| `concept_alt_label` | 18 |
| `concept_closure` | 162 |

The pinned sha256 digest of the default seed's rows, `PINNED` in `tests/seed/test_generate.py`,
is `79bcee403c3717d5f1c726363ffa73d3a76f74c3322a92397375816d3724a143`. It is the same under
`PYTHONHASHSEED=0` and `PYTHONHASHSEED=1`.

Revenue for 2025 totals 9,613,814.74 euros whichever way it is cut. The three stored answers
`questions/expected/metric-revenue-by-country-2025.json` (six countries),
`hierarchy-revenue-by-continent-2025.json` (three continents) and
`metric-revenue-by-quarter-2025.json` (four quarters) each sum to that figure when added with
`Decimal`. The sums were checked by hand-run Python, not by the questions command.

Roast batches follow demand. Every batch draws a planned size of 60 to 400 kg, and a batch that
sold needs its sales plus an unsold remainder of 2 to 20 percent of them, rounded up to the cent.
Its output is the larger of the two: a batch that sells little keeps its planned size, and one
that sells more than that was roasted larger. Read from `generate(taxonomy, DEFAULT_SEED)`, no
batch sells more than its output, where the share was 876 of 3,000 before the change (0 of 3,000
now), and none is under 60 kg. Across all 3,000 batches the smallest `output_kg` is 61.04 kg, the
median 281.745 kg (the mean of the two middle values) and the largest 1,881.00 kg. 26 batches
have no sales. Only `roast_batch` rows changed from the previous digest, so the twelve stored
answers are byte for byte the same.

## The ontology (unit 3)

Measured on 2026-11-18 on the owner's Mac. `uv.lock` pins `pyshacl` 0.40.2 and `pyyaml` 6.0.3.

`pyshacl` 0.40.2 ships a `py.typed` marker and PyYAML 6.0.3 does not, so `types-PyYAML` supplies
its stubs. With the ontology passed as `ont_graph` and `inference="none"`, a shape with
`sh:targetClass sl:Product` reported a node typed only `sl:SingleLotProduct`, and the call left
the data graph as it was. `sh:closed`, `sh:pattern`, `sh:lessThan` on two `xsd:date` values,
`sh:equals` on a sequence path, `sh:zeroOrMorePath`, `sh:inversePath`, `sh:node`,
`sh:targetSubjectsOf` and `sh:sparql` with `GROUP BY` and `HAVING` worked as the SHACL
specification says. A SPARQL `SUM` over `xsd:decimal` shares 0.33, 0.33 and 0.34 compared equal
to 1. A plain string literal satisfies `sh:datatype xsd:string`. `rdflib` writes a `Decimal` as
`xsd:decimal` with its scale kept, an `int` as `xsd:integer` and a `date` as `xsd:date`. A
malformed shape (`sh:minCount "many"`) raises `pyshacl.errors.ConstraintLoadError`, a subclass
of `pyshacl.errors.ReportableRuntimeError`, as do `ShapeLoadError` and `ValidationFailure`.

`yaml.safe_load` keeps the last of two equal keys and says nothing: with `sl:weightKg` written
twice in `mapping.yaml`, the command printed four `ok` lines, so the reader now uses a loader
that refuses the second one. `rdflib` builds a literal whose text does not fit its datatype,
such as `"SL28"^^xsd:integer`, and logs a Python traceback for each one: a mapping that put
`lot.variety` under `sl:altitudeMetres` printed 600 of them for the first 5 orders. The mapping
check now refuses that mapping before the export runs.

For the seeds 20240101, 1, 7 and 99, every rule the data shapes state held on the generated
rows, checked in plain Python: dates in order, shares summing to 1, one component for a one-lot
batch and two to four for a blend, lots from the product's region, no batch oversold, farms in
the lot's cooperative, the code formats and the positive amounts. The SHACL features `sh:xone`,
`sh:uniqueLang`, `sh:languageIn`, `sh:in` and `sh:or` were not probed in a failing case before
the fault tables of the shapes tests.

The command reports 442 triples for the four taxonomies and 360 for `ontology.ttl`. The mapping
holds 14 classes and 50 properties and names 63 distinct Postgres columns. The default seed's
whole dataset exports to 666,094 triples in 6.2 s, and with the 442 taxonomy triples the data
graph holds 666,536. The first 200 orders with the rows they name give a data graph of 17,767
triples. Unit 5 added `sl:margin`, and on 2026-12-17 the command reported 366 triples for
`ontology.ttl` and a mapping of 14 classes and 51 properties that still names 63 columns.

`python -m semantic_lab.commands.ontology` took 4.43 s of wall time for all four checks on the
first 200 orders. With `--full` it took 116.28 s on the 666,536 triples and conformed. The test
that validates the first 200 orders took 2.94 s. The plan's estimate of 16 s for a full
validation came from a probe with five shapes (16.37 s on 664,730 triples) and does not hold for
the real shapes, which take about two minutes. No test runs `--full`. The `full` job of CI runs
it on every pull request. Run by hand on 2026-11-19 on `main` at `f58fbf8`, it conformed on the
666,536 triples.

Measured on the branch `retro-guards` in three sittings: on 2026-11-19 before the rule about an
order line's amount existed, in the night of 2026-11-19 to 2026-11-20 with drafts of that rule
in the working tree, and on 2026-11-22 with the rule as committed. Each figure says which:

- `python -m tests.support.mutate_shapes` removes each rule of the data shapes in turn. On
  2026-11-22 there were 314 rules, a fault of `tests/support/data_faults.py` noticed every one,
  and the run took 11 minutes 40 seconds of wall time on ten cores. Twelve of the rules are a
  shape's `sh:closed`, which leaves together with its `sh:ignoredProperties`, because pyshacl
  refuses the second without the first. On 2026-11-19 the 313 rules took 8 minutes 38 seconds.
  The fault sample keeps all 40 products and the amount rule runs once for each, so one
  validation of that sample takes 0.50 s where it took 0.31 s.
- Exchanging the Postgres targets of two properties gives 1,225 mappings. On 2026-11-22 the
  mapping check refuses 1,191 of them, the export refuses 5, and the data shapes report 26, all
  of them already on three orders. No check notices the other 3: `city` with `country`,
  `destinationPort` with `originPort`, and `pricePerKg` with `weightKg`. On 2026-11-19 the data
  shapes reported 24, one of them only on the first 200 orders, and 5 went unnoticed: those
  three, `amount` with `unitPrice`, and `bags` with `lineNo`.
- Removing any one of the 136 lines of `mapping.yaml` that hold content is refused: 134 times by
  the reader and twice by the mapping check. Writing any one of them twice is refused by the
  reader all 136 times.
- The figures of the two points above for 2026-11-22 came from scratch scripts that were not
  kept, and the mutation test of that day tried a sample of three orders before the first 200.
  On 2026-11-30 `python -m tests.support.mutate_mapping` gave the same counts on the first 200
  orders alone, the sample the ontology command exports: 1,191, 5, 26 and 3 for the swaps, 134
  and 2 for the deleted lines, 136 for the repeated ones. It used 97 s of processor time. The
  mutation test now tries those 200 orders and no other sample, and its file took 92 s and
  100 s on one core in two runs that day, on a machine doing other work, where it took 31 s.
  The offline suite, run on ten cores one time after the other while the machine did other
  work, took 54 s with the change and 30 s without it. On a GitHub runner with four workers
  the suite took 172 s with the change and 81 s without it.
- pyshacl runs a SPARQL rule once for each focus node of its shape, and rdflib parses the
  rule's text again each time. The figures up to the two variants are from the night of
  2026-11-19 to 2026-11-20, with a draft of the amount rule on `shape:OrderLine`, whose focus
  nodes are the 60,000 order lines. Under a profiler, the 891 such queries of the first 200
  orders spent 12.2 of their 14.5 seconds in the parser. The data shapes took 7.1 s on the first
  200 orders against 2.3 s without the rule, 82.5 s on the first 3,000 against 17.5 s, and
  `--full` took 14 minutes 32 seconds while the mutation tool ran beside it: that placement was
  never timed alone. Two variants were timed alone the same night, each as the only shape over
  the 666,094 exported triples and in an earlier wording of the rule: hung from `shape:Order`,
  reaching the lines through `sl:lineOf`, the rule took 144.9 s for the 20,000 orders, and hung
  from `shape:Product`, reaching them through `sl:sells`, it took 11.3 s for the 40 products.
  Each named the line of an amount raised by a cent. The rule hangs from the products. With it
  there, on 2026-11-22, the data shapes took 2.4 s on the first 200 orders and 17.8 s on the
  first 3,000, and `--full` conformed in 2 minutes 2 seconds.

## The SQL baseline (before unit 6)

Measured on 2026-12-09 on the owner's Mac, against the test stack with the default seed loaded,
through Ollama with temperature 0, `num_ctx` 8192 and `num_predict` 5500. Unless an entry names
another source, a figure here is printed by `python -m tests.support.sql_baseline` or read from
the runs it wrote: `questions/baseline/2026-12-09-fenced.jsonl` and
`questions/baseline/2026-12-09-json.jsonl`, 72 runs each, for three models, the eight
development questions and the seeds 7, 8 and 9. A model gets the schema, the 70 concepts and one
question, answers with one query and sees no error.

A question counts for a model when its answer was right with every seed:

| Model | `--reply fenced` | `--reply json` | Median seconds for one answer, fenced |
|---|---|---|---|
| `qwen2.5-coder:3b` | 1 of 8 | 1 of 8 | 3.3 |
| `qwen2.5-coder:7b` | 1 of 8 | 0 of 8 | 5.1 |
| `gemma4:latest` | 3 of 8 | 2 of 8 | 42.8 |

The tool now asks the 18 development questions of `questions/dev.toml`, the eight of that day,
six path questions and the four development questions of unit 5, so a new run is no
like-for-like repeat of the runs in `questions/baseline/`.

The 72 fenced runs took 21 minutes of model time and the 72 JSON runs 18. The longest prompt
was 2,160 tokens for the qwen models and 2,434 for `gemma4`, and the longest answer 2,656
tokens, with `gemma4`'s reasoning counted in it.

- The fenced runs by outcome: `qwen2.5-coder:3b` had 3 correct, 18 that Postgres refused and 3
  with wrong rows, `qwen2.5-coder:7b` 3, 15 and 6, and `gemma4` 9, 1 and 14. Of the 33 refused
  queries of the two qwen models, 24 named a column that does not exist, 6 were syntax errors
  and 3 named a table that does not exist.
- Every model answered the orders of 2024 by customer segment, a join of two tables. `gemma4`
  also answered the revenue by quarter and the organic lots.
- A seed is no second sample at temperature 0. Both qwen models wrote the same query for the
  three seeds on every question, in both reply forms. `gemma4` wrote more than one query on 3
  questions with fenced replies and on 1 with JSON replies, and no question of any model was
  right with one seed and wrong with another.
- The reply form changed two verdicts. With JSON replies `qwen2.5-coder:7b` left the join to
  `customer` out of the orders by segment (`column "segment" does not exist`), and `gemma4`
  wrote `strftime`, which Postgres does not have, in the organic lots.
- Organic lots of 2025: `qwen2.5-coder:7b` answered 11 where the stored answer is 96. Its query
  compares the harvest date with `BETWEEN cc.valid_from AND cc.valid_until`, and a certification
  with no end date has a null there. A query run by hand in `psql` that day, not kept, counted 6
  of the 7 organic certifications with no end date, and the same query with that one comparison
  made to accept a null returned 96. `qwen2.5-coder:3b` answered 45.
- Margin by process: `gemma4` had washed right to the cent (2,866,710.16) and honey at
  544,752.30 where the stored answer is 2,074,016.06. It kept the lots whose process is one of
  the three named, so the lots of the three honey grades and of anaerobic natural fell out.
- Revenue by country: `gemma4` joined a cooperative's region and stopped there, so it returned
  15 regions where the stored answer has 6 countries.
- Kilograms of fruity coffees: with seed 8 `gemma4` answered 204,871.5 kg where the stored
  answer is 168,996. Its query joins `product_flavour` to the order lines, so a line counts once
  for each of its product's fruity notes. That is the fan-out
  `test_the_fruity_question_counts_each_line_once` holds the reference query against.
- Top customers by kilograms: `gemma4` kept only products of the category `category.coffee`,
  which is no concept, and returned no rows. `qwen2.5-coder:7b` had the five customers in the
  right order with their kilograms multiplied by 1,000.
- Revenue by continent: with seeds 7 and 8 `gemma4` summed the weight times the price of the
  lots harvested in 2025 and grouped them by country, which gives 6 rows that are neither the
  revenue nor the continents.

Three figures of that day came from scratch scripts that were not kept, before the tool was in
the repository:

- With `num_predict` at 2,048, `gemma4` ended 4 of 24 fenced runs with `done_reason` `length`
  and no query, in the middle of its reasoning. With 5,500 none of the 144 runs above ended that
  way.
- An earlier run sent each question three times in a row with seed 7 and JSON replies. In it
  `qwen2.5-coder:7b` answered the orders by segment correctly, where the JSON runs above have it
  wrong with every seed. The two runs differ in the order of the questions, in a warm-up request and in
  the cap on the answer's length, and which of the three made the difference was not isolated.
- In that earlier run the first request to each model took 10.0, 19.0 and 45.4 seconds against
  3.3, 5.7 and 37 for the same prompt afterwards, which is the time to load the model. The tool
  now sends one request that is not timed before the first question.

The tool reads a result through a server-side cursor, whose `DECLARE` takes nothing but a query.
That grammar is what refuses a `delete`, an `update`, a `create table` and a `commit`: each is
a syntax error, on a read-only connection and on a plain one alike. psycopg 3.3.9 sends the
`DECLARE` as one prepared statement, and Postgres 17.12 refuses a prepared statement that holds
two commands, so `select 1; commit; create table mine (n integer)` is refused with no table
made and nothing leaves the transaction. The read-only transaction is what refuses a write the
grammar lets through: `select lo_create(0)` makes a large object on a plain connection, and on
the tool's connection it is refused with `ReadOnlySqlTransaction`.
`tests/support/test_sql_baseline_db.py` holds each of these, and ten queries with a semicolon
in text, in a name or in a comment, which all run.

The read-only transaction is no sandbox. The test stack connects as the role its container was
created with, which is a superuser, and on 2026-12-10 the tool's own `run` returned the
container's host name for `select pg_read_file('/etc/hostname')` and the start of the role's
password hash for a query on `pg_authid` (called by hand, not kept). A model's query can read
whatever the server can, and its rows go into the file of runs. So the tool is for a throwaway
stack, and a file of runs is read before it is committed. The read-only role the design gives
`sql_query` belongs to unit 6.

The reading of a result stops at 201 rows, or at the row that takes it past 1,000,000
characters: `select * from order_line, lot` is cut at 201 rows, and
`select repeat('x', 400000) from generate_series(1, 300)` at 3. Before the second limit, 201
rows of a million characters each came back in 1.5 seconds with the process at 459 MB (a script
run by hand, not kept). One row can still be as large as Postgres lets a row be.

A number no float can hold comes back as its text and is scored wrong: an infinite numeric, a
NaN, and `10::numeric ^ 5000`, which as a whole number has more digits than the 4,300 Python
agrees to print. Before 2026-12-14 each of these stopped the whole run with a traceback. A
query that ends its own connection, `select pg_terminate_backend(pg_backend_pid())`, is the
`sql_error` of its run, and the tool then names the run and exits 1, because every later query
would fail on the closed connection and be counted against its model.

On 2026-12-15 the tool was run as a process against the test stack, once with
`qwen2.5-coder:3b` and several times with a scripted server in the place of Ollama. The server
and the scripts around it were not kept, and `.claude/skills/verify/SKILL.md` says how to
build them again. The real model wrote the same 24 queries as on 2026-12-09, with the same
outcome, rows and detail on every line. Seven things the runs showed were changed that day.
The last model of a run stayed in Ollama's memory after the tool ended, and now each model is
asked to leave when its questions are asked. An interrupt printed a traceback of 80 lines and
no summary, and now prints one line and the summary. The summary of a run that lost its
connection read like that of a whole run, and now the line of a model whose runs were cut
short is marked so. A run that asked no model left an empty `--out` file that the next run
refused, and now leaves none. An answer from Ollama that was JSON and no object stopped the
run with a traceback, and is now the `model_error` of its run. A model named twice became one
line of the summary with twice the runs, and is now refused before anything is asked. An
`--out` path that is a folder was refused with the words `a run never adds to a file`, and the
message now reads `a run writes a new file only`.

The scripted queries were run again after those changes, in both reply forms: a second
statement, `lo_create`, an infinite numeric, `10::numeric ^ 5000`, 120 million characters, a
cross join, a semicolon in text and half a surrogate pair. Afterwards Postgres held no table
`mine`, no large object and no session of the tool, and every one of the 48 lines written is
strict JSON. An interrupt sent while `select pg_sleep(20)` was running in Postgres ended the
tool in 0.2 seconds with exit 1, its one line and the summary. The request to unload the model
was sent and no session was left. On 2026-12-16 the `--out` file was taken away while such a
query slept and the tool was then interrupted: it printed `out: FileNotFoundError` in the place
of the summary. Now a file that is gone is left gone, and the summary is printed.

Until 2026-12-10 the tool also looked for a second statement itself, with a regular expression,
before the query reached Postgres. It was wrong both ways: it refused the one statement
`select E'it\'s; fine'`, and it let `select 1 as a$b$ ; commit; create table mine (n integer); -- $b$`
through, where Postgres reads `a$b$` as a name and three statements. Postgres refused that one
all the same, as the test above shows, so the expression was removed and Postgres alone decides.

The runs in `questions/baseline/` were written on 2026-12-09, before that change and before the
scorer learned to pair rows that a tolerance makes alike. None of the 144 runs was refused by
the expression. Scoring their rows again on 2026-12-10 gave every one of the 74 runs that have
rows the outcome it records (a script run by hand, not kept), and the other 70 are errors from
Postgres.

## The graph (unit 4)

Measured on 2026-12-16 on the same Mac, on the test stack (`semantic-lab-test`), never the
development stack, with the default seed, `neo4j:2026.10.2-community` and driver 6.4.1. The stack
was started with `docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d`
and the seed command ran once against it. The load average read 5.4 to 6.2 during the runs, so
the times include some waiting for a CPU. Unless an entry names another source, a figure here is
printed by `python -m semantic_lab.commands.graph` or read with `graph.query.read` in a short script
that was not kept.

- Rebuild time: `time uv run --env-file tests/stack.env python -m semantic_lab.commands.graph`
  took 7.09 s of wall time (2.21 s of user time) on the empty graph. Three more runs over the
  full graph, timed with `/usr/bin/time -p`, took 6.47 s, 4.95 s and 4.54 s. Each time covers
  reading the files, reading the rows back from Postgres, the constraints and the load.
- The graph holds 24,239 nodes and 90,879 relationships: `MATCH (n) RETURN count(n)` and
  `MATCH ()-[r]->() RETURN count(r)` gave those figures after the fourth rebuild. The command
  prints a node once under each of its labels, so its 13 label counts add up to 24,279, because
  the 10 blends and the 30 single-lot products are also products. The first run printed `Concept`
  70, `Cooperative` 15, `Certification` 12, `Farm` 120, `Shipment` 80, `Lot` 600, `Product` 40
  (`Blend` 10, `SingleLotProduct` 30), `RoastBatch` 3,000, `Customer` 300, `Order` 20,000 and
  `QualityIncident` 2. The relationships by type: `AFFECTS` 2, `BATCH_OF` 3,000, `BROADER` 58,
  `CATEGORY` 40, `CONTAINS` 60,000, `FLAVOUR_NOTE` 81, `HARVESTED_FROM` 1,194, `HELD_BY` 12,
  `IN_REGION` 15, `MEMBER_OF` 120, `ORIGIN_REGION` 30, `PLACED_BY` 20,000, `PROCESS` 600,
  `PRODUCED_BY` 600, `ROASTED_FROM` 4,527 and `SHIPPED_IN` 600. `tests/graph/test_project_db.py`
  pins every one of them.
- Memory: `docker stats --no-stream` right after the first load showed Neo4j at 1.507 GiB,
  Postgres at 37.19 MiB and Cube at 93.97 MiB. After three more rebuilds Neo4j stood at 1.705 GiB
  and Postgres at 39.58 MiB. Neo4j was at 1.29 GiB with no data in the Memory section above.
- `SHOW CONSTRAINTS` listed 10 constraints, all `NODE_PROPERTY_UNIQUENESS`.
- A rebuild over a graph that cannot take a constraint: with `farm_code` dropped by hand and two
  `Farm` nodes with the code `F-DUP` created, the command exited 1 with
  `graph: DatabaseError: {neo4j_code: Neo.DatabaseError.Schema.ConstraintCreationFailed} ...`
  and the next run exited 0 once the two nodes were deleted. The constraints come before the
  delete, so the failed run stopped before the load began, and the duplicates stay until someone
  removes them. No test holds this case, and the steps were run by hand.
- `python -m semantic_lab.commands.questions` printed 21 `ok` lines in 1.98 s of wall time, the
  nine path questions with their Cypher included. `python -m semantic_lab.commands.ontology`
  took 4.13 s, and its mapping line read `14 classes, 50 properties, 63 columns, 12 labels, 15
  relationship types`. Each of the 64 entries of `mapping.yaml` has a `neo4j` target. With
  `--full` the command took 1 minute 58.19 s of wall time on the branch `unit-4-graph` and its
  data line read `666536 triples from 20000 orders`.
- The mutation tool, `python -m tests.support.mutate_mapping`, took 87.03 s of processor time
  (1 minute 27.83 s of wall time) and printed the same swap counts as on 2026-11-30: 1,191 refused
  by the mapping check, 5 by the export, 26 by the data shapes and 3 unnoticed (`city` with
  `country`, `destinationPort` with `originPort`, `pricePerKg` with `weightKg`). The Neo4j lines
  raised the number of lines of the file to 200, and the tool printed `200 lines deleted: 198 by
  the reader, 2 by the mapping check` and `200 lines repeated: 200 by the reader`, where the 136
  lines of 2026-11-30 gave 134 and 2 and 136. No swap of two Neo4j targets was tried: the tool
  swaps the Postgres targets only.

Facts about the server that the design had left open. They come from a spike on 2026-12-15 and
2026-12-16 whose scripts were not kept, and each entry says what holds it now:

- A uniqueness constraint, `CREATE CONSTRAINT lot_code IF NOT EXISTS FOR (n:Lot) REQUIRE n.code
  IS UNIQUE`, works on Community. The test `test_the_constraints_are_exactly_the_ten` holds the
  ten the rebuild makes. A uniqueness constraint over two properties also worked, and no test
  holds that.
- An existence constraint (`IS NOT NULL`) and a type constraint (`IS :: STRING`) are refused on
  Community with a `DatabaseError`, code `Neo.DatabaseError.Schema.ConstraintCreationFailed`. A
  node key was not measured cleanly. No test holds these.
- A constraint and a data write cannot share a transaction: the server answers
  `Neo.ClientError.Transaction.ForbiddenDueToTransactionType`. No test tries it. The rebuild makes
  each constraint in a transaction of its own because of it.
- A unit subquery keeps its outer row when its `MATCH` finds nothing, and a plain `MATCH` after
  `UNWIND` drops the row. The load writes each reference as `CALL (n, row) { MATCH ... CREATE ... }`,
  and `test_a_value_that_is_none_leaves_out_its_relationship_or_property` holds that a product
  with no origin region is still a node. The older `CALL { WITH n, row ... }` works with a
  deprecation warning.
- The driver refuses a `Decimal` parameter with `ValueError`, bare or inside a map. No test sends
  one. `test_no_row_holds_a_decimal_or_a_value_the_driver_cannot_take` holds that no row of the
  load carries one, and `test_the_amounts_of_2025_sum_to_the_figure_of_postgres` holds the sum of
  60,000 amounts held as floats against 9,613,814.74 to within half a cent.
- The driver takes a `datetime.date`, which Neo4j stores as a `DATE`, and returns a
  `neo4j.time.Date`, whose `to_native()` gives a `datetime.date` back.
  `test_a_date_becomes_a_native_date` and `test_lot_0417_holds_the_values_and_the_ends_of_its_row`
  hold both directions.
- `session.execute_read` with `unit_of_work(timeout=2)` stopped a cartesian product after about 3
  s with `Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration` and left no query
  running. `test_a_query_that_never_ends_is_stopped_by_the_timeout` holds that `read` stops a
  query that never ends. `Session.run(query, parameters, timeout=2)` sets no timeout, because the
  keyword becomes a query parameter, and no test holds that.
- Without the constraints the same load took 484 s in the spike, of which `CONTAINS` took 478 s,
  against 2.8 to 6.9 s over six runs with them. The constraint's index is what makes the `MATCH` on
  `code` fast. That figure came from a script that is not in the repository, and the rebuild has
  not been run without the constraints since.

## The semantic layer (unit 5)

Measured on 2026-12-17 on the same Mac, on the test stack (`semantic-lab-test`), never the
development stack, with the default seed, `cubejs/cube:v1.8.26` and `postgres:17.12`. The stack
was started with `docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d`,
the smoke command printed three `ok` lines on its first run, with the cube line
`10 cubes, 4 views`, and then the seed command and the graph command ran once each. The load
average read 4.3 to 4.5 before the runs. Unless an entry names another source, a figure here is
printed by the command the entry names.

- `/usr/bin/time -p uv run --env-file tests/stack.env python -m semantic_lab.commands.questions`
  printed 27 `ok` lines and exited 0 in 3.18 s of wall time (0.48 s of user time), on a Cube
  that had answered no query since it started. A second run right after took 1.22 s.
  The 21 questions of unit 4 took 1.98 s, with no Cube query among them.
- Memory: `docker stats --no-stream` right after the first `questions` run showed Cube at
  194.9 MiB, Postgres at 42.73 MiB and Neo4j at 1.543 GiB. After the second run Cube stood at
  199.1 MiB. The spike before this unit saw Cube at 132.8 MiB with a throwaway model, and the
  graph's reading of 2026-12-16 had it at 93.97 MiB with the one `healthcheck` cube.
- `/usr/bin/time -p uv run python -m semantic_lab.commands.ontology` took 4.22 s of wall time
  while the mutation tool below ran beside it. Its lines read `442 triples`, `366 triples`,
  `14 classes, 51 properties, 63 columns, 12 labels, 15 relationship types, 41 cube members`
  and `17767 triples from the first 200 orders`. `mapping.yaml` has 65 entries, and each has a
  `postgres`, a `neo4j` and a `cube` key. 21 entries list Cube members and 44 say `cube: none`.
  `sl:sells` and `sl:margin` say `neo4j: none`, and `sl:margin` alone says `postgres: none`.
- The mutation tool, `/usr/bin/time -p uv run python -m tests.support.mutate_mapping`, took
  92.57 s of wall time (91.50 s of user time) and printed `1275 swaps of two properties: 1241 by
  the mapping check, 5 by the export, 26 by the data shapes, 3 unnoticed`, with the same three
  unnoticed as before (`city` with `country`, `destinationPort` with `originPort`, `pricePerKg`
  with `weightKg`). The 50 swaps more than on 2026-12-16 are those of `sl:margin` with each other
  property, and the mapping check refuses 50 more. It printed `268 lines deleted: 266 by the
  reader, 2 by the mapping check` and `268 lines repeated: 268 by the reader`. The 68 lines more
  than the 200 of 2026-12-16 are the 65 `cube` lines and the other three lines of the entry of
  `sl:margin`. The tool still swaps the Postgres targets only, so no swap of two Cube targets
  was tried.

The SQL Cube compiles for the Cube query of `hierarchy-kg-fruity-2025` came from
`/cubejs-api/v1/sql`, read by a scratch script that signed its token with
`semantic_lab.semantic.token` and was not kept. This is its core, with the long aliases and the
date filter cut:

```sql
SELECT sum("order_lines_key_order_lines".kg) "order_lines__kg"
FROM (SELECT DISTINCT "order_lines_key_order_lines".order_code || '/' || "order_lines_key_order_lines".line_no "order_lines__id"
  FROM order_line AS "order_lines_key_order_lines"
  LEFT JOIN sales_order AS "order_lines_key_orders" ON ...
  LEFT JOIN product AS "order_lines_key_products" ON ...
  LEFT JOIN (select note.product_code, closure.ancestor_key as flavour_key, ...) AS "order_lines_key_product_flavours"
    ON "order_lines_key_products".code = "order_lines_key_product_flavours".product_code
  WHERE ... AND ("order_lines_key_product_flavours".flavour_key = $3)) AS "keys"
LEFT JOIN order_line AS "order_lines_key_order_lines"
  ON "keys"."order_lines__id" = "order_lines_key_order_lines".order_code || '/' || "order_lines_key_order_lines".line_no
```

The join to the flavours is one to many, so Cube first collects the distinct primary keys of
the order lines that pass the filter and then sums the kilograms of those lines, joined back by
the key. A line whose product has two fruity notes comes out of the inner join twice and stands
in `keys` once. The count is right because the measures sit on `order_lines`, whose key is
unique. The parameter `$3` was `flavour.fruity`, and the year's ends went in as
`2025-01-01T00:00:00.000Z` and `2025-12-31T23:59:59.999Z`. Cube added `LIMIT 10000` to a query
that named no limit.
`test_a_flavour_filter_takes_every_note_under_it_and_counts_each_line_once` in
`tests/semantic/test_model_db.py` holds the result: 168,996 kg over 18,646 lines.

The plan of unit 5 took the facts below from a spike on 2026-12-17. The spike ran under a
project name of its own (`semantic-lab-spike5`, ports 5442 and 4002) with a throwaway model,
and its scripts were not kept. Each entry says what holds it now:

- `/cubejs-api/v1/meta` lists cubes and views in one `cubes` array, each with the `type` `cube`
  or `view`. `test_cube_compiles_the_cubes_and_the_views_the_reader_found` in
  `tests/semantic/test_model_db.py` holds it.
- A view member is named `<view>.<name>`, carries the `meta` of the cube member it includes and
  names that member in `aliasMember`, so `meta.iri` is written once, on the cube.
  `test_every_view_member_names_the_cube_member_the_reader_says_with_its_iri` holds it.
- A primary-key dimension is absent from `/meta`.
  `test_every_cube_member_cube_shows_is_the_readers_and_only_the_primary_keys_are_hidden`
  holds it. A query that names one is refused with `You requested hidden member`, and no test
  holds that. On 2026-12-17 a scratch script that was not kept saw Cube refuse
  `{"dimensions": ["lots.code"]}` with HTTP 500 and that message, where a query that names no
  cube is HTTP 400. The client turns only HTTP 400 into `QueryError`, so the `questions` command
  would end its run on such a query where it gives a refused query its own `ERROR` line. A view
  that includes the key under an alias shows it and can be queried by it: `origin_sales.lot` is
  `lots.code`, and the Cube query of `mixed-revenue-of-recalled-lots` groups by it in
  `test_the_stored_answers_match_the_seeded_database_the_graph_and_cube` in
  `tests/commands/test_questions_db.py`.
- Cube returns `meta` as written and expands no prefix. The model writes every IRI in full, so
  no test sends a prefix, and the spike's script was not kept.
- Every question in the spike's table of answers now has a reference Cube query on the real
  model, and `test_the_stored_answers_match_the_seeded_database_the_graph_and_cube` holds that
  each gives its stored answer: the quarter as a string dimension, the orders by segment, the
  top five customers, the organic lots, the fruity kilograms, the revenue by country and by
  continent, the margin by process, the honey kilograms and the average order value. Three tests of
  `tests/semantic/test_model_db.py` also hold the three rules straight through `Cube.load`:
  96 organic lots of 2025 and 118 that are not, the fruity kilograms over 18,646 lines, and the
  honey kilograms of 2024.
- A number arrives as text with every digit Postgres gave, a boolean as a JSON boolean, and a
  time dimension with a granularity as `'2025-01-01T00:00:00.000'`. The reply's `annotation`
  gives each member's `type`. With a fake Cube,
  `test_a_number_member_becomes_a_decimal_with_the_digits_of_its_text` and
  `test_a_null_a_boolean_a_string_and_a_time_stay_as_they_are` in
  `tests/semantic/test_client.py` hold how the client reads each form. Against Cube,
  `test_load_gives_the_count_of_the_orders_as_a_decimal` holds a count read as a `Decimal`
  through its annotation, and `test_a_lot_is_organic_at_harvest_when_a_certification_covers_the_date`
  holds a boolean. No test asks the real Cube for a granularity, and no reference query uses one.
- The stored answer of the honey question is 80,339.583 and Cube's sum is 80,339.5825.
  `test_a_process_filter_takes_its_grades_and_sales_are_attributed_by_share` rounds Cube's sum
  half up to three places and compares it with the stored answer, and
  `test_from_cube_rounds_half_up_to_the_columns_places` in `tests/evals/test_reference.py`
  holds the rounding of `80339.58250` to `80339.583`. The margin of 5e-12 by which the scorer's
  float comparison let the sum through came from the spike's script and is not kept.
- A query Cube refuses is HTTP 400 with `{"error": ...}`:
  `test_a_query_that_names_no_cube_is_refused` in `tests/semantic/test_client_db.py` holds it.
  A wrong token is HTTP 403: `test_a_token_signed_with_another_secret_is_refused_with_http_403`
  holds it. No token is HTTP 403 as well: on 2026-12-17 the scratch script that asked for
  `lots.code` saw it with `Authorization header isn't set`, and no test holds it. A model that
  does not compile leaves `/readyz` at 200 and makes `/meta` and `/load` answer HTTP 500 with
  "Compile errors". The tests of `tests/semantic/test_client.py` hold how the client reads such
  a 500, and no test breaks the real model.
- A query that ran 12 s came back as HTTP 200 with `{"error": "Continue wait"}` after 13.8 s,
  and the same request sent again returned the rows. With a fake Cube,
  `test_continue_wait_is_asked_again_with_a_fresh_token_and_the_later_rows_come_back` and
  `test_a_cube_that_never_stops_saying_continue_wait_raises_once_the_timeout_has_passed` hold
  that `load` asks again. The 13.8 s is not kept, and no test makes the real Cube wait.
- In production mode Cube does not read a changed model file. A restart of the container does,
  and `/readyz` answered 200 within 2 s of it. Not kept.
- Cube caches a result. After a row was added to `sales_order`, the same count query still gave
  the old number 12 s later and the new one at the next reading, about 25 s after the write. A
  query that had never run saw the new row at once. `renewQuery` inside the query is refused.
  Not kept: a test would have to wait out a window that was read once, so `AGENTS.md` tells a
  person to wait or to restart Cube after a reseed instead.
- The Cube container stood at 132.8 MiB with the spike's model. The reading above replaces it.

Two things no test and no data hold, as read on 2026-12-17:

- The default seed has no lot harvested on the first or the last day of an organic
  certification, so the answers stay the same if either end of the rule is read as exclusive.
  The open end is held: 98 lots of 2024 and 85 of 2025 are organic only through a certification
  with no end date. A scratch script over `generate` with the default seed gave these figures
  and was not kept.
- The Cube check of the mapping judges a member's kind against its term's kind, so a member
  tagged and listed under a wrong term of a fitting kind passes: `orders.value` tagged and
  listed under `sl:kg` in place of `sl:amount` would pass.
