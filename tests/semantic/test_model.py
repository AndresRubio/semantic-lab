from pathlib import Path

import pytest
import yaml

from semantic_lab.domain.errors import ModelError
from semantic_lab.domain.ontology import NAMESPACE
from semantic_lab.domain.semantic import CubeDefinition, Include, Member, View, ViewPart
from semantic_lab.semantic.model import load_model
from tests.support.paths import CUBE_MODEL_DIRECTORY

LOTS = """\
cubes:
  - name: lots
    sql_table: lot
    joins:
      - name: cooperatives
        relationship: many_to_one
        sql: "{CUBE}.cooperative_code = {cooperatives}.code"
    dimensions:
      - name: code
        sql: code
        type: string
        primary_key: true
        meta: {iri: "https://semantic-lab.example/ontology#Lot"}
    measures:
      - name: count
        type: count
"""

COOPERATIVES = """\
cubes:
  - name: cooperatives
    sql_table: cooperative
    dimensions:
      - name: name
        sql: name
        type: string
"""

LOT_SUPPLY = """\
views:
  - name: lot_supply
    cubes:
      - join_path: lots
        includes: [{name: code, alias: lot}, count]
      - join_path: lots.cooperatives
        includes: [name]
"""


def model_directory(root: Path, cubes: dict[str, str], views: dict[str, str]) -> Path:
    for folder, files in (("cubes", cubes), ("views", views)):
        (root / folder).mkdir()
        for name, text in files.items():
            (root / folder / name).write_text(text, encoding="utf-8")
    return root


def refusal(root: Path, cubes: dict[str, str], views: dict[str, str] | None = None) -> str:
    with pytest.raises(ModelError) as raised:
        load_model(model_directory(root, cubes, views or {}))
    message = str(raised.value)
    assert "\n" not in message
    return message


def test_a_cube_is_read_with_its_joins_its_members_and_their_iris(tmp_path: Path) -> None:
    model = load_model(model_directory(tmp_path, {"lots.yml": LOTS}, {}))

    assert model.cubes == (
        CubeDefinition(
            "lots",
            ("cooperatives",),
            (
                Member("lots.code", "dimension", "string", True, NAMESPACE + "Lot"),
                Member("lots.count", "measure", "count", False, None),
            ),
        ),
    )
    assert model.views == ()


def test_a_view_is_read_with_each_part_and_each_alias(tmp_path: Path) -> None:
    model = load_model(
        model_directory(
            tmp_path,
            {"lots.yml": LOTS, "cooperatives.yml": COOPERATIVES},
            {"lot_supply.yml": LOT_SUPPLY},
        )
    )

    assert [cube.name for cube in model.cubes] == ["cooperatives", "lots"]
    assert model.views == (
        View(
            "lot_supply",
            (
                ViewPart(("lots",), (Include("code", "lot"), Include("count", "count"))),
                ViewPart(("lots", "cooperatives"), (Include("name", "name"),)),
            ),
        ),
    )


def test_a_file_that_is_no_yaml_is_refused(tmp_path: Path) -> None:
    message = refusal(tmp_path, {"lots.yml": "cubes: [unclosed\n"})
    assert message.startswith("cubes/lots.yml: is not YAML: ")


def test_a_key_written_twice_is_refused(tmp_path: Path) -> None:
    text = LOTS.replace("    sql_table: lot\n", "    sql_table: lot\n    sql_table: lot\n")
    message = refusal(tmp_path, {"lots.yml": text})
    assert message == "cubes/lots.yml: the key 'sql_table' appears twice, on lines 3 and 4"


def test_a_top_level_without_cubes_or_views_is_refused(tmp_path: Path) -> None:
    message = refusal(tmp_path, {"lots.yml": "models: []\n"})
    assert message == "cubes/lots.yml: the top level must be a mapping with cubes or views"


def test_a_cube_with_no_name_is_refused(tmp_path: Path) -> None:
    message = refusal(tmp_path, {"lots.yml": LOTS.replace("  - name: lots\n", "  - title: lots\n")})
    assert message == "cubes/lots.yml: cube 1 has no name"


