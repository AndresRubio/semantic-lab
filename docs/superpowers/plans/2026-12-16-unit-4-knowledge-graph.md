# Unit 4, the knowledge graph in Neo4j: implementation plan

> For agentic workers: REQUIRED SUB-SKILL: use superpowers:subagent-driven-development to
> implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking. The owner
> asked on 2026-12-15 for subagents, with each stage verified before the next one starts.

Goal: the seeded Postgres rows and the taxonomy concepts become a property graph in Neo4j,
built by one command from a mapping that names a Neo4j target for every ontology term, and nine
path questions get a reference Cypher query that gives the same answer as their reference SQL.

Architecture: `ontology/mapping.yaml` gains a `neo4j` key on every entry. `domain/graph.py`
turns the mapping and the ontology into one value, a `GraphSchema`, and checks the targets
offline. `graph/` reads the rows back from Postgres, turns the schema into Cypher statements
with pure functions, and loads them in one write transaction that replaces the whole graph or
leaves it as it was. The `questions` command learns to run a question's Cypher beside its SQL.

Tech stack: Python 3.13, the `neo4j` driver 6.4.1 (already a dependency), `psycopg`,
`neo4j:2026.10.2-community`.

Spec: `docs/superpowers/specs/2026-11-16-semantic-lab-design.md`, sections "Four terms as this
repo uses them", "Architecture" (the mapping and check 2), "Questions the system must answer",
"The agent" (the three defences of `graph_query`), item 4 of "Order of work" and "Left to the
builder". Read `AGENTS.md` and `CODING_STANDARDS.md` first.

What this unit leaves out, on purpose:

- The agent's tools. `graph_schema()` and `graph_query(cypher)` are unit 6's. This unit builds
  what they will stand on: the `GraphSchema` value and a function that runs Cypher in a read
  transaction with a timeout. The refusal of `CALL` and `LOAD CSV` and the cut at 200 rows are
  the tool's and stay in unit 6.
- The mixed question ("revenue at risk from the two recalled lots") needs Cube and is unit 5's.
- No derived fact is stored. The design says units 4 and 5 write down the rules no schema
  states. In the graph two of them become structure with no new term: `BROADER` makes "honey
  includes its grades" a walk, and a `Certification` with no end date has no `validUntil`
  property. A stored `(:Lot)-[:COVERED_BY]->(:Certification)` would need a term the ontology
  does not hold, so it is left for the owner to decide after unit 5.
- n10s. The design keeps it as a later experiment.

## Global constraints

- Python 3.13 with `uv`. No new dependency of any kind.
- The generator's rows do not change. `PINNED` in `tests/seed/test_generate.py` and the twelve
  existing files in `questions/expected/` stay byte for byte as they are. Nine files are added.
- Every address, port and credential comes from the environment through `config.load`. A
  timeout is a named constant in code, as `pg.CONNECT_TIMEOUT_SECONDS` is.
- `domain/` imports only the standard library. `graph/` imports `domain/` and no other layer,
  and never `pg`, `bolt` or `probes`: a command opens the connection and the driver and passes
  them in.
- A label, a relationship type and a property name reach Cypher by string formatting, because
  Cypher takes no parameter in those places. Only names that passed the check of Task 2 are
  ever formatted in. Every value goes in as a parameter.
- No message, result or exception text holds a credential.
- No command in this unit names `.env`: the owner's settings deny agents that file. Use
  `tests/stack.env` wherever a command needs settings.
- Work happens in the worktree `.claude/worktrees/unit-4-graph` on the branch `unit-4-graph`,
  which was cut from `sql-baseline` at `9a5ee51` while pull request 10 was open. Another
  session works in the main checkout: never run a git command there.
- One writing agent in the worktree at a time. A reviewer may run beside a writer.
- `uv run pytest -m db` runs without `-n`, one run per machine, and every checkout shares the
  project name `semantic-lab-test`. The controller tells the session in the main checkout
  before a task starts the stack. An implementer runs the `db` suite only when its task says so.
- Names are English. Prose follows the humanizer rules. Comments and docstrings are short:
  they keep the reason and drop the history.
- Commits are one plain sentence, carry no attribution line and are authored as
  `AndresRubio <2109109+AndresRubio@users.noreply.github.com>`. Stage by path, never
  `git add -A`. `scripts/check.sh` passes before each commit, and no commit uses `--no-verify`.

## Measured before planning

A spike on 2026-12-15 and 2026-12-16 ran against the test stack (`neo4j:2026.10.2-community`,
driver 6.4.1, default seed) from scratch scripts that were not kept. Task 7 takes the figures
that go into `measured-facts.md` again from the real command. The data facts and every path
answer below were also recomputed in plain Python from `generate(taxonomy, DEFAULT_SEED)`, with
the same result. The facts about the server come from the spike alone.

The server:

- `CREATE CONSTRAINT lot_code IF NOT EXISTS FOR (n:Lot) REQUIRE n.code IS UNIQUE` works on
  Community, and so does a uniqueness constraint over two properties. An existence constraint
  (`IS NOT NULL`) and a type constraint (`IS :: STRING`) are refused with a `DatabaseError`,
  code `Neo.DatabaseError.Schema.ConstraintCreationFailed`. A node key was not measured cleanly.
- A constraint and a data write cannot share a transaction:
  `Neo.ClientError.Transaction.ForbiddenDueToTransactionType`. A constraint alone in a
  transaction works, also through `execute_write`.
- A unit subquery keeps its outer row when its `MATCH` finds nothing, and several can follow
  each other: `CALL (n, row) { MATCH (t:Y {code: row.ref}) CREATE (n)-[:R]->(t) }`. The older
  form `CALL { WITH n, row ... }` works with a deprecation warning. A plain `MATCH` after
  `UNWIND` drops the row when it finds nothing.
- The driver refuses a `Decimal` parameter with `ValueError`, bare or inside a map. It takes a
  `datetime.date`, which is stored as a `DATE`. A date comes back as `neo4j.time.Date`, whose
  `to_native()` gives a `datetime.date`. A float comes back as `float` and an integer as `int`.
- `session.execute_read` with `unit_of_work(timeout=2)` stopped a cartesian product after about
  3 s with a `ClientError`, code `Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration`,
  and left no query running. `Session.run(query, parameters, timeout=2)` sets no timeout: the
  keyword becomes a query parameter.

The load, all rows of a table in one `UNWIND`, one write transaction that deletes everything
first:

- With the ten uniqueness constraints in place it took 2.8 to 6.9 s over six runs on a busy
  machine, on an empty graph and over a full one alike, and never ran out of memory in the 1 GB
  heap. Batches of 1,000 or 10,000 rows gave no steady gain.
- Without the constraints the same load took 484 s, of which `CONTAINS` took 478 s. The
  constraint's index is what makes the `MATCH` on `code` fast, so the constraints come first.
- The graph holds 24,239 nodes and 90,879 relationships. The container stood at 1.55 to
  1.79 GiB after a load.

Nodes by label: `Concept` 70, `Cooperative` 15, `Certification` 12, `Farm` 120, `Shipment` 80,
`Lot` 600, `Product` 40 (of them `Blend` 10 and `SingleLotProduct` 30), `RoastBatch` 3,000,
`Customer` 300, `Order` 20,000, `QualityIncident` 2.

