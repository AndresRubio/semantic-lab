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

On 2026-11-16 a test asked `qwen2.5-coder:7b` through `/api/chat` (Ollama 0.40.16, temperature
0, seed 7) for "Revenue by origin country for 2025, by quarter." with the `cube_query` tool
passed in `tools`. It failed on all three runs with the same reply. The model put its call in
`message.content` as JSON text and left `message.tool_calls` empty:

```json
{"role": "assistant", "content": "{\"name\": \"cube_query\", \"arguments\": {\"dimensions\": [\"origin_country\"], \"measures\": [\"revenue\"], \"time\": {\"dimension\": \"quarter\", \"granularity\": \"quarter\", \"date_range\": [\"2025\"]}}}"}
```

That test, `tests/agent/test_tool_call_model.py`, is gone. Unit 6 takes the call through
Ollama's structured output, so a reply is read from `message.content` whatever the model does
with `tool_calls`: see "The agent (unit 6)" for what that cost and gained.
`tests/agent/test_ollama_model.py` replaces it. It asks the model named in the settings,
`qwen2.5-coder:7b` on the test stack, for the first call of `metric-revenue-by-quarter-2025`
with the specs of `cube_meta`, `cube_query` and `final_answer`, and requires a call to one of
the three, a reply that was not cut short and a successful unload. On 2026-12-19, with Ollama
0.40.24, `uv run --env-file tests/stack.env pytest -m model -q` printed `1 passed, 2270
deselected in 8.89s`.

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
is `d4b020b427e542f509e431c8f5e9e5e7f9e28a8606ff5e03c67ea3665f824329`. It is the same under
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

Lots cover the green coffee their batches take (2026-12-27). Every lot draws a weight of 600 to
3,000 kg before anything is roasted. A batch roasts its output times its share from each of its
lots, and a roasted kilo takes 1 / `ROAST_YIELD` kilos of green coffee, about 1.18 kg at the
yield of 0.85 in `seed/batches.py` that the cost of a batch already used. A lot whose drawn
weight is less than the green coffee its batches took was a larger lot: what they took plus an
unused remainder of 2 to 20 percent of that, rounded up to the cent. A lot whose drawn weight
covers its batches keeps it. Read from `generate(taxonomy, DEFAULT_SEED)`, no lot gives more
green coffee than it weighs, where 215 of 600 did before the change (223 with seed 7 and 214
with seed 99). Counted in roasted kilos with no loss, 198 lots gave more than they weighed. The
worst in proportion was `L-0358`, 838.98 kg for 8,314.07 kg roasted, and it now weighs
10,465.95 kg. The worst in kilos was `L-0391`, short by 10,662.15 kg of green coffee. Across the
600 lots the smallest `weight_kg` is still 600.15 kg, the median went from 1,855.64 kg to
2,322.645 kg (the mean of the two middle values), the largest from 2,997.64 kg to 13,364.03 kg
and the total from 1,085,299.70 kg to 1,692,928.60 kg. Only the `weight_kg` of those 215 `lot`
rows changed from the previous digest, so the one stored answer that changed is
`metric-organic-weight-2024.json`. The figures were read with a script that was not kept.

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

The text of `metric-organic-lots-2025` was reworded on 2026-12-17, so a new run's prompt for
that question differs from the one of the 2026-12-09 record: 2,125 tokens for the qwen models
against 2,115. On 2026-12-19 `python -m tests.support.sql_baseline --reply fenced` ran
`qwen2.5-coder:3b` against the test stack for the 18 development questions and the seeds 7, 8
and 9. Of the 24 lines it wrote for the eight questions of the record, 21 have the same query
and the same outcome as the record. The other 3 are the lines of the reworded question: the same
outcome (`wrong_rows`, one row against one stored) and another query. The file of that run was
not kept. The files in `questions/baseline/` are dated records and nothing rewrites them.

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

The read-only transaction is no sandbox. Until 2026-12-19 the tool connected as the role its
container was created with, which is a superuser on the test stack, and on 2026-12-10 the tool's
own `run` returned the container's host name for `select pg_read_file('/etc/hostname')` and the
start of the role's password hash for a query on `pg_authid` (called by hand, not kept). A
model's query could read whatever the server can, and its rows go into the file of runs. Since
2026-12-19 the tool reads through `agent.tools.sql` and connects as the reader role of unit 6,
which `pg_authid` and `pg_read_file` refuse: see "The agent (unit 6)". The tool still runs
against a throwaway stack, and a file of runs is read before it is committed, because that
role reads the 17 tables whole.

