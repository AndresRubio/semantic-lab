import io
import shutil
from pathlib import Path
from typing import Any

import pytest
from neo4j.exceptions import ServiceUnavailable

from semantic_lab import bolt, pg
from semantic_lab.commands import graph
from semantic_lab.domain.records import DATA_TABLES, Dataset
from semantic_lab.graph.statements import Expected
from tests.support import envfile

ROOT = Path(__file__).resolve().parent.parent.parent
FOLDER = ROOT / "ontology"
CUBE_FOLDER = ROOT / "cube" / "model"
PASSWORD = "hunter2-secret"
EMPTY = Dataset(**{attribute: () for _, attribute in DATA_TABLES})


def down_env() -> dict[str, str]:
    env = envfile.read(ROOT / ".env.example")
    env["SEMANTIC_LAB_POSTGRES_DSN"] = f"postgresql://lab:{PASSWORD}@127.0.0.1:1/lab"
    env["SEMANTIC_LAB_NEO4J_URI"] = "bolt://127.0.0.1:1"
    env["SEMANTIC_LAB_NEO4J_PASSWORD"] = PASSWORD
    return env


def run(env: dict[str, str], *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = graph.main(list(argv), env, out, err)
    return code, out.getvalue(), err.getvalue()


def copy_folder(tmp_path: Path) -> Path:
    target = tmp_path / "ontology"
    shutil.copytree(FOLDER, target)
    return target


class FakeConnection:
    read_only = False

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeDriver:
    def close(self) -> None:
        return None


def postgres_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(graph.source, "read_dataset", lambda connection: EMPTY)


def test_a_missing_setting_exits_2_and_names_it() -> None:
    env = {k: v for k, v in down_env().items() if k != "SEMANTIC_LAB_NEO4J_URI"}
    code, out, err = run(env, "--ontology-dir", str(FOLDER))
    assert code == 2
    assert err == "missing setting: SEMANTIC_LAB_NEO4J_URI\n"
    assert out == ""


def test_a_folder_without_a_mapping_exits_1_before_any_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = copy_folder(tmp_path)
    (folder / "mapping.yaml").unlink()

    def refuse(*args: object) -> Any:
        raise AssertionError("no connection may be opened")

    monkeypatch.setattr(pg, "connect", refuse)
    monkeypatch.setattr(bolt, "connect", refuse)
    code, out, err = run(down_env(), "--ontology-dir", str(folder))
    assert code == 1
    assert err.startswith("mapping: ")
    assert len(err.splitlines()) == 1
    assert out == ""


def test_a_mapping_with_a_bad_neo4j_target_exits_1_with_its_problem(tmp_path: Path) -> None:
    folder = copy_folder(tmp_path)
    mapping = folder / "mapping.yaml"
    text = mapping.read_text(encoding="utf-8")
    assert "neo4j: {label: Lot}" in text
    mapping.write_text(
        text.replace("neo4j: {label: Lot}", 'neo4j: {label: "Lot Node"}'), encoding="utf-8"
    )
    code, out, err = run(down_env(), "--ontology-dir", str(folder))
    assert code == 1
    assert err.startswith("mapping: ")
    assert "'Lot Node' is no plain name" in err
    assert len(err.splitlines()) == 1
    assert "postgres:" not in err
    assert out == ""


def refuse_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object) -> Any:
        raise AssertionError("no connection may be opened")

    monkeypatch.setattr(pg, "connect", refuse)
    monkeypatch.setattr(bolt, "connect", refuse)


def test_a_cube_model_the_reader_refuses_exits_1_before_any_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse_connections(monkeypatch)
    code, out, err = run(down_env(), "--cube-dir", str(tmp_path / "nope"))
    assert code == 1
    assert err == "cube model: nope: is no folder\n"
    assert out == ""


def test_a_cube_member_the_mapping_does_not_list_exits_1_with_its_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = copy_folder(tmp_path)
    mapping = folder / "mapping.yaml"
    text = mapping.read_text(encoding="utf-8")
    assert "cube: [cooperatives.code]" in text
    mapping.write_text(text.replace("cube: [cooperatives.code]", "cube: none"), encoding="utf-8")
    refuse_connections(monkeypatch)
    code, out, err = run(down_env(), "--ontology-dir", str(folder))
    assert code == 1
    assert err == (
        "mapping: cube member cooperatives.code carries "
        "https://semantic-lab.example/ontology#Cooperative, and the entry of "
        "https://semantic-lab.example/ontology#Cooperative does not list it\n"
    )
    assert out == ""