Relationships by type: `AFFECTS` 2, `BATCH_OF` 3,000, `BROADER` 58, `CATEGORY` 40, `CONTAINS`
60,000, `FLAVOUR_NOTE` 81, `HARVESTED_FROM` 1,194, `HELD_BY` 12, `IN_REGION` 15, `MEMBER_OF`
120, `ORIGIN_REGION` 30, `PLACED_BY` 20,000, `PROCESS` 600, `PRODUCED_BY` 600, `ROASTED_FROM`
4,527, `SHIPPED_IN` 600.

The data: the names of customers, cooperatives, products and farms are unique. No order has
two lines from the same roast batch. No order line's product differs from its batch's product,
and `shape:OrderLine` already requires that. Twelve concepts have no parent.

## Decisions

These were left to the builder by the design. The owner can overturn any of them in review.

1. An order line is a relationship. `(:Order)-[:CONTAINS {lineNo, bags, unitPrice, amount,
   kg}]->(:RoastBatch)` holds one row of `order_line`. The ontology keeps `sl:OrderLine` as a
   class because RDF has no properties on a relation, and a property graph has them. The line's
   product is not stored: it is the batch's product, so `sl:sells` has the target `none`.
2. A batch component is a relationship for the same reason:
   `(:RoastBatch)-[:ROASTED_FROM {share}]->(:Lot)`.
3. With 1 and 2 the graph has 24,239 nodes, far under the design's limit of 100,000, and "which
   customers received lot L-0417" is one pattern of three hops.
4. A subclass is a second label. A blend is `(:Product:Blend)`.
5. A taxonomy concept is a `(:Concept {key, scheme, iri, labelEn, labelEs})` and its parent is
   reached by `[:BROADER]`. The graph holds no closure table: `[:BROADER*0..]` walks it.
   Concepts are no ontology class, so they have no entry in the mapping, and `Concept` and
   `BROADER` are reserved names.
6. A label is the class's local name, a relationship type is the property's local name in
   upper snake case, and a property is the datatype property's local name. The mapping writes
   each one out, so the rule is a habit of the file and no check enforces it.
7. A `Decimal` becomes a float, because Neo4j has no decimal type. The questions' tolerances
   cover it, and Task 5 checks a sum over 60,000 amounts against Postgres.
8. Ten uniqueness constraints, on `code` of the nine classes keyed by one code and on
   `Concept.key`. `Certification` gets none: its key crosses the `HELD_BY` relationship.
9. A rebuild is one write transaction after the constraints: it deletes the graph, loads it
   and counts it. When a count is off, it raises and the old graph stays.

## The Neo4j targets

Every entry of `ontology/mapping.yaml` gains one line, `neo4j: ...`, after its `postgres` key.

| Term | Target |
|---|---|
| Classes `Certification`, `Cooperative`, `Customer`, `Farm`, `Lot`, `Order`, `Product`, `QualityIncident`, `RoastBatch`, `Shipment` | `{label: <local name>}` |
| `sl:Blend`, `sl:SingleLotProduct` (conditional) | `{label: Blend}`, `{label: SingleLotProduct}`: a second label on the `Product` node |
| `sl:BatchComponent` | `{relationship: ROASTED_FROM}` |
| `sl:OrderLine` | `{relationship: CONTAINS}` |
| `sl:componentOf`, `sl:lineOf` | `{endpoint: start}` |
| `sl:fromLot`, `sl:fromBatch` | `{endpoint: end}` |
| `sl:sells` | `none`, with a comment: the line's product is its batch's |
| The other 13 object properties | `{relationship: <LOCAL_NAME>}`: `AFFECTS`, `BATCH_OF`, `CATEGORY`, `FLAVOUR_NOTE`, `HARVESTED_FROM`, `HELD_BY`, `IN_REGION`, `MEMBER_OF`, `ORIGIN_REGION`, `PLACED_BY`, `PROCESS`, `PRODUCED_BY`, `SHIPPED_IN` |
| The 32 datatype properties | `{property: <localName>}`, for example `sl:weightKg` is `{property: weightKg}` and `sl:code` is `{property: code}` |

A relationship runs from the property's domain to its range. A datatype property whose domain
is a class projected as a relationship (`sl:share`, `sl:lineNo`, `sl:bags`, `sl:unitPrice`,
`sl:amount`, `sl:kg`) is a property of that relationship.

## The nine questions

Each has a reference SQL query and a reference Cypher query, and its stored answer comes from
the SQL. Neither query has an `ORDER BY`: every one of them is unordered. The Cypher below ran
against the spike's graph and agreed with the SQL.

Development (`questions/dev.toml`), all of kind `path`:

| id | Columns | Rows |
|---|---|---|
| `path-customers-of-lot-0417` | `customer` | 30 |
| `path-farms-shared-by-alba-and-brisa` | `farm` | 3 |
| `path-farms-of-recalled-lots` | `lot`, `farm` (key: both) | 6 |
| `path-products-of-cooperative-cerro-alto` | `product` | 9 |
| `path-products-from-africa` | `product` | 19 |
| `path-lots-shipped-with-lot-0417` | `lot` | 6 |

Held out (`questions/heldout.toml`), all of kind `path`:

| id | Columns | Rows |
|---|---|---|
| `path-customers-of-lot-0152` | `customer` | 27 |
| `path-cooperatives-of-customer-ultramarinos-jazmin` | `cooperative` | 14 |
| `path-blends-with-a-recalled-lot` | `product`, `lot` (key: both) | 7 |

The texts, which name every column and state every rule a query needs:

- `path-customers-of-lot-0417`: "Which customers received coffee from lot L-0417? A customer
  received it when one of its orders has a line filled from a roast batch that the lot is a
  component of. Give each customer's name." The held-out twin asks the same of L-0152.
- `path-farms-shared-by-alba-and-brisa`: "Which farms supply both the product Alba and the
  product Brisa? A farm supplies a product when a lot harvested from the farm is a component of
  a roast batch of the product. Give each farm's name."
- `path-farms-of-recalled-lots`: "From which farms was each recalled lot harvested? A recalled
  lot is one with a quality incident of the kind recall. Give the lot's code and the farm's
  name, one row for each pair."
- `path-products-of-cooperative-cerro-alto`: "Which products were roasted from lots of the
  cooperative Cerro Alto? A product was roasted from a lot when the lot is a component of one
  of the product's roast batches. Give each product's name."
- `path-products-from-africa`: "Which products contain coffee grown in Africa? A product
  contains it when one of its roast batches has a component lot whose cooperative's region is
  under Africa in the geography taxonomy. Give each product's name."
- `path-lots-shipped-with-lot-0417`: "Which other lots travelled in the same shipment as lot
  L-0417? Give each lot's code, without L-0417 itself."
- `path-cooperatives-of-customer-ultramarinos-jazmin`: "From which cooperatives did the
  customer Ultramarinos Jazmin receive coffee? It received a cooperative's coffee when one of
  its orders has a line filled from a roast batch with a component lot of that cooperative.
  Give each cooperative's name."
- `path-blends-with-a-recalled-lot`: "Which blends used a recalled lot? A blend is a product
  whose category is blend or under it, and it used a lot when the lot is a component of one of
  its roast batches. Give the product's name and the lot's code, one row for each pair."