The moves of that day changed what the tool cuts. The paragraphs below describe the tool of
2026-12-09 to 2026-12-16, which stopped a result at 201 rows or 1,000,000 characters. Through
`agent.tools.sql` a result is cut at 200 rows or 6,000 characters, one budget of 30 seconds
covers the whole read, and a cut result is the outcome `wrong_rows` with no rows in the run's
line, where the old tool kept the 201 rows when only the row cap had been reached.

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
  query that never ends. Neo4j's text for that code asks the client to retry the operation in a
  new transaction, so since 2026-12-19 `read` gives `the query ran past <timeout> s` in its
  place, and the same test holds that text. `Session.run(query, parameters, timeout=2)` sets no
  timeout, because the keyword becomes a query parameter, and no test holds that.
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

## The agent (unit 6)

Measured on 2026-12-19 on the same Mac, with Ollama 0.40.24, on the test stack
(`semantic-lab-test`), never the development stack, with the default seed, the graph rebuilt and
`python -m semantic_lab.commands.questions` printing `ok` for every question. Nothing else ran
on the models: `ollama ps` listed none before each run of eight.

Each of the sixteen runs was one command of this form, with the model, the profile, the
question's `columns` from `questions/dev.toml` and the question's `text` from the same file:

```bash
uv run --env-file tests/stack.env python -m semantic_lab.commands.ask --model MODEL --profile PROFILE --columns COLUMNS --trace TRACE "TEXT"
```

The outcome, the steps and the seconds are the `end` line of the trace, and the largest prompt is
the largest `prompt_tokens` of its `call` lines. The judging passed the rows of the `end` line to
`scorer.is_correct` with the question and its stored answer. The sixteen commands and the
judging ran from a scratch script that was not kept, so the form above is the record. The traces
stayed outside git. A search of the traces and of the printed output for every password, secret
and DSN of `tests/stack.env` found none. The model and the tools have the limits of the unit: 10
steps, temperature 0, seed 7, a window of 16,384 tokens and thinking off.

The description of the graph tool that the model reads was reworded after these runs, and it now
names SHOW, TERMINATE and the `\u` escape among what is refused, so the graph-profile runs saw
the earlier wording, which named only CALL and LOAD CSV.

| Model | Question | Profile | Outcome | Steps | Seconds | Largest prompt | The stored answer |
|---|---|---|---|---|---|---|---|
| `qwen2.5-coder:7b` | `metric-orders-by-segment-2024` | `sql` | answered | 3 | 16.0 | 1,438 | yes |
| `qwen2.5-coder:7b` | `metric-organic-lots-2025` | `sql` | `repeated_call` | 4 | 18.7 | 1,624 | no answer |
| `qwen2.5-coder:7b` | `metric-revenue-by-quarter-2025` | `cube` | answered | 3 | 22.4 | 1,961 | yes |
| `qwen2.5-coder:7b` | `metric-top-customers-kg-2025` | `cube` | answered | 4 | 20.6 | 2,014 | no |
| `qwen2.5-coder:7b` | `path-lots-shipped-with-lot-0417` | `graph` | answered | 3 | 9.4 | 917 | no |
| `qwen2.5-coder:7b` | `path-customers-of-lot-0417` | `graph` | answered | 3 | 9.0 | 920 | no |
| `qwen2.5-coder:7b` | `hierarchy-kg-fruity-2025` | `cube+taxonomy` | `repeated_call` | 5 | 23.7 | 2,336 | no answer |
| `qwen2.5-coder:7b` | `mixed-revenue-of-recalled-lots` | `full` | answered | 6 | 27.2 | 2,748 | no |
| `gemma4:latest` | `metric-orders-by-segment-2024` | `sql` | answered | 6 | 19.9 | 2,070 | yes |
| `gemma4:latest` | `metric-organic-lots-2025` | `sql` | answered | 3 | 8.9 | 1,757 | no |
| `gemma4:latest` | `metric-revenue-by-quarter-2025` | `cube` | answered | 3 | 11.3 | 2,089 | yes |
| `gemma4:latest` | `metric-top-customers-kg-2025` | `cube` | answered | 4 | 17.4 | 2,268 | yes |
| `gemma4:latest` | `path-lots-shipped-with-lot-0417` | `graph` | answered | 3 | 9.9 | 994 | yes |
| `gemma4:latest` | `path-customers-of-lot-0417` | `graph` | answered | 3 | 12.6 | 1,129 | yes |
| `gemma4:latest` | `hierarchy-kg-fruity-2025` | `cube+taxonomy` | `repeated_call` | 6 | 15.1 | 2,431 | no answer |
| `gemma4:latest` | `mixed-revenue-of-recalled-lots` | `full` | answered | 6 | 17.7 | 2,889 | no |

