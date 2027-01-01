# semantic-lab: design

The owner approved this design on 2026-11-16, along with the name, a public repository under
the MIT licence, and the invented domain.

## What this is for

Andrés wants one repository where he can learn four things by building them against the same
data: a taxonomy, an ontology, a knowledge graph and a semantic layer. An agent sits on top and
answers questions in plain language. Which tools the agent holds is a setting, so the same
question can be asked with Cube, without Cube, with the graph, or with everything. The stack
runs on his Mac with Docker and Ollama. A later step puts it on AWS so he can show it in
interviews.

The repo is a success when he can open it in an interview and show, with numbers, where a
semantic layer helps a small local model answer correctly, where a graph helps, and where
neither does.

## Four terms as this repo uses them

A taxonomy is a controlled list of concepts arranged from broad to narrow, with synonyms. Its
standard is SKOS. Here it answers "what does the user mean by fruity?" and "which concepts sit
under it?".

An ontology says which kinds of things exist, which relations may hold between them and which
constraints apply. Its standards are RDFS and OWL for the classes and properties, and SHACL for
the constraints. Here it is the one written definition of what a lot, a roast batch or an order
line is.

A knowledge graph is the data itself stored as things and relations, typed by the ontology.
Here it lives in Neo4j, which is a property graph and stores no RDF. The loader that turns the
ontology's terms into Neo4j labels and relationship types is part of what the repo teaches.

A semantic layer defines measures, dimensions and joins once, over SQL tables, and compiles a
request such as "revenue by country and month" into SQL. Here that is Cube Core.

Cube does not translate ontologies into SQL. It translates its own model of cubes, views,
measures and dimensions into SQL, and it knows nothing about RDF or OWL. This repo connects
the two by hand: every Cube measure and dimension carries the IRI of the ontology term it
measures, in its `meta` field, and a test fails when a member has no term or a term marked as
measurable has no member.

## Goals

- One invented domain, small enough to hold in your head, with questions of four kinds: a
  metric over time, a path through relations, a rollup over a concept hierarchy, and a mix.
- Each of the four layers is written by hand in its standard form and checked by a test.
- An agent whose tool set is a named profile, with a command to ask one question under one
  profile and one model.
- An evaluation that runs a fixed question set under every profile and model and scores the
  answers against known results, with no judge model.
- `docker compose up` plus one seed command gives a working stack on a 16 GB Mac.
- Nothing in the code assumes the Mac, so the same compose file can run on one AWS machine.

## Non-goals

- OWL reasoning beyond subclass and subproperty. No description-logic reasoner.
- Building the graph from documents with a model. The data is generated, so every answer is
  known.
- Vector search and GraphRAG over text. It can be a later unit once the four layers work.
- Cube's commercial features: its hosted agent, Analytics Chat and its official MCP server.
- A web interface and the AWS deployment. Each gets its own design later.

What would make it a failure even if it runs: four separate demos that share nothing, or a
chat that looks good and has no measured result behind it.

## What is on the machine

Measured on 2026-11-16. The Mac is an M1 Pro with 16 GB. Docker 29.9.1 has 10 CPUs and 8.3 GB
assigned, and two Postgres containers of another project already run on 5433 and 5434. Ollama is
0.40.16. `ollama show` lists the `tools` capability for `gemma4:latest` (8.0B, 9.6 GB),
`qwen2.5-coder:7b` (4.7 GB) and `qwen2.5-coder:3b` (1.9 GB). `nimble:9b-q4_K_M` does not list
it. `gh` is logged in as AndresRubio.

`gemma4` at 9.6 GB plus the containers is tight on 16 GB, so the default model for
development is `qwen2.5-coder:7b`, and `gemma4` runs for evaluation with the other project's
containers stopped. The compose file caps Neo4j at a 1 GB heap and a 512 MB page cache, which
is plenty for a graph under 100,000 nodes, so the three containers stay near 3 GB.

## The domain

Cumbre Coffee is an invented importer and roaster. It buys green coffee lots from
cooperatives, ships them, roasts them in batches and sells bags to cafés and shops. Every
customer is an organisation, so the data holds no people.

The things: country, region, cooperative, farm, lot, shipment, roast batch, product, customer,
order, order line and quality incident. A cooperative points at its region, and a farm belongs
to a cooperative, so a farm has no region of its own. A lot belongs to one cooperative, is
harvested from one or more of that cooperative's farms, and has a processing method, a variety
and a harvest date. Farm names are unique. Certifications are a table of dated periods per cooperative, so a
certification can lapse. A shipment carries lots. A roast batch consumes one lot, or several
when the product is a blend. A product is made from roast batches and has a category and
flavour notes. A one-lot product (single-origin, microlot or decaf) has an origin region and
is roasted only from the lots of that region. A blend has no origin region. A blend batch
splits its revenue among its lots by a `share` that sums to 1. Cumbre roasts to demand: a
batch has a planned size, and it is roasted larger when the orders from it need more, so no
batch sells more than it produced. In the same way a lot has a drawn weight, and a lot too
small for the green coffee its batches take, at the roast yield of 0.85, was a larger lot, so no
lot gives more than it weighs. An order line sells a quantity of a product from one roast batch to a customer. A quality incident recalls a lot.

In the ontology, regions are concepts of the geography taxonomy and have no class of their own.
`BatchComponent` is a class because RDF has no properties on a relation, and a blend batch's
`share` belongs to the pair of a batch and a lot.

The domain was picked because tracing a recalled lot forward to the customers who received it
is a path question that SQL handles badly and a graph handles in one pattern, while "revenue by
origin country per quarter" is the opposite.

Four taxonomies, each a SKOS concept scheme with labels in English and Spanish: geography
(continent, country, region), processing method (washed, natural with anaerobic under it,
honey with its grades), flavour (fruity, with berry and citrus under it, and so on) and product
category. Spanish synonyms such as "lavado" for washed give the agent something real to
resolve.