The reference Cypher, with the literal in place of the parameter the spike used:

```cypher
// path-customers-of-lot-0417 (and 0152)
MATCH (:Lot {code: 'L-0417'})<-[:ROASTED_FROM]-(:RoastBatch)<-[:CONTAINS]-(:Order)-[:PLACED_BY]->(c:Customer)
RETURN DISTINCT c.name AS customer

// path-farms-shared-by-alba-and-brisa
MATCH (f:Farm)<-[:HARVESTED_FROM]-(:Lot)<-[:ROASTED_FROM]-(:RoastBatch)-[:BATCH_OF]->(p:Product)
WHERE p.name IN ['Alba', 'Brisa']
WITH f, collect(DISTINCT p.name) AS names
WHERE size(names) = 2
RETURN f.name AS farm

// path-farms-of-recalled-lots
MATCH (:QualityIncident {kind: 'recall'})-[:AFFECTS]->(l:Lot)-[:HARVESTED_FROM]->(f:Farm)
RETURN DISTINCT l.code AS lot, f.name AS farm

// path-products-of-cooperative-cerro-alto
MATCH (:Cooperative {name: 'Cerro Alto'})<-[:PRODUCED_BY]-(:Lot)<-[:ROASTED_FROM]-(:RoastBatch)-[:BATCH_OF]->(p:Product)
RETURN DISTINCT p.name AS product

// path-products-from-africa
MATCH (:Concept {key: 'geo.africa'})<-[:BROADER*0..]-(:Concept)<-[:IN_REGION]-(:Cooperative)<-[:PRODUCED_BY]-(:Lot)<-[:ROASTED_FROM]-(:RoastBatch)-[:BATCH_OF]->(p:Product)
RETURN DISTINCT p.name AS product

// path-lots-shipped-with-lot-0417
MATCH (:Lot {code: 'L-0417'})-[:SHIPPED_IN]->(:Shipment)<-[:SHIPPED_IN]-(other:Lot)
WHERE other.code <> 'L-0417'
RETURN other.code AS lot

// path-cooperatives-of-customer-ultramarinos-jazmin
MATCH (:Customer {name: 'Ultramarinos Jazmin'})<-[:PLACED_BY]-(:Order)-[:CONTAINS]->(:RoastBatch)-[:ROASTED_FROM]->(:Lot)-[:PRODUCED_BY]->(co:Cooperative)
RETURN DISTINCT co.name AS cooperative

// path-blends-with-a-recalled-lot
MATCH (:QualityIncident {kind: 'recall'})-[:AFFECTS]->(l:Lot)<-[:ROASTED_FROM]-(:RoastBatch)-[:BATCH_OF]->(p:Product:Blend)
RETURN DISTINCT p.name AS product, l.code AS lot
```

The reference SQL joins the same tables in the same direction: `roast_batch_lot` for a
component, `order_line` for a line, `lot_farm` for a harvest, and `concept_closure` where the
Cypher walks `BROADER` or uses the `Blend` label (`cc.ancestor_key = 'geo.africa'` on the
cooperative's region, `cc.ancestor_key = 'category.blend'` on the product's category). Each
selects `distinct`. The implementer writes them, and the stored answer has to equal the plain
Python recomputation of Task 6 before it is trusted.

## Review focus

The five inputs most likely to bite a person, each with the task that pins it:

1. A row that names a node that is not there, or a mapping that sends a reference to the wrong
   label. The plain `MATCH` drops the row and says nothing. Expected: the rebuild counts every
   label and type inside its transaction, raises with the name and the two counts, and the
   graph of before is still there. Task 5.
2. A target in `mapping.yaml` that is no plain name, such as `` Lot`) DETACH DELETE (n `` or
   `HELD BY`. Expected: the mapping check refuses it offline and no statement is ever built
   from it. Task 2, and Task 4's last test shows that no value of a row reaches a statement's text.
3. A second rebuild, a rebuild after one that failed, and a rebuild over a graph whose
   constraints came from an older mapping. Expected: the same graph each time, and a constraint
   the schema no longer names is dropped. Task 5.
4. A reference Cypher that returns a node, a date or more columns than the question declares,
   and one that never ends. Expected: a date arrives as a `datetime.date`, a node is refused
   with a line that says to return its properties, a wrong column list is that question's
   error, and a query is stopped by the timeout of `unit_of_work`, never by a keyword on
   `Session.run`. Tasks 3 and 6.
5. The graph command against a Postgres that was never seeded, or with Neo4j down. Expected:
   one line on stderr with no password, exit 1, and the graph untouched. Task 5.

## File structure

```
ontology/mapping.yaml                 modify: a neo4j line on each of the 64 entries
src/semantic_lab/
  bolt.py                             create: the one way to open a Neo4j driver
  probes.py                           modify: the neo4j probe opens its driver through bolt
  domain/mapping.py                   modify: the four target types, the two new fields, Condition.covers
  domain/graph.py                     create: GraphSchema, graph_schema, problems
  rdf/mapping.py                      modify: read the neo4j key
  rdf/export.py                       modify: use Condition.covers
  graph/__init__.py                   create, empty
  graph/query.py                      create: read-only Cypher with a timeout
  graph/statements.py                 create: the schema and the rows as Cypher statements, pure
  graph/source.py                     create: the Dataset read back from Postgres
  graph/project.py                    create: the rebuild
  evals/questions.py                  modify: the optional cypher of a question
  evals/reference.py                  modify: arrange, shared by SQL and Cypher
  commands/graph.py                   create: the rebuild as a command
  commands/ontology.py                modify: the mapping line also checks the Neo4j targets
  commands/questions.py               modify: check each Cypher against the stored answer
questions/dev.toml, heldout.toml      modify: six and three path questions
questions/expected/                   create: nine answers
tests/                                mirrors each file above, see the tasks
tests/conftest.py                     modify: the `projected` fixture
tests/guards/test_layers.py           modify: graph may import domain, nobody imports bolt
AGENTS.md, CODING_STANDARDS.md, README.md, the design, measured-facts.md   modify in Task 7
```

---

### Task 1: the Neo4j targets in the mapping file and its value

**Files:**
- Modify: `src/semantic_lab/domain/mapping.py`, `src/semantic_lab/rdf/mapping.py`,
  `src/semantic_lab/rdf/export.py`, `ontology/mapping.yaml`
- Test: `tests/rdf/test_mapping.py`, `tests/domain/test_mapping.py`, and every test or support
  module that builds a `ClassEntry` or a `PropertyEntry`

**Interfaces:**
- Produces, in `domain/mapping.py`:

```python
@dataclass(frozen=True)
class NodeTarget:
    label: str

@dataclass(frozen=True)
class RelationshipTarget:
    type: str

@dataclass(frozen=True)
class PropertyTarget:
    name: str

@dataclass(frozen=True)
class EndpointTarget:
    end: Literal["start", "end"]

# ClassEntry gains a last field:    neo4j: NodeTarget | RelationshipTarget | None
# PropertyEntry gains a last field: neo4j: RelationshipTarget | PropertyTarget | EndpointTarget | None
# None is the file's `none`.

class Condition:
    def covers(self, taxonomy: Taxonomy) -> frozenset[str]:
        """The concept keys the condition holds for: each key of `under` and everything below it."""
