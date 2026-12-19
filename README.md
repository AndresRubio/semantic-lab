# semantic-lab

A lab for learning four things by building them over the same data: a taxonomy (SKOS), an
ontology (RDFS/OWL with SHACL), a knowledge graph (Neo4j) and a semantic layer (Cube Core). An
agent on a local Ollama model answers questions in plain language, and the tools it holds are
a setting, so the same question can be asked with Cube, without it, with the graph, or with
everything. An evaluation scores each combination against known answers.

The data is invented: Cumbre Coffee, an importer and roaster that buys lots from cooperatives
and sells bags to cafés.

## Status

Units 1 to 6 are built. `docker compose up -d` starts Postgres, Neo4j and Cube on the
development ports, and a smoke command checks that each one answers. A seeded generator
produces the Cumbre Coffee dataset (15 cooperatives, 600 lots, 20,000 orders and 60,000 order
lines), and `python -m semantic_lab.commands.seed` loads it into Postgres along with the four
SKOS taxonomies in `ontology/taxonomy/`. `python -m semantic_lab.commands.graph` rebuilds the
same rows and concepts as a graph in Neo4j, 24,239 nodes and 90,879 relationships for the
default seed. Cube reads the same tables through ten cubes and four views written by hand in
`cube/model/`, and every measure and dimension carries the IRI of the ontology term it
measures. The 27 questions in `questions/` (18 for development, 9 held out) each carry
reference SQL and a stored answer, and `python -m semantic_lab.commands.questions` checks them
against the database. Nine are path questions, such as which customers received coffee from one
lot, and each of those also carries a reference Cypher query that the same command runs
against the graph and holds to the stored answer. The other 18 are metric, hierarchy and mixed
questions, and each of those carries a reference Cube query that the command sends to Cube and
holds to the stored answer in the same way. The design is in
[`docs/superpowers/specs/2026-11-16-semantic-lab-design.md`](docs/superpowers/specs/2026-11-16-semantic-lab-design.md),
and what was measured against the running services is in
[`docs/superpowers/specs/measured-facts.md`](docs/superpowers/specs/measured-facts.md).

`ontology/` also holds `ontology.ttl` (14 classes and their properties), `shapes.ttl` (the SHACL
shapes for the taxonomies, the ontology and the data) and `mapping.yaml`, which says where each
ontology term lives: its Postgres table or column, its Neo4j label, relationship type or
property, and its Cube members. `python -m semantic_lab.commands.ontology` checks the three
against each other, against the Cube model and against the generator's rows exported as RDF,
with no database.

The scorer of the evaluation is built ahead of its unit, and a first measurement uses it: see
"A first result" below.

One unit remains, from "Order of work" in the design: the evaluation (7), which will run every
question under every profile and model and write the report. Unit 6 built the agent: one
command asks one local model one question under one of six profiles of tools, and prints each
tool call as it happens.

## Run it

