import io
import re
import shutil
from pathlib import Path

import psycopg

from semantic_lab import pg
from semantic_lab.commands import seed
from tests.support import envfile

ROOT = Path(__file__).resolve().parent.parent.parent
TAXONOMY = ROOT / "ontology" / "taxonomy"
PASSWORD = "hunter2-secret"
READER_PASSWORD = "reader-secret-word"


def down_env() -> dict[str, str]:
    env = envfile.read(ROOT / ".env.example")
    env["SEMANTIC_LAB_POSTGRES_DSN"] = f"postgresql://lab:{PASSWORD}@127.0.0.1:1/lab"
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = (
        f"postgresql://lab_reader:{READER_PASSWORD}@127.0.0.1:1/lab"
    )
    return env


def test_a_missing_setting_exits_2_and_names_it() -> None:
    env = {
        k: v
        for k, v in envfile.read(ROOT / ".env.example").items()
        if k != "SEMANTIC_LAB_POSTGRES_DSN"
    }
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], env, out, err) == 2
    assert err.getvalue() == "missing setting: SEMANTIC_LAB_POSTGRES_DSN\n"
    assert out.getvalue() == ""


def test_a_broken_taxonomy_exits_1_before_any_connection(tmp_path: Path) -> None:
    (tmp_path / "bad.ttl").write_text(
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"
        "<http://example.org/a> a skos:Concept .\n",
        encoding="utf-8",
    )
    out, err = io.StringIO(), io.StringIO()
    code = seed.main(["--taxonomy-dir", str(tmp_path)], down_env(), out, err)
    assert code == 1
    assert err.getvalue().startswith("taxonomy: ")
    assert len(err.getvalue().splitlines()) == 1
    assert out.getvalue() == ""


def test_a_taxonomy_dir_that_does_not_exist_exits_1(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    code = seed.main(["--taxonomy-dir", str(tmp_path / "missing")], down_env(), out, err)
    assert code == 1
    assert err.getvalue().startswith("taxonomy: ")


def test_postgres_down_exits_1_with_one_line_and_no_password() -> None:
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], down_env(), out, err) == 1
    assert err.getvalue().startswith("postgres: ")
    assert len(err.getvalue().splitlines()) == 1
    assert PASSWORD not in out.getvalue() + err.getvalue()
    assert READER_PASSWORD not in out.getvalue() + err.getvalue()
    assert out.getvalue() == ""


def test_an_unparsable_dsn_is_not_quoted() -> None:
    env = down_env()
    env["SEMANTIC_LAB_POSTGRES_DSN"] = "postgresql://lab:pa%zzword@127.0.0.1:1/lab"
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], env, out, err) == 1
    assert err.getvalue() == "postgres: ProgrammingError: invalid DSN\n"


def test_a_taxonomy_file_with_a_syntax_error_exits_1_before_any_connection(
    tmp_path: Path,
) -> None:
    (tmp_path / "bad.ttl").write_text("this is not turtle {{{", encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    code = seed.main(["--taxonomy-dir", str(tmp_path)], down_env(), out, err)
    assert code == 1
    assert err.getvalue().startswith("taxonomy: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "Traceback" not in err.getvalue()
    assert out.getvalue() == ""


def test_a_missing_reader_setting_exits_2_and_names_it() -> None:
    env = {k: v for k, v in down_env().items() if k != "SEMANTIC_LAB_POSTGRES_READER_DSN"}
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], env, out, err) == 2
    assert err.getvalue() == "missing setting: SEMANTIC_LAB_POSTGRES_READER_DSN\n"


def test_a_reader_dsn_without_a_password_exits_1_before_any_connection() -> None:
    env = down_env()
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = "postgresql://lab_reader@127.0.0.1:1/lab"
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], env, out, err) == 1
    assert err.getvalue().startswith("reader: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "postgres:" not in err.getvalue()
    assert out.getvalue() == ""


def test_an_unparsable_reader_dsn_is_not_quoted() -> None:
    env = down_env()
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = f"postgresql://lab_reader:{READER_PASSWORD}%zz@h/lab"
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], env, out, err) == 1
    assert err.getvalue().startswith("reader: ")
    assert READER_PASSWORD not in err.getvalue()


