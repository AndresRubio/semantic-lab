from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
import psycopg
import pytest
import yaml

from semantic_lab.config import Settings
from semantic_lab.domain.semantic import SemanticModel
from semantic_lab.evals import questions
from semantic_lab.semantic.client import HTTP_TIMEOUT_SECONDS, Cube
from semantic_lab.semantic.model import load_model
from tests.support.paths import CUBE_MODEL_DIRECTORY, ROOT

EXPECTED = ROOT / "questions" / "expected"
YEAR_2025 = ["2025-01-01", "2025-12-31"]
YEAR_2024 = ["2024-01-01", "2024-12-31"]


@pytest.fixture
def cube(seeded: Settings) -> Iterator[Cube]:
    with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as http:
        yield Cube(http, seeded.cube_url, seeded.cube_secret)


@pytest.fixture(scope="module")
def model() -> SemanticModel:
    return load_model(CUBE_MODEL_DIRECTORY)


def entries(meta: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [entry for entry in meta if entry.get("type") == kind]


def shown_members(entry: dict[str, Any]) -> list[dict[str, Any]]:
    return [*entry.get("measures", []), *entry.get("dimensions", []), *entry.get("segments", [])]


def stored(question_id: str) -> Decimal:
    """The one number a question's stored answer holds."""
    ((value,),) = questions.read_expected(EXPECTED, question_id)
    return Decimal(str(value))


def rounded(value: object, places: int) -> Decimal:
    assert isinstance(value, Decimal)
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


@pytest.mark.db
def test_cube_compiles_the_cubes_and_the_views_the_reader_found(
    cube: Cube, model: SemanticModel
) -> None:
    meta = cube.meta()

    assert sorted(entry["name"] for entry in entries(meta, "cube")) == [c.name for c in model.cubes]
    assert sorted(entry["name"] for entry in entries(meta, "view")) == [v.name for v in model.views]
    assert len(meta) == len(model.cubes) + len(model.views)


@pytest.mark.db
def test_every_cube_member_cube_shows_is_the_readers_and_only_the_primary_keys_are_hidden(
    cube: Cube, model: SemanticModel
) -> None:
    shown = {
        member["name"]: (member.get("meta") or {}).get("iri")
        for entry in entries(cube.meta(), "cube")
        for member in shown_members(entry)
    }
    members = model.members()

    assert shown == {name: members[name].iri for name in shown if name in members}
    assert set(members) - set(shown) == {n for n, m in members.items() if m.primary_key}


@pytest.mark.db
def test_every_view_member_names_the_cube_member_the_reader_says_with_its_iri(
    cube: Cube, model: SemanticModel
) -> None:
    shown = {
        member["name"]: (member.get("aliasMember"), (member.get("meta") or {}).get("iri"))
        for entry in entries(cube.meta(), "view")
        for member in shown_members(entry)
    }
    members = model.members()

    assert shown == {
        name: (target, members[target].iri) for name, target in model.view_members().items()
    }


@pytest.mark.db
def test_every_cube_gives_each_value_of_its_primary_key_to_one_row(seeded: Settings) -> None:
    # Each cube's rows and its key come from its file, run in Postgres as Cube would run them.
    repeated: dict[str, int] = {}
    with psycopg.connect(seeded.postgres_dsn) as connection:
        for path in sorted(CUBE_MODEL_DIRECTORY.glob("cubes/*.yml")):
            for cube in yaml.safe_load(path.read_text(encoding="utf-8"))["cubes"]:
                rows = cube.get("sql") or f"select * from {cube['sql_table']}"
                (key,) = [d["sql"] for d in cube["dimensions"] if d.get("primary_key")]
                key = key.replace("{CUBE}", "source")
                found = connection.execute(
                    f"select count(*) - count(distinct {key}) from ({rows}) as source"
                ).fetchone()
                assert found is not None
                repeated[cube["name"]] = found[0]

    assert repeated == {name: 0 for name in repeated}
    assert len(repeated) == 10


@pytest.mark.db
def test_a_lot_is_organic_at_harvest_when_a_certification_covers_the_date(cube: Cube) -> None:
    result = cube.load(
        {
            "measures": ["lot_supply.lots"],
            "dimensions": ["lot_supply.organic_at_harvest"],
            "timeDimensions": [{"dimension": "lot_supply.harvested_on", "dateRange": YEAR_2025}],
        }
    )

    counts = {row["lot_supply.organic_at_harvest"]: row["lot_supply.lots"] for row in result.rows}
    assert counts == {True: stored("metric-organic-lots-2025"), False: Decimal(118)}


@pytest.mark.db
def test_a_flavour_filter_takes_every_note_under_it_and_counts_each_line_once(
    cube: Cube,
) -> None:
    result = cube.load(
        {
            "measures": ["sales.kg", "sales.lines"],
            "filters": [
                {"member": "sales.flavour_key", "operator": "equals", "values": ["flavour.fruity"]}
            ],
            "timeDimensions": [{"dimension": "sales.ordered_on", "dateRange": YEAR_2025}],
        }
    )

    ((kg, lines),) = [(row["sales.kg"], row["sales.lines"]) for row in result.rows]
    assert rounded(kg, 3) == stored("hierarchy-kg-fruity-2025")
    assert lines == Decimal(18_646)


@pytest.mark.db
def test_a_process_filter_takes_its_grades_and_sales_are_attributed_by_share(
    cube: Cube,
) -> None:
    result = cube.load(
        {
            "measures": ["origin_sales.kg"],
            "filters": [
                {
                    "member": "origin_sales.process_key",
                    "operator": "equals",
                    "values": ["process.honey"],
                }
            ],
            "timeDimensions": [{"dimension": "origin_sales.ordered_on", "dateRange": YEAR_2024}],
        }
    )

    ((kg,),) = [(row["origin_sales.kg"],) for row in result.rows]
    assert rounded(kg, 3) == stored("hierarchy-kg-honey-process-2024")