You need Docker and [`uv`](https://docs.astral.sh/uv/). Run each line from the repository root.

```bash
cp .env.example .env
docker compose up -d
uv run --env-file .env python -m semantic_lab.commands.smoke --no-model
uv run --env-file .env python -m semantic_lab.commands.seed
uv run --env-file .env python -m semantic_lab.commands.graph
uv run --env-file .env python -m semantic_lab.commands.questions
uv run python -m semantic_lab.commands.ontology
```

The smoke command prints one `ok` line for Postgres, Neo4j and Cube, and the Cube line counts
10 cubes and 4 views. Give the containers half a minute after `up` and run it again if one of
them is not ready. The seed command prints the row count of each of the 17 tables. The graph
command prints the count of each label and each relationship type it loaded. The questions
command prints `ok` for each of the 27 stored answers, for a path question only when its Cypher
agrees as well, and for any other question only when its Cube query agrees, so run the graph
command first. The ontology command prints four `ok` lines and needs no Docker at all.

A path question is the same question asked of two stores. This one is in `questions/dev.toml`:

```sql
select distinct other.code as lot
from lot l
join lot other on other.shipment_code = l.shipment_code
where l.code = 'L-0417' and other.code <> 'L-0417'
```

```cypher
MATCH (:Lot {code: 'L-0417'})-[:SHIPPED_IN]->(:Shipment)<-[:SHIPPED_IN]-(other:Lot)
WHERE other.code <> 'L-0417'
RETURN other.code AS lot
```

Both return the six other lots of the shipment that carried lot L-0417.

A metric question is the same question asked of Postgres and of Cube. This one counts the lots
of 2025 that were organic at harvest, first in SQL and then as the query the questions command
sends to Cube:

```sql
select count(*) as lots
from lot l
where l.harvested_on >= date '2025-01-01' and l.harvested_on < date '2026-01-01'
  and exists (
    select 1
    from cooperative_certification cc
    where cc.cooperative_code = l.cooperative_code
      and cc.certification = 'organic'
      and cc.valid_from <= l.harvested_on
      and (cc.valid_until is null or l.harvested_on <= cc.valid_until)
  )
```

```json
{
  "measures": ["lot_supply.lots"],
  "timeDimensions": [{"dimension": "lot_supply.harvested_on", "dateRange": ["2025-01-01", "2025-12-31"]}],
  "filters": [{"member": "lot_supply.organic_at_harvest", "operator": "equals", "values": ["true"]}]
}
```

Both return 96. The SQL has to state that a certification with no end date still covers a
harvest. The Cube query names the dimension `organic_at_harvest`, and the rule is written once,
in the cube of the lots.

The `ask` command puts one question to one model. Its profiles are `sql`, `cube`, `graph`,
`cube+taxonomy`, `full` and `full+sql`, and a profile holds the tools of its stores and
`final_answer`. With the stack seeded, the graph rebuilt and Ollama up, this asks the revenue
question of the development set under the `cube` profile. The arguments of the calls are cut
at 200 characters, and the `trace:` line names the new file of the run:

```bash
uv run --env-file .env python -m semantic_lab.commands.ask --profile cube --model qwen2.5-coder:7b \
  --columns quarter,revenue "What was the revenue in 2025 in each quarter? Give the quarter as 2025-Q1 to 2025-Q4 and the revenue in euros, rounded to the cent. Revenue is the sum of the order lines' amounts, by the date of the order."
```

```text
1  cube_meta {}  ok  4584 chars  model 0.6s  tool 0.0s
2  cube_query {"measures": ["origin_sales.revenue"], "dimensions": ["origin_sales.quarter"], "filters": [{"member": "origin_sales.quarter", "operator": "equals", "values": ["2025-Q1", "2025-Q2", "2025-Q3", "2025-Q4...  ok  4 rows  model 11.0s  tool 0.0s
3  final_answer {"rows": [["2025-Q1", 2382767.28], ["2025-Q2", 2443793.2], ["2025-Q3", 2397331.89], ["2025-Q4", 2389922.37]], "explanation": "The revenue in 2025 by quarter is as follows: Q1 - 2,382,767.28 euros, Q2 ...  ok  model 8.5s  tool 0.0s
answered in 3 steps, 20.2s
["2025-Q1", 2382767.28]
["2025-Q2", 2443793.2]
["2025-Q3", 2397331.89]
["2025-Q4", 2389922.37]
explanation: The revenue in 2025 by quarter is as follows: Q1 - 2,382,767.28 euros, Q2 - 2,443,793.20 euros, Q3 - 2,397,331.89 euros, Q4 - 2,389,922.37 euros.
trace: traces/20261219-004549-cube.jsonl
```

Those four rows are the stored answer. Not every run ends like this one. On 2026-12-19 eight
development questions, each under one profile, were put to `qwen2.5-coder:7b` and to `gemma4`
once each: `qwen2.5-coder:7b` gave the stored answer for 2 of the 8 and `gemma4` for 5. The
measured facts hold the sixteen runs with their outcome and steps. The `sql` profile
connects as a Postgres role that can only read, which the seed command makes, and a `.env`
copied before unit 6 needs the line `SEMANTIC_LAB_POSTGRES_READER_DSN` from `.env.example`.

`docker compose down` stops the stack and keeps its data. The other commands, with what each one
writes, are in [`commands.md`](docs/superpowers/specs/commands.md), and the checks are in
[`AGENTS.md`](AGENTS.md).

## A first result: SQL from a local model

Before any layer helps it, how well does a small local model answer the questions in plain SQL?
[`tests/support/sql_baseline.py`](tests/support/sql_baseline.py) gives a model the schema, the
70 concepts and one question, and takes one query back. The model answers once and never sees
an error. On 2026-12-09, on a 16 GB MacBook with Ollama, a question counted when the answer was
right with each of three seeds:

| Model | Questions right, of 8 | Median seconds for one answer |
|---|---|---|
| `qwen2.5-coder:3b` | 1 | 3.3 |
| `qwen2.5-coder:7b` | 1 | 5.1 |
| `gemma4` | 3 | 42.8 |

The two small models mostly named columns that do not exist. `gemma4` wrote queries that ran
and were wrong about rules the schema does not state. Asked how many lots of 2025 were organic,
`qwen2.5-coder:7b` said 11 where the answer is 96, because it dropped every certification with
no end date. Asked for the margin by process, `gemma4` had washed right to the cent and honey
at 544,752 euros where the answer is 2,074,016, because it left out the grades under honey.

Unit 4 states neither rule. The graph leaves `validUntil` off an open-ended
certification, as Postgres leaves it NULL, so a query still has to treat a missing end date as
open. It stores the hierarchy of the taxonomies as `BROADER`, so honey and its grades are a walk
over it, which a query still has to write. It stores no derived fact, and whether it should
store that a certification covers a lot is still the owner's decision. Unit 5 writes both rules
into the semantic layer, each once: the dimension `organic_at_harvest` treats a missing end date
as open, and a filter on `process.honey` takes its grades. The agent of unit 6 asks the same
questions with Cube among its tools, and the first figures are in the measured facts. Eight questions with one attempt each describe this
question set and nothing wider. Every query each model wrote is in
[`questions/baseline/`](questions/baseline/), and the full figures are in the
[measured facts](docs/superpowers/specs/measured-facts.md). To run it yourself, with the stack
seeded, Ollama up and a model pulled:

```bash
uv run --env-file .env python -m tests.support.sql_baseline --reply fenced --out runs.jsonl qwen2.5-coder:7b
```

The model's query runs as the reader role that the seed command makes, in a read-only
transaction. That role writes nothing and is refused the password hashes and the server's files,
but it reads the 17 tables whole, and its rows go into `runs.jsonl`. Run it against this lab's
own database only. The text of one question, `metric-organic-lots-2025`, was reworded after the
runs in `questions/baseline/`, so a new run's prompt for it differs.

## Licence

MIT. See [`LICENSE`](LICENSE).
