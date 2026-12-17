"""The direct Postgres source: `patrol --postgres`.

Credentials come from an environment variable, never from a flag, so the DSN never reaches shell
history or a job log. The session is read-only, as on the dbt Postgres path, and the password is
scrubbed from anything this code prints.
"""

from __future__ import annotations

import importlib.util
import os

import pandas as pd
import pytest

from dataranger.connectors import postgres as pg
from dataranger.patrol import Mapping

PG_TEST_URL = os.environ.get("DATARANGER_POSTGRES_TEST_URL")
HAVE_DRIVER = bool(importlib.util.find_spec("psycopg") or importlib.util.find_spec("psycopg2"))
needs_driver = pytest.mark.skipif(
    not HAVE_DRIVER, reason='needs the driver: pip install "dataranger[postgres]"'
)
needs_pg = pytest.mark.skipif(
    not PG_TEST_URL, reason="set DATARANGER_POSTGRES_TEST_URL to a reachable database to run this"
)


class FakeCursor:
    """A cursor that answers like psycopg: `description` plus rows, never a DataFrame."""

    def __init__(self, queries, frame):
        self.queries = queries
        self.frame = frame

    def execute(self, query):
        self.queries.append(query)

    @property
    def description(self):
        return [(name,) for name in self.frame.columns]

    def fetchall(self):
        return list(self.frame.itertuples(index=False, name=None))

    def close(self):
        pass


class FakeConnection:
    """A DB-API connection that records the queries and hands out one frame per cursor."""

    def __init__(self, frames):
        self.frames = list(frames)
        self.queries = []
        self.closed = False
        self.seen = 0

    def cursor(self):
        frame = self.frames[self.seen]
        self.seen += 1
        return FakeCursor(self.queries, frame)

    def close(self):
        self.closed = True


def _frames():
    facts = pd.DataFrame(
        {
            "txn_id": [1, 2],
            "customer_id": [10, 11],
            "txn_date": ["2026-12-01", "2026-12-02"],
            "channel": ["web", "app"],
            "amount": [5.0, 6.0],
        }
    )
    refs = pd.DataFrame({"customer_id": [10, 11]})
    manifest = pd.DataFrame({"txn_date": ["2026-12-01"], "channel": ["*"], "n": [2], "amount": [11.0]})
    return facts, refs, manifest


def test_the_dsn_comes_from_the_environment_and_days_reaches_the_query(monkeypatch):
    monkeypatch.setenv(pg.DSN_ENV, "postgresql://ranger:secret@db.internal:5432/shop")
    seen, opened = {}, []

    def opener(params):
        seen.update(params)
        frames = _frames()
        conn = FakeConnection(frames)
        opened.append(conn)
        return conn

    mapping = Mapping(
        key="txn_id",
        reference="customer_id",
        ref_key="customer_id",
        date="txn_date",
        segment="channel",
        amount="amount",
        category=None,
    )
    facts, refs, manifest = pg.from_postgres(
        "transactions", "customers", "control_totals", mapping, days=7, opener=opener
    )
    assert seen["dsn"] == "postgresql://ranger:secret@db.internal:5432/shop"
    assert len(opened) == 1 and opened[0].closed
    assert all(q.startswith("select ") for q in opened[0].queries), opened[0].queries
    assert all("txn_date" in q and ">=" in q for q in (opened[0].queries[0], opened[0].queries[2]))
    assert list(facts.columns) == ["txn_id", "customer_id", "txn_date", "channel", "amount"]


def test_a_named_variable_is_read_instead_of_the_default(monkeypatch):
    monkeypatch.delenv(pg.DSN_ENV, raising=False)
    monkeypatch.setenv("PATROL_DSN", "postgresql://ranger:secret@db.internal:5432/shop")
    seen = {}

    def opener(params):
        seen.update(params)
        return FakeConnection(_frames())

    mapping = Mapping(
        key="txn_id",
        reference="customer_id",
        ref_key="customer_id",
        date="txn_date",
        segment="channel",
        amount="amount",
        category=None,
    )
    pg.from_postgres("transactions", "customers", "control_totals", mapping, dsn_env="PATROL_DSN", opener=opener)
    assert seen["dsn"].endswith("/shop")


def test_a_missing_dsn_names_the_variable(monkeypatch):
    monkeypatch.delenv(pg.DSN_ENV, raising=False)
    mapping = Mapping(
        key="txn_id",
        reference="customer_id",
        ref_key="customer_id",
        date="txn_date",
        segment="channel",
        amount="amount",
        category=None,
    )
    with pytest.raises(ValueError, match=pg.DSN_ENV):
        pg.from_postgres("transactions", "customers", "control_totals", mapping)


def test_the_password_never_appears_in_a_connection_error():
    """A driver that echoes the DSN must not take the password to the terminal with it."""
    dsn = "postgresql://ranger:sup3rs3cret@db.internal:5432/shop"

    def refused(params):
        raise RuntimeError(f"could not translate host name in {dsn}\nDETAIL: more text")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    assert "sup3rs3cret" not in str(err.value)
    assert "could not connect to Postgres" in str(err.value)