Target size for the seed: 6 countries, 24 regions, 15 cooperatives, 120 farms, 600 lots, 80
shipments, 3,000 roast batches, 40 products, 300 customers, 20,000 orders and 60,000 order
lines, dated 2024-01 to 2025-12. The generator is seeded, so two runs give the same rows. It
plants a few facts on purpose so that questions have answers worth checking: two recalled
lots, two blends that share farms, and a cooperative whose organic certification lapses in
mid 2025. The graph stays under 100,000 nodes.

The Turtle files are the source of the taxonomies, and Postgres holds a copy. The seed command
loads every concept into a `concept` table with a short key, and every ancestor and descendant
pair into a `concept_closure` table. Cooperatives (through their region), lots (through their
process) and products (through their category, origin region and flavour notes) point at concept
keys. This lets Cube filter on a concept key, and it gives the `sql` profile the same hierarchy
the other profiles get, so the comparison is fair.

## Questions the system must answer

The question set is the specification of behaviour. It reaches about 30 questions by the end
of unit 5, because each unit adds the questions its layer can answer. Each question is tagged
with the kind of answer it needs and stored with a reference query written by hand and the
result that query gives on the seed.

Each question also declares the shape of its answer: the columns wanted, in order, and which
of them identify a row. It may give a column a tolerance, which is how far a number in that
column may be from the stored one. The question's text names those columns. Answers use business keys
and names (a lot code, a customer name, a country), never IRIs or database ids.

The questions are written to be answerable, and nothing is arranged so that a profile fails.
The `sql` profile may answer a path question with a recursive query. The report shows what
each profile did.

| Kind | Example | Layer that should answer it |
|---|---|---|
| Metric | Revenue by origin country per quarter in 2025 | Cube |
| Metric | Average margin of washed against natural products | Cube |
| Path | Which customers received bags from lot L-0417? | Graph |
| Path | Which farms supply both the Alba blend and the Brisa blend? | Graph |
| Hierarchy | Kilograms sold of fruity coffees in 2025 | Taxonomy, then Cube |
| Mixed | Revenue at risk from the two recalled lots | Graph, then Cube |

## Approaches considered

Where the graph lives. Neo4j Community Edition in Docker is free, GPLv3, and is the graph
database an interviewer is most likely to know. Apache AGE would put the graph inside the
Postgres that Cube already reads, with one container fewer, and teaches less that carries
over. An RDF triple store such as Fuseki or Oxigraph would keep the ontology and the data in
one model with SPARQL, and loses the property graph and Cypher. Picked: Neo4j Community, as
the owner asked, with the RDF side handled in Python.

How RDF reaches Neo4j. The neosemantics plugin (n10s) imports OWL, RDFS and SKOS into Neo4j
and can validate SHACL there. It is a Neo4j Labs project, outside the supported product. The
other way is to parse the Turtle files with `rdflib`, validate with `pyshacl`, and write nodes
and relationships with the official driver under an explicit mapping. Picked: the Python
loader, because the mapping from RDF to a property graph then sits in code you wrote and can
test. n10s is a later experiment to compare against.

How the ontology and Cube stay in step. One way is to generate the Cube model from the
ontology and a mapping file. The other is to write the Cube model by hand and check it against
the ontology in a test. Picked: by hand with a test, so the Cube modelling is learned
directly. Generation can come later.

How the agent is built. A framework (LangGraph, PydanticAI) would give a tool loop and
tracing on day one. A plain loop over Ollama's `/api/chat` with `tools` is about a hundred
lines, has no dependency, and every step of it can be shown in an interview. Picked: the plain
loop, behind a small model interface so another provider can be added for AWS.

These four picks are Claude's calls, made because the owner handed over the how. The owner
chose Cube, Neo4j, Python, Ollama and Docker.

## Architecture

```
ontology/      taxonomy/*.ttl (SKOS) · ontology.ttl (RDFS/OWL) · shapes.ttl (SHACL) · mapping.yaml
cube/model/    cubes/*.yml · views/*.yml
questions/     the question set, each with its reference query and expected result
src/semantic_lab/
  domain/      the row types, the taxonomy, the ontology and the mapping as values, errors:
               standard library only
  seed/        the seeded generator and the Postgres schema
  rdf/         load Turtle, validate SHACL, read the mapping, export the rows as RDF
  graph/       project Postgres rows and taxonomy concepts into Neo4j; run read-only Cypher
  semantic/    the Cube client: read the model's metadata, run a query
  agent/       the model interface, the loop, the tools, the profiles
  evals/       the runner and the scorer
  commands/    the `python -m` entry points
compose.yaml   postgres · neo4j · cube
```

Postgres is the system of record. The generator writes it and nothing else does. Neo4j holds a
projection of the same rows plus the taxonomy concepts, rebuilt from Postgres and the Turtle
files by one command. Cube reads Postgres. The ontology folder is the written meaning, and
`mapping.yaml` has one entry per ontology class and property. An entry names the term's
Postgres table or column, its Neo4j label or relationship type, and its Cube members. Any of
the three may be `none`, written out, for a term that a store does not hold: a recall has no
Cube member, for example. A term may have several Cube members (a sum and an average of the
same amount), and each Cube member carries exactly one IRI in `meta.iri`.

Three checks hold the layers together:

1. The Turtle files parse, and the taxonomies and the ontology pass their own SHACL shapes.
   This runs offline.
2. Every class and property in the ontology has an entry in `mapping.yaml`. In unit 3 the
   check covers the ontology against the mapping, every column of the data tables being mapped
   once, and the Postgres targets, which exist as tables and columns of the generator's row
   types and, in the database suite, of the schema. A column also has to fit its property: it
   sits on a table of the property's domain, and its row type holds what the range needs.
   Unit 4 added the Neo4j targets with their checks, and unit 5 added the Cube targets, both
   described below: the Cube members are checked offline against the model's YAML files, and
   every Cube member's `meta.iri` is an ontology term whose entry lists that member.
3. The first 200 orders of the generator's rows, taken in memory with the rows they name and
   exported as RDF through the mapping, pass the SHACL shapes. This runs offline, with no
   Postgres. The offline suite validates the first 200 orders, and `--full` validates every row
   in about two minutes.