```

- [ ] **Step 1: write the failing reader tests** in `tests/rdf/test_mapping.py`. A good file
  loads with `NodeTarget("Lot")`, `RelationshipTarget("CONTAINS")` on a class,
  `RelationshipTarget("PRODUCED_BY")`, `PropertyTarget("weightKg")`, `EndpointTarget("start")`
  and `None` for `neo4j: none`. Add these cases to the parametrized
  `test_a_broken_file_is_refused_in_one_line`, each a one-line `MappingError` that starts with
  the file's name: an entry with no `neo4j` key (`class sl:Lot has no neo4j`), `neo4j: {}`,
  two keys in one target, an unknown key such as `{node: Lot}`, `{label: ""}`,
  `{endpoint: middle}`, `{property: weightKg}` on a class, `{label: Lot}` on a property,
  `{endpoint: start}` on a class, a bare string other than `none`, and `neo4j: ~` (a null is
  no target: `none` has to be written out).
- [ ] **Step 2: write the failing test of the repository's file**: every class entry of
  `mapping.yaml` has a target, the only property whose target is `None` is `sl:sells`, and the
  targets of `sl:BatchComponent`, `sl:OrderLine`, `sl:Blend`, `sl:componentOf`, `sl:fromLot`,
  `sl:lineOf`, `sl:fromBatch`, `sl:share` and `sl:code` are the ones in "The Neo4j targets".
- [ ] **Step 3: write the failing test of `Condition.covers`** in
  `tests/domain/test_mapping.py`: with the repository's taxonomy,
  `Condition("category_key", ("category.blend",)).covers(taxonomy)` holds `category.blend`,
  `category.espresso-blend` and `category.filter-blend` and not `category.decaf`.
- [ ] **Step 4: run them and see them fail.**
  `uv run pytest tests/rdf/test_mapping.py tests/domain/test_mapping.py -q`
- [ ] **Step 5: implement.** Add the types and fields. In `rdf/mapping.py`, `_class` and
  `_property` require the `neo4j` key and read it with one helper that takes the kinds a class
  or a property allows. Use `Condition.covers` in `rdf/export._holds`. Write the 64 `neo4j`
  lines of "The Neo4j targets" into `mapping.yaml`, each on its own line under its `postgres`
  key, and say in the file's first comment that `domain.graph.problems` checks them. Update
  every construction of the two entry types in `tests/` and `tests/support/mutate_mapping.py`
  (`swapped` exchanges the Postgres targets only, as today).
- [ ] **Step 6: run the tests of the mapping and its mutants.**
  `uv run pytest tests/rdf tests/domain tests/guards/test_mapping_mutants.py tests/support/test_mutate_mapping.py -q`
  Expected: all pass. A deleted `neo4j` line is refused by the reader, and so is a repeated one.
- [ ] **Step 7: `scripts/check.sh`, then commit**: "The mapping names a Neo4j target for every
  ontology term."

### Task 2: the graph schema and the check of the targets

**Files:**
- Create: `src/semantic_lab/domain/graph.py`
- Modify: `src/semantic_lab/commands/ontology.py`, `tests/support/mutate_mapping.py`
- Test: `tests/domain/test_graph.py`, `tests/commands/test_ontology.py`

**Interfaces:**
- Consumes: the types of Task 1, `Ontology`, `domain.records.DATA_TABLES`.
- Produces, in `domain/graph.py`:

```python
CONCEPT_LABEL = "Concept"
CONCEPT_KEY = "key"
BROADER = "BROADER"
CONCEPT_PROPERTIES = ("key", "scheme", "iri", "labelEn", "labelEs")

@dataclass(frozen=True)
class Reference:
    """A relationship a node's own row makes: the column names the node at the other end."""
    type: str
    column: str
    target: str       # the label at the end: a class's label or CONCEPT_LABEL
    target_key: str   # the property that identifies it: "code", or CONCEPT_KEY

@dataclass(frozen=True)
class ExtraLabel:
    label: str
    condition: Condition

@dataclass(frozen=True)
class NodeType:
    label: str
    table: str
    key: str | None                           # the property under a uniqueness constraint
    properties: tuple[tuple[str, str], ...]   # (property, column), sorted
    references: tuple[Reference, ...]         # sorted by type
    extra_labels: tuple[ExtraLabel, ...]      # sorted by label

@dataclass(frozen=True)
class Endpoint:
    label: str
    key: str
    column: str

@dataclass(frozen=True)
class RelationshipType:
    """A relationship that has a table of its own: a link table or a class projected as one."""
    type: str
    table: str
    start: Endpoint
    end: Endpoint
    properties: tuple[tuple[str, str], ...]

@dataclass(frozen=True)
class GraphSchema:
    nodes: tuple[NodeType, ...]                   # in the order of DATA_TABLES
    relationships: tuple[RelationshipType, ...]   # in the order of DATA_TABLES

    def labels(self) -> frozenset[str]: ...               # with the extra labels and CONCEPT_LABEL
    def relationship_types(self) -> frozenset[str]: ...   # with the references' types and BROADER

def problems(mapping: Mapping, ontology: Ontology) -> tuple[str, ...]:
    """One line per fault of the Neo4j targets, sorted. The mapping has passed mapping.problems."""

def graph_schema(mapping: Mapping, ontology: Ontology) -> GraphSchema:
    """The schema the targets describe. A MappingError, with the first problem, when there is one."""
