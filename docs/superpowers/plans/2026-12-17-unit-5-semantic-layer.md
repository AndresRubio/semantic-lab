# Unit 5, the semantic layer in Cube Core: implementation plan

> For agentic workers: REQUIRED SUB-SKILL: use superpowers:subagent-driven-development to
> implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking. One
> writer at a time, each task reviewed before the next one starts, and one review of the whole
> branch at the end.

Goal: the Cumbre Coffee tables get a Cube model of cubes and views, every Cube member carries
the IRI of the ontology term it measures, `ontology/mapping.yaml` names the Cube members of
every term and the mapping check holds the two against each other, and every metric, hierarchy
and mixed question gets a reference Cube query that gives the stored answer.

Architecture: `cube/model/` holds ten cubes and four views written by hand. `semantic/model.py`
reads those files into one value of `domain/semantic.py`, a `SemanticModel`, and
`domain/semantic.problems` checks it against the mapping and the ontology offline.
`domain/checks.py` is the one place that says which mapping checks run and in which order.
`semantic/client.py` is the only module that speaks to Cube: it signs each request, waits while
Cube says "Continue wait" and turns Cube's text numbers into `Decimal`. A command opens the
HTTP client and passes it in. The `questions` command learns to run a question's Cube query
after its SQL and its Cypher.

Tech stack: Python 3.13, `httpx` and `pyyaml` (both already dependencies),
`cubejs/cube:v1.8.26`, `postgres:17.12`.

Spec: `docs/superpowers/specs/2026-11-16-semantic-lab-design.md`, sections "Four terms as this
repo uses them" (the last paragraph), "Architecture" (the mapping and check 2), "Questions the
system must answer", "The agent" (`cube_meta`, `cube_query`), "A baseline before the agent"
(finding 3), "Tests" and item 5 of "Order of work". Read `AGENTS.md` and `CODING_STANDARDS.md`
first.

What this unit leaves out, on purpose:

- The agent's tools. `cube_meta()` and `cube_query(...)` are unit 6's. This unit builds what
  they stand on: `Cube.meta` and `Cube.load`. The cut at 200 rows is the tool's.
- A stored `(:Lot)-[:COVERED_BY]->(:Certification)` in the graph. It is the owner's decision
  after this unit. "What unit 5 learned about it" below is what this plan hands over.
- Synonyms on measures (idea 3 of "Later: ideas from AWS's Context Ontology Accelerator"). The
  design says none of those ideas is designed and each gets its own design.
- Pre-aggregations, Cube Store and the SQL API. The stack stays at three containers.
- Hiding the cubes behind the views with `public: false`. Unit 6 decides what `cube_meta()`
  shows. Until then the cubes stay public, which lets a test compare every member Cube
  compiled with what the offline reader found.
- Members no question needs: the product category, the lot's variety, farms, shipments, roast
  batches and quality incidents have `cube: none`. A recall has no Cube member, as the design
  says.

## Global constraints

- Python 3.13 with `uv`. No new dependency.
- The generator's rows do not change. `PINNED` in `tests/seed/test_generate.py` and the 21
  existing files of `questions/expected/` stay byte for byte as they are. Six files are added.
- Every address, port and credential comes from the environment through `config.load`. A
  timeout is a named constant in code.
- `domain/` imports only the standard library. `semantic/` imports `domain/` and no other
  layer, and never `pg`, `bolt`, `probes` or `redaction`: a command opens the HTTP client and
  passes it in, and a command redacts an error before it prints it.
- No message, result or exception text holds the Cube secret or a signed token.
- No command names `.env` or `.env.example`. Use `tests/stack.env`.
- Work happens in the worktree `.claude/worktrees/brave-chaplygin-6487dd` on the branch
  `unit-5-semantic-layer`, cut from `unit-4-graph` at `4501fef` while pull requests 10 and 11
  were open. Never run a git command in the main checkout.
- One writing agent in the worktree at a time. A reviewer may run beside a writer.
- `uv run pytest -m db` runs without `-n`, one run per machine, and every checkout shares the
  project name `semantic-lab-test`. Say so to the session that started this one before a task
  starts the stack, and check `docker ps` first.
- Names are English. Prose follows the humanizer rules. Comments and docstrings keep the
  reason and drop the history.
- Commits are one plain sentence, carry no attribution line and are authored as
  `AndresRubio <2109109+AndresRubio@users.noreply.github.com>`. Stage by path, never
  `git add -A`. `scripts/check.sh` passes before each commit, and no commit uses `--no-verify`.
- Nothing is pushed and no pull request is opened until the owner says so.

## Measured before planning

A spike on 2026-12-17 ran `cubejs/cube:v1.8.26` and `postgres:17.12` under a project name of
its own (`semantic-lab-spike5`, ports 5442 and 4002, default seed), so the shared test stack
was never touched. It used a throwaway model and scratch scripts that were not kept. Task 8
takes every figure that goes into `measured-facts.md` again from the real model, a test or a
command.

The metadata:

- `/cubejs-api/v1/meta` lists cubes and views in one `cubes` array, each with `type` `cube` or
  `view`. A view member is named `<view>.<name>`, carries the `meta` of the cube member it
  includes and names that member in `aliasMember`. So `meta.iri` is written once, on the cube.
- A primary-key dimension is hidden: it is absent from `/meta` and a query that names it is
  refused with "You requested hidden member". A view that includes it under an alias shows it
  and can be queried by it.
- Cube returns `meta` as written. It does not expand a prefix.

The answers. Every query below gave the stored answer of its question:

| Question | What Cube needed |
|---|---|
| Revenue by quarter 2025 | a string dimension `to_char(ordered_on, 'YYYY-"Q"Q')` gives `2025-Q1` |
| Orders by segment 2024, top five customers by kilograms | a count and a sum, `order` with two keys and `limit` |
| Organic lots 2025 (96) | a boolean dimension whose SQL is the `exists` with `valid_until is null or ...` |
| Kilograms of fruity coffees 2025 (168,996) | a filter on a cube joined `one_to_many` twice over. Cube counted each order line once: 18,646 lines |
| Revenue by country and by continent 2025 | one cube over `concept` joined to itself twice: region, country, continent |
| Margin by process 2025, kilograms of honey 2024 | a cube over `concept_closure`, so a lot stands under its process and every process above it |
| Average order value by segment 2025 | a dimension whose SQL is a correlated `sum` over the order's lines, and an `avg` measure of it |

The wire:

- A number arrives as text with every digit Postgres gave: `'2443793.20'`, `'96'`,
  `'963.5182787797817858'`, `'80339.58250'`. A boolean arrives as a JSON boolean. A time
  dimension with a granularity arrives as `'2025-01-01T00:00:00.000'`.
- The reply's `annotation` gives each member's `type` (`number`, `string`, `time`, `boolean`).
- The stored answer of the honey question is 80,339.583 and Cube's sum is 80,339.5825. The
  scorer's float comparison let it through by 5e-12. A reference check that compares floats
  can go either way on such a value, so the check rounds in `Decimal` as Postgres does.
- A query Cube refuses is HTTP 400 with `{"error": ...}`. No token and a wrong token are both
  HTTP 403. A model that does not compile leaves `/readyz` at 200 and makes `/meta` and `/load`
  answer HTTP 500 with "Compile errors".
- A query that ran 12 s came back as HTTP 200 with `{"error": "Continue wait"}` after 13.8 s.
  The same request sent again returned the rows.
- In production mode Cube does not read a changed model file. A restart of the container
  does, and `/readyz` answered 200 within 2 s of it.
- Cube caches a result. After a row was added to `sales_order`, the same count query still
  gave the old number 12 s later and the new one at the next reading, about 25 s after the
  write. A query that had never run saw the new row at once. `renewQuery` inside the query is
  refused.
- The Cube container stood at 132.8 MiB with the spike model loaded.

## Decisions

The design leaves these to the builder. The owner can overturn any of them in review. Decision
4 is the one this plan asks the owner about before the build starts.

1. The cubes follow the tables and the views follow the questions. A cube is one table, or
   one SQL statement where a rule lives. The four views are what a person asks about: `sales`
   (order lines), `order_totals` (orders), `origin_sales` (sales attributed to lots) and
   `lot_supply` (lots). Every reference query goes through a view.
2. A rule no schema states is written once, in the cube that owns it:
   - `lots.organic_at_harvest` holds the certification rule, the open end included.
   - `process_groups` and `product_flavours` are built on `concept_closure`, so a filter on
     `process.honey` takes its grades and a filter on `flavour.fruity` takes every note under it.
   - Cube keeps an order line counted once however many of its notes match, because
     `products` joins `product_flavours` as `one_to_many` and the measures sit on
     `order_lines`, whose key is unique.
   - `line_lots` holds the attribution: a line's amount, kilograms and margin times the share.
   - `regions` holds that a lot's country is the parent of its cooperative's region.
3. `meta.iri` holds the full IRI, `https://semantic-lab.example/ontology#amount`, because
   Cube returns it as written and the agent will read it.
4. The margin gets an ontology term, `sl:margin`, with `postgres: none` and `neo4j: none`. The
   margin of an order line is its amount less its kilograms times its batch's cost per
   kilogram, and no column holds it. The design already says any of the three targets may be
   `none`. The alternative is to point `line_lots.margin` at `sl:amount`, which makes the check
   unable to tell revenue from margin. `lots.organic_at_harvest` carries `sl:standard`, an
   existing term, and gets no term of its own in this unit, because a term for "a
   certification covers a lot" is the same decision as `COVERED_BY`.
5. A class's Cube members are its count measures and its primary-key dimensions. An object
   property's members are dimensions, a primary key included, so the synthetic keys of
   `product_flavours`, `process_groups` and `regions` carry the property they stand for. A
   datatype property's members are measures other than a count and dimensions that are no
   primary key. The check enforces this.
6. The reference Cube query of a question is a TOML table, sent to Cube as written, with the
   member that fills each column and the decimals a number column is rounded to. The check
   rounds half up in `Decimal` and then compares as the SQL check does, row for row.
7. The `healthcheck` cube goes. Its `meta.iri` is no ontology term, and the smoke probe now
   has real cubes to count.
8. The probe goes through the client, which `CODING_STANDARDS.md` left for this unit to decide.
9. The graph command runs all three mapping checks, the Cube one included, because the
   composition is one function. A graph rebuilt from a mapping whose Cube targets are wrong
   would be a graph built from a file the repository calls broken.
10. Six questions are added, so the set reaches 27: three mixed ones, which the design gave to
    this unit, and three that turn on the two rules. A mixed question's Cube query has the keys
    written into its filter, with a comment that says the graph gives them. Its reference SQL
    derives them, so a wrong key shows as `DRIFT`.

## The model

Ten cubes in `cube/model/cubes/`, one file each. `pk` marks the primary key. Every member has
a `description` in one sentence and `meta.iri`.