Unit 4 gave every entry of `mapping.yaml` a `neo4j` key beside `postgres`. The key takes one of
four forms or `none`: `{label: Lot}` for a class that becomes a node label, `{relationship:
ROASTED_FROM}` for a class or an object property that becomes a relationship type, `{property:
weightKg}` for a datatype property, and `{endpoint: start}` or `{endpoint: end}` for the property
that names one end of a class projected as a relationship. The offline part of check 2 for these
targets is in the ontology command's mapping line, which refuses a name that is no plain label,
type or property name, a form a term cannot take, and a reference or endpoint column that is no
column of its table. The part that needs a database is in `tests/graph/test_project_db.py`: the
rebuild counts every label and relationship type against the rows and refuses a graph whose
counts differ.

Unit 5 gave every entry a `cube` key after `neo4j`: the list of Cube members that carry the
term, each written `cube.member`, or `none`. A property that no table stores may now say
`postgres: none`, as `sl:margin` does, since the margin of an order line is worked out from the
line and its batch and no column holds it. A class always has a table. The `cube` key is where a
term is marked as measurable: an entry that lists a member no cube has is refused. The offline
part of check 2 for these targets is the third mapping check, after the Postgres and the Neo4j
ones. `domain/checks.py` runs the three in that order, and both the ontology command and the
graph command call it. `semantic/model.py` reads the model's YAML files into a value of the
domain, and the third check refuses a member with no `meta.iri`, an IRI that is no ontology
term, a member that the entry of its IRI does not list, and a member of a kind its term cannot
take. A class takes count measures and primary-key dimensions, an object property takes
dimensions, a primary key among them, and a datatype property takes the other measures and the
dimensions that are no primary key. It also refuses a cube with no primary key or with two, a
join that names no cube, and a view whose join path follows no join or that includes a member
its cube does not have. The
first check refuses a member listed under two terms and a property that has no target in any
store, and the Neo4j check refuses a Neo4j target on a property with `postgres: none`, because
the graph is a projection of the Postgres rows. The part that needs a running Cube is in
`tests/semantic/test_model_db.py`: every member Cube compiles carries the IRI the reader found,
and Cube hides the primary keys and nothing else.

## The agent

The model is asked to answer by calling tools and to finish by calling `final_answer` with
rows and a one-sentence explanation. The scorer reads those rows, so no judge model is needed.

| Tool | What it does |
|---|---|
| `taxonomy_search(text)` | Finds concepts by any label in either language and returns each with its scheme, IRI and narrower concepts |
| `cube_meta()` | Lists the views, measures and dimensions Cube exposes, with their descriptions |
| `cube_query(measures, dimensions, filters, time)` | Sends a structured query to Cube, which writes the SQL, and returns rows |
| `graph_schema()` | Lists the labels, relationship types and properties in Neo4j |
| `graph_query(cypher)` | Runs Cypher in a read transaction with a row limit and a timeout |
| `sql_schema()` and `sql_query(sql)` | The baseline without Cube: raw SQL through a read-only Postgres role with a statement timeout |
| `final_answer(rows, explanation)` | Ends the run |

Unit 6 built the agent as this section describes it, with these departures. `cube_query` also
takes `order` and `limit`: without them the top five of 300 customers cannot be asked for,
because a result is cut at 200 rows. Its `time` is a time dimension and two dates, checked by
the tool, because Cube answered a one-item date range with a wrong number and no error. A
filter has eight operators and always values, since Cube ignores the values given with `set` and
`notSet`. `cube_meta()` shows the four views and no cube, and `cube_query` accepts only the
members it shows, which sets aside the expectation of unit 5's decision 3 that the agent reads
`meta.iri`.

Since 2026-12-21 `final_answer` departs from decision 5 of unit 6 under "Left to the builder". It
reads a text that is a number written out, such as `"96"`, as that number, an int when the text
has no decimal part and a float when it has one, and it changes the type of no other value. The
trace counts the values read this way in the field `read_from_text` of that call, so unit 7 can
report them. The owner decided it because the refusal had turned a right figure of
`gemma4:latest` into no answer, and two other wordings of the error did not help. No stored
answer holds such a text, which a guard checks, so the reading cannot make a right answer wrong.

Profiles are named sets of tools: `sql`, `cube`, `graph`, `cube+taxonomy`, `full` (taxonomy,
Cube and graph) and `full+sql`. One command asks one question:
`python -m semantic_lab.commands.ask --profile full --model qwen2.5-coder:7b "..."`, and it
prints each tool call as it happens.

The loop has a step limit. A tool error goes back to the model as the tool's result, so the
model can correct a query. Every run writes a trace as JSON lines: the question, the profile,
the model, each tool call with its arguments, its duration and the size of its result, and the
final answer.

`cube_query` takes a structured query and the client sends it to Cube's JSON endpoint. Cube
said in May 2026 that its SQL API is the main Core API from now on and that the JSON one stays
without new features, so the client lives in one module and can move to the SQL API without
touching the tool's contract.

A mixed question passes a result from one tool to the next through the model's context: the
graph returns lot or product keys and the model puts them in a Cube filter. There is no
composed tool in the first version. Every tool cuts its result at 200 rows and says so when it
does, and the planted recalls are sized so the list a mixed question carries stays well under
that. If small models still fail to carry the keys across, the report says so.

`taxonomy_search` returns concept keys together with the keys of everything narrower, so a
hierarchy question becomes one Cube filter on a list of keys.

The read-only Postgres role behind `sql_query` has to survive a rebuild. The seed command drops
and recreates all 17 tables, and a table's grants go with it, so the role needs
`pg_read_all_data`, or a grant written inside `schema.sql` so that every rebuild repeats it, to
keep its access afterwards.

Unit 6 took neither of the two as written. The rebuild makes the role when it is missing, sets
its password as a SCRAM verifier and grants it `select` on the 17 tables, in the transaction that
recreates them, so every rebuild repeats the grant. `pg_read_all_data` is ruled out: it keeps its
access after a rebuild, and it also reads `pg_authid`, where a spike got the start of the owner's
password hash. By Postgres defaults the role can still connect to the other databases of the
server, execute the functions granted to `public` and read the catalogs. Outside a read-only
transaction it can change its own password and create temporary tables, so `sql_query` keeps
every statement in one. Since 2026-12-21 the rebuild also refuses a role that holds a right outside
the 17 tables.