def test_the_password_is_scrubbed_from_a_keyword_value_dsn():
    """libpq accepts `host=... password=...` as well as a URL, and that form has no URL to parse."""
    dsn = "host=db.internal port=5432 user=ranger password=s3cret dbname=shop"

    def refused(params):
        raise RuntimeError(f'connection to server failed for "{dsn}"')

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "s3cret" not in text
    assert "***" in text, "nothing was scrubbed"
    assert "could not connect to Postgres" in text


def test_the_password_is_scrubbed_in_its_decoded_form_too():
    """urlsplit returns the percent-encoded password; a driver may print the decoded one."""
    dsn = "postgresql://ranger:p%40ssw0rd@db.internal:5432/shop"

    def refused(params):
        raise RuntimeError("could not translate host name: password authentication failed for "
                           "user ranger with password p@ssw0rd (dsn p%40ssw0rd)")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "p@ssw0rd" not in text
    assert "p%40ssw0rd" not in text
    assert "***" in text, "nothing was scrubbed"


def test_a_quoted_keyword_value_password_with_an_escaped_quote_is_scrubbed():
    """libpq quoting: the value may be single-quoted, hold spaces, and escape a quote with a backslash."""
    dsn = r"host=db.internal user=ranger password='a b\'c' dbname=shop"

    def refused(params):
        raise RuntimeError(f"could not connect using {dsn}")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "***" in text, "nothing was scrubbed"
    assert "a b'c" not in text
    assert r"a b\'c" not in text


def test_an_overlapping_encoded_form_cannot_leave_a_partial():
    """`100%` encodes to `100%25`; scrubbing the short form first would leave `***25` behind."""
    dsn = "postgresql://ranger:100%25@db.internal:5432/shop"

    def refused(params):
        raise RuntimeError("password authentication failed with password 100%25 (decoded 100%)")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "***" in text, "nothing was scrubbed"
    assert "100%25" not in text
    assert "100%" not in text


def test_a_quoted_keyword_value_password_is_scrubbed():
    dsn = "host=db.internal user=ranger password='s3 cret' dbname=shop"

    def refused(params):
        raise RuntimeError(f"could not connect using {dsn}")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "s3 cret" not in text
    assert "***" in text, "nothing was scrubbed"



def test_a_password_given_as_a_url_query_parameter_is_scrubbed():
    """libpq also takes the password as a query parameter, which leaves urlsplit's password empty."""
    dsn = "postgresql://ranger@db.internal:5432/shop?sslmode=require&password=s3cret&connect_timeout=5"

    def refused(params):
        raise RuntimeError(f"could not translate host name in {dsn}")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "s3cret" not in text
    assert "***" in text, "nothing was scrubbed"
    assert "could not connect to Postgres" in text


def test_a_query_parameter_password_is_scrubbed_in_its_decoded_form_too():
    """libpq decodes `%XX` but keeps `+` as `+`: `p%40ss%2Bw0rd+x` is the password `p@ss+w0rd+x`."""
    dsn = "postgresql://ranger@db.internal:5432/shop?password=p%40ss%2Bw0rd+x"

    def refused(params):
        raise RuntimeError("password authentication failed for user ranger with password "
                           "p@ss+w0rd+x (dsn p%40ss%2Bw0rd+x)")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "p@ss+w0rd+x" not in text
    assert "p%40ss%2Bw0rd+x" not in text
    assert "***" in text, "nothing was scrubbed"


def test_both_url_passwords_are_scrubbed_when_a_dsn_has_two():
    """With a password in the userinfo and in the query, libpq uses the query one: scrub both."""
    dsn = "postgresql://ranger:inuserinfo@db.internal:5432/shop?password=inquery"

    def refused(params):
        raise RuntimeError(f"could not connect using {dsn}")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    assert "inuserinfo" not in text
    assert "inquery" not in text



def test_every_password_query_parameter_is_scrubbed_in_any_case():
    """A query may repeat the parameter (libpq uses the last) or spell it in another case."""
    dsn = "postgresql://ranger@db.internal:5432/shop?password=first&Password=second&PASSWORD=third"

    def refused(params):
        raise RuntimeError(f"invalid URI query parameter in {dsn}")

    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn}, opener=refused)
    text = str(err.value)
    for password in ("first", "second", "third"):
        assert password not in text


@needs_driver
def test_the_password_never_appears_with_a_real_bad_dsn():
    dsn = "postgresql://ranger:sup3rs3cret@127.0.0.1:1/shop?connect_timeout=2"
    with pytest.raises(ValueError) as err:
        pg.run_queries(["select 1"], {"dsn": dsn})
    assert "sup3rs3cret" not in str(err.value)