def test_two_cubes_of_one_name_across_two_files_are_refused(tmp_path: Path) -> None:
    message = refusal(tmp_path, {"a.yml": LOTS, "b.yml": LOTS})
    assert message == "cubes/b.yml: the name lots is already taken by the cube in cubes/a.yml"


def test_a_view_named_as_a_cube_is_refused(tmp_path: Path) -> None:
    view = LOT_SUPPLY.replace("name: lot_supply", "name: lots")
    message = refusal(tmp_path, {"lots.yml": LOTS}, {"lots.yml": view})
    assert message == "views/lots.yml: the name lots is already taken by the cube in cubes/lots.yml"


def test_a_member_with_no_type_is_refused(tmp_path: Path) -> None:
    message = refusal(tmp_path, {"lots.yml": LOTS.replace("        type: count\n", "")})
    assert message == "cubes/lots.yml: cube lots: measure count has no type"


def test_two_members_of_one_name_in_a_cube_are_refused(tmp_path: Path) -> None:
    text = LOTS.replace("      - name: count\n", "      - name: code\n")
    message = refusal(tmp_path, {"lots.yml": text})
    assert message == "cubes/lots.yml: cube lots has two members named code"


def test_a_view_that_includes_every_member_is_refused(tmp_path: Path) -> None:
    view = LOT_SUPPLY.replace("[name]", '"*"')
    message = refusal(tmp_path, {"lots.yml": LOTS, "c.yml": COOPERATIVES}, {"v.yml": view})
    assert message == (
        "views/v.yml: view lot_supply: lots.cooperatives: includes must be a list of names"
        " written out"
    )


def test_a_view_part_with_a_key_the_reader_does_not_know_is_refused(tmp_path: Path) -> None:
    view = LOT_SUPPLY.replace("includes: [name]", "includes: [name]\n        prefix: true")
    message = refusal(tmp_path, {"lots.yml": LOTS, "c.yml": COOPERATIVES}, {"v.yml": view})
    assert message == "views/v.yml: view lot_supply: lots.cooperatives has the unknown key 'prefix'"


def test_two_view_members_of_one_name_are_refused(tmp_path: Path) -> None:
    view = LOT_SUPPLY.replace("{name: code, alias: lot}", "{name: code, alias: count}")
    message = refusal(tmp_path, {"lots.yml": LOTS, "c.yml": COOPERATIVES}, {"v.yml": view})
    assert message == "views/v.yml: view lot_supply has two members named count"


def test_an_iri_that_is_no_string_is_refused(tmp_path: Path) -> None:
    text = LOTS.replace('{iri: "https://semantic-lab.example/ontology#Lot"}', "{iri: [Lot]}")
    message = refusal(tmp_path, {"lots.yml": text})
    assert message == "cubes/lots.yml: cube lots: dimension code: meta.iri must be a string"


@pytest.mark.parametrize(
    "name",
    [
        "cubes/lots.yaml",
        "views/lot_supply.js",
        "cubes/extra/lots.yml",
        "lots.yml",
        "cubes/.hidden",
        "cubes/.hidden.yml",
    ],
)
def test_a_file_cube_would_read_and_the_reader_would_not_is_refused(
    tmp_path: Path, name: str
) -> None:
    directory = model_directory(tmp_path, {"lots.yml": LOTS}, {})
    (directory / name).parent.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(LOTS, encoding="utf-8")

    with pytest.raises(ModelError) as raised:
        load_model(directory)

    assert str(raised.value) == f"{name}: is no cubes/*.yml or views/*.yml file"


@pytest.mark.parametrize(
    "key",
    ["extends: other", "segments: []", "pre_aggregations: []", "public: false", "hierarchies: []"],
)
def test_a_cube_key_the_reader_does_not_read_is_refused(tmp_path: Path, key: str) -> None:
    text = LOTS.replace("    sql_table: lot\n", f"    sql_table: lot\n    {key}\n")
    message = refusal(tmp_path, {"lots.yml": text})
    assert message == f"cubes/lots.yml: cube lots has the unknown key {key.split(':')[0]!r}"


