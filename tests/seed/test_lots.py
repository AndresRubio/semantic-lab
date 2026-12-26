import dataclasses
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import pytest

from semantic_lab.domain.records import Dataset, Lot, RoastBatch, RoastBatchLot
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.seed import generate, planted
from semantic_lab.seed.batches import ROAST_YIELD
from semantic_lab.seed.lots import PROCESS_WEIGHTS, finish_lots
from semantic_lab.seed.supply import Supply, generate_supply
from tests.support.seed import CENTS, EARLY_END, SEEDS, lot_arrivals, lot_countries


def test_a_lot_has_one_to_three_farms_all_from_its_cooperative(supply: Supply) -> None:
    farm_cooperative = {f.code: f.cooperative_code for f in supply.farms}
    farms_of: dict[str, list[str]] = defaultdict(list)
    for link in supply.lot_farms:
        farms_of[link.lot_code].append(link.farm_code)
    assert len(supply.lot_farms) == len(set(supply.lot_farms))
    for lot in supply.lots:
        farms = farms_of[lot.code]
        assert 1 <= len(farms) <= 3, lot.code
        assert {farm_cooperative[f] for f in farms} == {lot.cooperative_code}, lot.code


def test_lot_values_are_in_range(supply: Supply, taxonomy: Taxonomy) -> None:
    processes = {c.key for c in taxonomy.in_scheme("process")}
    cents = Decimal("0.01")
    for lot in supply.lots:
        assert date(2023, 10, 1) <= lot.harvested_on <= date(2025, 9, 30), lot.code
        assert Decimal("600") <= lot.weight_kg <= Decimal("3000"), lot.code
        assert Decimal("4.00") <= lot.price_per_kg <= Decimal("14.00"), lot.code
        assert lot.weight_kg == lot.weight_kg.quantize(cents), lot.code
        assert lot.price_per_kg == lot.price_per_kg.quantize(cents), lot.code
        assert lot.process_key in processes, lot.code
        assert lot.variety


def test_enough_lots_arrive_before_roasting_starts(supply: Supply, taxonomy: Taxonomy) -> None:
    arrival = lot_arrivals(supply)
    countries = lot_countries(supply, taxonomy)
    early = [lot for lot in supply.lots if arrival[lot.code] <= EARLY_END]
    assert len(early) >= 60
    assert {countries[lot.code] for lot in early} == set(countries.values())


def test_the_blend_pools(supply: Supply) -> None:
    assert len(planted.ALBA_POOL) == len(planted.BRISA_POOL) == 12
    assert not set(planted.ALBA_POOL) & set(planted.BRISA_POOL)
    farms_of: dict[str, set[str]] = defaultdict(set)
    for link in supply.lot_farms:
        farms_of[link.lot_code].add(link.farm_code)
    arrival = lot_arrivals(supply)
    pool_farms = []
    for pool in (planted.ALBA_POOL, planted.BRISA_POOL):
        assert set(pool) <= set(arrival)
        farms = set().union(*(farms_of[code] for code in pool))
        assert len(farms) >= 5
        pool_farms.append(farms)
        early = [code for code in pool if arrival[code] <= EARLY_END]
        assert len(early) >= 4
    assert len(pool_farms[0] & pool_farms[1]) == planted.SHARED_FARMS


def test_a_recalled_lot_arrives_60_days_or_more_before_its_recall(supply: Supply) -> None:
    arrival = lot_arrivals(supply)
    for code in planted.RECALLED_LOTS:
        assert arrival[code] <= planted.RECALL_DATES[code] - timedelta(days=60)


def test_the_recalled_lots_exist(supply: Supply) -> None:
    codes = {lot.code for lot in supply.lots}
    assert set(planted.RECALLED_LOTS) <= codes
    assert set(planted.RECALL_DATES) == set(planted.RECALLED_LOTS)


def test_the_lapsed_cooperative_harvests_before_and_after_its_certificate_ends(
    supply: Supply,
) -> None:
    harvests = [
        lot.harvested_on
        for lot in supply.lots
        if lot.cooperative_code == planted.LAPSED_COOPERATIVE
    ]
    before = [h for h in harvests if date(2025, 1, 1) <= h <= planted.LAPSE_DATE]
    after = [h for h in harvests if h > planted.LAPSE_DATE]
    assert len(before) >= 5
    assert len(after) >= 5


HONEY_FAMILY = {
    "process.honey",
    "process.yellow-honey",
    "process.red-honey",
    "process.black-honey",
}


def test_every_process_has_a_weight_and_no_weight_names_a_missing_process(
    taxonomy: Taxonomy,
) -> None:
    assert set(PROCESS_WEIGHTS) == {c.key for c in taxonomy.in_scheme("process")}


def test_washed_is_the_most_common_process(supply: Supply) -> None:
    counts = Counter(lot.process_key for lot in supply.lots)
    assert len(supply.lots) == 600
    assert counts.most_common(1)[0][0] == "process.washed"


def test_the_honey_family_holds_between_15_and_40_percent_of_the_lots(supply: Supply) -> None:
    honey = sum(1 for lot in supply.lots if lot.process_key in HONEY_FAMILY)
    assert 0.15 <= honey / len(supply.lots) <= 0.40