@needs_driver
@needs_pg
def test_a_write_is_refused_on_this_path():
    """The session is read-only before any statement runs, so a write cannot land even for a superuser."""
    import psycopg

    with psycopg.connect(PG_TEST_URL) as setup:
        setup.execute("create table if not exists pg_source_write_probe (i integer)")
        setup.commit()
    with pytest.raises(ValueError, match="read-only transaction"):
        pg.run_queries(["insert into pg_source_write_probe values (1)"], {"dsn": PG_TEST_URL})


@needs_driver
@needs_pg
def test_a_patrol_from_postgres_matches_the_same_data_from_files(tmp_path):
    import psycopg

    facts, refs, manifest = _frames()
    with psycopg.connect(PG_TEST_URL) as setup:
        for name in ("txn_facts", "txn_customers", "txn_totals"):
            setup.execute(f"drop table if exists {name}")
        setup.execute(
            "create table txn_facts (txn_id int, customer_id int, txn_date date, channel text, amount numeric)"
        )
        setup.execute("create table txn_customers (customer_id int)")
        setup.execute("create table txn_totals (txn_date date, channel text, n int, amount numeric)")
        for row in facts.itertuples(index=False):
            setup.execute("insert into txn_facts values (%s, %s, %s, %s, %s)", tuple(row))
        for row in refs.itertuples(index=False):
            setup.execute("insert into txn_customers values (%s)", tuple(row))
        for row in manifest.itertuples(index=False):
            setup.execute("insert into txn_totals values (%s, %s, %s, %s)", tuple(row))
        setup.commit()
    facts.to_csv(tmp_path / "facts.csv", index=False)
    refs.to_csv(tmp_path / "refs.csv", index=False)
    manifest.to_csv(tmp_path / "totals.csv", index=False)

    from dataranger.patrol import from_files, patrol

    mapping = Mapping(
        key="txn_id",
        reference="customer_id",
        ref_key="customer_id",
        date="txn_date",
        segment="channel",
        amount="amount",
        category=None,
    )
    got = pg.from_postgres("txn_facts", "txn_customers", "txn_totals", mapping, dsn=PG_TEST_URL)
    want = from_files(str(tmp_path / "facts.csv"), str(tmp_path / "refs.csv"), str(tmp_path / "totals.csv"))
    a, b = patrol(*got, mapping), patrol(*want, mapping)
    assert sorted((str(r["partition"]), r["decision"]) for r in a.incidents) == sorted(
        (str(r["partition"]), r["decision"]) for r in b.incidents
    )


def test_the_cli_names_the_missing_variable(monkeypatch, tmp_path):
    monkeypatch.delenv(pg.DSN_ENV, raising=False)
    from dataranger.cli import main

    with pytest.raises(SystemExit, match=pg.DSN_ENV):
        main(
            [
                "patrol",
                "--postgres",
                "--table",
                "t",
                "--ref-table",
                "r",
                "--manifest-table",
                "m",
                "--out",
                str(tmp_path / "out"),
            ]
        )


def test_the_cli_refuses_two_sources(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(pg.DSN_ENV, "postgresql://ranger:secret@db.internal:5432/shop")
    from dataranger.cli import main

    with pytest.raises(SystemExit) as err:
        main(
            [
                "patrol",
                "--postgres",
                "--db",
                "shop.duckdb",
                "--table",
                "t",
                "--ref-table",
                "r",
                "--manifest-table",
                "m",
                "--out",
                str(tmp_path / "out"),
            ]
        )
    assert err.value.code == 2
    assert "use one source" in capsys.readouterr().err


@needs_driver
@needs_pg
def test_the_cli_patrols_a_real_postgres(monkeypatch, tmp_path):
    import psycopg
    from dataranger.cli import main

    facts, refs, manifest = _frames()
    with psycopg.connect(PG_TEST_URL) as setup:
        setup.execute("drop table if exists cli_facts")
        setup.execute("drop table if exists cli_customers")
        setup.execute("drop table if exists cli_totals")
        setup.execute(
            "create table cli_facts (txn_id int, customer_id int, txn_date date, channel text, amount numeric)"
        )
        setup.execute("create table cli_customers (customer_id int)")
        setup.execute("create table cli_totals (txn_date date, channel text, n int, amount numeric)")
        for row in facts.itertuples(index=False):
            setup.execute("insert into cli_facts values (%s, %s, %s, %s, %s)", tuple(row))
        for row in refs.itertuples(index=False):
            setup.execute("insert into cli_customers values (%s)", tuple(row))
        for row in manifest.itertuples(index=False):
            setup.execute("insert into cli_totals values (%s, %s, %s, %s)", tuple(row))
        setup.commit()

    monkeypatch.setenv(pg.DSN_ENV, PG_TEST_URL)
    out = tmp_path / "report"
    assert (
        main(
            [
                "patrol",
                "--postgres",
                "--table",
                "cli_facts",
                "--ref-table",
                "cli_customers",
                "--manifest-table",
                "cli_totals",
                "--out",
                str(out),
                "--quiet",
            ]
        )
        == 0
    )
    assert (out / "dashboard.html").exists() and (out / "audit.jsonl").exists()
