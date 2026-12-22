import dataclasses
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.sql import Composable

from semantic_lab.config import Settings
from semantic_lab.domain.records import Dataset
from semantic_lab.domain.taxonomy import Taxonomy
from semantic_lab.seed import load

pytestmark = pytest.mark.db


READER_PASSWORD = "lab-local-reader-test"


def _reader(settings: Settings) -> load.Reader:
    return load.reader_of(settings.postgres_reader_dsn)


def _as_reader(
    settings: Settings, autocommit: bool = False, **changes: str
) -> psycopg.Connection[Any]:
    return psycopg.connect(
        make_conninfo(settings.postgres_reader_dsn, **changes), autocommit=autocommit
    )


def _broken(dataset: Dataset) -> Dataset:
    line = dataclasses.replace(dataset.order_lines[0], roast_batch_code="B-9999")
    return dataclasses.replace(dataset, order_lines=(line, *dataset.order_lines[1:]))


def _drop_role(settings: Settings, name: str) -> None:
    with psycopg.connect(settings.postgres_dsn, autocommit=True) as connection:
        exists = connection.execute("select 1 from pg_roles where rolname = %s", (name,))
        if exists.fetchone():
            connection.execute(f'drop owned by "{name}"')
            connection.execute(f'drop role "{name}"')


def _settings_of(connection: psycopg.Connection[Any], role: str) -> list[list[str]]:
    """The settings of the role, for every database and for single ones."""
    rows = connection.execute(
        "select s.setconfig from pg_db_role_setting s join pg_roles r on r.oid = s.setrole"
        " where r.rolname = %s",
        (role,),
    ).fetchall()
    return [row[0] for row in rows]


def _counts(connection: psycopg.Connection[Any]) -> dict[str, int]:
    counts = {}
    for table in load.TABLES:
        row = connection.execute(f"select count(*) from {table}").fetchone()
        assert row is not None
        counts[table] = row[0]
    return counts


def _total(connection: psycopg.Connection[Any]) -> Decimal:
    row = connection.execute("select sum(amount) from order_line").fetchone()
    assert row is not None
    return row[0]


def test_every_table_holds_its_rows(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn) as connection:
        counts = _counts(connection)
    for table, attribute in load.DATA_TABLES:
        assert counts[table] == len(getattr(dataset, attribute)), table
    assert counts["concept"] == 70
    assert counts["concept_closure"] == len(taxonomy.closure())


def test_money_and_dates_survive_the_round_trip(seeded: Settings, dataset: Dataset) -> None:
    line = dataset.order_lines[0]
    lot = dataset.lots[0]
    with psycopg.connect(seeded.postgres_dsn) as connection:
        line_row = connection.execute(
            "select unit_price, amount, kg from order_line where order_code = %s and line_no = %s",
            (line.order_code, line.line_no),
        ).fetchone()
        lot_row = connection.execute(
            "select harvested_on, weight_kg, price_per_kg from lot where code = %s",
            (lot.code,),
        ).fetchone()
    assert line_row is not None
    assert line_row == (line.unit_price, line.amount, line.kg)
    assert all(isinstance(value, Decimal) for value in line_row)
    assert lot_row == (lot.harvested_on, lot.weight_kg, lot.price_per_kg)


def test_a_second_rebuild_leaves_the_same_rows(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn) as connection:
        before = _counts(connection)
        total = connection.execute("select sum(amount) from order_line").fetchone()
    with psycopg.connect(seeded.postgres_dsn) as connection:
        counts = load.rebuild(connection, taxonomy, dataset, _reader(seeded))
    with psycopg.connect(seeded.postgres_dsn) as connection:
        after = _counts(connection)
        total_after = connection.execute("select sum(amount) from order_line").fetchone()
    assert after == before == counts
    assert total_after == total