Neo4j Community has no roles, so there is no read-only database user. `graph_query` has three
defences. It runs in a read transaction, which refuses writes, and a test proves that a `CREATE`
sent through the tool fails. It refuses any query containing `CALL` or `LOAD CSV` before sending
it, since a read transaction does not stop those. Unit 6 widened that refusal to the words
`CALL`, `LOAD`, `SHOW` and `TERMINATE` and to any `\u`, because a read transaction runs `SHOW
SETTINGS` and `TERMINATE TRANSACTIONS` as well, and Neo4j decodes `\uXXXX` before it parses. The
check is blunt on purpose: it tells no string or comment from code. And the Neo4j container installs no extra
procedures and has file import switched off. The graph is also a projection that one command
rebuilds.

Unit 4 built the first defence: `graph/query.read` runs Cypher in a read transaction with a
timeout, and the tool calls it. Unit 6 built the refusal and the cut at 200 rows in
`graph/query.py`, so the reference Cypher of the `questions` command passes through them too.

On 2026-12-16 a read transaction also refused `CREATE CONSTRAINT`, `CREATE INDEX` and `CREATE
USER` with the code `Neo.ClientError.Statement.AccessMode`, and `DROP CONSTRAINT` with the same
message, so the first defence covers those schema and user commands as well as data writes. Tests
hold these four, and that the three creates run in a write transaction. A throwaway run saw
`CREATE DATABASE`, `ALTER USER` and `DROP USER` refused the same way, and `SHOW USERS` run in a
read transaction, with no test. The measured facts have the details.

## Evaluation

`python -m semantic_lab.commands.evaluate` runs every question under every profile for each
model named, and writes one row per run: correct or not, the number of steps, the seconds
taken, and which tools were called.

`final_answer` takes rows as lists of values in the column order the question declared. The
scorer compares values by position and ignores column names. A result is correct when it has
the expected rows and no others, matched on the identifying columns, with numbers compared to
a stated tolerance, text compared without regard to case or surrounding spaces, and row order
ignored unless the question asks for one. An extra column makes the answer wrong.

The tolerance is the question's own: half a cent for a column of euros, half a gram for one of
kilograms, and none for a count, which has to be equal. A value of another type than the stored
one is wrong, so the text "96" is not the number 96. The scorer pairs whole rows. A tolerance can
make one row of an answer like two stored rows, so it looks for a pairing that gives every
stored row a row of its own, and the verdict does not turn on the order of the rows. Where the
key of a stored answer is text or a count, that is the pairing on the identifying columns. It
is `evals/scorer.py`, built on 2026-12-09 ahead of unit 7 for the baseline below.

Every run uses temperature 0 and a fixed seed, and each question runs three times per profile
and model, since a local model can still vary. The report gives counts, such as 7 of 10 path
questions, by profile, model and question kind. It sets no pass mark: with about 30 questions
the numbers describe what happened on this question set and support no wider claim. With 6
profiles, 2 models and 3 repetitions that is about 1,080 runs, so the runner can take a subset
of profiles, models or questions.

The questions are split in two files from the first day: a development set used while tuning
prompts and tool descriptions, and a held-out set that is run only to report.

## A baseline before the agent

Built on 2026-12-09, ahead of units 4 to 7, so that the later units have a number to be held
against. `python -m tests.support.sql_baseline` gives a local model the schema, the rows of the
concept table and one development question, and takes one SQL query back. The query runs in a
read-only transaction and the scorer compares its rows with the stored answer. Nothing goes back
to the model. It is the `sql` profile with its loop taken away: the model cannot look at the
data first and cannot correct a query that failed, so a model that fails here may still succeed
under the `sql` profile of unit 6. The held-out questions are never asked.

The tool lives in `tests/support/` with the other tools that produce measured figures. It held
its own request to Ollama and its own guarded query, because the model interface and the
`sql_query` tool belonged to unit 6 and were designed there. Unit 6 chose to keep the baseline
and to send it through the agent's pieces: its request goes through `agent.ollama.chat`, its
query through `agent.tools.sql.read`, and it connects as the reader role. Its figure is the one
the `sql` profile is held against.

The read-only transaction keeps a query from writing, and it is no sandbox. Until unit 6 the
tool connected with the role of the settings, which on the test stack is a superuser, so a
model's query could read whatever the server could, and its rows go into the file of runs. It
now connects as the reader role of unit 6, which is refused the password hashes and the
server's files. That role reads the 17 tables whole, so the tool is still for a throwaway
stack, and a file of runs is read before it is committed. The text of `metric-organic-lots-2025`
was reworded on 2026-12-17, so a new run's prompt for it differs from the record of 2026-12-09.

The first runs are in `questions/baseline/` and their figures in the measured facts. Three of
the findings bear on later units:

1. At temperature 0 a different seed is no second sample. Both qwen models wrote the same query
   for the seeds 7, 8 and 9 on every question. The three repetitions planned under "Evaluation",
   with one fixed seed, would be the same request sent three times, so unit 7 decides what they
   vary or runs each question once.
2. The reply form changes the score. Taking the query through Ollama's structured output cost
   two of the three models a question each, against a fenced block in free text. Unit 6 chooses
   between tool calls and text with this in hand, beside the tool-call failure in the measured
   facts.
