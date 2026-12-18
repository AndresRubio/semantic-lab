import dataclasses

from semantic_lab.domain.mapping import ClassEntry, Mapping, PropertyEntry
from semantic_lab.domain.ontology import CONCEPT, Ontology, OntologyClass, Property
from semantic_lab.domain.ontology import NAMESPACE as SL
from semantic_lab.domain.semantic import (
    CubeDefinition,
    Include,
    Member,
    SemanticModel,
    View,
    ViewPart,
    problems,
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


# The check of the Cube targets, on a small ontology, model and mapping that fit each other.

XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
LOT, COOPERATIVE = SL + "Lot", SL + "Cooperative"
WEIGHT, NAME_TERM, IN_REGION = SL + "weightKg", SL + "name", SL + "inRegion"

ONTOLOGY = Ontology(
    classes=(OntologyClass(COOPERATIVE, None), OntologyClass(LOT, None)),
    properties=(
        Property(IN_REGION, "object", COOPERATIVE, CONCEPT),
        Property(NAME_TERM, "datatype", None, XSD_STRING),
        Property(WEIGHT, "datatype", LOT, XSD_DECIMAL),
    ),
)

SMALL = SemanticModel(
    cubes=(
        CubeDefinition(
            "cooperatives",
            ("regions",),
            (
                Member("cooperatives.code", "dimension", "string", True, COOPERATIVE),
                Member("cooperatives.name", "dimension", "string", False, NAME_TERM),
            ),
        ),
        CubeDefinition(
            "lots",
            ("cooperatives",),
            (
                Member("lots.code", "dimension", "string", True, LOT),
                Member("lots.count", "measure", "count", False, LOT),
                Member("lots.weight_kg", "measure", "sum", False, WEIGHT),
            ),
        ),
        CubeDefinition(
            "regions",
            (),
            (
                Member("regions.key", "dimension", "string", True, IN_REGION),
                Member("regions.region", "dimension", "string", False, IN_REGION),
            ),
        ),
    ),
    views=(
        View(
            "lot_supply",
            (
                ViewPart(("lots",), (Include("count", "lots"), Include("weight_kg", "weight_kg"))),
                ViewPart(("lots", "cooperatives"), (Include("name", "cooperative"),)),
                ViewPart(("lots", "cooperatives", "regions"), (Include("region", "region"),)),
            ),
        ),
    ),
)

SMALL_MAPPING = Mapping(
    classes=(
        ClassEntry(COOPERATIVE, "cooperative", ("code",), None, None, ("cooperatives.code",)),
        ClassEntry(LOT, "lot", ("code",), None, None, ("lots.code", "lots.count")),
    ),
    properties=(
        PropertyEntry(
            IN_REGION, (("cooperative", "region_key"),), None, None, ("regions.key", "regions.region")
        ),
        PropertyEntry(NAME_TERM, (("cooperative", "name"),), None, None, ("cooperatives.name",)),
        PropertyEntry(WEIGHT, (("lot", "weight_kg"),), None, None, ("lots.weight_kg",)),
    ),
)


def with_member(model: SemanticModel, member: Member) -> SemanticModel:
    """The model with a member put in place of the one of its name, or added to its cube."""
    cube_name = member.name.partition(".")[0]
    cubes = []
    for cube in model.cubes:
        if cube.name == cube_name:
            kept = tuple(m for m in cube.members if m.name != member.name)
            cube = dataclasses.replace(cube, members=(*kept, member))
        cubes.append(cube)
    return dataclasses.replace(model, cubes=tuple(cubes))


def with_listing(mapping: Mapping, iri: str, *members: str) -> Mapping:
    """The mapping with the entry of a term listing these members and no other."""
    return dataclasses.replace(
        mapping,
        classes=tuple(
            dataclasses.replace(e, cube=members) if e.iri == iri else e for e in mapping.classes
        ),
        properties=tuple(
            dataclasses.replace(e, cube=members) if e.iri == iri else e for e in mapping.properties
        ),
    )


def with_parts(model: SemanticModel, *parts: ViewPart) -> SemanticModel:
    """The model with its one view made of these parts."""
    return dataclasses.replace(model, views=(View("lot_supply", parts),))


def check(
    mapping: Mapping = SMALL_MAPPING, model: SemanticModel = SMALL
) -> tuple[str, ...]:
    return problems(mapping, ONTOLOGY, model)


def test_a_model_and_a_mapping_that_fit_have_no_problem() -> None:
    assert check() == ()


def test_the_repository_files_have_no_problem(
    mapping: Mapping, ontology: Ontology, model: SemanticModel
) -> None:
    assert problems(mapping, ontology, model) == ()


def test_a_member_with_no_iri_is_refused() -> None:
    model = with_member(SMALL, Member("lots.weight_kg", "measure", "sum", False, None))
    assert check(model=model) == ("cube member lots.weight_kg has no meta.iri",)


def test_a_member_whose_iri_is_no_term_is_refused() -> None:
    model = with_member(SMALL, Member("lots.weight_kg", "measure", "sum", False, SL + "weight"))
    assert check(model=model) == (
        f"cube member lots.weight_kg carries {SL}weight, which is no term of the ontology",
    )


def test_a_member_its_terms_entry_does_not_list_is_refused() -> None:
    mapping = with_listing(SMALL_MAPPING, IN_REGION, "regions.key")
    assert check(mapping=mapping) == (
        f"cube member regions.region carries {IN_REGION}, and the entry of {IN_REGION} "
        "does not list it",
    )


def test_an_entry_that_lists_a_member_no_cube_has_is_refused() -> None:
    mapping = with_listing(SMALL_MAPPING, WEIGHT, "lots.weight_kg", "lots.weight")
    assert check(mapping=mapping) == (
        f"property {WEIGHT} lists cube member lots.weight, which no cube has",
    )


def test_a_member_listed_under_a_term_other_than_its_iri_is_refused() -> None:
    model = with_member(SMALL, Member("cooperatives.name", "dimension", "string", False, WEIGHT))
    assert check(model=model) == (
        f"cube member cooperatives.name carries {WEIGHT}, and the entry of {NAME_TERM} lists it",
    )


def test_a_count_under_a_datatype_property_is_refused() -> None:
    model = with_member(SMALL, Member("lots.weighed", "measure", "count", False, WEIGHT))
    mapping = with_listing(SMALL_MAPPING, WEIGHT, "lots.weight_kg", "lots.weighed")
    assert check(mapping, model) == (
        f"property {WEIGHT}: cube member lots.weighed is a measure of type count, and a "
        "datatype property takes measures other than a count and dimensions that are no "
        "primary key",
    )


def test_a_count_under_an_object_property_is_refused() -> None:
    model = with_member(SMALL, Member("regions.count", "measure", "count", False, IN_REGION))
    mapping = with_listing(SMALL_MAPPING, IN_REGION, "regions.key", "regions.region", "regions.count")
    assert check(mapping, model) == (
        f"property {IN_REGION}: cube member regions.count is a measure of type count, and an "
        "object property takes dimensions",
    )


def test_a_primary_key_under_a_datatype_property_is_refused() -> None:
    model = with_member(SMALL, Member("cooperatives.code", "dimension", "string", True, NAME_TERM))
    mapping = with_listing(
        with_listing(SMALL_MAPPING, COOPERATIVE), NAME_TERM, "cooperatives.name", "cooperatives.code"
    )
    assert check(mapping, model) == (
        f"property {NAME_TERM}: cube member cooperatives.code is a primary-key dimension, and a "
        "datatype property takes measures other than a count and dimensions that are no "
        "primary key",
    )


def test_a_primary_key_under_an_object_property_is_accepted() -> None:
    assert SMALL.members()["regions.key"].primary_key
    assert check() == ()


def test_a_sum_under_a_class_is_refused() -> None:
    model = with_member(SMALL, Member("lots.weight", "measure", "sum", False, LOT))
    mapping = with_listing(SMALL_MAPPING, LOT, "lots.code", "lots.count", "lots.weight")
    assert check(mapping, model) == (
        f"class {LOT}: cube member lots.weight is a measure of type sum, and a class takes "
        "count measures and primary-key dimensions",
    )


def test_a_dimension_that_is_no_primary_key_under_a_class_is_refused() -> None:
    model = with_member(SMALL, Member("lots.label", "dimension", "string", False, LOT))
    mapping = with_listing(SMALL_MAPPING, LOT, "lots.code", "lots.count", "lots.label")
    assert check(mapping, model) == (
        f"class {LOT}: cube member lots.label is a dimension of type string, and a class takes "
        "count measures and primary-key dimensions",
    )


def test_a_measure_under_an_object_property_is_refused() -> None:
    model = with_member(SMALL, Member("regions.area", "measure", "sum", False, IN_REGION))
    mapping = with_listing(SMALL_MAPPING, IN_REGION, "regions.key", "regions.region", "regions.area")
    assert check(mapping, model) == (
        f"property {IN_REGION}: cube member regions.area is a measure of type sum, and an "
        "object property takes dimensions",
    )


def test_a_join_path_that_names_no_cube_is_refused() -> None:
    model = with_parts(SMALL, ViewPart(("lots", "farms"), (Include("name", "farm"),)))
    assert check(model=model) == (
        "view lot_supply: join path lots.farms names farms, which is no cube",
    )


def test_a_join_path_that_follows_no_join_is_refused() -> None:
    model = with_parts(SMALL, ViewPart(("lots", "regions"), (Include("region", "region"),)))
    assert check(model=model) == (
        "view lot_supply: join path lots.regions follows no join from lots to regions",
    )


def test_a_join_path_that_goes_against_a_join_is_refused() -> None:
    model = with_parts(SMALL, ViewPart(("cooperatives", "lots"), (Include("count", "lots"),)))
    assert check(model=model) == (
        "view lot_supply: join path cooperatives.lots follows no join from cooperatives to lots",
    )


def test_a_join_to_a_cube_the_model_lacks_is_refused_though_no_view_follows_it() -> None:
    lots = next(cube for cube in SMALL.cubes if cube.name == "lots")
    joined = dataclasses.replace(lots, joins=(*lots.joins, "cooperative"))
    cubes = tuple(joined if cube is lots else cube for cube in SMALL.cubes)
    model = dataclasses.replace(SMALL, cubes=cubes)
    assert check(model=model) == ("cube lots joins cooperative, which is no cube",)


def test_a_view_part_with_no_join_path_is_refused() -> None:
    model = with_parts(SMALL, ViewPart((), (Include("code", "lot"),)))
    assert check(model=model) == ("view lot_supply has a part with no join path",)


def test_an_entry_whose_term_the_ontology_lacks_gets_no_kind_line() -> None:
    mapping = dataclasses.replace(
        SMALL_MAPPING,
        properties=(
            *SMALL_MAPPING.properties,
            PropertyEntry(SL + "label", (), None, None, ("lots.weight_kg",)),
        ),
    )
    found = check(mapping=mapping)
    assert [line for line in found if "takes" in line] == []


def test_a_view_that_includes_a_member_its_cube_does_not_have_is_refused() -> None:
    model = with_parts(SMALL, ViewPart(("lots",), (Include("variety", "variety"),)))
    assert check(model=model) == (
        "view lot_supply: join path lots includes variety, which cube lots does not have",
    )


def test_two_members_of_one_view_under_one_alias_are_refused() -> None:
    model = with_parts(
        SMALL,
        ViewPart(("lots",), (Include("code", "code"),)),
        ViewPart(("lots", "cooperatives"), (Include("code", "code"),)),
    )
    assert check(model=model) == ("view lot_supply has 2 members named code",)


def test_a_cube_with_no_primary_key_is_refused() -> None:
    model = with_member(SMALL, Member("regions.key", "dimension", "string", False, IN_REGION))
    assert check(model=model) == ("cube regions has no primary key",)


def test_a_cube_with_two_primary_keys_is_refused() -> None:
    model = with_member(SMALL, Member("regions.region", "dimension", "string", True, IN_REGION))
    assert check(model=model) == (
        "cube regions has 2 primary keys: regions.key, regions.region",
    )


def test_the_problems_come_sorted() -> None:
    model = with_member(
        with_member(SMALL, Member("regions.region", "dimension", "string", True, IN_REGION)),
        Member("lots.weight_kg", "measure", "sum", False, None),
    )
    found = check(model=model)
    assert len(found) == 2
    assert list(found) == sorted(found)
