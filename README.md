# semantic-lab

A lab for learning four things by building them over the same data: a taxonomy (SKOS), an
ontology (RDFS/OWL with SHACL), a knowledge graph (Neo4j) and a semantic layer (Cube Core). An
agent on a local Ollama model answers questions in plain language, and the tools it holds are
a setting, so the same question can be asked with Cube, without it, with the graph, or with
everything. An evaluation scores each combination against known answers.

The data is invented: Cumbre Coffee, an importer and roaster that buys lots from cooperatives
and sells bags to cafés.

## Status

Units 1 to 3 are built. `docker compose up -d` starts Postgres, Neo4j and Cube on the
development ports, and a smoke command checks that each one answers. A seeded generator
produces the Cumbre Coffee dataset (15 cooperatives, 600 lots, 20,000 orders and 60,000 order
lines), and `python -m semantic_lab.commands.seed` loads it into Postgres along with the four
SKOS taxonomies in `ontology/taxonomy/`. Twelve questions in `questions/` (eight for
development, four held out) each carry reference SQL and a stored answer, and
`python -m semantic_lab.commands.questions` checks them against the database. The design is in
[`docs/superpowers/specs/2026-11-16-semantic-lab-design.md`](docs/superpowers/specs/2026-11-16-semantic-lab-design.md),
and what was measured against the running services is in
[`docs/superpowers/specs/measured-facts.md`](docs/superpowers/specs/measured-facts.md).

`ontology/` also holds `ontology.ttl` (14 classes and their properties), `shapes.ttl` (the SHACL
shapes for the taxonomies, the ontology and the data) and `mapping.yaml`, which says which
Postgres table and column each ontology term comes from. `python -m
semantic_lab.commands.ontology` checks the three against each other and against the generator's
rows exported as RDF, with no database.

The scorer of the evaluation is built ahead of its unit, and a first measurement uses it: see
"A first result" below.

Four units remain, from "Order of work" in the design: the knowledge graph (4), the semantic
layer (5), the agent (6) and the evaluation (7).

## Run it

You need Docker and [`uv`](https://docs.astral.sh/uv/). Run each line from the repository root.

```bash
cp .env.example .env
docker compose up -d
uv run --env-file .env python -m semantic_lab.commands.smoke --no-model
uv run --env-file .env python -m semantic_lab.commands.seed
uv run --env-file .env python -m semantic_lab.commands.questions
uv run python -m semantic_lab.commands.ontology
```

The smoke command prints one `ok` line for Postgres, Neo4j and Cube. Give the containers half
a minute after `up` and run it again if one of them is not ready. The seed command prints the
row count of each of the 17 tables. The questions command prints `ok` for each of the twelve
stored answers. The ontology command prints four `ok` lines and needs no Docker at all.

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

The semantic layer and the graph of the next units are where those rules get written down
once, and the same questions will be asked again. Eight questions with one attempt each
describe this question set and nothing wider. Every query each model wrote is in
[`questions/baseline/`](questions/baseline/), and the full figures are in the
[measured facts](docs/superpowers/specs/measured-facts.md). To run it yourself, with the stack
seeded, Ollama up and a model pulled:

```bash
uv run --env-file .env python -m tests.support.sql_baseline --reply fenced --out runs.jsonl qwen2.5-coder:7b
```

The model's query runs with the database role of your `.env`. A read-only transaction keeps it
from writing, but it can read whatever that role can, and its rows go into `runs.jsonl`. Run it
against this lab's own database only.

## Licence

MIT. See [`LICENSE`](LICENSE).
