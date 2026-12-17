from semantic_lab.domain.semantic import (
    CubeDefinition,
    Include,
    Member,
    SemanticModel,
    View,
    ViewPart,
)

CODE = Member("lots.code", "dimension", "string", True, "https://semantic-lab.example/ontology#Lot")
COUNT = Member("lots.count", "measure", "count", False, None)
NAME = Member("cooperatives.name", "dimension", "string", False, None)

MODEL = SemanticModel(
    cubes=(
        CubeDefinition("cooperatives", (), (NAME,)),
        CubeDefinition("lots", ("cooperatives",), (CODE, COUNT)),
    ),
    views=(
        View(
            "lot_supply",
            (
                ViewPart(("lots",), (Include("count", "lots"), Include("code", "lot"))),
                ViewPart(("lots", "cooperatives"), (Include("name", "cooperative"),)),
            ),
        ),
    ),
)


def test_members_holds_every_cube_member_by_its_name() -> None:
    assert MODEL.members() == {"cooperatives.name": NAME, "lots.code": CODE, "lots.count": COUNT}


def test_view_members_names_the_cube_member_at_the_end_of_each_join_path() -> None:
    assert MODEL.view_members() == {
        "lot_supply.lots": "lots.count",
        "lot_supply.lot": "lots.code",
        "lot_supply.cooperative": "cooperatives.name",
    }


def test_a_model_with_no_view_has_no_view_member() -> None:
    assert SemanticModel(cubes=MODEL.cubes, views=()).view_members() == {}