3. Most of the wrong answers that ran were wrong about a rule no schema states: a certification
   with no end date still covers a harvest, honey includes its grades, and an order line counts
   once however many of its flavour notes match. Unit 4 states neither of the first two. The graph
   leaves `validUntil` off an open-ended certification, as Postgres leaves it NULL, so a query
   still has to treat a missing end date as open. It stores the hierarchy of the taxonomies as
   `BROADER`, so honey and its grades are a walk over it, which a query still has to write. The
   graph stores no derived fact, and whether it should store that a certification covers a lot
   (`COVERED_BY`) is the owner's decision after unit 5. Unit 5 wrote the three rules into the
   semantic layer, each once, in the cube that owns it. The dimension `organic_at_harvest` of
   the cube `lots` holds the certification rule, the open end included. The cube
   `process_groups` joins a lot's process to every process above it in `concept_closure`, so a
   filter on `process.honey` takes its grades, and `product_flavours` does the same for the
   flavour notes. Cube counts an order line once however many of its notes match, because
   `products` joins `product_flavours` one to many and the measures sit on `order_lines`, whose
   key is unique. Two more rules live in a cube of their own: `line_lots` splits a line's
   amount, kilograms and margin over the lots of its batch by their shares, and `regions` holds
   that a lot's country is the parent of its cooperative's region. The same questions asked
   again are the comparison.

   Whether the graph stores `COVERED_BY` is still open. Unit 5 learned three things about it.
   The semantic layer had to write the coverage rule out in SQL, inside one dimension, and it
   had no ontology term to carry: `organic_at_harvest` points at `sl:standard`, the nearest
   term, which says less than the rule does. Unit 5's decision 4, under "Left to the builder",
   gives the mapping a way to hold a term no table stores, so a term `sl:coveredBy` (a lot, a
   certification) with `postgres: none` would cost one entry, and the Cube dimension and a
   `COVERED_BY` relationship would then point at the same term. As built, the Neo4j check
   refuses a Neo4j target on a property with `postgres: none`, so such an entry would also need
   that check to change or a table that holds the pairs. The rule would still be written twice,
   once in Cube's SQL and once in the projection, and nothing would hold the two against each
   other except the questions.

## Tests

The offline suite needs no model and no Docker. It covers the Turtle files, the mapping
checks, the generator, the scorer, and the agent loop driven by a scripted model that replays
a list of tool calls. Tests marked `db` start Postgres, Neo4j and Cube and check the
projection, the reference queries and that each reference Cube query gives the same numbers as
its reference SQL. Tests marked `model` call Ollama and run only on the Mac. CI runs ruff,
mypy, the offline suite and the `db` suite, and on a pull request it also runs the ontology
command with `--full`. It never runs `model`, because GitHub's runners have no Ollama.

## Conventions

Python 3.13 with `uv`. Runtime dependencies: `httpx`, `psycopg`, `neo4j`, `rdflib`, `pyshacl`
and `pyyaml`. `ruff check` and `mypy` pass, `scripts/check.sh` runs every offline check so the
check-gate mod can use it, and CI pins its actions to commits. Names are English, since the
repo will be shown to interviewers. Prose follows the humanizer rules. The repo carries its
own `AGENTS.md`, a `CLAUDE.md` that imports it, and a `CODING_STANDARDS.md`.

Ports avoid the two already taken, 5433 and 5434: Postgres on 5440, Neo4j on 7474 and 7687,
Cube on 4000.

## Order of work

1. Skeleton: the repo, `uv`, ruff, mypy, `scripts/check.sh`, CI, the compose file with three
   pinned images, `AGENTS.md`. It ends with a smoke test that each service answers.
2. Domain and seed: the Postgres schema, the generator, the planted facts, and the first
   questions with reference SQL. The four taxonomy files and `rdflib` arrive here too,
   earlier than first planned, because the seed needs the concept keys.
3. Ontology: the ontology, the SHACL shapes, the mapping file with its Postgres targets, the
   `ontology` command that runs the three checks and prints four lines (the first check has
   one line for the taxonomies and one for the ontology), and the checks themselves. The
   taxonomy files already exist from unit 2.
4. Knowledge graph: the projection into Neo4j, its constraints, the Neo4j targets in
   `mapping.yaml` with their check, and reference Cypher for the path questions.
5. Semantic layer: the Cube model and views, the Cube targets in `mapping.yaml`, the `meta.iri`
   check, and reference Cube queries that match the reference SQL.
6. Agent: the model interface, the loop, the tools, the profiles and the `ask` command.
7. Evaluation: the runner, the scorer, the two question files and the first report.
8. Comparison with NVIDIA Auto Ontology: point it at the seeded Postgres, let it draft its
   semantic layer with no hand edits, and score its answers on the same questions with the
   unit 7 scorer. It gets its own design first. Its README, read on 2026-11-18, says the
   default setup sends schema samples to NVIDIA's hosted models and needs four model roles
   (reasoning, non-reasoning, embedding and rerank). Nothing here has run it, so that design
   starts by measuring whether it runs on local models.

After that, each with its own design: a small web page for the demo, the AWS deployment, and
optional experiments (n10s, an MCP server over the same tools, vector search).

Unit 1 is built in a Claude Code session, because nothing can take an issue to a pull request
in a repo that does not exist. Once it is merged and `/issue-pipeline:setup` has run, units 2
to 7 can each be one or more GitHub issues for `/issue-pipeline:ship`.

## Later: ideas from AWS's Context Ontology Accelerator

AWS's Context Ontology Accelerator (COA,
[`aws/context-ontology-accelerator`](https://github.com/aws/context-ontology-accelerator), read
at release `v0.3.10` on 2026-11-19) does at production scale what this lab does by hand. It
reads a database's schema, induces an OWL ontology with R2RML mappings to SQL, stores named
metrics, and answers a question in tiers through an MCP server. Running it is not a candidate:
its getting-started guide prices a default deployment at "about $1,600/month" while idle, it
needs an AWS account, and its docs describe no local mode. Five of its ideas fit here. None is
built or designed. Each would get its own design, as an experiment after unit 7 unless its line
says otherwise.

1. The ontology as a query layer. COA's mappings let Ontop translate SPARQL over the ontology
   into SQL over the tables, so the data is never copied into a store. Here `mapping.yaml`
   already says which table and column each term comes from, and nothing queries the ontology:
   the `ontology` command only checks it. The experiment generates R2RML from `mapping.yaml`,
   runs Ontop beside Postgres, adds a `sparql_query` tool and an `ontology` profile, and gives
   the report a column for it. Ontop is a translator and holds no data, so this does not reopen
   the choice of Neo4j over a triple store. To confirm first: Ontop's image, its licence and
   its memory on this Mac. COA gives its Ontop task 1 vCPU and 2 GB by default.