| Cube | Source | Joins | Dimensions (term) | Measures (term) |
|---|---|---|---|---|
| `order_lines` | `order_line` | `orders`, `products` many to one | `id` pk (`OrderLine`) | `revenue` sum of `amount` (`amount`), `kg` (`kg`), `bags` (`bags`), `count` (`OrderLine`) |
| `orders` | `sales_order` | `customers` many to one | `code` pk (`Order`), `ordered_on` time (`orderedOn`), `quarter` (`orderedOn`), `value`, the sum of the order's lines (`amount`) | `count` (`Order`), `average_value` avg of `value` (`amount`) |
| `customers` | `customer` | | `code` pk (`Customer`), `name` (`name`), `segment`, `city`, `country` | `count` (`Customer`) |
| `products` | `product` | `product_flavours` one to many | `code` pk (`Product`), `name` (`name`) | `count` (`Product`) |
| `product_flavours` | SQL: `product_flavour` with `concept_closure` and `concept` | | `id` pk, `flavour_key`, `flavour` (all `flavourNote`) | |
| `line_lots` | SQL: `order_line` with `roast_batch` and `roast_batch_lot` | `orders`, `lots` many to one | `id` pk (`OrderLine`) | `revenue` (`amount`), `kg` (`kg`), `margin` (`margin`) |
| `lots` | `lot` | `cooperatives` many to one, `process_groups` one to many | `code` pk (`Lot`), `harvested_on` time (`harvestedOn`), `organic_at_harvest` boolean (`standard`) | `count` (`Lot`), `weight_kg` sum (`weightKg`) |
| `process_groups` | SQL: `concept_closure` with `concept`, scheme `process` | | `id` pk, `group_key`, `group` (all `process`) | |
| `cooperatives` | `cooperative` | `regions` many to one | `code` pk (`Cooperative`), `name` (`name`) | |
| `regions` | SQL: `concept` joined to itself twice, scheme `geo` | | `key` pk, `region`, `country`, `continent` (all `inRegion`) | |

Four views in `cube/model/views/`, one file each:

| View | Members |
|---|---|
| `sales` | `revenue`, `kg`, `bags`, `lines` (the count) from `order_lines`; `ordered_on`, `quarter` from `orders`; `customer_code` (the key), `customer`, `segment`, `city`, `country` from `customers`; `product_code` (the key), `product` from `products`; `flavour_key`, `flavour` from `product_flavours` |
| `order_totals` | `orders` (the count), `average_value`, `ordered_on`, `quarter` from `orders`; `customer_code` (the key), `customer`, `segment`, `city`, `country` from `customers` |
| `origin_sales` | `revenue`, `kg`, `margin` from `line_lots`; `ordered_on`, `quarter` from `orders`; `lot`, `organic_at_harvest` from `lots`; `process_key`, `process` from `process_groups`; `cooperative` from `cooperatives`; `region`, `country`, `continent` from `regions` |
| `lot_supply` | `lots` (the count), `weight_kg`, `harvested_on`, `organic_at_harvest`, `lot` from `lots`; `process_key`, `process` from `process_groups`; `cooperative` from `cooperatives`; `region`, `country`, `continent` from `regions` |

A date column is cast with `::timestamp` in a time dimension. A reference query names a year as
`dateRange: ["2025-01-01", "2025-12-31"]`.

## The Cube targets

Every entry of `ontology/mapping.yaml` gains one line, `cube: ...`, after its `neo4j` key: a
list of cube members, or `none` written out.

| Term | `cube` |
|---|---|
| `sl:OrderLine` | `[order_lines.id, order_lines.count, line_lots.id]` |
| `sl:Order` | `[orders.code, orders.count]` |
| `sl:Customer`, `sl:Product`, `sl:Lot` | the cube's `code` and `count` |
| `sl:Cooperative` | `[cooperatives.code]` |
| The other eight classes | `none` |
| `sl:amount` | `[order_lines.revenue, orders.value, orders.average_value, line_lots.revenue]` |
| `sl:kg` | `[order_lines.kg, line_lots.kg]` |
| `sl:bags`, `sl:margin`, `sl:weightKg`, `sl:harvestedOn` | their one member |
| `sl:orderedOn` | `[orders.ordered_on, orders.quarter]` |
| `sl:name` | `[customers.name, products.name, cooperatives.name]` |
| `sl:segment`, `sl:city`, `sl:country` | the `customers` dimension |
| `sl:standard` | `[lots.organic_at_harvest]` |
| `sl:flavourNote`, `sl:process`, `sl:inRegion` | the three or four dimensions of `product_flavours`, `process_groups`, `regions` |
| Every other property | `none` |

`sl:margin` is new: a datatype property with the domain `sl:OrderLine`, the range
`xsd:decimal`, a label in English and in Spanish, `postgres: none`, `neo4j: none` and
`cube: [line_lots.margin]`.

## The questions

The twelve metric and hierarchy questions of today get a Cube reference. Six questions are
new. Each has reference SQL, a stored answer, a recomputation in plain Python in
`tests/evals/test_reference_answers.py` and a Cube reference.

| Id | File | Text in short | Cube query |
|---|---|---|---|
| `mixed-revenue-of-recalled-lots` | dev | The revenue attributed to each recalled lot, over all dates: lot code and euros | `origin_sales.revenue` by `lot`, filtered to the recalled lots |
| `mixed-revenue-2025-of-products-from-cerro-alto` | dev | The 2025 revenue of each product roasted from lots of the cooperative Cerro Alto: product and euros | `sales.revenue` by `product_code` and `product`, filtered to those products' codes |
| `metric-organic-revenue-2025` | dev | The 2025 revenue attributed to lots that were organic at harvest | `origin_sales.revenue`, `organic_at_harvest` true |
| `hierarchy-lots-by-process-2025` | dev | The lots harvested in 2025 under each of washed, natural and honey: process and count | `lot_supply.lots` by `process`, three process keys |
| `mixed-revenue-2025-of-blends-with-a-recalled-lot` | held-out | The 2025 revenue of each blend that used a recalled lot: product and euros | `sales.revenue` by `product_code` and `product`, filtered to those blends' codes |
| `metric-organic-weight-2024` | held-out | The kilograms of green coffee harvested in 2024 in lots organic at harvest | `lot_supply.weight_kg`, `organic_at_harvest` true |