`qwen2.5-coder:7b` answered 6 of 8 and was right on 2. `gemma4:latest` answered 7 of 8 and was
right on 5. In the spike of 2026-12-18, `gemma4:latest` was right on 6 of the same 8 cases
through Ollama's `tools` and on 4 through the strict schema with its thinking on, and 5 with its
thinking off. The runs here use the schema and no thinking, with a longer system text and the
tool rules of decisions 5 and 7, so its 5 of 8 matches the spike's figure for that form and
stands one below the `tools` figure. One run of each case cannot tell a difference of one from
chance. The first run of each model includes loading it, 16.0 s and 19.9 s. `ollama ps` read
while each model was loaded gave `qwen2.5-coder:7b` at 5.5 GB and `gemma4:latest` at 3.3 GB, both
100% on the GPU with a context of 16,384.

What the traces show, read run by run:

- `gemma4:latest` found the right number for `hierarchy-kg-fruity-2025`, 168,996, and sent it as
  `[["168996"]]`. The tool refused the text, and the model sent the same call again and a third
  time, which ends the run. So the rule that keeps a text out of a numeric column turned a right
  query into no answer. No stored answer has such a text, and the model did not change the
  call when told to write the number without quotes. The reviewer tried two other wordings of
  that error from a scratch script that was not kept, one naming the corrected value and one
  handing over the corrected rows, and `gemma4:latest` sent the identical call three times under
  each. The rule changed after these runs, on 2026-12-21: see "After the review of unit 6".
- `gemma4:latest` on `mixed-revenue-of-recalled-lots` read the two recalled lots from the graph
  and then sent one Cube query with two `equals` filters on the same dimension, one lot each.
  Cube returned no rows and the model answered `[]`. Its first Cube query had named a member of
  `quality_incident`, which the views do not list, and the tool said so in one line.
- `gemma4:latest` answered 104 for `metric-organic-lots-2025` where the stored answer is 96.
- `qwen2.5-coder:7b` sent a query that named the column `valid_until` where the table it read has
  none, three times unchanged, on `metric-organic-lots-2025`. On `hierarchy-kg-fruity-2025` it
  sent the same refused Cube query three times, with `origin_sales.kg` beside `sales.flavour_key`.
- `qwen2.5-coder:7b` ordered the top customers over the first quarter only, so its five
  customers are those of 2025-Q1. For `path-customers-of-lot-0417` it wrote a relationship type
  the graph does not have, `PLACED_ORDER`, got no rows and answered with a sentence in one cell.
  For `path-lots-shipped-with-lot-0417` it answered `[["L-0417"]]`, the lot the question leaves
  out. For `mixed-revenue-of-recalled-lots` it answered one row holding the two column names.
- The Neo4j driver printed a notification on stderr for the unknown relationship type, outside
  the run's own lines. It holds no credential. Since 2026-12-21 `bolt.connect` tells the server to
  send no notifications, and
  `test_a_relationship_type_the_graph_does_not_have_prints_nothing` in
  `tests/graph/test_query_db.py` holds that such a query prints nothing on stderr.

Three facts of the same day, each from a scratch script that was not kept. The first two were
measured on the test stack, and the third needs no server:

- Postgres reports `is_superuser` when a connection opens: `on` for the owner `lab` and `off` for
  `lab_reader`. `agent.tools.sql.read` refuses a connection that reports `on` before any
  statement, and `test_a_connection_as_the_owner_is_refused_with_no_credential_in_the_text` in
  `tests/agent/tools/test_sql_db.py` holds that for the owner's DSN.
