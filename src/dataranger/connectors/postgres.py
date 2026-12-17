"""Read Postgres tables: the tables behind a dbt target, or a patrol's own three tables. Read-only:
SELECT statements, nothing else.

Needs a Postgres driver: pip install "dataranger[postgres]" (psycopg 3; psycopg2 works too).
The session is opened with default_transaction_read_only=on and application_name=dataranger, so a
write is refused by the server even for a superuser.
"""
from __future__ import annotations

import os
import re
from urllib.parse import unquote, urlsplit

import pandas as pd

from . import sql

INSTALL = 'A Postgres source needs a Postgres driver: pip install "dataranger[postgres]"'

# The DSN of `patrol --postgres`. An environment variable, never a flag value, so a password cannot
# land in shell history or a job log.
DSN_ENV = "DATARANGER_POSTGRES_URL"


def dsn_from_env(name: str | None = None) -> str:
    """The libpq DSN for a Postgres source, from the environment variable `name` (default DSN_ENV)."""
    var = name or DSN_ENV
    dsn = (os.environ.get(var) or "").strip()
    if not dsn:
        raise ValueError(f"no Postgres DSN in {var}: set it to a libpq URL, such as "
                         f"postgresql://user:password@host:5432/dbname")
    return dsn


# `password=...` in a keyword/value DSN, which libpq accepts and a URL parser cannot read: the value may
# be bare, single-quoted or double-quoted, and quoted values may contain spaces.
_KV_PASSWORD = re.compile(
    r"(?:^|\s)password\s*=\s*(?:'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"|(\S+))",
    re.IGNORECASE,
)


def _unescape(value: str) -> str:
    """libpq: inside a quoted keyword/value value, a backslash escapes the next character."""
    return re.sub(r"\\(.)", r"\1", value)


def _secrets_of(dsn: str) -> list[str]:
    """Every form a driver might print the DSN's password in, longest first.

    A URL DSN is scrubbed in both the percent-encoded form `urlsplit` returns and the decoded form a
    driver would print, since a password with special characters differs between them. libpq also
    takes the password as a query parameter (`postgresql://user@host/db?password=...`), so that one is
    scrubbed the same way. A keyword/value DSN has no URL to parse, so its `password=` value is read
    directly.
    """
    dsn = (dsn or "").strip()
    if not dsn:
        return []
    secrets: list[str] = []
    if "://" in dsn:
        try:
            parts = urlsplit(dsn)
            passwords = [parts.password]
            query = parts.query
        except ValueError:  # a DSN libpq accepts but urlsplit cannot parse
            passwords = []
            query = dsn.partition("?")[2].partition("#")[0]
        # Split the query by hand: libpq decodes `%XX` but keeps `+` as `+`, while parse_qsl would turn
        # `+` into a space and miss the decoded form. Every `password` parameter is scrubbed, in any case:
        # libpq uses the last one and refuses another case, but a driver may still echo the whole DSN.
        # libpq also prefers the query password over the userinfo one; both are scrubbed.
        for pair in query.split("&"):
            key, _, value = pair.partition("=")
            if unquote(key).lower() == "password":
                passwords.append(value)
        for password in passwords:
            if password:
                secrets.append(password)
                decoded = unquote(password)
                if decoded != password:
                    secrets.append(decoded)
    else:
        match = _KV_PASSWORD.search(dsn)
        if match:
            value = next((g for g in match.groups() if g is not None), "")
            if value:
                secrets.append(_unescape(value))
                secrets.append(value)
    # Longest first, so a form that contains another form cannot be scrubbed only in part.
    return sorted({s for s in secrets if s}, key=len, reverse=True)


def _scrub(text: str, params: dict) -> str:
    """Remove the DSN's password from a driver message: a driver may echo the connection string."""
    for secret in _secrets_of(str(params.get("dsn") or "")):
        text = text.replace(secret, "***")
    return text

# dbt-postgres profile key -> libpq connection argument
PROFILE_KEYS = {
    "host": "host", "port": "port", "user": "user", "password": "password", "pass": "password",
    "dbname": "dbname", "database": "dbname", "sslmode": "sslmode", "sslcert": "sslcert", "sslkey": "sslkey",
    "sslrootcert": "sslrootcert", "connect_timeout": "connect_timeout", "keepalives_idle": "keepalives_idle",
}


def params_from_profile(output: dict) -> dict:
    """Connection arguments for a dbt-postgres output. `role` is kept so the session can SET ROLE to it."""
    params = {arg: output[key] for key, arg in PROFILE_KEYS.items() if output.get(key) not in (None, "")}
    if output.get("role"):
        params["role"] = output["role"]
    return params


def _quote(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def connect(params: dict):
    """Open a read-only session with psycopg 3, or psycopg2 when that is what is installed.

    `params` is either a dbt profile's connection arguments, or `{"dsn": ...}` for a DSN from the
    environment. The read-only `options` replaces any `options` inside the DSN, deliberately.
    """
    try:
        import psycopg as driver
    except ImportError:
        try:
            import psycopg2 as driver
        except ImportError:
            raise SystemExit(INSTALL) from None
    params = dict(params)
    role = params.pop("role", None)
    dsn = params.pop("dsn", None)
    params.setdefault("application_name", "dataranger")
    params["options"] = "-c default_transaction_read_only=on"
    conn = driver.connect(dsn, **params) if dsn else driver.connect(**params)
    if role:
        cur = conn.cursor()
        try:
            cur.execute(f"set role {_quote(role)}")
        finally:
            cur.close()
    return conn


def _frame(conn, query: str) -> pd.DataFrame:
    cur = conn.cursor()
    try:
        cur.execute(query)
        columns = [getattr(d, "name", None) or d[0] for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)
    finally:
        cur.close()


def run_queries(queries, params: dict, opener=None) -> tuple:
    """Open a session, run the read-only queries and close it. Postgres errors come back as one readable line."""
    try:
        conn = (opener or connect)(params)
    except SystemExit:
        raise
    except Exception as e:
        raise ValueError(_scrub(f"could not connect to Postgres: {_first_line(e)}", params)) from None
    try:
        return tuple(_frame(conn, q) for q in queries)
    except Exception as e:
        raise ValueError(_scrub(f"Postgres query failed: {_first_line(e)}", params)) from None
    finally:
        conn.close()


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0]


def from_postgres(table: str, ref_table: str, manifest_table: str, mapping, days: int | None = None,
                  dsn: str | None = None, dsn_env: str | None = None, opener=None):
    """Read facts, reference keys and control totals straight from Postgres, as `from_snowflake` does.

    The DSN comes from `dsn`, or from the environment variable `dsn_env` (default DSN_ENV). `days` is
    pushed into the facts and manifest SELECTs by `sql.build_queries`, so nothing is read whole and
    filtered afterwards.
    """
    queries = sql.build_queries(table, ref_table, manifest_table, mapping, days)
    params = {"dsn": dsn or dsn_from_env(dsn_env)}
    return sql.normalize(*run_queries(queries, params, opener), mapping)
