"""Recomputes each stored answer in plain Python from the in-memory dataset, without SQL.

The reference SQL and these functions are two derivations of the same definitions. When they
disagree, one of them misreads a definition, and the stored answer is not trusted until the
wrong one is fixed.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from semantic_lab.domain.records import Dataset, Lot, OrderLine
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.domain.values import to_json_rows
from semantic_lab.evals import questions
from semantic_lab.evals.questions import Question
from semantic_lab.rdf.taxonomy import load_taxonomy
from semantic_lab.seed.generate import DEFAULT_SEED, generate

QUESTIONS = Path(__file__).resolve().parent.parent.parent / "questions"
CENT = Decimal("0.01")
GRAM = Decimal("0.001")

Rows = list[list[object]]


class Model:
    """The dataset indexed the way the definitions are worded."""

    def __init__(self, taxonomy: Taxonomy, dataset: Dataset) -> None:
        self.taxonomy = taxonomy
        self.dataset = dataset
        self.order_date = {o.code: o.ordered_on for o in dataset.orders}
        self.order_customer = {o.code: o.customer_code for o in dataset.orders}
        self.customers = {c.code: c for c in dataset.customers}
        self.region_of_coop = {c.code: c.region_key for c in dataset.cooperatives}
        self.lots = {lot.code: lot for lot in dataset.lots}
        self.cost = {b.code: b.cost_per_kg for b in dataset.roast_batches}
        self.shares: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
        for link in dataset.roast_batch_lots:
            self.shares[link.roast_batch_code].append((link.lot_code, link.share))
        self.notes: dict[str, set[str]] = defaultdict(set)
        for flavour in dataset.product_flavours:
            self.notes[flavour.product_code].add(flavour.flavour_key)
        self.batches_of_lot: dict[str, set[str]] = defaultdict(set)
        for link in dataset.roast_batch_lots:
            self.batches_of_lot[link.lot_code].add(link.roast_batch_code)
        self.farms_of_lot: dict[str, set[str]] = defaultdict(set)
        for harvest in dataset.lot_farms:
            self.farms_of_lot[harvest.lot_code].add(harvest.farm_code)
        self.orders_of_batch: dict[str, set[str]] = defaultdict(set)
        for line in dataset.order_lines:
            self.orders_of_batch[line.roast_batch_code].add(line.order_code)
        self.product_of_batch = {b.code: b.product_code for b in dataset.roast_batches}
        self.products = {p.code: p for p in dataset.products}
        self.farms = {f.code: f for f in dataset.farms}
        self.cooperatives = {c.code: c for c in dataset.cooperatives}
        self.recalled = {i.lot_code for i in dataset.quality_incidents if i.kind == "recall"}

    def lines(self, start: date, end: date) -> list[OrderLine]:
        """The order lines of orders placed from start to end, both days included."""
        return [
            line
            for line in self.dataset.order_lines
            if start <= self.order_date[line.order_code] <= end
        ]

    def year(self, year: int) -> list[OrderLine]:
        return self.lines(date(year, 1, 1), date(year, 12, 31))

    def lot_region(self, lot_code: str) -> str:
        return self.region_of_coop[self.lots[lot_code].cooperative_code]

    def up(self, key: str, steps: int) -> str:
        for _ in range(steps):
            parent = self.taxonomy.get(key).parent_key
            assert parent is not None
            key = parent
        return key

    def self_and_below(self, key: str) -> set[str]:
        return {key} | {c.key for c in self.taxonomy.descendants(key)}

    def label(self, key: str) -> str:
        return self.taxonomy.get(key).label_en

    def organic_at_harvest(self, lot: Lot) -> bool:
        """Whether the lot's cooperative held an organic certification on the harvest date, both
        ends included. A certification with no end date has not ended."""
        return any(
            cert.cooperative_code == lot.cooperative_code
            and cert.certification == "organic"
            and cert.valid_from <= lot.harvested_on
            and (cert.valid_until is None or lot.harvested_on <= cert.valid_until)
            for cert in self.dataset.certifications
        )


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def weight(value: Decimal) -> Decimal:
    return value.quantize(GRAM, rounding=ROUND_HALF_UP)


def quarter_of(day: date) -> str:
    return f"{day.year}-Q{(day.month - 1) // 3 + 1}"


def quarter_revenue(model: Model, lines: list[OrderLine]) -> Rows:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        totals[quarter_of(model.order_date[line.order_code])] += line.amount
    return [[name, money(total)] for name, total in totals.items()]


def attributed_revenue_by_ancestor(model: Model, lines: list[OrderLine], steps: int) -> Rows:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        for lot_code, share in model.shares[line.roast_batch_code]:
            ancestor = model.up(model.lot_region(lot_code), steps)
            totals[model.label(ancestor)] += line.amount * share
    return [[name, money(total)] for name, total in totals.items()]


def has_note_under(model: Model, product_code: str, concept: str) -> bool:
    return bool(model.notes[product_code] & model.self_and_below(concept))


def metric_revenue_by_country_2025(model: Model) -> Rows:
    return attributed_revenue_by_ancestor(model, model.year(2025), steps=1)


def metric_revenue_by_quarter_2025(model: Model) -> Rows:
    return quarter_revenue(model, model.year(2025))


def metric_top_customers_kg_2025(model: Model) -> Rows:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for line in model.year(2025):
        totals[model.order_customer[line.order_code]] += line.kg
    ranked = sorted(
        ((model.customers[code].name, total) for code, total in totals.items()),
        key=lambda pair: (-pair[1], pair[0]),
    )
    return [[name, weight(total)] for name, total in ranked[:5]]


def metric_orders_by_segment_2024(model: Model) -> Rows:
    counts: dict[str, int] = defaultdict(int)
    for order in model.dataset.orders:
        if order.ordered_on.year == 2024:
            counts[model.customers[order.customer_code].segment] += 1
    return [[segment, count] for segment, count in counts.items()]


def metric_organic_lots_2025(model: Model) -> Rows:
    count = sum(
        1
        for lot in model.dataset.lots
        if lot.harvested_on.year == 2025 and model.organic_at_harvest(lot)
    )
    return [[count]]


def metric_organic_revenue_2025(model: Model) -> Rows:
    total = Decimal(0)
    for line in model.year(2025):
        for lot_code, share in model.shares[line.roast_batch_code]:
            if model.organic_at_harvest(model.lots[lot_code]):
                total += line.amount * share
    return [[money(total)]]


def hierarchy_kg_fruity_2025(model: Model) -> Rows:
    total = Decimal(0)
    for line in model.year(2025):
        if has_note_under(model, line.product_code, "flavour.fruity"):
            total += line.kg
    return [[weight(total)]]


def hierarchy_revenue_by_continent_2025(model: Model) -> Rows:
    return attributed_revenue_by_ancestor(model, model.year(2025), steps=2)


def hierarchy_margin_by_process_2025(model: Model) -> Rows:
    groups = {
        key: model.self_and_below(key)
        for key in ("process.washed", "process.natural", "process.honey")
    }
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for line in model.year(2025):
        margin = line.amount - line.kg * model.cost[line.roast_batch_code]
        for lot_code, share in model.shares[line.roast_batch_code]:
            process = model.lots[lot_code].process_key
            for key, members in groups.items():
                if process in members:
                    totals[model.label(key)] += margin * share
    return [[name, money(total)] for name, total in totals.items()]


def hierarchy_lots_by_process_2025(model: Model) -> Rows:
    counts: dict[str, int] = defaultdict(int)
    for key in ("process.washed", "process.natural", "process.honey"):
        members = model.self_and_below(key)
        for lot in model.dataset.lots:
            if lot.harvested_on.year == 2025 and lot.process_key in members:
                counts[model.label(key)] += 1
    return [[name, count] for name, count in counts.items()]


def metric_revenue_by_country_2024_q4(model: Model) -> Rows:
    lines = model.lines(date(2024, 10, 1), date(2024, 12, 31))
    return attributed_revenue_by_ancestor(model, lines, steps=1)


def metric_average_order_value_by_segment_2025(model: Model) -> Rows:
    order_value: dict[str, Decimal] = defaultdict(Decimal)
    for line in model.year(2025):
        order_value[line.order_code] += line.amount
    by_segment: dict[str, list[Decimal]] = defaultdict(list)
    for order_code, value in order_value.items():
        by_segment[model.customers[model.order_customer[order_code]].segment].append(value)
    return [
        [segment, money(sum(values, Decimal(0)) / len(values))]
        for segment, values in by_segment.items()
    ]


def metric_organic_weight_2024(model: Model) -> Rows:
    total = sum(
        (
            lot.weight_kg
            for lot in model.dataset.lots
            if lot.harvested_on.year == 2024 and model.organic_at_harvest(lot)
        ),
        Decimal(0),
    )
    return [[weight(total)]]


def hierarchy_kg_honey_process_2024(model: Model) -> Rows:
    honey = model.self_and_below("process.honey")
    total = Decimal(0)
    for line in model.year(2024):
        for lot_code, share in model.shares[line.roast_batch_code]:
            if model.lots[lot_code].process_key in honey:
                total += line.kg * share
    return [[weight(total)]]


def hierarchy_revenue_floral_by_quarter_2025(model: Model) -> Rows:
    lines = [
        line
        for line in model.year(2025)
        if has_note_under(model, line.product_code, "flavour.floral")
    ]
    return quarter_revenue(model, lines)


def customers_of_lot(model: Model, lot_code: str) -> Rows:
    names = {
        model.customers[model.order_customer[order_code]].name
        for batch_code in model.batches_of_lot[lot_code]
        for order_code in model.orders_of_batch[batch_code]
    }
    return [[name] for name in names]


def products_of_lots(model: Model, lot_codes: set[str]) -> set[str]:
    """The products with a roast batch that one of the lots is a component of."""
    return {
        model.products[model.product_of_batch[batch_code]].name
        for lot_code in lot_codes
        for batch_code in model.batches_of_lot[lot_code]
    }


def lots_of_cooperative(model: Model, name: str) -> set[str]:
    return {
        lot.code
        for lot in model.dataset.lots
        if model.cooperatives[lot.cooperative_code].name == name
    }


def blends_with_a_recalled_lot(model: Model) -> set[tuple[str, str]]:
    """Each blend that used a recalled lot, with that lot: a product name and a lot code."""
    blend = model.self_and_below("category.blend")
    return {
        (product.name, lot_code)
        for lot_code in model.recalled
        for batch_code in model.batches_of_lot[lot_code]
        if (product := model.products[model.product_of_batch[batch_code]]).category_key in blend
    }


def revenue_by_product(model: Model, lines: list[OrderLine], names: set[str]) -> Rows:
    """The amounts of every line of each named product, whatever lots filled the line."""
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        name = model.products[line.product_code].name
        if name in names:
            totals[name] += line.amount
    return [[name, money(total)] for name, total in totals.items()]


def path_customers_of_lot_0417(model: Model) -> Rows:
    return customers_of_lot(model, "L-0417")


def path_farms_shared_by_alba_and_brisa(model: Model) -> Rows:
    supplied: dict[str, set[str]] = defaultdict(set)
    for lot_code, farm_codes in model.farms_of_lot.items():
        for product in products_of_lots(model, {lot_code}) & {"Alba", "Brisa"}:
            for farm_code in farm_codes:
                supplied[model.farms[farm_code].name].add(product)
    return [[farm] for farm, products in supplied.items() if len(products) == 2]


def path_farms_of_recalled_lots(model: Model) -> Rows:
    return [
        [lot_code, model.farms[farm_code].name]
        for lot_code in model.recalled
        for farm_code in model.farms_of_lot[lot_code]
    ]


def path_products_of_cooperative_cerro_alto(model: Model) -> Rows:
    lots = lots_of_cooperative(model, "Cerro Alto")
    return [[name] for name in products_of_lots(model, lots)]


def path_products_from_africa(model: Model) -> Rows:
    africa = model.self_and_below("geo.africa")
    lots = {lot.code for lot in model.dataset.lots if model.lot_region(lot.code) in africa}
    return [[name] for name in products_of_lots(model, lots)]


def path_lots_shipped_with_lot_0417(model: Model) -> Rows:
    shipment = model.lots["L-0417"].shipment_code
    return [
        [lot.code]
        for lot in model.dataset.lots
        if lot.shipment_code == shipment and lot.code != "L-0417"
    ]


def path_customers_of_lot_0152(model: Model) -> Rows:
    return customers_of_lot(model, "L-0152")


def path_cooperatives_of_customer_ultramarinos_jazmin(model: Model) -> Rows:
    orders = {
        order.code
        for order in model.dataset.orders
        if model.customers[order.customer_code].name == "Ultramarinos Jazmin"
    }
    names = {
        model.cooperatives[model.lots[lot_code].cooperative_code].name
        for line in model.dataset.order_lines
        if line.order_code in orders
        for lot_code, _ in model.shares[line.roast_batch_code]
    }
    return [[name] for name in names]


def path_blends_with_a_recalled_lot(model: Model) -> Rows:
    return [[name, lot_code] for name, lot_code in blends_with_a_recalled_lot(model)]


def mixed_revenue_of_recalled_lots(model: Model) -> Rows:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for line in model.dataset.order_lines:
        for lot_code, share in model.shares[line.roast_batch_code]:
            if lot_code in model.recalled:
                totals[lot_code] += line.amount * share
    return [[lot_code, money(total)] for lot_code, total in totals.items()]


def mixed_revenue_2025_of_products_from_cerro_alto(model: Model) -> Rows:
    products = products_of_lots(model, lots_of_cooperative(model, "Cerro Alto"))
    return revenue_by_product(model, model.year(2025), products)


def mixed_revenue_2025_of_blends_with_a_recalled_lot(model: Model) -> Rows:
    blends = {name for name, _ in blends_with_a_recalled_lot(model)}
    return revenue_by_product(model, model.year(2025), blends)


RECOMPUTE: dict[str, Callable[[Model], Rows]] = {
    "metric-revenue-by-country-2025": metric_revenue_by_country_2025,
    "metric-revenue-by-quarter-2025": metric_revenue_by_quarter_2025,
    "metric-top-customers-kg-2025": metric_top_customers_kg_2025,
    "metric-orders-by-segment-2024": metric_orders_by_segment_2024,
    "metric-organic-lots-2025": metric_organic_lots_2025,
    "metric-organic-revenue-2025": metric_organic_revenue_2025,
    "hierarchy-kg-fruity-2025": hierarchy_kg_fruity_2025,
    "hierarchy-revenue-by-continent-2025": hierarchy_revenue_by_continent_2025,
    "hierarchy-margin-by-process-2025": hierarchy_margin_by_process_2025,
    "hierarchy-lots-by-process-2025": hierarchy_lots_by_process_2025,
    "metric-revenue-by-country-2024-q4": metric_revenue_by_country_2024_q4,
    "metric-average-order-value-by-segment-2025": metric_average_order_value_by_segment_2025,
    "metric-organic-weight-2024": metric_organic_weight_2024,
    "hierarchy-kg-honey-process-2024": hierarchy_kg_honey_process_2024,
    "hierarchy-revenue-floral-by-quarter-2025": hierarchy_revenue_floral_by_quarter_2025,
    "path-customers-of-lot-0417": path_customers_of_lot_0417,
    "path-farms-shared-by-alba-and-brisa": path_farms_shared_by_alba_and_brisa,
    "path-farms-of-recalled-lots": path_farms_of_recalled_lots,
    "path-products-of-cooperative-cerro-alto": path_products_of_cooperative_cerro_alto,
    "path-products-from-africa": path_products_from_africa,
    "path-lots-shipped-with-lot-0417": path_lots_shipped_with_lot_0417,
    "path-customers-of-lot-0152": path_customers_of_lot_0152,
    "path-cooperatives-of-customer-ultramarinos-jazmin": (
        path_cooperatives_of_customer_ultramarinos_jazmin
    ),
    "path-blends-with-a-recalled-lot": path_blends_with_a_recalled_lot,
    "mixed-revenue-of-recalled-lots": mixed_revenue_of_recalled_lots,
    "mixed-revenue-2025-of-products-from-cerro-alto": (
        mixed_revenue_2025_of_products_from_cerro_alto
    ),
    "mixed-revenue-2025-of-blends-with-a-recalled-lot": (
        mixed_revenue_2025_of_blends_with_a_recalled_lot
    ),
}


@pytest.fixture(scope="module")
def model() -> Model:
    taxonomy = load_taxonomy(QUESTIONS.parent / "ontology" / "taxonomy")
    return Model(taxonomy, generate(taxonomy, DEFAULT_SEED))


def every_question() -> tuple[Question, ...]:
    return questions.load(QUESTIONS / "dev.toml") + questions.load(QUESTIONS / "heldout.toml")


def as_stored(rows: Rows) -> list[list[object]]:
    """A recomputed row in the form the answer files hold: whole numbers as int, the rest of the
    Decimals as float."""
    return to_json_rows(rows)


def test_every_question_has_a_recomputation() -> None:
    assert {q.id for q in every_question()} == set(RECOMPUTE)


@pytest.mark.parametrize("question", every_question(), ids=lambda q: q.id)
def test_the_stored_answer_is_what_plain_python_gets_from_the_dataset(
    model: Model, question: Question
) -> None:
    stored = questions.read_expected(QUESTIONS / "expected", question.id)
    recomputed = as_stored(RECOMPUTE[question.id](model))
    position = [question.columns.index(name) for name in question.key]

    def key_of(row: list[object]) -> tuple[object, ...]:
        return tuple(row[i] for i in position)

    assert len(recomputed) == len(stored), question.id
    if question.ordered:
        assert recomputed == stored
    else:
        assert sorted(recomputed, key=key_of) == sorted(stored, key=key_of)