- A connection that fails at login has no SQLSTATE in psycopg 3.3.9, and its `used_password` is
  true for a missing database as well as for a wrong password. Under SCRAM a role that does not
  exist gets the same `password authentication failed for user` text as a wrong password, and a
  missing database gets `database "..." does not exist`. So `pg.connect` tells a refused login
  by that text, and `pg.connect_reader`, which the `ask` command and the SQL baseline share, adds the
  hint about the seed command to that one alone.
  `test_a_reader_the_server_refuses_names_the_seed_command` in `tests/commands/test_ask_db.py`
  holds the wrong password and the missing role.
- A password with an `@` that the DSN does not escape ends at that `@`, and the driver takes
  the rest as the start of the host: `failed to resolve host 'tailXw9@127.0.0.1'`. `pg.detail`
  blanks a host that holds an `@`, and `tests/test_pg.py` holds that offline.

Not run again here: the figures of the reply-form table of the spike (the form of the call for
two sizes of `qwen2.5-coder` and `gemma4:latest`, 8 cases each). Their scratch loop was not
kept, so the table is not repeated in this file. Unit 7's runner is what will give counts by
profile and model, and its figures will replace the sixteen runs above.

On 2026-12-24 `qwen2.5-coder:7b` under `sql` ran `metric-revenue-by-quarter-2025` with
`--columns quarter,revenue`, sent the right query and then rows of three values, such as
`[2025, 1, 2382767.28]`. The refusal then read `each row must have 2 values, one for each
column`, and the model sent the identical call twice more, which ended the run as
`repeated_call`. A rerun of the same question, model and seed changed only the refusal, to
`each row has 3 values and must have 2, one for each column and nothing else: quarter, revenue`.
The model corrected its rows on the next call and the answer scored right, and `final_answer` now
refuses with that text. This is one run at temperature 0, so it speaks for this case and gives no
general figure. The script of the run was not kept.

### After the review of unit 6

Measured on 2026-12-21 on the test stack, with Ollama 0.40.25. The probes ran from scratch
scripts that were not kept, so each entry says which test holds it.

- `final_answer` now reads a number written as text as the number. The command of the table above
  ran once more for `gemma4:latest` and `hierarchy-kg-fruity-2025` under `cube+taxonomy`, with a
  seeded Postgres. The model sent `[["168996"]]` again, and the run ended `answered` in 4 steps
  and 15.0 s with `[[168996]]`, which `scorer.is_correct` takes for the stored answer. The `call`
  line of the `final_answer` holds `"read_from_text": 1`. One run is no new count for the table.
  `test_a_number_the_model_wrote_as_text_ends_the_run_answered_and_the_event_counts_it` in
  `tests/agent/test_loop.py` holds the rule with a scripted model.
- `alter role ... reset all` leaves the settings a role has `in database`, and the rebuild runs
  the `in database` form for the current database too. An owner with `createrole` that made the
  role may run both, and both leave a setting only a superuser may set, `log_statement` for one
  (measured on 2026-12-22 by a scratch script that is not kept).
  `test_a_rebuild_takes_the_extra_rights_and_settings_off_an_existing_role` and
  `test_an_owner_that_is_no_superuser_rebuilds_again_and_again` in `tests/seed/test_load_db.py`
  hold what the two forms take.
- Neo4j goes on serving a connection that logged in before the user's password changed, and even
  after the user was dropped. A new connection with the old password gets an `AuthError` with
  the code `Neo.ClientError.Security.Unauthorized`, and one whose password must be changed first
  gets a plain `ClientError` with `Neo.ClientError.Security.CredentialsExpired`. The tool ends the
  run as a service failure for both. `test_a_password_changed_during_a_run_is_a_service_failure`
  in `tests/agent/tools/test_graph_db.py` holds the first.
- With the container stopped under a running query, the driver raised `ServiceUnavailable` for
  that query and for each one after it, and no `DatabaseError`.
- Neo4j 2026.10.2 files ordinary mistakes of a query under `DatabaseError`, with the code
  `Neo.DatabaseError.Statement.ExecutionFailed` (measured on 2026-12-22): a `shortestPath` or an
  `allShortestPaths` from a node to itself, and `date.truncate` or `datetime.truncate` with a unit
  they do not have. So a code that starts `Neo.DatabaseError.Statement.` goes back to the model as
  the query's error, and every other `DatabaseError` ends the run. `tests/graph/test_query.py`
  holds offline how the codes are sorted, and
  `test_a_query_neo4j_files_under_its_database_errors_is_the_querys_fault_and_the_next_one_runs`
  in `tests/agent/tools/test_graph_db.py` runs two of the mistakes.