The text of each names its columns and states its rule in full, as today's questions do. Task
7 checks that no mixed question's key list passes 200 rows and picks another path if one does.

A Cube reference in the TOML file:

```toml
[question.cube]
members = ["origin_sales.country", "origin_sales.revenue"]
places = { revenue = 2 }

[question.cube.query]
measures = ["origin_sales.revenue"]
dimensions = ["origin_sales.country"]
timeDimensions = [{ dimension = "origin_sales.ordered_on", dateRange = ["2025-01-01", "2025-12-31"] }]
```

## What unit 5 learned about `COVERED_BY`

To hand to the owner with the pull request, and to check again once the build is done:

1. The semantic layer had to write the coverage rule out in SQL, inside one dimension, and it
   had no ontology term to carry. `lots.organic_at_harvest` points at `sl:standard`, which is
   the nearest term and says less than the rule does.
2. Decision 4 gives the mapping a way to hold a term no table stores. A term
   `sl:coveredBy` (a lot, a certification) with `postgres: none` would cost one entry. With it
   the Cube dimension and a `COVERED_BY` relationship would point at the same term, and the
   rule would have one name in three places.
3. The rule would still be written twice, once in Cube's SQL and once in the projection, and
   nothing would hold the two against each other except the questions.

## Review focus

The inputs most likely to bite a person, each with the task that pins it:

1. A Cube member with no `meta.iri`, with an IRI that is no ontology term, or listed under
   another term's entry, and an entry that names a member no cube has. Expected: the mapping
   line of the `ontology` command names the member and the term, offline. Task 5.
2. A model file Cube reads differently from the offline reader. Expected: a `db` test holds
   every member of `/meta`, with its `meta.iri`, against the reader's value. Task 3.
3. Cube answering "Continue wait", HTTP 500 on a broken model, HTTP 403, a body that is no
   JSON, or nothing at all. Expected: `load` asks again until its timeout, and each failure is
   one line with no secret and no token in it. Task 2.
4. A number on the edge of rounding, a count, a null and a column the query did not return.
   Expected: a `Decimal` rounded half up to the stated places, a count as an integer, a
   missing member as that question's error. Task 6.
5. The `questions` command with Cube down, with a question whose Cube query is refused, and
   right after a reseed. Expected: one line on stderr and exit 1, `ERROR <id>  cube: ...` and
   the next question still runs, and the documents say that Cube may serve an answer about
   25 s old. Tasks 6 and 8.
6. A property with `postgres: none`: the export, the graph schema, the swaps of
   `mutate_mapping` and a term with no target at all. Expected: the export writes nothing for
   it, a Neo4j target on it is refused, and an entry with three `none` is refused. Task 4.

## File structure

```
cube/model/cubes/                     create ten files, delete healthcheck.yml
cube/model/views/                     create four files
ontology/ontology.ttl                 modify: sl:margin
ontology/mapping.yaml                 modify: a cube line on each entry, the entry of sl:margin
src/semantic_lab/
  domain/checks.py                    create: mapping_problems, the one composition
  domain/semantic.py                  create: SemanticModel and the check of the Cube targets
  domain/mapping.py                   modify: the cube field, a property with no Postgres target
  domain/graph.py                     modify: a Neo4j target needs a Postgres target
  domain/errors.py                    modify: ModelError
  rdf/mapping.py                      modify: read the cube key and `postgres: none`
  semantic/client.py                  create: Cube, Result, QueryError, ServiceError
  semantic/model.py                   create: load_model
  probes.py                           modify: the cube probe goes through the client
  evals/questions.py                  modify: CubeReference
  evals/reference.py                  modify: from_cube
  commands/ontology.py, graph.py      modify: mapping_problems, the model's folder
  commands/questions.py               modify: check each Cube reference
questions/dev.toml, heldout.toml      modify: twelve references, four and two new questions
questions/expected/                   create: six answers
tests/                                mirrors each file above, see the tasks
tests/support/mutate_mapping.py       modify: mapping_problems, the model in World
tests/guards/test_layers.py           modify: semantic may import domain
AGENTS.md, CODING_STANDARDS.md, README.md, the design, measured-facts.md   modify in Task 8
```

---

### Task 1: one function for the mapping checks

**Files:**
- Create: `src/semantic_lab/domain/checks.py`, `tests/domain/test_checks.py`
- Modify: `src/semantic_lab/commands/ontology.py`, `src/semantic_lab/commands/graph.py`,
  `tests/support/mutate_mapping.py`

**Interfaces:**

```python
def mapping_problems(mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy) -> tuple[str, ...]:
    """The problems of the first mapping check that has any, in the order the checks build on
    each other: the Postgres targets, then the Neo4j targets."""
```

- [ ] **Step 1: write the failing tests.** With the repository's files the result is empty. A
  mapping with a Postgres fault and a Neo4j fault gives the Postgres lines only. A mapping
  with a Neo4j fault alone gives that line.
- [ ] **Step 2: run them and see them fail.** `uv run pytest tests/domain/test_checks.py -q`
- [ ] **Step 3: implement, and replace the three call sites.** No output of any command
  changes.