def test_a_failed_rebuild_keeps_the_old_rows(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    broken_line = dataclasses.replace(dataset.order_lines[0], roast_batch_code="B-9999")
    broken = dataclasses.replace(dataset, order_lines=(broken_line, *dataset.order_lines[1:]))
    with psycopg.connect(seeded.postgres_dsn) as connection:
        before = _counts(connection)
        total = _total(connection)
    with psycopg.connect(seeded.postgres_dsn) as connection:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            load.rebuild(connection, taxonomy, broken, _reader(seeded))
    with psycopg.connect(seeded.postgres_dsn) as connection:
        assert _counts(connection) == before
        assert _total(connection) == total


def test_a_view_over_a_table_makes_the_rebuild_fail_and_keeps_the_rows(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as connection:
        before = _counts(connection)
        total = _total(connection)
        connection.execute("create view order_line_copy as select * from order_line")
    try:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            with pytest.raises(psycopg.Error):
                load.rebuild(connection, taxonomy, dataset, _reader(seeded))
        with psycopg.connect(seeded.postgres_dsn) as connection:
            assert _counts(connection) == before
            assert _total(connection) == total
            view = connection.execute("select to_regclass('order_line_copy')").fetchone()
            assert view is not None
            assert view[0] is not None
    finally:
        with psycopg.connect(seeded.postgres_dsn, autocommit=True) as connection:
            connection.execute("drop view if exists order_line_copy")


def test_a_lock_held_by_another_session_makes_the_rebuild_fail_in_seconds(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn) as connection:
        before = _counts(connection)
        total = _total(connection)
    with psycopg.connect(seeded.postgres_dsn) as holder:
        holder.execute("lock table order_line in access share mode")
        started = time.monotonic()
        with psycopg.connect(seeded.postgres_dsn) as connection:
            with pytest.raises(psycopg.Error):
                load.rebuild(connection, taxonomy, dataset, _reader(seeded))
        assert time.monotonic() - started < 10
    with psycopg.connect(seeded.postgres_dsn) as connection:
        assert _counts(connection) == before
        assert _total(connection) == total


def test_fruity_revenue_can_be_read_through_the_closure(seeded: Settings) -> None:
    query = """
        select p.code, sum(l.amount)
        from order_line l
        join product p on p.code = l.product_code
        join product_flavour f on f.product_code = p.code
        join concept_closure c on c.descendant_key = f.flavour_key
        where c.ancestor_key = 'flavour.fruity'
        group by p.code
    """
    with psycopg.connect(seeded.postgres_dsn) as connection:
        rows = connection.execute(query).fetchall()
    assert rows


def test_the_reader_counts_the_rows_and_still_does_after_a_second_rebuild(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with _as_reader(seeded) as reader:
        assert reader.execute("select count(*) from lot").fetchone() == (600,)
    with psycopg.connect(seeded.postgres_dsn) as connection:
        load.rebuild(connection, taxonomy, dataset, _reader(seeded))
    with _as_reader(seeded) as reader:
        assert reader.execute("select count(*) from lot").fetchone() == (600,)
        counts = _counts(reader)
    assert len(counts) == 17
    assert all(count > 0 for count in counts.values())


@pytest.mark.parametrize(
    "statement",
    [
        "update lot set variety = variety",
        "delete from lot",
        "truncate lot",
        "create table mine (n integer)",
        "drop table lot",
        "alter table lot add column extra integer",
        "insert into concept (key, scheme, iri, label_en, label_es) values ('k', 's', 'i', 'e', 'e')",
        "create index on lot (variety)",
        "comment on table lot is 'mine'",
    ],
)
def test_the_reader_cannot_change_a_table(seeded: Settings, statement: str) -> None:
    with _as_reader(seeded, autocommit=True) as reader:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "select rolpassword from pg_authid",
        "select passwd from pg_shadow",
        "select pg_read_file('/etc/hostname')",
        "select pg_ls_dir('/')",
        "select lo_import('/etc/hostname')",
        "copy lot to program 'true'",
        "copy lot to '/var/lib/postgresql/lot-copy.csv'",
        "create extension pgcrypto",
        "set role lab",
        "set session authorization lab",
        "alter role lab_reader superuser",
        "create role intruder",
        "grant pg_read_all_data to lab_reader",
        "alter system set work_mem = '1MB'",
    ],
)
def test_the_reader_cannot_reach_the_server_or_its_own_rights(
    seeded: Settings, statement: str
) -> None:
    with _as_reader(seeded, autocommit=True) as reader:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "alter role lab_reader password 'x'",
        "alter role lab_reader set statement_timeout = 0",
        "create temp table mine (n integer)",
        "select lo_create(0)",
    ],
)
def test_a_read_only_transaction_stops_what_the_reader_may_still_do_outside_one(
    seeded: Settings, statement: str
) -> None:
    with _as_reader(seeded) as reader:
        reader.read_only = True
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            reader.execute(statement)