- Neo4j files a query that collects too much under `TransientError`, the errors it asks a client
  to retry: `Neo.TransientError.General.MemoryPoolOutOfMemoryError` for a `collect` over the pairs
  of the orders, and `Neo.TransientError.General.OutOfMemoryError` for
  `RETURN range(1, 2000000000)`. The server ran the next query each time, so the two codes go back
  to the model as the query's error and every other `TransientError` ends the run.
  `test_a_query_that_takes_too_much_memory_is_a_tool_error_and_the_next_one_runs` holds the first.
- `USE nothere` gets `Neo.ClientError.Database.DatabaseNotFound`, which stays the query's error,
  because the query chose the name.
- A Cypher expression that nests deep can get no answer. The server's parser overflows its stack,
  and Neo4j then fails to send the error: `debug.log` says `Unable to send error back to the client`
  and `payload cannot be null`. The driver waits 120 s for the reply and raises
  `ServiceUnavailable`, past the 30 s of the read's timeout, so the run ends as a service failure.
  A limit on the length of the text does not bound it. 1,000 nested parentheses or lists, 2,013
  characters, got no answer, and neither did 1,400 `NOT` in a row or 5,000 parentheses, while 850
  conditions joined by `OR`, 8,537 characters, ran in 0.7 s. The depth at which it happens moves:
  3,000 additions had no answer in one session and ran in 1.0 s in another, and the 1,000
  parentheses ran in 0.1 s after the server was restarted. A regular expression on a long text
  does the same: a `reduce(...)` that builds 20,000 characters, matched with `=~ '(a|b)*'`, got
  `ServiceUnavailable` after 120.0 s in the review of the branch, twice and with two patterns, and
  after 120.3 s in one more run on 2026-12-22, after which the next query ran. Those runs came
  from scratch scripts that are not kept. The driver, version 6.4.1, has no option
  for a read timeout. It takes the 120 s from the server, and with
  `server.bolt.connection_keep_alive` at 15 s on the test stack the wait was 30 s, while a query
  that ran for 75 s still ended at its own timeout. `compose.yaml` does not set it. No test holds
  any of this.
- A lost connection made the driver log a line of its own on stderr. `bolt.py` gives the driver's
  logger a handler that drops it, and
  `test_a_neo4j_connection_lost_during_the_run_prints_the_commands_own_line_and_no_other` in
  `tests/commands/test_questions_db.py` holds that the command prints its one line alone.
- `toString()` takes a datetime, a duration, a point and a vector, which the driver gives as a
  `neo4j.vector.Vector`, and `type(r)`, `length(p)`, `nodes(p)` and `relationships(p)` give what a
  refused relationship or path holds.
  `test_a_refused_value_comes_back_when_the_query_does_what_the_refusal_says` in
  `tests/agent/tools/test_graph_db.py` runs what each refusal suggests.
- Cube answers HTTP 400 for every failure of its database that was tried, and the text depends on
  whether Cube had reached the database since it started. With Cube's connections ended and then
  the owner's password changed, the role set to `nologin` or the database renamed, a Cube that
  had answered before gave `Error: ResourceRequest timed out (postgres#default)` after 20 s. A Cube
  restarted in the same three states gave, within 1 s,
  `Error: Unable to connect to the database (postgres#default): ` and then
  `password authentication failed for user "lab"`, `role "lab" is not permitted to log in` or
  `database "lab" does not exist`. With Postgres stopped it ended in `getaddrinfo ENOTFOUND postgres`.
  `/meta` still answered in the states where it was asked. A connection ended under a running query
  gave `Error: terminating connection due to administrator command`, and a Postgres killed under
  one gave `Error: Connection terminated unexpectedly`. `SERVICE_PREFIXES` in
  `semantic/client.py` holds the start of these four texts, and the same test in
  `tests/semantic/test_client.py` holds each. The database tests make no Cube fail.