- [ ] **Step 4:** `uv run pytest tests/domain tests/commands tests/support tests/guards -q -n auto -m "not db and not model"`
- [ ] **Step 5: `scripts/check.sh`, then commit**: "The mapping checks run from one function."

### Task 2: the Cube client, and the probe through it

**Files:**
- Create: `src/semantic_lab/semantic/client.py`, `tests/semantic/test_client.py`,
  `tests/semantic/test_client_db.py`
- Modify: `src/semantic_lab/probes.py`, `tests/test_probes.py`,
  `tests/semantic/test_cube_meta_db.py` (its two tests move into `test_client_db.py`)

**Interfaces:**

```python
HTTP_TIMEOUT_SECONDS = 10.0   # one request; a command gives it to httpx.Client
LOAD_TIMEOUT_SECONDS = 30.0   # how long load keeps asking while Cube says "Continue wait"

class QueryError(Exception):
    """A query Cube refused, as one line."""

class ServiceError(Exception):
    """Cube did not answer as its API promises, as one line with no secret in it."""

@dataclass(frozen=True)
class Result:
    rows: list[dict[str, object]]   # member -> value; a number member holds a Decimal or None

@dataclass(frozen=True)
class Cube:
    http: httpx.Client
    url: str
    secret: str = field(repr=False)
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep

    def ready(self) -> None: ...                       # returns on HTTP 200, else ServiceError
    def meta(self) -> list[dict[str, Any]]: ...        # the cubes and views of /v1/meta
    def load(self, query: Mapping[str, object], timeout: float = LOAD_TIMEOUT_SECONDS) -> Result: ...
```

- [ ] **Step 1: write the failing offline tests** with `httpx.MockTransport`. `load` posts
  `{"query": ...}` to `/cubejs-api/v1/load` with a token that `token.sign` gives for the
  clock's second. A member whose annotation type is `number` becomes a `Decimal` with the
  digits of the text (`'80339.58250'`), a null stays `None`, a boolean and a string stay as
  they are. HTTP 400 raises `QueryError` with Cube's `error` on one line. "Continue wait" is
  asked again and the rows of the later reply come back, and a Cube that never stops saying it
  raises `ServiceError` once the timeout has passed, with the fake clock and no real sleep.
  HTTP 403, HTTP 500 with "Compile errors", a body that is no JSON, a reply with no `data`, a
  number that is no number and `httpx.ConnectError` each raise `ServiceError`. No message
  holds the secret or the token. `meta` returns the list under `cubes` and raises
  `ServiceError` when it is missing.
- [ ] **Step 2: run them and see them fail.** `uv run pytest tests/semantic/test_client.py -q`
- [ ] **Step 3: implement.** One private function sends a request and turns every failure
  into `ServiceError`. The token is signed for each request.
- [ ] **Step 4: the probe.** `probes.cube` keeps its signature and builds a `Cube` with a
  clock that returns `now`. Its detail lines stay `readyz: HTTP 503`, `meta: ...` and
  `N cubes`. `tests/test_probes.py` passes with at most its fakes adjusted.
- [ ] **Step 5: the `db` tests**, written against the `healthcheck` cube that still exists:
  `meta` returns its member's `meta`, a `Cube` with another secret raises `ServiceError` that
  says HTTP 403, `load` of `healthcheck.rows` gives `Decimal(1)`, and a query that names no
  cube raises `QueryError`. Tell the starting session, check `docker ps`, then
  `uv run pytest -m db tests/semantic -q`.
- [ ] **Step 6: `scripts/check.sh`, then commit**: "A client asks Cube for its metadata and
  for the rows of a query."

### Task 3: the Cube model, its reader and its value

**Files:**
- Create: the fourteen files of "The model", `src/semantic_lab/domain/semantic.py`,
  `src/semantic_lab/semantic/model.py`, `tests/semantic/test_model.py`,
  `tests/semantic/test_model_db.py`, `tests/domain/test_semantic.py`
- Modify: `src/semantic_lab/domain/errors.py`, `tests/guards/test_layers.py`,
  `tests/support/paths.py` (`CUBE_MODEL_DIRECTORY`), `tests/semantic/test_client_db.py`
- Delete: `cube/model/cubes/healthcheck.yml`

**Interfaces:**

```python
# domain/semantic.py
@dataclass(frozen=True)
class Member:
    name: str                              # "order_lines.revenue"
    kind: Literal["measure", "dimension"]
    type: str                              # Cube's: count, sum, avg, number, string, time, boolean
    primary_key: bool
    iri: str | None                        # meta.iri as written, None when absent

@dataclass(frozen=True)
class CubeDefinition:
    name: str
    joins: tuple[str, ...]
    members: tuple[Member, ...]

@dataclass(frozen=True)
class Include:
    member: str     # the name inside the cube at the end of the path
    alias: str      # the name inside the view

@dataclass(frozen=True)
class ViewPart:
    join_path: tuple[str, ...]
    includes: tuple[Include, ...]

@dataclass(frozen=True)
class View:
    name: str
    parts: tuple[ViewPart, ...]

@dataclass(frozen=True)
class SemanticModel:
    cubes: tuple[CubeDefinition, ...]   # sorted by name
    views: tuple[View, ...]             # sorted by name

    def members(self) -> dict[str, Member]: ...            # every cube member by its name
    def view_members(self) -> dict[str, str]: ...          # "sales.revenue" -> "order_lines.revenue"

# semantic/model.py
def load_model(directory: Path) -> SemanticModel:
    """Read cubes/*.yml and views/*.yml. Any fault is a one-line ModelError that starts with
    the file's name."""
```