def test_the_reader_belongs_to_no_role_that_reads_everything(seeded: Settings) -> None:
    with _as_reader(seeded) as reader:
        row = reader.execute(
            "select pg_has_role(current_user, 'pg_read_all_data', 'member'),"
            " pg_has_role(current_user, 'pg_write_all_data', 'member'),"
            " pg_has_role(current_user, 'pg_execute_server_program', 'member'),"
            " pg_has_role(current_user, 'pg_read_server_files', 'member'),"
            " rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls"
            " from pg_roles where rolname = current_user"
        ).fetchone()
    assert row == (False,) * 9


def test_a_failed_rebuild_keeps_the_password_the_reader_had(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    changed = load.Reader(_reader(seeded).name, "another")
    with psycopg.connect(seeded.postgres_dsn) as connection:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            load.rebuild(connection, taxonomy, _broken(dataset), changed)
    with _as_reader(seeded) as reader:
        assert reader.execute("select count(*) from lot").fetchone() == (600,)
    with pytest.raises(psycopg.OperationalError):
        _as_reader(seeded, password="another")


def test_a_failed_first_rebuild_leaves_no_role_behind(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn) as connection:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            load.rebuild(connection, taxonomy, _broken(dataset), load.Reader("lab_newcomer", "x"))
    with psycopg.connect(seeded.postgres_dsn) as connection:
        found = connection.execute("select 1 from pg_roles where rolname = 'lab_newcomer'")
        assert found.fetchone() is None


def test_a_rebuild_with_another_password_changes_the_password(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    try:
        for password in ("first-password", "second-password"):
            with psycopg.connect(seeded.postgres_dsn) as connection:
                load.rebuild(connection, taxonomy, dataset, load.Reader("lab_second", password))
        with _as_reader(seeded, user="lab_second", password="second-password") as reader:
            assert reader.execute("select count(*) from lot").fetchone() == (600,)
        with pytest.raises(psycopg.OperationalError):
            _as_reader(seeded, user="lab_second", password="first-password")
    finally:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            load.rebuild(connection, taxonomy, dataset, _reader(seeded))
        _drop_role(seeded, "lab_second")


def test_a_password_with_quotes_and_dollars_works(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    password = "it's a \\ \"pass\" $$ word"
    try:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab_quote", password))
        with _as_reader(seeded, user="lab_quote", password=password) as reader:
            assert reader.execute("select count(*) from lot").fetchone() == (600,)
    finally:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            load.rebuild(connection, taxonomy, dataset, _reader(seeded))
        _drop_role(seeded, "lab_quote")


def test_a_reader_named_as_the_connections_own_user_is_refused_and_the_rows_stay(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn) as connection:
        before = _counts(connection)
    with psycopg.connect(seeded.postgres_dsn) as connection:
        with pytest.raises(load.ReaderError) as caught:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab", "whatever"))
    assert "whatever" not in str(caught.value)
    with psycopg.connect(seeded.postgres_dsn) as connection:
        assert _counts(connection) == before


def test_a_reader_that_is_another_superuser_is_refused_and_left_as_it_was(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as connection:
        connection.execute("create role lab_super superuser login password 'super-password'")
    try:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            with pytest.raises(load.ReaderError):
                load.rebuild(connection, taxonomy, dataset, load.Reader("lab_super", "new-one"))
        with _as_reader(seeded, user="lab_super", password="super-password") as other:
            assert other.execute("select 1").fetchone() == (1,)
    finally:
        _drop_role(seeded, "lab_super")


class _Recording(psycopg.Cursor[Any]):
    seen: list[str] = []

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        _Recording.seen.append(
            query.as_string(self) if isinstance(query, Composable) else str(query)
        )
        return super().execute(query, *args, **kwargs)


def test_no_statement_of_the_rebuild_holds_the_password(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    _Recording.seen = []
    with psycopg.connect(seeded.postgres_dsn) as connection:
        connection.cursor_factory = _Recording
        load.rebuild(connection, taxonomy, dataset, _reader(seeded))
    assert any("SCRAM-SHA-256$" in text for text in _Recording.seen)
    assert not [text for text in _Recording.seen if READER_PASSWORD in text]


def test_a_rebuild_takes_the_extra_rights_and_settings_off_an_existing_role(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as connection:
        connection.execute(
            "create role lab_grown login createrole createdb bypassrls password 'old-password'"
        )
        connection.execute("alter role lab_grown set statement_timeout = '1s'")
        connection.execute("alter role lab_grown set search_path = pg_catalog")
        connection.execute("alter role lab_grown in database lab set work_mem = '1MB'")
    try:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab_grown", "new-password"))
        with psycopg.connect(seeded.postgres_dsn) as connection:
            row = connection.execute(
                "select rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls,"
                " rolcanlogin, rolconfig from pg_roles where rolname = 'lab_grown'"
            ).fetchone()
        assert row == (False, False, False, False, False, True, None)
        with psycopg.connect(seeded.postgres_dsn) as connection:
            assert _settings_of(connection, "lab_grown") == []
        with _as_reader(seeded, user="lab_grown", password="new-password") as reader:
            assert reader.execute("select count(*) from lot").fetchone() == (600,)
            assert reader.execute("show statement_timeout").fetchone() == ("0",)
    finally:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            load.rebuild(connection, taxonomy, dataset, _reader(seeded))
        _drop_role(seeded, "lab_grown")


def test_a_role_that_is_a_member_of_another_role_is_refused_and_nothing_changes(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset
) -> None:
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as connection:
        connection.execute(
            "create role lab_member login password 'old-password' in role pg_read_all_data"
        )
    try:
        with psycopg.connect(seeded.postgres_dsn) as connection:
            before = _counts(connection)
        with psycopg.connect(seeded.postgres_dsn) as connection:
            with pytest.raises(load.ReaderError) as caught:
                load.rebuild(connection, taxonomy, dataset, load.Reader("lab_member", "new-pw"))
        assert str(caught.value) == "the reader is a member of another role"
        with psycopg.connect(seeded.postgres_dsn) as connection:
            assert _counts(connection) == before
            held = connection.execute(
                "select count(*) from pg_auth_members m join pg_roles r on r.oid = m.member"
                " where r.rolname = 'lab_member'"
            ).fetchone()
            assert held == (1,)
            granted = connection.execute(
                "select has_table_privilege('lab_member', 'lot', 'select')"
            ).fetchone()
            assert granted == (True,)  # through pg_read_all_data, as before the attempt
        with _as_reader(seeded, user="lab_member", password="old-password") as old:
            assert old.execute("select 1").fetchone() == (1,)
        with pytest.raises(psycopg.OperationalError):
            _as_reader(seeded, user="lab_member", password="new-pw")
    finally:
        _drop_role(seeded, "lab_member")


@pytest.fixture
def holder(seeded: Settings) -> Iterator[psycopg.Connection[Any]]:
    """The owner's connection, beside a role `lab_holder` with no right of its own and a table
    `extra` that is none of the 17. Both are gone afterwards."""
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as connection:
        connection.execute("create role lab_holder login password 'old-password'")
        connection.execute("create table extra (n integer generated always as identity)")
        try:
            yield connection
        finally:
            connection.execute("drop table extra")
            _drop_role(seeded, "lab_holder")


@pytest.mark.parametrize(
    "statement",
    [
        "grant select on extra to lab_holder",
        "grant select (n) on extra to lab_holder",
        "alter table extra owner to lab_holder",
        "grant usage on sequence extra_n_seq to lab_holder",
        "grant create on schema public to lab_holder",
        "grant select on pg_authid to lab_holder",
        "grant execute on function pg_read_file(text) to lab_holder",
        "grant temporary on database lab to lab_holder",
        "grant connect on database postgres to lab_holder",
        "grant set on parameter log_min_messages to lab_holder",
        "alter default privileges grant select on tables to lab_holder",
    ],
)
def test_a_role_that_holds_a_right_outside_the_17_tables_is_refused_and_nothing_changes(
    seeded: Settings,
    taxonomy: Taxonomy,
    dataset: Dataset,
    holder: psycopg.Connection[Any],
    statement: str,
) -> None:
    holder.execute(statement.encode())
    before = _counts(holder)

    with psycopg.connect(seeded.postgres_dsn) as connection:
        with pytest.raises(load.ReaderError) as caught:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab_holder", "new-password"))

    assert str(caught.value) == "the reader holds a right outside the 17 tables"
    assert _counts(holder) == before
    with _as_reader(seeded, user="lab_holder", password="old-password") as old:
        assert old.execute("select 1").fetchone() == (1,)


def test_a_right_that_everyone_holds_is_no_right_of_the_role(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset, holder: psycopg.Connection[Any]
) -> None:
    holder.execute("grant select on extra to public")

    # The second rebuild meets a role that holds the grants on the 17 tables from the first.
    for _ in range(2):
        with psycopg.connect(seeded.postgres_dsn) as connection:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab_holder", "new-password"))

    with psycopg.connect(seeded.postgres_dsn) as connection:
        load.rebuild(connection, taxonomy, dataset, _reader(seeded))


@pytest.mark.parametrize("exists", [False, True], ids=["create", "alter"])
def test_a_role_statement_that_fails_leaves_no_verifier_in_the_servers_log(
    seeded: Settings,
    taxonomy: Taxonomy,
    dataset: Dataset,
    postgres_log: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
    exists: bool,
) -> None:
    # Another session changes the same role and does not commit, so the statement waits for it
    # until the lock timeout ends the wait.
    monkeypatch.setattr(load, "LOCK_TIMEOUT", "300ms")
    name = "lab_logged"
    logged = len(postgres_log())
    try:
        with psycopg.connect(seeded.postgres_dsn) as other:
            other.execute(f"create role {name}".encode())
            if exists:
                other.commit()
                other.execute(f"alter role {name} connection limit 5".encode())
            with psycopg.connect(seeded.postgres_dsn) as connection:
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    load.rebuild(connection, taxonomy, dataset, load.Reader(name, "new-password"))
            other.rollback()
    finally:
        _drop_role(seeded, name)

    log = postgres_log()[logged:]
    assert "canceling statement due to lock timeout" in log
    assert "SCRAM-SHA-256$" not in log


def test_the_setting_of_the_servers_log_is_put_back_after_the_role_statement(
    seeded: Settings,
) -> None:
    with psycopg.connect(seeded.postgres_dsn) as connection, connection.cursor() as cursor:
        cursor.execute("set local log_min_error_statement = 'warning'")
        load._admit(cursor, load.Reader("lab_logged", "new-password"))
        kept = cursor.execute("show log_min_error_statement").fetchone()
        connection.rollback()

    assert kept == ("warning",)


@pytest.fixture
def builder(seeded: Settings) -> Iterator[str]:
    """The DSN of an owner that is no superuser: a role with `createrole` and a database of its
    own. Its database, itself and the reader `lab_low` its rebuilds make are gone afterwards."""
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as owner:
        owner.execute("create role lab_builder login createrole password 'builder-password'")
        owner.execute("create database lab_built owner lab_builder")
        try:
            yield make_conninfo(
                seeded.postgres_dsn,
                dbname="lab_built",
                user="lab_builder",
                password="builder-password",
            )
        finally:
            owner.execute("drop database lab_built")
            _drop_role(seeded, "lab_low")
            _drop_role(seeded, "lab_builder")


def test_an_owner_that_is_no_superuser_rebuilds_again_and_again(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset, builder: str
) -> None:
    for password in ("first-password", "second-password"):
        with psycopg.connect(builder) as connection:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab_low", password))
            assert _settings_of(connection, "lab_low") == []
            connection.execute("alter role lab_low in database lab_built set work_mem = '1MB'")

    with _as_reader(
        seeded, dbname="lab_built", user="lab_low", password="second-password"
    ) as reader:
        assert reader.execute("select count(*) from lot").fetchone() == (600,)


@pytest.mark.parametrize("right", ["createdb", "replication", "bypassrls"])
def test_a_reader_with_a_right_the_owner_cannot_take_away_is_refused_and_left_as_it_was(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset, builder: str, right: str
) -> None:
    with psycopg.connect(builder) as connection:
        load.rebuild(connection, taxonomy, dataset, load.Reader("lab_low", "old-password"))
    with psycopg.connect(seeded.postgres_dsn, autocommit=True) as superuser:
        superuser.execute(f"alter role lab_low {right}".encode())

    with psycopg.connect(builder) as connection:
        with pytest.raises(load.ReaderError) as caught:
            load.rebuild(connection, taxonomy, dataset, load.Reader("lab_low", "new-password"))

    assert str(caught.value) == "the reader holds a right the owner cannot take away"
    with _as_reader(seeded, dbname="lab_built", user="lab_low", password="old-password") as reader:
        assert reader.execute("select count(*) from lot").fetchone() == (600,)


def test_an_owner_that_is_no_superuser_takes_away_the_right_it_holds_itself(
    seeded: Settings, taxonomy: Taxonomy, dataset: Dataset, builder: str
) -> None:
    with psycopg.connect(builder) as connection:
        load.rebuild(connection, taxonomy, dataset, load.Reader("lab_low", "low-password"))
        connection.execute("alter role lab_low createrole")
    with psycopg.connect(builder) as connection:
        load.rebuild(connection, taxonomy, dataset, load.Reader("lab_low", "low-password"))
        row = connection.execute("select rolcreaterole from pg_roles where rolname = 'lab_low'")
        assert row.fetchone() == (False,)