- `sql_query` shows a `json`, `jsonb` or array cell as the JSON it is, down to 20 levels, where it
  showed Python's text of it before (`{'k': 1.5}`). `[1.50, 2, NaN]` as `numeric[]` comes out as
  `[1.5, 2, "NaN"]`, and a `jsonb` value 1,200 or 5,000 lists deep as 20 lists around
  `"nested too deep"`. The cases of `tests/agent/tools/test_sql_db.py` hold these. A `jsonb` integer of
  more than 4,300 digits raises `ValueError` in the driver, and the tool tells the model to cast it to
  text. The same integer written in a Cypher is the server's `integer is too large`.
- A query cancelled by the timeout and one cancelled by `pg_cancel_backend` have the same SQLSTATE,
  so the tool tells them apart by its own clock. The timeout it sets is rounded up to the
  millisecond, so the server never cancels a query inside the budget.
- `pg_shdepend` had a row for a role after each of eleven rights was given to it: on a table, a
  column, a sequence, a schema, a catalogue table, a function of the server, two databases, a
  server setting and the default privileges, and for a table it owned. It had none for a grant to
  `public`, and the drop of the 17 tables takes theirs.
  `test_a_role_that_holds_a_right_outside_the_17_tables_is_refused_and_nothing_changes` and
  `test_a_right_that_everyone_holds_is_no_right_of_the_role` in `tests/seed/test_load_db.py` hold it.
- A `create role` or an `alter role` that failed on a lock put its whole statement in the server's
  log, the `SCRAM-SHA-256$` verifier included. With `log_min_error_statement` at `panic` for that one
  statement the log holds the error and no statement, which
  `test_a_role_statement_that_fails_leaves_no_verifier_in_the_servers_log` checks by reading the
  container's log. The setting does not reach `log_statement`, which logs a statement before it
  runs and is off by default.
- An owner that is no superuser, with `createrole` and a database of its own, rebuilt it once and
  failed the second time with `permission denied to alter role`: Postgres 17 lets such an owner name
  only the attributes it holds itself in `alter role`, even to take one away, and the statement named
  all five. In `create role` it may name each one that is off. The rebuild now names only the
  attributes the reader has, and `test_an_owner_that_is_no_superuser_rebuilds_again_and_again` in
  `tests/seed/test_load_db.py` holds a second rebuild. A reader given `createdb`, `replication` or
  `bypassrls` by a superuser is refused, and
  `test_a_reader_with_a_right_the_owner_cannot_take_away_is_refused_and_left_as_it_was` holds that.
- When an `alter role` with the verifier fails for an owner that may not set
  `log_min_error_statement`, the log holds the verifier. With `grant set on parameter
  log_min_error_statement` to that owner, the same failure left none in the log. No test holds
  either.

### Facts from the spike of 2026-12-18

The plan of unit 6 took these from a spike on 2026-12-18 against the test stack with Ollama
0.40.23. Its scripts were not kept. Each entry says what holds it now.

The reader role:

- A role with `pg_read_all_data` keeps its access after the rebuild and reads `pg_authid`: the
  spike got the start of the owner's password hash through it. No test makes such a role.
  `test_the_reader_belongs_to_no_role_that_reads_everything` and
  `test_the_reader_cannot_reach_the_server_or_its_own_rights` in `tests/seed/test_load_db.py`
  hold that the role the rebuild makes has no such membership and is refused `pg_authid`.
- A role with a plain `grant select` on the tables loses every table at the rebuild, because
  the rebuild drops them. Not kept. The rebuild repeats the grant after it creates the tables,
  and `test_the_reader_counts_the_rows_and_still_does_after_a_second_rebuild` holds that the
  reader reads the 17 tables after a second rebuild.
- That role is refused `pg_authid`, `pg_shadow`, `pg_read_file`, `copy ... to program`,
  `create extension`, `set role` and every write to a table: the same two tests and
  `test_the_reader_cannot_change_a_table`.
- Outside a read-only transaction the role can still `create temp table`, call
  `lo_create(0)` and change its own password. Inside one, each is refused with
  `ReadOnlySqlTransaction`, and
  `test_a_read_only_transaction_stops_what_the_reader_may_still_do_outside_one` holds that. No
  test holds that they succeed outside one, and the spike's script was not kept. Postgres gives
  every role those rights over itself, so `sql_query` keeps every statement in a read-only
  transaction.