- [ ] **Step 1: write the failing reader tests** on small files in `tmp_path`: a cube with a
  measure, a dimension, a primary key, a join and `meta.iri`; a view with two parts, an alias
  written as `{name: code, alias: lot}` and a plain name. Refused in one line each: a file
  that is no YAML, a top level without `cubes` or `views`, a cube with no name, two cubes of
  one name across two files, a view named as a cube, a member with no `type`, a view whose
  `includes` is `"*"` (the reader needs the names written out) and a `meta.iri` that is no
  string.
- [ ] **Step 2: write the failing test of the repository's model**: ten cubes and four views
  with the names of "The model", every member has an IRI in the ontology's namespace, every
  cube has exactly one primary key, and `view_members()` maps `origin_sales.lot` to
  `lots.code` and `sales.lines` to `order_lines.count`.
- [ ] **Step 3: run them and see them fail.**
- [ ] **Step 4: implement** the value, the reader and the fourteen model files. `semantic`
  joins `ALLOWED` in `tests/guards/test_layers.py` with `{"domain"}`.
- [ ] **Step 5: the `db` test that Cube reads the model as the reader does.** With the
  `seeded` stack: the cubes and views of `Cube.meta()` have the names the reader found. Every
  public cube member of `/meta` is one of the reader's with the same `meta.iri`, and the
  members the reader has and `/meta` lacks are exactly the primary keys. Every view member's
  `aliasMember` and `meta.iri` are what `view_members()` and `members()` say. The tests of
  Task 2 that used `healthcheck` move to `orders.count` (20,000).
- [ ] **Step 6: one `db` test for each rule of decision 2**, straight through `Cube.load`,
  with the stored answers as the expectation: 96 organic lots of 2025 and 118 that are not,
  168,996 kg of fruity coffees over 18,646 lines, and the honey kilograms of 2024.
- [ ] **Step 7: tell the starting session, then** `uv run pytest -m db tests/semantic tests/commands/test_smoke_db.py -q`.
  A model Cube refuses shows here as HTTP 500 with its compile error.
- [ ] **Step 8: `scripts/check.sh`, then commit**: "Cube models the sales, the orders, the lots
  and their origin, with the rules no schema states."

### Task 4: the Cube targets in the mapping file, and a term no table stores

**Files:**
- Modify: `ontology/ontology.ttl`, `ontology/mapping.yaml`,
  `src/semantic_lab/domain/mapping.py`, `src/semantic_lab/domain/graph.py`,
  `src/semantic_lab/rdf/mapping.py`, and whatever of `rdf/export.py` a property with no column
  reaches
- Test: `tests/rdf/test_mapping.py`, `tests/domain/test_mapping.py`,
  `tests/domain/test_graph.py`, `tests/rdf/test_export.py`, `tests/rdf/test_ontology.py`, every
  test and support module that builds a `ClassEntry` or a `PropertyEntry`

**Interfaces:**

```python
# ClassEntry and PropertyEntry gain a last field:  cube: tuple[str, ...]   # empty is `none`
# PropertyEntry with columns == () and link is None is the file's `postgres: none`.
class Mapping:
    def cube_members(self) -> dict[str, str]: ...   # member -> the IRI of the entry that lists it
```

- [ ] **Step 1: write the failing reader tests.** `cube: [order_lines.revenue]` and
  `cube: none` load. Refused in one line: an entry with no `cube` key, `cube: []`, a null, a
  bare string other than `none`, a name that is not of the form `cube.member`, and a member
  written twice in one list. `postgres: none` loads on a property and is refused on a class.