2. A profile that calls no model. COA's first tier matches a question to a metric by name or
   synonym (an exact match, then a fuzzy string match at 0.88 or more), runs the metric's
   stored SQL as written, and declines when part of the question is left over. The same rule
   over Cube's measures gives the evaluation a baseline: how many questions a matcher answers
   before any model is asked.
3. Synonyms on measures. That first tier depends on each metric carrying synonyms. Here every
   ontology term has an English and a Spanish label, and `ontology.ttl` has no alternative
   labels. The change adds them to the measurable terms, copies them into each Cube member's
   `meta` beside `meta.iri`, returns them from `cube_meta()`, and extends the unit 5 check to
   them. It belongs in unit 5, and idea 2 needs it.
4. The spread across repetitions in the report. COA's context-manager README calls an A/B of
   one switch a null result because "every delta" sat "inside its cell's own seed spread".
   Unit 7 already runs each question three times. The report would print the spread beside
   each count and treat a difference inside it as no difference.
5. A mechanical ontology as a baseline for unit 8. COA's default induction makes one class per
   table, a datatype property per column and an object property per foreign key, before any
   model describes them. Deriving that from `schema.sql` with no model and comparing it with
   `ontology.ttl` shows what the hand modelling added (regions as concepts, `BatchComponent`,
   the two product subclasses) and gives unit 8 a second point of comparison.

Left out on purpose: COA's steward approval states, its roles and namespaces, its Bedrock
guardrails and its document pipeline, since GraphRAG is a non-goal here. Its MCP server has six
tools (`list_metrics`, `describe_schema`, `query`, `translate_sparql`, `rag_retrieval`,
`graph_traversal`), which changes nothing in the MCP experiment listed under "Order of work".
One caution for the AWS step comes from its docs: its guardrail rewrites a name in a question
to `{NAME}` before the model sees it, and its README measures the wrong answers that causes. A
guardrail here should leave a question's literals alone.

## Later: ideas from open-ontologies