- `create role`, `alter role ... password` and `grant` are transactional: a password changed in a
  transaction that rolled back still let the old one log in.
  `test_a_failed_rebuild_keeps_the_password_the_reader_had` holds that.
- `connection.pgconn.encrypt_password(password, user, "scram-sha-256")` gives a verifier that
  `create role ... password` accepts, and the role logs in with the clear password.
  `test_no_statement_of_the_rebuild_holds_the_password` holds that no statement of the rebuild
  holds the clear one and that one holds a `SCRAM-SHA-256$` verifier.
- By Postgres defaults the reader can also connect to the other databases of the server, execute
  functions granted to `public` and read the catalogs, `pg_roles` and `pg_user` included. The
  role names are visible and no password hash is.
  `test_the_reader_sees_no_password_hash_in_the_catalogue_it_may_read` in
  `tests/agent/tools/test_sql_db.py` holds that no hash shows in `pg_roles`. No test holds the
  other rights, and the rebuild changes none of these defaults.
- A statement timeout guards one statement. Through a server-side cursor each `FETCH` is one
  statement, so ten rows of `pg_sleep(0.7)` passed a 2 s timeout, and a query whose first row
  called `set_config('statement_timeout', '0', false)` slept its 6 s through on the second fetch.
  The tool sets the timeout again before each fetch, to what is left of one budget.
  `test_a_query_that_runs_past_the_budget_is_a_tool_error_in_under_4_seconds` in
  `tests/agent/tools/test_sql_db.py` holds that all four of those forms end inside the budget.
  The times of 0.7 s against 0.3 s to read 201 rows are not kept.

Cube:

- Cube answers a hidden primary key with HTTP 500 and a body that has no `type` key, and the same
  key inside a filter is HTTP 200. `test_a_hidden_primary_key_is_refused_as_a_dimension_and_open_as_a_filter`
  in `tests/semantic/test_client_db.py` holds both.
- `measures` sent as a text and a limit of 50001 are HTTP 500 too, and an error of Postgres is HTTP
  400. `test_a_mistake_of_the_model_that_cube_refuses_is_a_tool_error_and_never_a_service_failure`
  in `tests/agent/tools/test_cube_db.py` holds that the mistakes it sends come back as a tool
  error. The HTTP codes of the two 500 are not kept.
- A date range of `["2025"]` is HTTP 200 with 36,901.83 euros where the year has 9,613,814.74.
  Not kept. The tool refuses a range that is not two dates, and
  `test_a_date_range_that_is_not_two_valid_dates_in_order_is_refused` in
  `tests/agent/tools/test_cube.py` holds that offline.
- Members of two views in one query are joined through their cubes and gave the right numbers in
  three tries. Not kept.
- With Postgres stopped, a Cube query that was not in its cache got `Continue wait` for 10 s and
  then HTTP 400 with `ResourceRequest timed out (postgres#default)`, and `/meta` still answered
  HTTP 200. Not kept. On 2026-12-18 the `ask` command met the same answer. The client of that day
  read every HTTP 400 with an error text as a refused query, so the run went on at more than 40 s
  a step until its step limit and did not end as `service_error`. Since 2026-12-19 the client
  reads an HTTP 400 whose error starts `Error: ResourceRequest timed out` as Cube's own failure.
  That day, on a test stack seeded and then left with Postgres stopped, one `cube_query` through
  the tool ended after 42.2 s with the `ServiceFailure`
  `cube: load: HTTP 400: Error: ResourceRequest timed out (postgres#default)`, which ends a run
  as `service_error`. That probe ran from a scratch script that was not kept.
  `test_a_database_that_fails_behind_cube_with_http_400_is_a_service_error_and_no_refused_query` in
  `tests/semantic/test_client.py` and
  `test_a_store_behind_cube_that_does_not_answer_is_a_service_failure` in
  `tests/agent/tools/test_cube.py` hold it offline.

Neo4j:

- In a read transaction `CALL db.labels()`, `SHOW SETTINGS` and `TERMINATE TRANSACTIONS` run, and
  `LOAD CSV FROM 'http://127.0.0.1:1/x.csv'` makes the server try the connection. The tests
  `test_a_read_transaction_runs_a_procedure_so_the_refusal_is_the_only_gate`,
  `test_a_read_transaction_runs_show_and_terminate_so_the_refusal_is_the_only_gate` and
  `test_a_read_transaction_loads_a_file_so_the_refusal_is_the_only_gate` in
  `tests/graph/test_query_db.py` hold each, and hold that `graph/query.read` refuses all of them.
  The refusal names `SHOW` and `TERMINATE` as well as `CALL`, `LOAD` and `\u`, because
  `TERMINATE TRANSACTIONS` runs in a read transaction.