- [ ] **Step 2: write the failing check tests.** `mapping.problems` refuses a property with
  `postgres: none` that an entry of the same file gives no `cube` either ("has no target in
  any store"), and a member listed under two terms. `graph.problems` refuses a Neo4j target
  on a property with no Postgres target. The export writes no triple for such a property.
- [ ] **Step 3: write the failing test of the repository's files**: the ontology holds
  `sl:margin` with its domain, range and two labels and passes its shapes, and the `cube`
  values of the mapping are the ones in "The Cube targets".
- [ ] **Step 4: run them and see them fail.**
- [ ] **Step 5: implement**, and write the 65 `cube` lines. The file's first comment says
  `domain.semantic.problems` checks them. Update every construction of the two entry types.
  `swapped` in `mutate_mapping` still exchanges the Postgres targets only.
- [ ] **Step 6:** `uv run pytest tests/rdf tests/domain tests/guards tests/support tests/commands -q -n auto -m "not db and not model"`.
  The pinned counts of the ontology command's lines (classes, properties, triples) move by
  one property: correct each pin from the command's own output.
- [ ] **Step 7:** `uv run python -m semantic_lab.commands.ontology` prints four `ok` lines.
- [ ] **Step 8: `scripts/check.sh`, then commit**: "The mapping names the Cube members of
  every ontology term, and the margin is a term no table stores."

### Task 5: the check of the Cube targets, in the one composition

**Files:**
- Modify: `src/semantic_lab/domain/semantic.py`, `src/semantic_lab/domain/checks.py`,
  `src/semantic_lab/commands/ontology.py`, `src/semantic_lab/commands/graph.py`,
  `tests/support/mutate_mapping.py`, `tests/conftest.py` (a `model` fixture)
- Test: `tests/domain/test_semantic.py`, `tests/domain/test_checks.py`,
  `tests/commands/test_ontology.py`, `tests/commands/test_graph.py`,
  `tests/guards/test_mapping_mutants.py`, `tests/support/test_mutate_mapping.py`

**Interfaces:**

```python
# domain/semantic.py
def problems(mapping: Mapping, ontology: Ontology, model: SemanticModel) -> tuple[str, ...]:
    """One line per fault of the Cube targets, sorted. The mapping has passed the two checks
    before this one."""

# domain/checks.py
def mapping_problems(
    mapping: Mapping, ontology: Ontology, taxonomy: Taxonomy, model: SemanticModel
) -> tuple[str, ...]: ...
```

- [ ] **Step 1: write the failing check tests**, one fault each, on a small model and
  mapping: a member with no `meta.iri`; an IRI that is no term of the ontology; a member whose
  IRI's entry does not list it; an entry that lists a member no cube has; a member listed
  under a term other than its IRI; a count measure under any property, and a primary key under
  a datatype property; a sum under a class; a measure under an object property; a view part whose path names a cube that
  does not exist or follows no join; a view that includes a member its cube does not have; two
  members of one view under one alias; a cube with no primary key or with two. The
  repository's files give no line.
- [ ] **Step 2: run them and see them fail.**
- [ ] **Step 3: implement `problems`,** and add it to `mapping_problems` as the third check.
- [ ] **Step 4: the commands.** `ontology` gains `--cube-dir` (default `cube/model`). A model
  the reader refuses makes the mapping line `not read` with the reader's reason, as a refused
  `mapping.yaml` does. The mapping line's coverage ends with the number of Cube members.
  `graph` gains the same argument and prints `cube model: <reason>` with exit 1 when the
  reader refuses. `mutate_mapping.World` holds the model.
- [ ] **Step 5:** `uv run pytest tests/domain tests/commands tests/guards tests/support -q -n auto -m "not db and not model"`.
  A deleted `cube` line is refused by the reader and so is a repeated one. If a swap of two
  properties is now noticed that was not, `UNNOTICED` loses it.
- [ ] **Step 6:** `uv run python -m semantic_lab.commands.ontology` prints four `ok` lines.
- [ ] **Step 7: `scripts/check.sh`, then commit**: "The mapping check holds every Cube member
  against the ontology term it names."

### Task 6: a reference Cube query for the twelve metric and hierarchy questions

**Files:**
- Modify: `src/semantic_lab/evals/questions.py`, `src/semantic_lab/evals/reference.py`,
  `src/semantic_lab/commands/questions.py`, `questions/dev.toml`, `questions/heldout.toml`
- Test: `tests/evals/test_questions.py`, `tests/evals/test_reference.py`,
  `tests/commands/test_questions.py`, `tests/commands/test_questions_db.py`,
  `tests/guards/test_questions.py`

**Interfaces:**

```python
# evals/questions.py
@dataclass(frozen=True)
class CubeReference:
    query: Mapping[str, object]      # sent to Cube as written
    members: tuple[str, ...]         # the member that fills each column, in the columns' order
    places: tuple[int | None, ...]   # the decimals a number is rounded to, None for no rounding

# Question gains:  cube: CubeReference | None = None

# evals/reference.py
def from_cube(question: Question, records: Sequence[Mapping[str, object]]) -> list[list[object]]:
    """The rows of a Cube result in the question's columns, rounded half up and arranged."""
```

- [ ] **Step 1: write the failing tests of the file form.** The table of "The questions"
  loads. Refused: `members` of another length than `columns`, a `places` column that is no
  column, places that are no whole number from 0 to 6, a `query` that is no table, and a
  query with no `measures` and no `dimensions`.
- [ ] **Step 2: write the failing tests of `from_cube`.** `Decimal("80339.58250")` with three
  places is `Decimal("80339.583")`, and `Decimal("0.125")` with two is `Decimal("0.13")`. A
  count stays whole. A null stays `None`. A record without one of the members is a
  `QuestionError` that names the member. The rows are arranged by `arrange`.
- [ ] **Step 3: write the failing command tests** with a fake `Cube`: a question whose Cube
  rows are the stored ones prints `ok`; other rows print `DRIFT <id>  cube`; a `QueryError`
  prints `ERROR <id>  cube: <reason>` and the next question still runs; a `ServiceError` ends
  the run with `cube: <reason>` on stderr, exit 1 and no secret; the Cube check runs only
  after the SQL matched, and after the Cypher where there is one; `--write-expected` opens no
  HTTP client.
- [ ] **Step 4: run them and see them fail.**
- [ ] **Step 5: implement.** The command opens one `httpx.Client` when a question has a Cube
  reference and it is not writing, and closes it at the end. It compares the rounded rows
  with the stored ones as it compares the SQL's.
- [ ] **Step 6: write the twelve references**, through the views. The guard in
  `tests/guards/test_questions.py` gains: every metric, hierarchy and mixed question has a
  Cube reference, every column with a tolerance has `places`, and every member a reference
  names is a view member of the repository's model.
- [ ] **Step 7: the `db` test**: with the `projected` stack the `questions` command prints
  `ok` for every question and exits 0. Tell the starting session, then
  `uv run pytest -m db tests/commands/test_questions_db.py -q`.
- [ ] **Step 8: `scripts/check.sh`, then commit**: "Twelve questions get a reference Cube
  query that the questions command checks against the stored answer."

### Task 7: six questions for what this layer adds

**Files:**
- Modify: `questions/dev.toml`, `questions/heldout.toml`,
  `tests/evals/test_reference_answers.py`, `tests/guards/test_questions.py`
- Create: six files in `questions/expected/`

- [ ] **Step 1: write the six recomputations in plain Python** in
  `tests/evals/test_reference_answers.py`, from the in-memory dataset, and see them fail for
  the missing answers.
- [ ] **Step 2: write the six questions** of "The questions" with their reference SQL. For a
  mixed question, compute its key list in Python first: if it passes 200 rows, or is empty,
  pick another path question as its first step and say so in the commit.
- [ ] **Step 3: produce the answers against the test stack**, one command per call, as
  `AGENTS.md` says under "When the generator changes", with `--write-expected`. `git diff
  --stat questions/expected` shows six new files and no changed one. Read each new file.
- [ ] **Step 4: write the six Cube references.** A mixed one carries its keys in a filter,
  under a comment that says which path gives them.
- [ ] **Step 5:** the guard counts 18 and 9. `uv run pytest tests/evals tests/guards -q`, then
  with the stack `uv run pytest -m db tests/commands/test_questions_db.py tests/support -q`.
- [ ] **Step 6: `scripts/check.sh`, then commit**: "Six questions for the semantic layer:
  three mixed ones and three on the rules no schema states."

### Task 8: the documents, the measured facts and the hand-over

**Files:**
- Modify: `AGENTS.md`, `CODING_STANDARDS.md`, `README.md`,
  `docs/superpowers/specs/2026-11-16-semantic-lab-design.md`,
  `docs/superpowers/specs/measured-facts.md`, `.claude/skills/verify/SKILL.md` if it counts
  the development questions

- [ ] **Step 1: measure** on the test stack with the real model, the stack free: the Cube
  container's memory from `docker stats --no-stream` after the `questions` command, the wall
  time of that command, and the SQL Cube compiles for the fruity question (from
  `/cubejs-api/v1/sql`), which shows how a line is counted once. Write them into
  `measured-facts.md` under "The semantic layer (unit 5)" with the date and the command. Add
  the facts of "Measured before planning" and say of each whether a test now holds it or that
  its script was not kept. The cache window gets a `db` test or the words "not kept".
- [ ] **Step 2: `uv run python -m tests.support.mutate_mapping`** and correct its counts in
  `measured-facts.md`: the mapping has one property and 65 lines more.
- [ ] **Step 3: `AGENTS.md`.** Units 1 to 5 are built. The `ontology` entry says the mapping
  line also judges the Cube targets and names `--cube-dir`. The `graph` entry says three
  checks. The `questions` entry says a Cube reference is checked after the SQL and the
  Cypher, needs Cube up, and may see an answer about 25 s old after a reseed. Architecture:
  `semantic/` lists `client.py` and `model.py`, `domain/` lists `checks.py` and `semantic.py`,
  `cube/model/` lists ten cubes and four views, `ontology.ttl` keeps 14 classes, and
  `questions/` counts 18 and 9. "When the generator changes" says to wait or restart Cube
  before the last `questions` run.
- [ ] **Step 4: `CODING_STANDARDS.md`.** The `semantic/` row: it imports `domain/`, because
  `model.py` reads the model files into the domain's type, and the client still holds no
  domain knowledge. The paragraph on `probes.cube` says the probe goes through the client.
- [ ] **Step 5: the design.** Under "Architecture", say what unit 5 built for check 2. Under
  "Left to the builder", record decisions 1 to 10. Under "A baseline before the agent",
  finding 3 says where each rule now lives. Add `sl:margin` where the design counts terms.
- [ ] **Step 6: `README.md`.** Units 1 to 5, one metric question shown with its Cube query
  beside its SQL, and the counts of questions.
- [ ] **Step 7: the humanizer skill** over every paragraph written in this task.
- [ ] **Step 8: the ladder.** `scripts/check.sh --force`,
  `uv run pytest -n auto -m "not db and not model"`, `uv run pytest -m db -q` with the stack
  free, `uv run python -m semantic_lab.commands.ontology --full`, and the `questions` command
  against a seeded and projected test stack, every line `ok`.
- [ ] **Step 9: commit**: "Document the semantic layer: its model, its decisions and what was
  measured." Then one review of the whole branch, its fixes, and the ladder again at the
  final commit. The pull request waits for the owner's word. Its description lists under
  `Parked` every finding left unfixed, carries "What unit 5 learned about `COVERED_BY`", and
  names the base: `unit-4-graph` until pull request 11 is merged.

## Self-review

- Spec coverage. Item 5 of "Order of work" has four parts: the Cube model and views (Task 3),
  the Cube targets in `mapping.yaml` (Task 4), the `meta.iri` check (Task 5) and reference
  Cube queries that match the reference SQL (Tasks 6 and 7). "The Cube members are checked
  offline against the model's YAML files, and every Cube member's `meta.iri` is an ontology
  term whose entry lists that member" is Task 5. "A term may have several Cube members, and
  each Cube member carries exactly one IRI" is Tasks 3 and 4. "Tests marked `db` check that
  each reference Cube query gives the same numbers as its reference SQL" is Task 6's `db`
  test. "The client lives in one module" is Task 2. "Unit 5 writes the rules in the semantic
  layer" is decision 2 and Task 3's Step 6.
- The two points unit 4 left open: the composition is Task 1 and grows in Task 5, and
  `COVERED_BY` is not built and has its own section.
- Left to unit 6, and said so above: the two Cube tools, the cut at 200 rows and whether the
  cubes stay public.
- Types. `Cube`, `Result`, `QueryError`, `ServiceError`, `Member`, `CubeDefinition`,
  `Include`, `ViewPart`, `View`, `SemanticModel`, `ModelError`, `CubeReference` and
  `mapping_problems` are each defined in one task and used under the same name after it.
  `mapping_problems` takes three arguments in Task 1 and four from Task 5 on.
- Review focus. Line 1 is Task 5's fault tests, line 2 is Task 3's Step 5, line 3 is Task 2's
  Step 1, line 4 is Task 6's Step 2, line 5 is Task 6's Step 3 and Task 8's Step 3, and line 6
  is Task 4's Step 2.