```

A node's `key` is the property of its key column when the class's Postgres key is one column
under a datatype property, and `None` otherwise (`Certification`).

- [ ] **Step 1: write the failing tests of the repository's schema** in
  `tests/domain/test_graph.py`, from the `mapping` and `ontology` fixtures:
  `problems(mapping, ontology) == ()`; the node labels in order are `Cooperative`,
  `Certification`, `Farm`, `Shipment`, `Lot`, `Product`, `RoastBatch`, `Customer`, `Order`,
  `QualityIncident`; `Certification.key is None` and every other key is `"code"`; `Product` has
  the extra labels `Blend` and `SingleLotProduct`, the references `CATEGORY` and
  `ORIGIN_REGION` to `Concept` by `key`, and the properties `bagWeightGrams`, `code`,
  `listPrice`, `name`; the relationships in order are `HARVESTED_FROM` (`Lot` by `lot_code` to
  `Farm` by `farm_code`), `FLAVOUR_NOTE` (`Product` to `Concept`), `ROASTED_FROM` (`RoastBatch`
  by `roast_batch_code` to `Lot` by `lot_code`, property `share`) and `CONTAINS` (`Order` by
  `order_code` to `RoastBatch` by `roast_batch_code`, properties `amount`, `bags`, `kg`,
  `lineNo`, `unitPrice`); `len(schema.labels()) == 13` and
  `len(schema.relationship_types()) == 16`.
- [ ] **Step 2: write the failing tests of the faults.** Each takes the repository's mapping
  with one entry replaced (`dataclasses.replace`) and expects exactly one problem line that
  names the term:
  - a label, type or property that is no plain name: `` Lot`) DETACH DELETE (n ``, `HELD BY`,
    `weight-kg`, an empty-looking `_`, a label in lower case. The patterns are
    `[A-Z][A-Za-z0-9]*` for a label, `[A-Z][A-Z0-9_]*` for a type and `[a-z][A-Za-z0-9]*` for
    a property, each matched whole;
  - the label `Concept`, and the type `BROADER`, which are reserved;
  - two classes with one label, and two terms with one relationship type;
  - an object property with a `PropertyTarget`, a datatype property with a
    `RelationshipTarget`, an `EndpointTarget` on a datatype property, an `EndpointTarget` on a
    property whose domain is a node;
  - a class projected as a relationship with no `start` or no `end`, with two of either, or
    with an object property that is neither an endpoint nor `none`;
  - a conditional class whose target is a relationship or `none`;
  - a relationship that starts or ends at `Certification`, which has no key of one property
    (the link `sl:harvestedFrom` pointed at it, and a reference from `Lot` to it);
  - an object property whose range is a class projected as a relationship;
  - two properties of one table with one Neo4j name;
  - a class whose target is `none` while a property of its domain has a target, or a
    relationship ends at it;
  - a reference whose target's table comes later in `DATA_TABLES` than the node's own.
  And `graph_schema` raises `MappingError` with the first of those lines. One more test:
  `problems` returns lines and never raises, on the repository's mapping with any two
  properties' Neo4j targets exchanged (every pair, as `mutate_mapping.pairs` lists them). The
  mutation tests call it on mappings that passed `mapping.problems` and fail on an exception.
- [ ] **Step 3: run them and see them fail.** `uv run pytest tests/domain/test_graph.py -q`
- [ ] **Step 4: implement `domain/graph.py`.** `problems` collects, `graph_schema` builds and
  raises on the first line of `problems`.
- [ ] **Step 5: wire the check into the mapping line.** In `commands/ontology.mapping_check`
  the problems are `problems(mapping, ontology, taxonomy) or graph.problems(mapping,
  ontology)`, so the Neo4j targets are judged once the Postgres side is sound, and `covered`
  ends with `, 12 labels, 15 relationship types` (the counts of the mapping's own, without
  `Concept` and `BROADER`). `tests/support/mutate_mapping.refused_by` uses the same expression.
  Add to `tests/commands/test_ontology.py`: the mapping line of the repository's files reads
  `ok` with that text, and a `mapping.yaml` whose `sl:Lot` has `neo4j: {label: "Lot Node"}`
  prints `FAIL` on the mapping line with one problem and `not run` on the data line.
- [ ] **Step 6: run** `uv run pytest tests/domain tests/commands/test_ontology.py tests/guards -q`
  and `uv run python -m semantic_lab.commands.ontology`. Expected: four `ok` lines.
- [ ] **Step 7: `scripts/check.sh`, then commit**: "The mapping check judges the Neo4j targets
  and gives the graph's schema."

### Task 3: one way to open the driver, and read-only Cypher

**Files:**
- Create: `src/semantic_lab/bolt.py`, `src/semantic_lab/graph/__init__.py`,
  `src/semantic_lab/graph/query.py`
- Modify: `src/semantic_lab/probes.py`, `tests/guards/test_layers.py`, `CODING_STANDARDS.md`,
  `tests/graph/test_read_only_db.py` (renamed `tests/graph/test_query_db.py`)
- Test: `tests/test_bolt.py`, `tests/graph/test_query.py`, `tests/graph/test_query_db.py`

**Interfaces:**
- Produces:

```python
# semantic_lab/bolt.py
CONNECT_TIMEOUT_SECONDS = 5

class ConnectError(Exception):
    """Why a driver could not be opened, as one line that holds no credential."""

def connect(uri: str, user: str, password: str, timeout: float = CONNECT_TIMEOUT_SECONDS) -> neo4j.Driver:
    """A driver that has answered once (`verify_connectivity`), or ConnectError. The caller closes it."""

def detail(error: Exception, password: str) -> str: ...

# semantic_lab/graph/query.py
READ_TIMEOUT_SECONDS = 30.0

class QueryError(Exception):
    """A query the server refused or stopped, or a value a row cannot hold, as one line."""

@dataclass(frozen=True)
class Result:
    columns: tuple[str, ...]
    rows: list[list[object]]

def read(driver: neo4j.Driver, cypher: str, parameters: Mapping[str, object] | None = None,
         timeout: float = READ_TIMEOUT_SECONDS) -> Result: ...
```

`bolt.connect` builds the driver with `connection_timeout=timeout` and
`max_transaction_retry_time=0`, as `probes.neo4j` does today. An address the driver cannot
parse (`ConfigurationError`, `ValueError`) gives `redaction.unparsable_detail(error, "URI")`,
and any other failure `redaction.detail(error, [password])`, with the cause dropped from the
chain as `pg.connect` drops it.

`read` runs in `session.execute_read` with the work function wrapped in
`neo4j.unit_of_work(timeout=timeout)`. A `neo4j.exceptions.Neo4jError` becomes a `QueryError`
of its class name and the first line of its message. A `neo4j.time.Date` becomes a
`datetime.date`, and lists and maps are converted in depth. Any value that is then no number,
text, boolean, null, date, list or map (a node, a relationship, a path, a point, another
temporal type) is a `QueryError`: `column <name> holds a <type>: return its properties`.

- [ ] **Step 1: write the failing offline tests.** `tests/test_bolt.py` mirrors
  `tests/test_pg.py`: a closed port gives a `ConnectError` of one line without the password,
  and an unparsable URI is not quoted. `tests/graph/test_query.py` tests the value conversion
  through a small function `query._plain(name, value)`: a `neo4j.time.Date(2025, 3, 18)`
  becomes `date(2025, 3, 18)`, a list of dates converts, and a `neo4j.time.DateTime` raises
  `QueryError` naming the column.
- [ ] **Step 2: write the failing `db` tests** in `tests/graph/test_query_db.py`, with the
  `stack` fixture and a module fixture that opens the driver through `bolt.connect`:
  `read(driver, "RETURN 1 AS n, 'a' AS s, date('2025-03-18') AS d")` gives the columns
  `("n", "s", "d")` and the row `[1, "a", date(2025, 3, 18)]`; `CREATE (:Probe)` raises
  `QueryError` and no `Probe` node exists afterwards (the old test, kept); a parameter arrives
  (`RETURN $x AS x`); `RETURN point({x: 1, y: 2}) AS p` raises `QueryError`, and so does
  `MATCH (n) RETURN n LIMIT 1` once a node exists (make one in a write
  transaction of the test and delete it in a `finally`); and
  `UNWIND range(1, 100000) AS a UNWIND range(1, 100000) AS b RETURN count(*)` with
  `timeout=1` raises `QueryError` within 10 seconds.
- [ ] **Step 3: run the offline ones and see them fail.**
  `uv run pytest tests/test_bolt.py tests/graph/test_query.py -q`
- [ ] **Step 4: implement `bolt.py` and `graph/query.py`,** and make `probes.neo4j` open its
  driver through `bolt.connect`, keeping its two results (`ConnectError` becomes the failed
  check with the error's text).
- [ ] **Step 5: the layer rules.** In `tests/guards/test_layers.py` add `"graph": {"domain"}`
  to `ALLOWED`, add `bolt` beside `pg` and `probes` in the test that no layer package imports
  them, and add `bolt.py` to the top-level modules it lists. In `CODING_STANDARDS.md` add the
  `graph/` row to the table (imports `domain/`; it receives a `psycopg` connection and a
  `neo4j` driver from a command, as `evals/` receives its connection) and name `bolt.py` beside
  `pg.py` in the paragraph on top-level modules, which then counts five.
- [ ] **Step 6: run** `uv run pytest tests/test_bolt.py tests/test_probes.py tests/graph tests/guards/test_layers.py -m "not db" -q`,
  then, with the stack free, `uv run pytest -m db tests/graph tests/commands/test_smoke_db.py`.
  Expected: all pass.
- [ ] **Step 7: `scripts/check.sh`, then commit**: "Add the one way to open a Neo4j driver and
  a function that runs Cypher in a read transaction."

### Task 4: the schema and the rows as Cypher statements

**Files:**
- Create: `src/semantic_lab/graph/statements.py`
- Test: `tests/graph/test_statements.py`

**Interfaces:**
- Consumes: `GraphSchema` of Task 2, `Dataset`, `Taxonomy`.
- Produces:

```python
@dataclass(frozen=True)
class Statement:
    cypher: str
    rows: tuple[dict[str, object], ...]

@dataclass(frozen=True)
class Expected:
    """What a correct load holds: the count of nodes for each label and of relationships for each type."""
    nodes: dict[str, int]
    relationships: dict[str, int]

def constraints(schema: GraphSchema) -> dict[str, str]:
    """The Cypher of each uniqueness constraint by its name: `<label in lower case>_<key>`."""

def statements(schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset) -> tuple[Statement, ...]:
    """Concepts, then each node type with its references, then BROADER and the relationship types."""

def expected(schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset) -> Expected: ...
```

The three statement shapes, which the tests pin as text:

```cypher
UNWIND $rows AS row
CREATE (n:Product:Blend)
SET n += row.properties
WITH n, row
CALL (n, row) { MATCH (t:Concept {key: row.category_key}) CREATE (n)-[:CATEGORY]->(t) }
CALL (n, row) { MATCH (t:Concept {key: row.origin_region_key}) CREATE (n)-[:ORIGIN_REGION]->(t) }
```

```cypher
UNWIND $rows AS row
MATCH (a:Order {code: row.start})
MATCH (b:RoastBatch {code: row.end})
CREATE (a)-[r:CONTAINS]->(b)
SET r += row.properties
```

```cypher
CREATE CONSTRAINT lot_code IF NOT EXISTS FOR (n:Lot) REQUIRE n.code IS UNIQUE
```

A node row is `{"properties": {...}, "<column>": value}` with one entry for each reference
column, `None` included. A relationship row is `{"start": ..., "end": ..., "properties":
{...}}`. A property whose value is `None` is left out of `properties`, a `Decimal` goes in as
a `float`, and a date as it is. The rows of a node type are grouped by the set of extra labels
that hold for them, one statement for each group in the order of the label lists, and a group
with no row gives no statement. `expected` counts a reference once for each row whose column
is not `None`, and a node once under each of its labels.

- [ ] **Step 1: write the failing tests** in `tests/graph/test_statements.py`, with the
  repository's schema, taxonomy and the `dataset` fixture:
  - the three texts above, exactly, are among the statements and the constraints;
  - `len(constraints(schema)) == 10` and their names are `concept_key`, `cooperative_code`,
    `customer_code`, `farm_code`, `lot_code`, `order_code`, `product_code`,
    `qualityincident_code`, `roastbatch_code`, `shipment_code`;
  - the first statement creates `Concept` nodes and has 70 rows, and a `BROADER` statement
    with 58 rows comes after every node statement;
  - `Product` gives two statements, of 10 rows with `:Product:Blend` and 30 with
    `:Product:SingleLotProduct`;
  - a certification with no end date has no `validUntil` in its `properties`;
  - a lot's `weightKg` is a `float` equal to `float(lot.weight_kg)` and its `harvestedOn` a
    `date`; no `Decimal` is anywhere in any row;
  - `expected(...)` is the two tables of "Measured before planning", figure for figure, with
    `Product` 40, `Blend` 10 and `SingleLotProduct` 30;
  - with `first_orders(dataset, 200)`, `expected.nodes["Order"] == 200`;
  - a statement's text is built from names of the schema alone: with one farm's name replaced
    by `` x`) DETACH DELETE (n `` (`dataclasses.replace`), that text is in a row and in no
    `cypher`, and the statement texts are the same as for the untouched dataset.
- [ ] **Step 2: run them and see them fail.** `uv run pytest tests/graph/test_statements.py -q`
- [ ] **Step 3: implement `graph/statements.py`.** It reads the dataset with
  `domain.records.rows` and expands a condition with `Condition.covers`.
- [ ] **Step 4: run** `uv run pytest tests/graph/test_statements.py -q`. Expected: pass.
- [ ] **Step 5: `scripts/check.sh`, then commit**: "The graph's schema and the rows become
  Cypher statements."

### Task 5: the rebuild, the rows read from Postgres, and the command

**Files:**
- Create: `src/semantic_lab/graph/source.py`, `src/semantic_lab/graph/project.py`,
  `src/semantic_lab/commands/graph.py`
- Modify: `tests/conftest.py`
- Test: `tests/graph/test_source_db.py`, `tests/graph/test_project_db.py`,
  `tests/commands/test_graph.py`, `tests/commands/test_graph_db.py`

**Interfaces:**
- Consumes: `statements`, `constraints`, `expected` of Task 4, `bolt.connect`, `pg.connect`,
  `graph.query.read`.
- Produces:

```python
# graph/source.py
def read_dataset(connection: psycopg.Connection[Any]) -> Dataset:
    """Every data table of Postgres as the generator's row types, each ordered by its columns."""

# graph/project.py
LOAD_TIMEOUT_SECONDS = 300.0

class ProjectionError(Exception):
    """A load whose counts are not the ones the rows call for. The graph is as it was."""

def rebuild(driver: neo4j.Driver, schema: GraphSchema, taxonomy: Taxonomy, dataset: Dataset) -> Expected:
    """Replace the whole graph. Returns the counts it holds."""

# tests/conftest.py
@pytest.fixture(scope="session")
def projected(seeded: Settings, ...) -> Settings:
    """The test stack with Postgres seeded and the graph rebuilt from the same dataset."""
```

`rebuild` first drops every uniqueness constraint whose name is not in `constraints(schema)`
(`SHOW CONSTRAINTS YIELD name`) and creates the missing ones, each statement in a transaction
of its own. Then one `session.execute_write`, wrapped in
`unit_of_work(timeout=LOAD_TIMEOUT_SECONDS)`, runs `MATCH (n) DETACH DELETE n`, every
statement of Task 4, and two counting queries (`MATCH (n) UNWIND labels(n) AS label RETURN
label, count(*)` and `MATCH ()-[r]->() RETURN type(r), count(*)`). When the counts differ from
`expected`, it raises `ProjectionError` inside the transaction, so the write rolls back. The
message names each label or type that is off with both counts, for example
`PLACED_BY: 19999 relationships, the rows call for 20000`.

The command, `python -m semantic_lab.commands.graph [--ontology-dir ontology]`, follows
`commands/seed.py`: `main(argv, env, out, err) -> int`. It loads the settings (exit 2 with
`missing setting: NAME`), reads the taxonomy, the ontology and the mapping (exit 1 with
`taxonomy:`, `ontology:` or `mapping:` and the reason), refuses a mapping with problems (exit
1, `mapping:` and the first problem, from `mapping.problems` and then `graph.problems`), reads
the dataset from Postgres in a read-only transaction (exit 1, `postgres:`), opens the driver
(exit 1, `neo4j:`), rebuilds (exit 1, `graph:` with the `ProjectionError` or the driver's
error through `bolt.detail`) and prints one line for each label and then each relationship
type, sorted by name within each group, as `Lot  600`. Exit 0.

- [ ] **Step 1: write the failing offline tests** in `tests/commands/test_graph.py`, after
  `tests/commands/test_seed.py`: a missing setting exits 2; an ontology folder without
  `mapping.yaml` exits 1 with a `mapping:` line before any connection; a mapping with a bad
  Neo4j target exits 1 with its problem; Postgres down exits 1 with one `postgres:` line and
  no password; an unparsable Neo4j URI is not quoted. The command reads Postgres before it
  opens the driver, so that last test replaces `read_dataset` and `pg.connect` with stand-ins,
  as `tests/commands/test_seed.py` replaces the loader.
- [ ] **Step 2: write the failing `db` tests.**
  `tests/graph/test_source_db.py`: for each table of `DATA_TABLES`, `read_dataset` on the
  seeded Postgres holds the same rows as the `dataset` fixture, compared as sets and by
  length, and each row is of the table's record type.
  `tests/graph/test_project_db.py`, on `projected`:
  - the labels in use (`MATCH (n) UNWIND labels(n) AS l RETURN DISTINCT l`) and the types in
    use (`MATCH ()-[r]->() RETURN DISTINCT type(r)`) are exactly `schema.labels()` and
    `schema.relationship_types()`, and the property keys in use on each label
    (`MATCH (n:Lot) UNWIND keys(n) AS k RETURN DISTINCT k`) are the schema's;
  - the count of every label and type is the figure of "Measured before planning", 24,239
    nodes and 90,879 relationships in all;
  - lot `L-0417` has the `weightKg`, `pricePerKg`, `harvestedOn` and `variety` of the
    dataset's row, and its `PRODUCED_BY`, `SHIPPED_IN` and `PROCESS` ends are the row's codes
    and key;
  - the ten products with no origin region have no `ORIGIN_REGION`, and a certification with
    no end date has no `validUntil`;
  - the sum of `r.amount` over `CONTAINS` of orders placed in 2025 is within 0.005 of
    9,613,814.74;
  - `SHOW CONSTRAINTS` lists exactly the ten names;
  - a second `rebuild` gives the same counts;
  - with a constraint `stale_one` created on `(n:Gone) REQUIRE n.x IS UNIQUE` beforehand, a
    rebuild leaves it gone;
  - a dataset whose first order names the customer `K-NONE` (`dataclasses.replace`) makes
    `rebuild` raise `ProjectionError` whose message names `PLACED_BY` with 19999 and 20000,
    and afterwards the graph still holds 20,000 `PLACED_BY` and 24,239 nodes;
  - `rebuild` with `first_orders(dataset, 200)` leaves 200 `Order` nodes, and a last rebuild
    with the whole dataset restores the graph for the tests that follow.
  `tests/commands/test_graph_db.py`: on `seeded`, the command exits 0 and prints `Lot  600`
  and `CONTAINS  60000`; against a Postgres with the tables dropped (drop them inside the
  test and re-seed in a `finally`), it exits 1 with one `postgres:` line and the graph's node
  count is unchanged.
- [ ] **Step 3: run the offline ones and see them fail.**
  `uv run pytest tests/commands/test_graph.py -q`
- [ ] **Step 4: implement** `graph/source.py`, `graph/project.py`, `commands/graph.py` and the
  `projected` fixture, which builds the schema from the `mapping` and `ontology` fixtures and
  calls `rebuild` with the `dataset` fixture.
- [ ] **Step 5: run**, with the stack free,
  `uv run pytest -m db tests/graph tests/commands/test_graph_db.py`. Expected: all pass. Then
  the whole `uv run pytest -m db`, because the fixtures changed.
- [ ] **Step 6: `scripts/check.sh`, then commit**: "Add the command that rebuilds the graph in
  Neo4j from Postgres and the taxonomies."

### Task 6: the nine path questions and their Cypher

**Files:**
- Modify: `src/semantic_lab/evals/questions.py`, `src/semantic_lab/evals/reference.py`,
  `src/semantic_lab/commands/questions.py`, `questions/dev.toml`, `questions/heldout.toml`
- Create: nine files in `questions/expected/`
- Test: `tests/evals/test_questions.py`, `tests/evals/test_reference_answers.py`,
  `tests/guards/test_questions.py`, `tests/commands/test_questions.py`,
  `tests/commands/test_questions_db.py`

**Interfaces:**
- Consumes: `graph.query.read`, `QueryError`, `bolt.connect`, `scorer.is_correct`, the
  `projected` fixture.
- Produces:

```python
# evals/questions.py: Question gains a last field, with a default so that the tests that
# build a Question by hand stay as they are
cypher: str | None = None   # the reference Cypher, for a question the graph answers

# evals/reference.py
def arrange(question: Question, names: Sequence[str], rows: list[list[object]]) -> list[list[object]]:
    """The rows of a reference query in a fixed order, or QuestionError: the columns must be the
    question's and the key must identify a row."""
```

`run_sql` keeps its signature and calls `arrange`. A `cypher` key in a question file must be a
non-empty string when it is there.

The `questions` command: a question with `cypher` gets a second check after its SQL. The rows
of `graph.query.read`, arranged and turned into JSON rows, must be the stored answer by
`scorer.is_correct`. The line stays `ok <id>` when every reference of the question gives the
stored answer. A Cypher that differs prints `DRIFT <id>  cypher`, and one that fails
`ERROR <id>  cypher: <reason>`. The SQL is judged first: a question whose SQL gives `DRIFT`,
`MISSING` or `ERROR` prints that line as today and its Cypher is not run. The command opens the driver only when a question has
`cypher` and `--write-expected` is absent: stored answers are written from SQL alone. Neo4j
down is one `neo4j:` line on stderr and exit 1.

- [ ] **Step 1: write the failing loader and guard tests.** `tests/evals/test_questions.py`: a
  question with `cypher` loads it, one without has `None`, and `cypher = ""` or `cypher = 3`
  is a `QuestionError`. `tests/evals/test_reference.py` (create it if absent): `arrange`
  refuses other column names and a key that repeats, and sorts an unordered question by its
  key. `tests/guards/test_questions.py`: every question of kind `path` has a `cypher` and no
  other kind has one yet, and the floor of the count test becomes 14 development and 7
  held-out questions.
- [ ] **Step 2: implement the field and `arrange`,** so that the question files can carry a
  `cypher` key and Step 1's tests pass. The command does not run Cypher yet.
- [ ] **Step 3: add the nine questions** to the two files, with the ids, texts, columns and
  keys of "The nine questions", `ordered = false`, no tolerance, their SQL and their Cypher.
- [ ] **Step 4: write the nine recomputations** in `tests/evals/test_reference_answers.py`,
  each a plain Python function over `Model` worded as the question's text is, and add them to
  `RECOMPUTE`. `Model.shares` gives the lots of a batch. Add the indexes the new functions
  need: the batches of a lot, the farms of a lot, the orders of a batch and the product of a
  batch.
- [ ] **Step 5: produce the nine stored answers** against the test stack, one command per
  call, with the stack free. Only the SQL runs here:

```bash
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d
uv run --env-file tests/stack.env python -m semantic_lab.commands.smoke --no-model   # until three ok lines
uv run --env-file tests/stack.env python -m semantic_lab.commands.seed
uv run --env-file tests/stack.env python -m semantic_lab.commands.questions --write-expected
git status --short questions/expected    # nine new files, and no existing file modified
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env down -v
```

  Read each new file. Its row count is the one in "The nine questions", and
  `path-farms-shared-by-alba-and-brisa` holds Finca El Sauce, Hacienda El Cafetal and Rancho
  Los Cedros.
- [ ] **Step 6: run** `uv run pytest tests/evals tests/guards/test_questions.py -q`. Expected:
  pass, with each stored answer equal to its recomputation.
- [ ] **Step 7: write the failing command tests.** Offline, in
  `tests/commands/test_questions.py`: with a questions folder whose one question has `cypher`
  and Postgres down, the command still fails on `postgres:` first. In
  `tests/commands/test_questions_db.py`: the tests that run the repository's own questions
  take the `projected` fixture in place of `seeded`, and the counts they pin change from 12 to
  21 and from 11 `ok` lines to 20 (lines 68, 83, 106, 110 and 189 today). New tests, on
  `projected`: the repository's questions give 21 `ok` lines and exit 0; a copy of the folder
  where one Cypher returns one row fewer prints `DRIFT <id>  cypher` and exits 1; a Cypher
  that returns a column under another name prints `ERROR <id>  cypher:` with the two column
  lists, and the next question still runs; a Cypher with `CREATE` prints
  `ERROR <id>  cypher:` and creates nothing; a question whose SQL drifts prints `DRIFT <id>`
  with no `cypher` after it; `--write-expected` with an unreachable Neo4j URI in the settings
  still writes every file and exits 0.
- [ ] **Step 8: implement** the command's second check.
- [ ] **Step 9: check what else counts the questions.**
  `grep -rn "dev.toml\|of 8\|== 8\|== 11\|== 12" tests src` and fix what the new questions
  break. `tests/support/sql_baseline.py` asks every development question, so its tests may pin
  the old count. The files in `questions/baseline/` are dated records: leave them.
- [ ] **Step 10: run**, with the stack free, `uv run pytest -m db tests/commands tests/evals`,
  then `scripts/check.sh`, then commit: "Add nine path questions, each with a reference Cypher
  that the questions command checks against the stored answer."

### Task 7: the documents, the measured facts and the pull request

**Files:**
- Modify: `AGENTS.md`, `CODING_STANDARDS.md`, `README.md`,
  `docs/superpowers/specs/2026-11-16-semantic-lab-design.md`,
  `docs/superpowers/specs/measured-facts.md`

- [ ] **Step 1: measure** on the test stack with the real commands, the stack free: the wall
  time of `python -m semantic_lab.commands.graph` on an empty graph and again over the full
  one (`time`), the container's memory from `docker stats --no-stream` after it, and the
  command's own counts. Write them into `measured-facts.md` under a new section "The graph
  (unit 4)" with the date and the commands. Add the server facts of "Measured before planning"
  there too, and say of each whether a test now holds it (the read transaction, the timeout,
  the `Decimal` refusal) or that it came from a scratch script that was not kept (the load
  without constraints, the refused constraint kinds).
- [ ] **Step 2: `AGENTS.md`.** The opening says units 1 to 4 are built. Add the `graph`
  command under Commands as `[writes]`, with its exit codes. The `questions` entry says a path
  question's Cypher is checked too and needs the graph rebuilt. Architecture: `graph/` loses
  "planned" and lists its four modules, `bolt.py` joins the top-level modules, `domain/` lists
  `graph.py`, `questions/` counts 14 and 7, and the paragraph on tests for planned layers
  drops `tests/graph/`. "When the generator changes" gains the `graph` command after the seed
  and before the check without `--write-expected`.
- [ ] **Step 3: the design.** Under "Architecture", after check 2, say what unit 4 built: the
  `neo4j` key and its four forms, that the offline part is in the mapping line and the
  database part in `tests/graph/test_project_db.py`. Under "Left to the builder", record
  decisions 1 to 9 of this plan in a short paragraph each line of which is a fact. In "Order
  of work" item 4 stays as written. In "The agent", note that `graph/query.read` is the read
  transaction and the timeout, and that the refusal of `CALL` and the row limit are still to
  build.
- [ ] **Step 4: `README.md`.** "Units 1 to 4 are built", the `graph` command in "Run it", one
  path question shown with its Cypher beside its SQL, and the two places that count twelve
  questions (lines 18 and 52 today) count 21.
- [ ] **Step 4b: the other places the change reaches.** `AGENTS.md`'s entry for the `ontology`
  command says its mapping line also judges the Neo4j targets. `.claude/skills/verify/SKILL.md`
  says "8 of 8" of the development questions: the SQL baseline now asks 14, so correct the
  figure, and say in `measured-facts.md` beside the baseline's figures that a new run asks 14
  questions and is no like-for-like repeat of the runs in `questions/baseline/`.
- [ ] **Step 5: the humanizer skill** over every paragraph written in this task.
- [ ] **Step 6: the ladder.** `scripts/check.sh --force`,
  `uv run pytest -n auto -m "not db and not model"`, `uv run pytest -m db` with the stack free,
  `uv run python -m semantic_lab.commands.ontology --full`, and
  `uv run python -m tests.support.mutate_mapping` (a minute and a half; its counts in
  `measured-facts.md` change if the new lines changed them).
- [ ] **Step 7: commit**: "Document the graph: its command, its decisions and what was
  measured." The pull request waits for the owner's word. Its description lists under `Parked`
  every review finding left unfixed, and names the base: `main` once pull request 10 is
  merged, `sql-baseline` until then.

## Self-review

- Spec coverage. Item 4 of "Order of work" has four parts: the projection (Tasks 4 and 5), its
  constraints (Tasks 4 and 5), the Neo4j targets with their check (Tasks 1 and 2 offline, Task
  5 in the database suite, as "Architecture" check 2 asks) and reference Cypher for the path
  questions (Task 6). "Rebuilt from Postgres and the Turtle files by one command" is Task 5.
  "A test proves that a `CREATE` sent through the tool fails" stays true through Task 3's
  `read`. "Any of the three may be `none`, written out" is Task 1.
- Left to unit 6, and said so above: the `graph_query` tool's refusal of `CALL` and
  `LOAD CSV`, its row limit, and `graph_schema()`.
- Types. `Expected`, `Statement`, `GraphSchema`, `NodeType`, `RelationshipType`, `Reference`,
  `Endpoint`, `ExtraLabel`, the four targets, `Result`, `QueryError`, `ProjectionError` and
  `ConnectError` are each defined in one task and used under the same name after it.
- Review focus. Line 1 is Task 5's `K-NONE` test, line 2 is Task 2's fault tests and Task 4's
  last test, line 3 is Task 5's second rebuild and `stale_one`, line 4 is Task 3's conversion
  and timeout tests and Task 6's command tests, line 5 is Task 5's command tests.
