import io
from pathlib import Path

import psycopg
import pytest

from semantic_lab.commands import seed
from semantic_lab.seed import load
from tests.support import envfile

STACK_ENV = Path(__file__).resolve().parent.parent / "stack.env"


def run_seed() -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = seed.main([], envfile.read(STACK_ENV), out, err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.db
def test_seed_prints_17_lines_and_fills_the_tables(stack):
    code, out, err = run_seed()

    assert code == 0, err
    lines = out.splitlines()
    assert [line.split()[0] for line in lines] == list(load.TABLES)
    assert len(lines) == 17
    assert "order_line  60000" in lines


@pytest.mark.db
def test_seed_leaves_the_reader_able_to_read_and_prints_no_password(stack):
    code, out, err = run_seed()
    reader_dsn = envfile.read(STACK_ENV)["SEMANTIC_LAB_POSTGRES_READER_DSN"]

    assert code == 0, err
    for password in ("lab-local-reader-test", "lab-local-postgres-test"):
        assert password not in out + err
    with psycopg.connect(reader_dsn) as connection:
        assert connection.execute("select count(*) from lot").fetchone() == (600,)


@pytest.mark.db
def test_seed_refuses_a_reader_that_is_the_owner(stack):
    env = envfile.read(STACK_ENV)
    env["SEMANTIC_LAB_POSTGRES_READER_DSN"] = env["SEMANTIC_LAB_POSTGRES_DSN"]
    out, err = io.StringIO(), io.StringIO()

    assert seed.main([], env, out, err) == 1
    assert err.getvalue().startswith("reader: ")
    assert len(err.getvalue().splitlines()) == 1
    assert "lab-local-postgres-test" not in err.getvalue()
    assert out.getvalue() == ""


@pytest.mark.db
def test_seed_twice_gives_the_same_output(stack):
    first = run_seed()
    second = run_seed()

    assert first[0] == second[0] == 0
    assert first[1] == second[1]