@dataclass(frozen=True)
class Roasting:
    """One seed's lots as they were drawn and as the dataset holds them, with what was roasted."""

    lots: tuple[tuple[Lot, Lot], ...]
    roasted_kg: dict[str, Decimal]


@pytest.fixture(scope="session", params=SEEDS)
def roasting(request: pytest.FixtureRequest, taxonomy: Taxonomy) -> Roasting:
    # The supply is the first thing `generate` draws, so the same seed gives the same lots.
    supply = generate_supply(taxonomy, random.Random(request.param))
    dataset: Dataset = generate.generate(taxonomy, request.param)
    output = {batch.code: batch.output_kg for batch in dataset.roast_batches}
    roasted: dict[str, Decimal] = defaultdict(Decimal)
    for link in dataset.roast_batch_lots:
        roasted[link.lot_code] += output[link.roast_batch_code] * link.share
    return Roasting(tuple(zip(supply.lots, dataset.lots, strict=True)), dict(roasted))


def test_no_lot_gives_more_green_coffee_than_it_weighs(roasting: Roasting) -> None:
    assert roasting.roasted_kg
    for _, lot in roasting.lots:
        roasted = roasting.roasted_kg.get(lot.code, Decimal(0))
        assert roasted <= lot.weight_kg * ROAST_YIELD, lot.code
        assert lot.weight_kg == lot.weight_kg.quantize(CENTS), lot.code


def test_a_lot_that_covers_the_green_coffee_its_batches_took_keeps_its_drawn_weight(
    roasting: Roasting,
) -> None:
    checked = 0
    for drawn, lot in roasting.lots:
        if roasting.roasted_kg.get(drawn.code, Decimal(0)) > drawn.weight_kg * ROAST_YIELD:
            continue
        checked += 1
        assert lot == drawn
        assert Decimal("600") <= lot.weight_kg <= Decimal("3000"), lot.code
    assert checked > 100


def test_a_lot_too_small_for_its_batches_was_larger_by_2_to_20_percent_of_what_they_took(
    roasting: Roasting,
) -> None:
    checked = 0
    for drawn, lot in roasting.lots:
        roasted = roasting.roasted_kg.get(drawn.code, Decimal(0))
        if roasted <= drawn.weight_kg * ROAST_YIELD:
            continue
        checked += 1
        assert dataclasses.replace(lot, weight_kg=drawn.weight_kg) == drawn
        assert roasted * Decimal("1.02") <= lot.weight_kg * ROAST_YIELD, lot.code
        # Rounding the weight up to the cent adds less than one cent.
        assert (lot.weight_kg - CENTS) * ROAST_YIELD < roasted * Decimal("1.20"), lot.code
    assert checked > 100


class LowestDraw(random.Random):
    """Draws the lowest value of any range: an unused remainder of 2 percent."""

    def randint(self, a: int, b: int) -> int:
        return a


def drawn_lot(code: str, weight_kg: str) -> Lot:
    return Lot(
        code=code,
        cooperative_code="C-01",
        shipment_code="S-01",
        process_key="process.washed",
        variety="SL28",
        harvested_on=date(2023, 11, 1),
        weight_kg=Decimal(weight_kg),
        price_per_kg=Decimal("9.50"),
    )


def roasted_batch(code: str, output_kg: str) -> RoastBatch:
    return RoastBatch(code, "P-01", date(2024, 1, 2), Decimal(output_kg), Decimal("11.00"))


def test_finish_lots_makes_a_lot_larger_only_when_its_batches_took_more_than_it() -> None:
    lots = (
        drawn_lot("L-0001", "600.00"),  # its batch took less
        drawn_lot("L-0002", "600.00"),  # its two batches took more
        drawn_lot("L-0003", "850.00"),  # its batch took exactly its weight
        drawn_lot("L-0004", "800.00"),  # no batch used it
    )
    batches = (roasted_batch("B-0001", "1000.01"), roasted_batch("B-0002", "1445.00"))
    links = (
        RoastBatchLot("B-0001", "L-0001", Decimal("0.20")),
        RoastBatchLot("B-0001", "L-0002", Decimal("0.10")),
        RoastBatchLot("B-0002", "L-0002", Decimal("0.50")),
        RoastBatchLot("B-0002", "L-0003", Decimal("0.50")),
    )
    finished = finish_lots(lots, batches, links, Decimal("0.85"), LowestDraw())
    # At a yield of 0.85, L-0003 gave 1445.00 * 0.50 = 722.5 kg roasted, which is 850 kg green.
    # L-0002 gave 1000.01 * 0.10 + 722.5 = 822.501 kg roasted, which is 967.648... kg green. With
    # 2 percent unused that is 987.0012, which rounds up to 987.01 where nearest would give 987.00.
    assert [(lot.code, lot.weight_kg) for lot in finished] == [
        ("L-0001", Decimal("600.00")),
        ("L-0002", Decimal("987.01")),
        ("L-0003", Decimal("850.00")),
        ("L-0004", Decimal("800.00")),
    ]
    assert finished[1] == dataclasses.replace(lots[1], weight_kg=Decimal("987.01"))