- Neo4j decodes `\uXXXX` before it parses, so `CALL db.labels()` ran as `CALL`. The test
  with `\\u0043ALL dbms.components()` in the same file holds that `read` refuses it.
  `LOAD/**/CSV` is still `LOAD CSV`, and `\U00000043ALL`, `\uu0043ALL` and `CA/**/LL` are syntax
  errors. `test_a_text_the_refusal_passes_with_call_glued_to_a_word_is_a_syntax_error` holds
  `\U00000043ALL`, and `tests/graph/test_query.py` holds offline that `refusal` turns away
  `LOAD/**/CSV` and `\uu0043ALL`. No test holds that `CA/**/LL` is a syntax error.
- Reading stops early without cost: 201 rows of `MATCH (a:Order), (b:Order)` came back in 0.08 s
  when the loop over the result broke at 201. `test_a_limit_stops_the_read_one_row_past_it`
  holds that the read stops one row past the limit. The 0.08 s is not kept.

Sizes and tokens, all from the spike and not kept:

- In characters: the four views of `/meta` as one line a member 4,584, and 6,873 with each
  member's IRI. The ten cubes and four views 8,170. The raw `/meta` 35,299. The schema of the 17
  tables 4,312. The graph schema 1,443. 200 rows of seven columns of `order_line` as JSON 9,666,
  200 customers with two numbers 7,984 and all 70 concepts with their narrower keys 13,628.
- The same texts in tokens, as `prompt_eval_count` of a request that holds one of them, for
  `gemma4:latest` and then `qwen2.5-coder:7b`: the four views 1,152 and 1,000, the schema of the
  tables 1,198 and 966, the graph schema 438 and 428, 200 rows of seven columns 8,390 and 8,384,
  200 customers with two numbers 4,878 and 5,044, and all 70 concepts 4,758 and 4,688. Prose costs a
  token for about four characters and rows of codes and numbers one for 1.15 to 1.6. The largest
  prompt of the spike's loop had 7,044 tokens. The largest of the sixteen runs above had 2,889.

Ollama:

- Ollama cuts a prompt larger than the window without a word: 8,403 tokens sent with `num_ctx`
  2048 came back as HTTP 200 with a `prompt_eval_count` of 1,026. With `"truncate": false` the
  same prompt is HTTP 400. Not kept as a test, because it needs a model and a prompt that large.
  On 2026-12-18 with Ollama 0.40.24 the error read `the prompt is longer than the context length
  currently available to the model; ...` for three prompts, and the other wording the spike
  saw on 0.40.23, `request (8403 tokens) exceeds the available context size`, did not appear.
  `agent/ollama.py` treats both as a full context, and `tests/agent/test_ollama.py` holds that
  against a fake server.
- A reply that would pass the window moves the window along by default: with a prompt of 1,022
  tokens and `num_ctx` 2048, `qwen2.5-coder:7b` wrote 3,000 tokens. With `"shift": false` the
  reply stopped at 1,026 tokens with `done_reason` `length`. Not kept.
- `"think": false` is accepted for both models, and the reply of `gemma4:latest` then has no
  `thinking` key. The request of `tests/agent/test_ollama_model.py` carries `think`, `truncate` and
  `shift`, so the model test holds that 0.40.24 accepts all three. Under the strict schema with
  its thinking off `gemma4:latest` read a call at every step in 8 of 8 runs, 7 answered, 5 right,
  a median step of 3.6 s and 141 s for the eight runs, against 609 s with thinking on. Those four
  figures are not kept. Decision 17 of the plan, now in the design, puts the switch in one
  constant.
- Under `tools`, `qwen2.5-coder:7b` left `message.tool_calls` empty in all 29 steps and wrote
  the call into the content, `qwen2.5-coder:3b` wrote JSON nothing reads there, and
  `gemma4:latest` filled `tool_calls` in 28 of 29 steps. Not kept. The spike's reply-form table
  (two models and three forms, 8 cases each) is not kept either.