open-ontologies
([`fabio-rovai/open-ontologies`](https://github.com/fabio-rovai/open-ontologies), read at
release `v3.0.1` on 2026-12-31) is one Rust binary that reads documents into an RDF graph,
reasons over OWL and validates against SHACL. Its README says it keeps a fact only when the
sentence quoted for it is found in the document, and that its reasoner writes a certificate
which a separate checker, proved in Lean 4, accepts or refuses. Running it is not a candidate.
Building a graph from documents and a description-logic reasoner are non-goals here. It is
also one person's project that changes fast. GitHub's list of its contributors, read on
2027-01-01, gives 1,719 commits by 32 contributors, 1,515 of them by one author and 55 by the
next, and it went from `v2.0.0` on 2026-09-21 to `v3.0.0` on 2026-12-27.
Nothing here has run it. Two of its ideas fit, both in unit 7's report. Neither is built or
designed. The first is cheapest in place before unit 7's runs, because its count is made
while a run still has its results. A trace written before it holds each call with its
arguments and no result, so completing it later means sending those calls to the stores
again, with no model. The seeded data should give the same results, except where a query
with no order was cut. Nothing here has tried that. The second reads what every trace
already holds.

1. Where the values of an answer came from. The rule about the quoted sentence has a
   counterpart here: when `final_answer` is accepted, count how many of its values were in a
   tool result of the same run. Unit 7 as designed records whether an answer was right and
   which tools were called. It cannot say whether the answer's values were in what those
   tools returned, because a trace holds the size of each result and never its rows
   (decision 14 of unit 6). The count would be made in the loop, which has every result, and
   written to the trace beside `read_from_text` as two numbers: the values of the answer and
   those of them found in a result. The report sorts an answer by whether every one of its
   values was found, which gives four cases: a right answer read whole from the results, a
   right answer with a value the model worked out or guessed, a wrong answer read whole from
   the results, where the query or the reading was wrong, and a wrong answer with a value no
   result held. The same check gives the figure "The agent" promises for mixed questions,
   whether a model carries the keys across: count the values of a `cube_query` filter that
   were in an earlier result of the run. That count sees a key the model made up or copied
   wrong. A key the model left out is in no filter, so the figure needs a second count, of
   the keys in the graph's result that the filter lacks. The three mixed questions filter on
   lot codes and product codes, which their texts do not give. On other questions a filter
   can hold a value the question itself gives, such as the `true` of `organic_at_harvest`,
   which is in no result and was never carried, so the count is taken on mixed questions only
   or leaves such a value out. The design of these counts has five things to settle.
   `ToolResult` holds the text the model is shown and a count of its rows, so the check
   either reads the values back from that text or the result carries them. What makes two
   values the same is the second. The scorer's tolerance and its reading of a text without
   regard to case live in `evals/`, which `agent/` may not import (decision 16 of unit 6), so
   a loop that compares exactly counts a right figure the model rounded as not read from a
   result. The third is a value inside a cell. A cell of `graph_query` can be a list or a
   map, and `taxonomy_search` gives the keys under a concept as a list in `narrower`, so the
   design says whether a value found only there counts as being in the result. The fourth is
   which result and which column hold the keys a filter should have. And a small count such
   as 3 can be in a result by chance, so the figure says more for a column of euros or
   kilograms than for a count.
2. Wrong answers after a cut result. open-ontologies asks of a slice of a graph whether it
   still entails each claim made from it. A tool here cuts its result at 200 rows or 6,000
   characters and the trace records `cut` for each call, so the report can count the wrong
   answers among the runs in which a result was cut and among the runs in which none was,
   with no change to the agent, by profile, model and question kind as its other counts are.
   The two figures say whether cuts and wrong answers go together. They cannot say that a cut
   made an answer wrong, because a cut falls where results are long, and a question with long
   results may be harder for other reasons.

Left out on purpose: its plans, blast radius reports and rollbacks for a change to an
ontology, since this one has 14 classes and changes in a pull request under the checks of the
`ontology` command. Two of its habits are here already. Its checker shares no code with its
engine, and `tests/evals/test_reference_answers.py` recomputes every stored answer in plain
Python from the in-memory dataset. It labels a figure it measured as measured, which
`measured-facts.md` does for this lab.

## Later: AWS

Nothing is designed here. Three constraints apply from the first unit so the later step stays
small: every address, port and credential comes from the environment; the model sits behind
the interface in `agent/`; and the whole stack runs from one compose file. The expected shape
is one EC2 machine with the compose stack and Ollama, Pulumi in Python, and a
script that starts and stops it around an interview. Neo4j Community runs there in its
container. Aura Free is the alternative for the graph: its limit is 200,000 nodes and 400,000
relationships, and it pauses after three days without use.

## To confirm in unit 1

These come from memory or from secondary sources and get checked against the running
services before anything is built on them:

- The Cube image and tag to pin, and its licence file. Cube's own article says Core is Apache
  2.0; a third-party listing put it at v1.8.18 on 2026-11-03.
- That Cube's metadata endpoint returns each member's `meta`.
- The Neo4j Community image and tag to pin, and that a write inside a read transaction fails.
- That `qwen2.5-coder:7b` returns well-formed tool calls through `/api/chat` for a tool with
  nested arguments such as `cube_query`. It does not: it leaves `tool_calls` empty and writes
  the call into the content. Unit 6 settled it by taking the call through Ollama's structured
  output, and the measured facts hold the runs.

## Left to the builder

The exact Postgres columns, the Cypher constraints, whether order lines are nodes or
relationships (inside the 100,000-node limit), the prompt text, the trace field names, and how
the `db` tests start their containers.

Unit 4 settled these as follows:

1. An order line is a relationship, `(:Order)-[:CONTAINS {lineNo, bags, unitPrice, amount, kg}]->(:RoastBatch)`.
   The ontology keeps `sl:OrderLine` as a class because RDF has no properties on a relation. The
   line's product is the batch's product, so `sl:sells` has the target `none`.
2. A batch component is a relationship for the same reason, `(:RoastBatch)-[:ROASTED_FROM {share}]->(:Lot)`.
3. With 1 and 2 the graph holds 24,239 nodes for the default seed, far under the limit of 100,000.
4. A subclass is a second label: a blend is `(:Product:Blend)`.
5. A taxonomy concept is a `(:Concept {key, scheme, iri, labelEn, labelEs})` and reaches its parent
   by `[:BROADER]`. The graph keeps no closure table, because `[:BROADER*0..]` walks the
   hierarchy. Concepts are no ontology class, so they have no entry in the mapping, and `Concept`
   and `BROADER` are reserved names.
6. A label is the class's local name, a relationship type is the property's local name in upper
   snake case and a property name is the datatype property's local name. The mapping writes
   each one out, so this is a habit of the file, and `test_the_neo4j_targets_of_the_file` in
   `tests/rdf/test_mapping.py` pins the repository's file to it.
7. A `Decimal` becomes a float, because Neo4j has no decimal type.
8. Ten uniqueness constraints: on `code` for the nine classes keyed by one code, and on
   `Concept.key`. `Certification` has none, because its key crosses the `HELD_BY` relationship.
   Community refuses existence and type constraints.
9. A rebuild makes the constraints first and then, in one write transaction, deletes the graph,
   loads it and counts it. A count that differs from the rows raises, and the old graph stays.

Unit 5 settled these as follows:

1. The cubes follow the tables and the views follow the questions. A cube is one table, or one
   SQL statement where a rule lives: `line_lots`, `process_groups`, `product_flavours` and
   `regions`. The four views are what a person asks about: `sales` (order lines),
   `order_totals` (orders), `origin_sales` (sales attributed to lots) and `lot_supply` (lots).
   Every reference Cube query goes through a view. The cubes stay public, so a test can compare
   every member Cube compiles with what the offline reader found, and unit 6 decides what
   `cube_meta()` shows.
2. A rule no schema states is written once, in the cube that owns it. Finding 3 under "A
   baseline before the agent" names each rule and its cube.
3. `meta.iri` holds the full IRI, such as `https://semantic-lab.example/ontology#amount`,
   because Cube returns `meta` as written and the agent will read it.
4. The margin has a term of its own, `sl:margin`: a datatype property of `sl:OrderLine` with
   the range `xsd:decimal`, `postgres: none`, `neo4j: none` and the one Cube member
   `line_lots.margin`. Pointing that member at `sl:amount` would leave the check unable to tell
   revenue from margin. `lots.organic_at_harvest` carries the existing term `sl:standard` and
   gets no term of its own, because a term for a certification that covers a lot is the same
   decision as `COVERED_BY`.
5. A class's Cube members are its count measures and its primary-key dimensions. An object
   property's members are dimensions, a primary key included, so the synthetic keys of
   `product_flavours`, `process_groups` and `regions` carry the property they stand for. A
   datatype property's members are measures other than a count and dimensions that are no
   primary key. So a primary key may sit under a class or an object property and never under a
   datatype property, and a count measure sits under a class only. The third mapping check
   enforces this.
6. A question's reference Cube query is a `[question.cube]` table in its TOML file: the query,
   sent to Cube as written, the member that fills each column, and the decimals each number
   column is rounded to. The `questions` command rounds half up in `Decimal`, as Postgres rounds
   a numeric, and then compares the rows with the stored answer as it compares the SQL's, row
   for row. A comparison of floats could go either way on Cube's 80,339.5825 against the stored
   80,339.583.
7. The `healthcheck` cube is gone. Its `meta.iri` named no ontology term, and the smoke probe
   now counts the real cubes and views.
8. The smoke probe goes through the client in `semantic/client.py`. The `questions` command
   gives one request up to `HTTP_TIMEOUT_SECONDS`, 20 s, which is longer than the 13.8 s Cube
   held a long query before it answered "Continue wait". `load` then asks again every
   `PAUSE_SECONDS`, 1 s, for up to `LOAD_TIMEOUT_SECONDS`, 60 s.
9. The graph command runs all three mapping checks, the Cube one included, because they are one
   function, and a graph rebuilt from a mapping whose Cube targets are wrong would come from a
   file the repository calls broken.
10. Six questions were added, so the set holds 27: 18 for development and 9 held out. Three are
    mixed questions, which this design gave to unit 5, and three turn on the certification rule
    or the process hierarchy. A mixed question's Cube query carries the keys in its filter,
    under a comment that names the path question that gives them. Its reference SQL derives the
    keys, so a wrong key shows as `DRIFT`.

One known limit was found while building unit 5 and stays as it is. The YAML loader that
refuses a key written twice exists twice, in `rdf/mapping.py` and in `semantic/model.py`,
because neither layer may import the other. The views `sales` and `order_totals` show the
customer's code as `customer_code`, and `sales` shows the product's code as `product_code`, so
the Cube query of `metric-top-customers-kg-2025` groups by the customer's code and name as its
SQL does, and the two mixed questions on products filter by the products' codes.

Unit 6 settled these as follows:

1. The call comes through Ollama's structured output with a strict schema: the request carries
   a JSON schema in `format` with one branch for each tool, and the reply's content is
   `{"tool": ..., "arguments": {...}}`. In the spike every run under a schema gave a call that
   could be read at every step. Ollama's `tools` is ruled out for the two qwen models, which
   never fill `tool_calls`, and the loose schema for `gemma4:latest`, which copied the schema
   into its arguments. The interface keeps the form inside `agent/ollama.py`, where a second
   form can be added without a change to the loop.
2. The model interface asks for the next call: `Model.next_call(system, question, turns,
   tools)` returns a `Reply` that holds a `Call` or none. The loop owns the conversation as the
   question and a list of turns, and a provider turns that into its own messages.
3. The third identical call in a row ends the run with the outcome `repeated_call`, whether the
   two before it were refused or answered. One repeat is let through, because `gemma4:latest`
   with its thinking off corrected a refused call on the third try.
4. The step limit is 10. The longest run of the spike that reached an answer took 6 steps.
5. `final_answer` makes no value into another type, and it refuses a text that is a number
   written out, such as `"96"`, with the words `write the number 96 without quotes`. A tool
   shows a number as a JSON number and a date as its ISO text, through the function that writes
   the stored answers, so a model that copies a value hands the scorer the type the stored answer
   has. A guard holds that no stored answer has such a text. The rest of the check is the shape:
   a list of rows, each a list of texts, numbers, booleans and nulls, all of one width, and of
   the width of `columns` when the caller named them.
6. `cube_meta()` shows the four views and nothing of the cubes, without each member's IRI, and
   `cube_query` accepts only members it shows. The views are what every reference query uses,
   the cubes would add 3,586 characters and a second way to every number, and the IRI adds 2,289
   characters that no tool takes as an argument. This sets aside the expectation in unit 5's
   decision 3 that the agent reads `meta.iri`.
7. `cube_query` takes `measures`, `dimensions`, `filters`, `time`, `order` and `limit`. The
   design names the first four. `time` is a time dimension and two dates, both checked by the
   tool. A filter has eight operators and always values: Cube's `set` and `notSet` are left out,
   because Cube ignores the values given with them and `gemma4:latest` took `set` for "is one of"
   in 7 of its 27 spike runs, 6 of which did not end right.
8. `graph_schema()` is written from the `GraphSchema` of the mapping and asks Neo4j nothing. The
   rebuild already holds the graph to that schema, and the server's own schema comes through
   `CALL`, which `graph_query` refuses.
9. The refusal lives in `graph/query.read`, so the reference Cypher of the `questions` command
   passes through it as well. The first version named `CALL`, `LOAD` and any `\u`. Unit 6 added
   `SHOW` and `TERMINATE` after a read transaction ran `TERMINATE TRANSACTIONS` and ended
   another session's query. The check is blunt on purpose: it refuses `CALL { ... }` subqueries
   and a text such as `'call'` too, and the error says why.
10. The read-only role gets its access from the rebuild. `seed.load.rebuild` makes the role when
    it is missing, sets its password as a SCRAM verifier and grants `select` on the 17 tables,
    in the transaction that recreates them. `pg_read_all_data` is ruled out because it reads
    `pg_authid`. A role that exists loses the attributes and settings it had, and one that
    belongs to another role, has a reserved name or is a superuser is refused. The role's name
    and password come from one new setting, `SEMANTIC_LAB_POSTGRES_READER_DSN`, which is also
    the address `sql_query` connects to.
11. `sql_query` reads through a server-side cursor, as the baseline does, in a read-only
    transaction, with one budget of 30 s for the whole read. Before the `DECLARE` and before
    each `FETCH` it sets `statement_timeout` to what is left.
12. A tool's result is cut at 200 rows and at 6,000 characters, whichever comes first, and says
    which. Rows of codes and numbers cost a token for every 1.15 to 1.6 characters, so 200 rows
    of seven columns would take 8,390 tokens of a window of 16,384.
13. A store that does not answer ends the run with the outcome `service_error`. An error the
    model can act on goes back to it. `ToolError` and `ServiceFailure` are the two, and each
    tool sorts its failures into them.
14. The trace is one file for each run, written by the command from the loop's events. The
    loop blanks every secret it was given in each event and in each text it shows the model, so
    the tools need no knowledge of the credentials. A trace holds the size of each tool's
    result, never its rows, and the rows of the final answer.
15. The baseline goes through the agent's pieces and stays. Its request goes through
    `agent.ollama.chat`, its query through `agent.tools.sql.read`, and it connects as the reader
    role. Its figure is the one the `sql` profile is held against. The 18 development questions
    have no kept baseline run yet: the run of `qwen2.5-coder:3b` on 2026-12-19 that the measured
    facts describe left no file.
16. The JSON form of a value moved from `evals/questions.py` to `domain/values.py`. The tools and
    the stored answers share it, `agent/` may not import `evals/`, and unit 7's runner in
    `evals/` will import `agent/`.
17. The request turns the model's thinking off. On the eight cases of the spike `gemma4:latest`
    answered 5 right with it off and 4 with it on, in under a quarter of the time, and one reply
    with it on ran into the cap on its length. Eight cases settle little, so the value is one
    constant in `agent/ollama.py`.