def test_a_join_key_the_reader_does_not_read_is_refused(tmp_path: Path) -> None:
    text = LOTS.replace("relationship: many_to_one\n", "relationship: many_to_one\n        x: 1\n")
    message = refusal(tmp_path, {"lots.yml": text})
    assert message == "cubes/lots.yml: cube lots: join cooperatives has the unknown key 'x'"


@pytest.mark.parametrize("key", ["shown: false", "format: currency", "title: Code"])
def test_a_member_key_the_reader_does_not_read_is_refused(tmp_path: Path, key: str) -> None:
    text = LOTS.replace("        primary_key: true\n", f"        primary_key: true\n        {key}\n")
    message = refusal(tmp_path, {"lots.yml": text})
    assert message == (
        f"cubes/lots.yml: cube lots: dimension code has the unknown key {key.split(':')[0]!r}"
    )


def test_a_view_key_the_reader_does_not_read_is_refused(tmp_path: Path) -> None:
    view = LOT_SUPPLY.replace("  - name: lot_supply\n", "  - name: lot_supply\n    public: false\n")
    message = refusal(tmp_path, {"lots.yml": LOTS, "c.yml": COOPERATIVES}, {"v.yml": view})
    assert message == "views/v.yml: view lot_supply has the unknown key 'public'"


def test_a_folder_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ModelError) as raised:
        load_model(tmp_path / "missing")
    assert str(raised.value) == "missing: is no folder"


CUBES = (
    "cooperatives",
    "customers",
    "line_lots",
    "lots",
    "order_lines",
    "orders",
    "process_groups",
    "product_flavours",
    "products",
    "regions",
)
VIEWS = ("lot_supply", "order_totals", "origin_sales", "sales")


def test_the_repository_model_has_the_ten_cubes_and_the_four_views() -> None:
    model = load_model(CUBE_MODEL_DIRECTORY)

    assert tuple(cube.name for cube in model.cubes) == CUBES
    assert tuple(view.name for view in model.views) == VIEWS


def test_every_member_of_the_repository_model_names_a_term_of_the_ontology_namespace() -> None:
    members = load_model(CUBE_MODEL_DIRECTORY).members()

    outside = [
        name
        for name, member in members.items()
        if member.iri is None
        or not member.iri.startswith(NAMESPACE)
        or member.iri == NAMESPACE
    ]
    assert outside == []


def test_every_cube_of_the_repository_model_has_exactly_one_primary_key() -> None:
    model = load_model(CUBE_MODEL_DIRECTORY)

    keys = {cube.name: sum(m.primary_key for m in cube.members) for cube in model.cubes}
    assert keys == {name: 1 for name in CUBES}


def test_the_views_of_the_repository_model_rename_the_members_they_include() -> None:
    view_members = load_model(CUBE_MODEL_DIRECTORY).view_members()

    assert view_members["origin_sales.lot"] == "lots.code"
    assert view_members["sales.lines"] == "order_lines.count"
    assert view_members["sales.customer_code"] == "customers.code"
    assert view_members["sales.product_code"] == "products.code"
    assert view_members["order_totals.customer_code"] == "customers.code"


def test_every_view_member_of_the_repository_model_is_a_cube_member() -> None:
    model = load_model(CUBE_MODEL_DIRECTORY)

    members = model.members()
    assert [m for m in model.view_members().values() if m not in members] == []


def test_every_member_of_the_repository_model_has_a_one_sentence_description() -> None:
    lacking = []
    for path in sorted(CUBE_MODEL_DIRECTORY.glob("cubes/*.yml")):
        for cube in yaml.safe_load(path.read_text(encoding="utf-8"))["cubes"]:
            for member in cube.get("measures", []) + cube.get("dimensions", []):
                text = member.get("description")
                if not isinstance(text, str) or not text.endswith(".") or ". " in text:
                    lacking.append(f"{cube['name']}.{member['name']}")
    assert lacking == []
