"""Patrol tables in Snowflake. Read-only: three SELECT statements, nothing else.

Needs the Snowflake connector: pip install "dataranger[snowflake]"

Credentials come from the environment or from a named connection in ~/.snowflake/connections.toml
(the file the Snowflake CLI and connector already use). Nothing is stored by DataRanger.
"""
from __future__ import annotations

import os

from datetime import date as _date

import pandas as pd

from . import sql

TOTAL = "*"

# Environment variable -> connector argument. The same names the Snowflake CLI and dbt examples use.
ENV = {
    "SNOWFLAKE_ACCOUNT": "account",
    "SNOWFLAKE_USER": "user",
    "SNOWFLAKE_PASSWORD": "password",
    "SNOWFLAKE_AUTHENTICATOR": "authenticator",
    "SNOWFLAKE_PASSCODE": "passcode",  # the current code from an authenticator app, with username_password_mfa
    "SNOWFLAKE_TOKEN": "token",
    "SNOWFLAKE_PRIVATE_KEY_PATH": "private_key_file",
    "SNOWFLAKE_PRIVATE_KEY_FILE": "private_key_file",
    "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": "private_key_file_pwd",
    "SNOWFLAKE_ROLE": "role",
    "SNOWFLAKE_WAREHOUSE": "warehouse",
    "SNOWFLAKE_DATABASE": "database",
    "SNOWFLAKE_SCHEMA": "schema",
}


def connection_params(connection: str | None = None, env=None) -> dict:
    """Connector arguments for a named connection, or for the SNOWFLAKE_* environment variables."""
    if connection:
        return {"connection_name": connection}
    env = os.environ if env is None else env
    params = {arg: env[var] for var, arg in ENV.items() if env.get(var)}
    if params and "account" not in params:
        raise ValueError("SNOWFLAKE_ACCOUNT is not set. Set SNOWFLAKE_ACCOUNT and SNOWFLAKE_USER plus a password, "
                         "key or authenticator, or name a connection from ~/.snowflake/connections.toml.")
    return params  # empty: the connector falls back to its default connection


def connect(connection: str | None = None, params: dict | None = None):
    """Open a Snowflake session tagged 'dataranger', so its queries are easy to find in query history."""
    try:
        import snowflake.connector
    except ImportError:
        raise SystemExit('The Snowflake source needs the Snowflake connector: pip install "dataranger[snowflake]"') from None
    params = dict(params if params is not None else connection_params(connection))
    params.setdefault("session_parameters", {"QUERY_TAG": "dataranger"})
    params.setdefault("application", "dataranger")
    import warnings

    with warnings.catch_warnings():  # the connector's notices about its own future defaults are not for our users
        warnings.simplefilter("ignore", FutureWarning)
        return snowflake.connector.connect(**params)


def _frame(conn, query: str) -> pd.DataFrame:
    cur = conn.cursor()
    try:
        cur.execute(query)
        if hasattr(cur, "fetch_pandas_all"):
            try:
                return cur.fetch_pandas_all()
            except Exception:  # connector installed without pyarrow: read the rows directly
                cur.execute(query)
        return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
    finally:
        cur.close()


def run_queries(queries, connection: str | None = None, params: dict | None = None, opener=None) -> tuple:
    """Open a session, run the read-only queries and close it. Snowflake errors come back as one readable line."""
    try:
        conn = (opener or connect)(connection, params)
    except SystemExit:
        raise
    except Exception as e:
        raise ValueError(f"could not connect to Snowflake: {_first_line(e)}") from None
    try:
        return tuple(_frame(conn, q) for q in queries)
    except Exception as e:
        raise ValueError(f"Snowflake query failed: {_first_line(e)}") from None
    finally:
        conn.close()


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0]


def from_snowflake(table: str, ref_table: str, manifest_table: str, mapping, days: int | None = None,
                   connection: str | None = None, params: dict | None = None, opener=None):
    """Read facts, reference keys and control totals from Snowflake.

    `table`, `ref_table` and `manifest_table` may be qualified (DATABASE.SCHEMA.TABLE). Only the mapped
    columns are selected, and `days` limits both the facts and the control totals to the last N days.
    """
    queries = sql.build_queries(table, ref_table, manifest_table, mapping, days)  # refuses bad names before connecting
    return sql.normalize(*run_queries(queries, connection, params, opener), mapping)


def build_totals_query(table: str, date: str = "txn_date", segment: str = "channel",
                       amount: str = "amount", days: int | None = None,
                       today: _date | None = None) -> str:
    """Build a single pushed-down aggregate SELECT for control totals in Snowflake."""
    rel = sql.relation(table, "source table")
    d = sql.column(date, "date column")
    s = sql.column(segment, "segment column")
    a = sql.column(amount, "amount column")
    since = sql.cutoff(days, today)
    where = f" where {d} >= '{since.isoformat()}'::date" if since else ""
    return (
        f"select cast({d} as date) as {d}, "
        f"case when grouping({s}) = 1 then '{TOTAL}' else cast({s} as varchar) end as {s}, "
        f"count(*) as n, "
        f"sum({a}) as amount, "
        f"grouping({s}) as _dr_is_total, "
        f"sum(case when {d} is null then 1 else 0 end) as _dr_undated, "
        f"sum(case when cast({s} as varchar) = '{TOTAL}' then 1 else 0 end) as _dr_star "
        f"from {rel}{where} "
        f"group by grouping sets ((cast({d} as date)), (cast({d} as date), {s})) "
        f"having grouping({s}) = 1 or {s} is not null "
        f"order by 1, grouping({s}) desc, 2"
    )


def _normalize_totals(df: pd.DataFrame, date: str, segment: str) -> pd.DataFrame:
    df = sql._match_case(df, [date, segment, "n", "amount", "_dr_is_total", "_dr_undated", "_dr_star"])
    whole_day = df[pd.to_numeric(df["_dr_is_total"], errors="coerce").eq(1)] if len(df) else df
    undated = int(pd.to_numeric(whole_day["_dr_undated"], errors="coerce").fillna(0).sum()) if len(whole_day) else 0
    if undated:
        raise ValueError(f"{undated} row(s) have no {date}, so they can't be counted toward a day")
    star = int(pd.to_numeric(whole_day["_dr_star"], errors="coerce").fillna(0).sum()) if len(whole_day) else 0
    if star:
        raise ValueError(f"{star} row(s) have {segment} {TOTAL!r}, which the control totals use for the whole day")
    out = df[[date, segment, "n", "amount"]].copy()
    out[date] = pd.to_datetime(out[date]).dt.date
    out["n"] = pd.to_numeric(out["n"], errors="coerce").astype("int64")
    out["amount"] = pd.to_numeric(out["amount"], errors="coerce").astype(float)
    return out


def totals_from_snowflake(table: str, date: str = "txn_date", segment: str = "channel",
                          amount: str = "amount", days: int | None = None,
                          connection: str | None = None, params: dict | None = None,
                          opener=None, today: _date | None = None) -> pd.DataFrame:
    """Compute control totals in Snowflake with a single pushed-down aggregate SELECT.

    No raw rows are fetched to the client. Raises ValueError for rows with no date or with
    ``'*'`` as a segment value, matching the DuckDB/file path in `dataranger.totals`.
    """
    query = build_totals_query(table, date, segment, amount, days, today)
    (df,) = run_queries((query,), connection, params, opener)
    return _normalize_totals(df, date, segment)