def test_the_cube_folder_is_read_from_the_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[Path] = []
    real = graph.load_model

    def spy(directory: Path) -> Any:
        read.append(directory)
        return real(directory)

    postgres_answers(monkeypatch)
    monkeypatch.setattr(graph, "load_model", spy)
    monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: FakeDriver())
    monkeypatch.setattr(graph.project, "rebuild", lambda *args: Expected({}, {}))
    assert run(down_env(), "--cube-dir", str(CUBE_FOLDER))[0] == 0
    assert read == [CUBE_FOLDER]


def test_a_broken_ontology_exits_1_with_an_ontology_line(tmp_path: Path) -> None:
    folder = copy_folder(tmp_path)
    (folder / "ontology.ttl").write_text("this is not turtle {{{", encoding="utf-8")
    code, out, err = run(down_env(), "--ontology-dir", str(folder))
    assert code == 1
    assert err.startswith("ontology: ")
    assert len(err.splitlines()) == 1
    assert out == ""


def test_postgres_down_exits_1_with_one_line_and_no_password() -> None:
    code, out, err = run(down_env(), "--ontology-dir", str(FOLDER))
    assert code == 1
    assert err.startswith("postgres: ")
    assert len(err.splitlines()) == 1
    assert PASSWORD not in out + err
    assert out == ""


def test_neo4j_down_exits_1_with_one_line_and_no_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres_answers(monkeypatch)
    code, out, err = run(down_env(), "--ontology-dir", str(FOLDER))
    assert code == 1
    assert err.startswith("neo4j: ")
    assert len(err.splitlines()) == 1
    assert PASSWORD not in out + err
    assert out == ""


def test_an_unparsable_neo4j_uri_is_not_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    postgres_answers(monkeypatch)
    env = down_env()
    env["SEMANTIC_LAB_NEO4J_URI"] = f"bolt://neo4j:{PASSWORD}@[127.0.0.1:1"
    code, out, err = run(env, "--ontology-dir", str(FOLDER))
    assert code == 1
    assert err.startswith("neo4j: ")
    assert err.endswith("invalid URI\n")
    assert PASSWORD not in out + err
    assert out == ""


def test_a_driver_error_in_the_rebuild_is_one_graph_line_with_no_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object) -> Any:
        raise ServiceUnavailable(f"lost the server at neo4j:{PASSWORD}@127.0.0.1\nsecond line")

    postgres_answers(monkeypatch)
    monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: FakeDriver())
    monkeypatch.setattr(graph.project, "rebuild", fail)
    code, out, err = run(down_env(), "--ontology-dir", str(FOLDER))
    assert code == 1
    assert err.startswith("graph: ServiceUnavailable: ")
    assert len(err.splitlines()) == 1
    assert PASSWORD not in out + err
    assert out == ""


def test_a_load_with_counts_off_is_one_graph_line(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> Any:
        raise graph.project.ProjectionError("PLACED_BY: 19999 relationships, the rows call for 20000")

    postgres_answers(monkeypatch)
    monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: FakeDriver())
    monkeypatch.setattr(graph.project, "rebuild", fail)
    code, out, err = run(down_env(), "--ontology-dir", str(FOLDER))
    assert code == 1
    assert err == "graph: PLACED_BY: 19999 relationships, the rows call for 20000\n"
    assert out == ""


def test_the_rows_are_read_in_a_read_only_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    modes: list[bool] = []

    def read(connection: FakeConnection) -> Dataset:
        modes.append(connection.read_only)
        return EMPTY

    postgres_answers(monkeypatch)
    monkeypatch.setattr(graph.source, "read_dataset", read)
    monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: FakeDriver())
    monkeypatch.setattr(graph.project, "rebuild", lambda *args: Expected({}, {}))
    assert run(down_env(), "--ontology-dir", str(FOLDER))[0] == 0
    assert modes == [True]


def test_the_counts_are_printed_labels_first_each_group_sorted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres_answers(monkeypatch)
    monkeypatch.setattr(bolt, "connect", lambda *args, **kwargs: FakeDriver())
    monkeypatch.setattr(
        graph.project,
        "rebuild",
        lambda *args: Expected(
            {"Lot": 600, "Concept": 70}, {"SHIPPED_IN": 600, "BROADER": 58}
        ),
    )
    code, out, err = run(down_env(), "--ontology-dir", str(FOLDER))
    assert code == 0, err
    assert out == "Concept  70\nLot  600\nBROADER  58\nSHIPPED_IN  600\n"