def test_a_reader_the_rebuild_refuses_is_one_reader_line(monkeypatch) -> None:
    def refuse(*args: object) -> dict[str, int]:
        raise seed.load.ReaderError("the reader is the connection's own user")

    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(seed.load, "rebuild", refuse)
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], down_env(), out, err) == 1
    assert err.getvalue() == "reader: the reader is the connection's own user\n"
    assert out.getvalue() == ""


def test_an_error_that_quotes_either_password_is_blanked(monkeypatch) -> None:
    def fail(*args: object) -> dict[str, int]:
        raise psycopg.errors.SyntaxError(f"near {PASSWORD} and {READER_PASSWORD}")

    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(seed.load, "rebuild", fail)
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], down_env(), out, err) == 1
    assert err.getvalue() == "postgres: SyntaxError: near *** and ***\n"


def test_a_connect_error_that_quotes_the_reader_password_is_blanked(monkeypatch) -> None:
    def fail(dsn: str) -> None:
        raise pg.ConnectError(f"refused for {READER_PASSWORD}")

    monkeypatch.setattr(pg, "connect", fail)
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], down_env(), out, err) == 1
    assert err.getvalue() == "postgres: refused for ***\n"


class FakeConnection:
    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_a_programming_error_in_the_rebuild_is_reported_as_itself(monkeypatch) -> None:
    def fail(*args: object) -> dict[str, int]:
        raise psycopg.errors.UndefinedTable("relation \"concept\" does not exist")

    monkeypatch.setattr(pg, "connect", lambda dsn: FakeConnection())
    monkeypatch.setattr(seed.load, "rebuild", fail)
    out, err = io.StringIO(), io.StringIO()
    assert seed.main([], down_env(), out, err) == 1
    assert err.getvalue() == 'postgres: UndefinedTable: relation "concept" does not exist\n'
    assert "invalid DSN" not in err.getvalue()
    assert out.getvalue() == ""


def test_a_taxonomy_the_generator_cannot_use_exits_1_with_one_line_before_any_connection(
    tmp_path: Path,
) -> None:
    for source in TAXONOMY.glob("*.ttl"):
        shutil.copy(source, tmp_path / source.name)
    geo = tmp_path / "geo.ttl"
    blocks = re.split(r"\n\n", geo.read_text(encoding="utf-8"))
    removed = ("geo:ethiopia ", "geo:yirgacheffe ", "geo:sidama ", "geo:guji ", "geo:harrar ")
    kept = [block for block in blocks if not block.startswith(removed)]
    assert len(kept) == len(blocks) - len(removed)
    geo.write_text("\n\n".join(kept), encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    code = seed.main(["--taxonomy-dir", str(tmp_path)], down_env(), out, err)
    assert code == 1
    assert err.getvalue().startswith("seed: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "postgres:" not in err.getvalue()
    assert out.getvalue() == ""


def test_a_taxonomy_with_a_process_the_generator_has_no_weight_for_exits_1_in_one_line(
    tmp_path: Path,
) -> None:
    for source in TAXONOMY.glob("*.ttl"):
        shutil.copy(source, tmp_path / source.name)
    process = tmp_path / "process.ttl"
    process.write_text(
        process.read_text(encoding="utf-8")
        + """
process:carbonic-maceration a skos:Concept ;
    skos:notation "process.carbonic-maceration" ;
    skos:prefLabel "Carbonic maceration"@en, "Maceracion carbonica"@es ;
    skos:inScheme <https://semantic-lab.example/taxonomy/process> .
""",
        encoding="utf-8",
    )
    out, err = io.StringIO(), io.StringIO()
    code = seed.main(["--taxonomy-dir", str(tmp_path)], down_env(), out, err)
    assert code == 1
    assert err.getvalue().startswith("seed: ")
    assert "process.carbonic-maceration" in err.getvalue()
    assert len(err.getvalue().splitlines()) == 1
    assert "postgres:" not in err.getvalue()
    assert out.getvalue() == ""
