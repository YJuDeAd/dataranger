"""Build control totals from the raw or landing table a fact table is loaded from, or read them
straight from the source's own trailer or control record.

`patrol` checks fixes against the source's control totals: one row per date and segment, plus a row
with segment ``*`` for the whole day, each with ``n`` (rows) and ``amount`` (sum). `totals` writes that
layout from the source table itself, for teams that don't keep such a table yet (issue #62); or, for
upstream flat files, from the delivery's own trailer record or a sidecar control file, which is
stronger evidence because the sender wrote it (issue #86).
"""
import glob as _glob
import math
import re
from dataclasses import dataclass
from datetime import date as _date
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from ._excel import is_workbook, read_sheet
from .patrol import _quoted, _reader_for

TOTAL = "*"


@dataclass
class TrailerFormat:
    """How to read one control/trailer record.

    A field is either a plain 0-based index into the line's delimiter-split parts (delimited), or a
    ``(start, end)`` 0-based character slice of the raw line (fixed-width); mixing the two in one
    format is not supported. ``record_type_field``/``record_type_value`` pick out the trailer line
    among a delivery file's data rows (for example the last field reading ``"TRL"``); leave
    `record_type_field` as None to read the file's (or sidecar's) last non-blank line as the trailer.
    """

    count_field: int | tuple[int, int]
    amount_field: int | tuple[int, int]
    delimiter: str = ","
    record_type_field: int | tuple[int, int] | None = None
    record_type_value: str | None = None

    @property
    def fixed_width(self) -> bool:
        return isinstance(self.count_field, tuple) or isinstance(self.amount_field, tuple) or \
            isinstance(self.record_type_field, tuple)


def _parse_field_spec(spec: str) -> int | tuple[int, int]:
    """"3" -> 3 (a delimited field index); "10:20" -> (10, 20) (a fixed-width character slice)."""
    if ":" in spec:
        start, end = spec.split(":", 1)
        return int(start), int(end)
    return int(spec)


def _field(line: str, parts: list[str] | None, spec: int | tuple[int, int]) -> str:
    if isinstance(spec, tuple):
        start, end = spec
        return line[start:end].strip()
    return parts[spec].strip()


def read_trailer(path: str, fmt: TrailerFormat, encoding: str = "utf-8") -> tuple[int, float]:
    """Read one delivery file's trailer (or a sidecar control file) and return (n, amount).

    Raises ValueError if the file has no lines, or no line matches `record_type_value` when one is
    given, or the count/amount fields do not parse as a whole number and a number.
    """
    lines = [ln for ln in Path(path).read_text(encoding=encoding).splitlines() if ln.strip()]
    if not lines:
        raise ValueError(f"{path} has no lines to read a trailer from")
    parts_of = (lambda ln: None) if fmt.fixed_width else (lambda ln: ln.split(fmt.delimiter))
    if fmt.record_type_field is not None:
        matches = [ln for ln in lines if _field(ln, parts_of(ln), fmt.record_type_field) == fmt.record_type_value]
        if not matches:
            raise ValueError(f"{path} has no line with field {fmt.record_type_field} = {fmt.record_type_value!r}")
        line = matches[-1]
    else:
        line = lines[-1]
    parts = parts_of(line)
    try:
        n = int(_field(line, parts, fmt.count_field))
    except (ValueError, IndexError) as e:
        raise ValueError(f"{path}: could not read the record count from field {fmt.count_field}: {e}") from None
    try:
        amount = float(_field(line, parts, fmt.amount_field))
    except (ValueError, IndexError) as e:
        raise ValueError(f"{path}: could not read the record amount from field {fmt.amount_field}: {e}") from None
    return n, amount


def control_totals_from_trailer(path: str, fmt: TrailerFormat, date: "_date | str", segment: str = TOTAL,
                                encoding: str = "utf-8") -> pd.DataFrame:
    """One control-total row (date, segment, n, amount) read from a delivery file's own trailer.

    `date` is the business date the file covers (the trailer itself rarely says, so the caller
    supplies it); `segment` defaults to the whole-day row ``'*'``, since a single trailer total
    usually covers a whole delivery rather than one segment.
    """
    n, amount = read_trailer(path, fmt, encoding)
    return pd.DataFrame([{"txn_date": pd.Timestamp(date).date(), "channel": segment, "n": n, "amount": float(amount)}])


_GLOB_CHARS = re.compile(r"[*?\[]")
_DATE_PLACEHOLDER = re.compile(r"\{date:([^}]+)\}")
_DATE_DIRECTIVES = {"Y": r"\d{4}", "y": r"\d{2}", "m": r"\d{2}", "d": r"\d{2}"}


def expand_trailer_paths(spec: str) -> list[str]:
    """The files a ``--from-trailer`` value names: the path itself, or, when it has glob characters
    (``*``, ``?``, ``[``), every match in name order. A glob that matches nothing raises ValueError."""
    if not _GLOB_CHARS.search(spec):
        return [spec]
    paths = sorted(p for p in _glob.glob(spec) if Path(p).is_file())
    if not paths:
        raise ValueError(f"no file matches {spec!r}")
    return paths


def date_from_filename(path: str, pattern: str) -> _date:
    """The business date in a file's name. *pattern* is the whole file name with one ``{date:FORMAT}``
    placeholder, for example ``payments_{date:%Y%m%d}.csv``; FORMAT uses ``%Y``, ``%y``, ``%m`` and
    ``%d``, with any other text taken literally. Raises ValueError if the name doesn't fit."""
    match = _DATE_PLACEHOLDER.search(pattern)
    if not match or len(_DATE_PLACEHOLDER.findall(pattern)) != 1:
        raise ValueError(f"--trailer-date-pattern {pattern!r} needs exactly one {{date:FORMAT}} placeholder, "
                         "for example payments_{date:%Y%m%d}.csv")
    fmt = match.group(1)
    regex, directives = "", ""
    for token in re.split(r"(%.)", fmt):
        if token.startswith("%") and len(token) == 2:
            if token[1] not in _DATE_DIRECTIVES:
                raise ValueError(f"--trailer-date-pattern: {token!r} is not supported; use %Y, %y, %m and %d")
            regex += f"({_DATE_DIRECTIVES[token[1]]})"
            directives += token
        else:
            regex += re.escape(token)
    whole = re.escape(pattern[:match.start()]) + regex + re.escape(pattern[match.end():])
    name = Path(path).name
    found = re.fullmatch(whole, name)
    if not found:
        raise ValueError(f"{name} does not fit --trailer-date-pattern {pattern!r}")
    try:
        return datetime.strptime("".join(found.groups()), directives).date()
    except ValueError:
        raise ValueError(f"{name}: the date in the file name is not a real date") from None


def control_totals_from_trailers(spec: str, fmt: TrailerFormat, date: "_date | str | None" = None,
                                 date_pattern: str | None = None, segment: str = TOTAL,
                                 encoding: str = "utf-8") -> pd.DataFrame:
    """Control-total rows (date, segment, n, amount), one per file *spec* names.

    *spec* is a file or a glob. The business date is *date* for every file, or, with *date_pattern*,
    read from each file name (see `date_from_filename`). Two files for the same date and segment, or a
    file whose trailer can't be read, raise ValueError naming the file(s); nothing is returned then.
    """
    paths = expand_trailer_paths(spec)
    seen: dict[tuple, str] = {}
    frames = []
    for path in paths:
        day = date_from_filename(path, date_pattern) if date_pattern else date
        frame = control_totals_from_trailer(path, fmt, day, segment, encoding)
        key = (frame.iloc[0]["txn_date"], frame.iloc[0]["channel"])
        if key in seen:
            raise ValueError(f"{seen[key]} and {path} are both for {key[0]}, segment {key[1]!r}")
        seen[key] = path
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def read_totals_file(path: str) -> pd.DataFrame:
    """Read a control-totals file written by `totals` (CSV, TSV, Parquet or JSON Lines), for --compare-to."""
    con = duckdb.connect()
    try:
        df = con.execute(f"select * from {_reader_for(path)}(?)", [path]).df()
    finally:
        con.close()
    df["txn_date"] = pd.to_datetime(df["txn_date"]).dt.date
    return df


def _amounts_agree(trailer_amount, computed_amount) -> bool:
    """True when two amounts are the same total, allowing for float noise.

    Money summed as doubles drifts in the last bits: the rows ``0.10`` and ``0.20`` add up to
    ``0.30000000000000004``, which is not equal to the ``0.30`` a trailer states, so a plain ``!=``
    reported a disagreement on a delivery that was exactly right. The tolerance is float noise for a
    total of any size and stays far below a cent, so a real difference is still reported.
    """
    if pd.isna(trailer_amount) or pd.isna(computed_amount):
        return False
    return math.isclose(float(trailer_amount), float(computed_amount), rel_tol=1e-12, abs_tol=1e-6)


def compare_trailer_to_computed(trailer: pd.DataFrame, computed: pd.DataFrame) -> pd.DataFrame:
    """Rows where the trailer's totals and the totals computed from the raw table disagree.

    A disagreement here is an incident in its own right (issue #86): the sender's own trailer and
    DataRanger's own count of the landed rows don't match, independently of anything patrol checks
    against the warehouse. Returns an empty frame when every matched (date, segment) agrees.

    The two sides need not be at the same granularity. A trailer row for the whole day (``'*'``)
    already accounts for every segment of that day, and the computed whole-day row is the sum of the
    computed segment rows, so a computed row that only exists because it was summed the other way is
    covered rather than a disagreement. ``totals --facts-file`` writes both kinds, so without this
    every delivery whose trailer was right still failed. A date the trailer never mentions, or a
    segment it claims that the computed totals have nothing for, is still reported.
    """
    merged = trailer.merge(computed, on=["txn_date", "channel"], how="outer", suffixes=("_trailer", "_computed"),
                           indicator=True)
    channel = merged["channel"].astype(str)
    whole_day = set(trailer.loc[trailer["channel"].astype(str) == TOTAL, "txn_date"])
    by_segment = set(trailer.loc[trailer["channel"].astype(str) != TOTAL, "txn_date"])
    only_computed = merged["_merge"] == "right_only"
    covered = (
        (only_computed & (channel != TOTAL) & merged["txn_date"].isin(whole_day))
        | (only_computed & (channel == TOTAL) & merged["txn_date"].isin(by_segment))
    )
    mismatched = merged[(merged["_merge"] != "both") & ~covered]
    both = merged[merged["_merge"] == "both"]
    disagree = both[[n_t != n_c or not _amounts_agree(a_t, a_c)
                     for n_t, n_c, a_t, a_c in zip(both["n_trailer"], both["n_computed"],
                                                   both["amount_trailer"], both["amount_computed"])]]
    out = pd.concat([mismatched, disagree], ignore_index=True).drop(columns=["_merge"])
    return out.sort_values(["txn_date", "channel"], ignore_index=True)


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _relation(con: duckdb.DuckDBPyConnection, table: str | None, path: str | None,
              sheet: str | None = None) -> str:
    if table:
        return _quoted(table)
    if sheet is not None and path and not is_workbook(path):
        raise ValueError(f"--sheet {sheet!r} names a worksheet, but {path!r} is not an .xlsx workbook")
    if path and is_workbook(path):  # no DuckDB reader for a workbook: read it and register it
        con.register("dataranger_facts", read_sheet(path, sheet))
        return _quoted("dataranger_facts")
    return f"{_reader_for(path)}({_literal(path)})"


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


EXTRAS = ("hash_total", "min_max")


def control_totals(con: duckdb.DuckDBPyConnection, relation: str, date: str, segment: str, amount: str,
                   key: str | None = None, min_max: bool = False,
                   distinct: tuple[str, ...] | list[str] = ()) -> pd.DataFrame:
    """Per-day (segment ``*``) and per-segment rows of ``n`` and ``amount`` for *relation*.

    With *key* (the primary key column), the whole-day row also carries a ``hash_total``: the sum of a
    stable hash of each row's key and amount. Counts and sums alone cannot tell two errors that cancel
    inside a day from a correct day; the hash total can, so a fix that only lines up the sums is no
    longer enough to be applied.

    The date column is cast to DATE, so a timestamp counts toward its calendar day. Rows with no date
    can't be placed on a day and raise ValueError.

    Two more optional measures go on the whole-day row, the ones `patrol` reads when the control totals
    carry them: *min_max* adds ``min_amount`` and ``max_amount`` (the smallest and largest amount of the
    day), and each column in *distinct* adds ``distinct_<column>`` (its distinct count for the day). Without
    them the output is exactly as before. Rows with no segment count toward the day's ``*`` row
    only, because there is no segment to put them under.
    """
    columns = con.execute(f"select * from {relation} limit 0").df().columns.tolist()
    wanted = [(date, "--date"), (segment, "--segment"), (amount, "--amount")] + ([(key, "--key")] if key else []) \
        + [(name, "--distinct") for name in distinct]
    missing = [f"{name!r} ({flag})" for name, flag in wanted if name not in columns]
    if missing:
        raise ValueError(f"the source table has no column {', '.join(missing)}; columns are: {', '.join(map(str, columns))}")
    d, s, a = _ident(date), _ident(segment), _ident(amount)
    undated = con.execute(f"select count(*) from {relation} where {d} is null").fetchone()[0]
    if undated:
        raise ValueError(f"{undated} row(s) have no {date}, so they can't be counted toward a day")
    star = con.execute(f"select count(*) from {relation} where cast({s} as varchar) = ?", [TOTAL]).fetchone()[0]
    if star:
        raise ValueError(f"{star} row(s) have {segment} {TOTAL!r}, which the control totals use for the whole day")
    out = con.execute(f"""
        select cast({d} as date) as {d},
               case when grouping({s}) = 1 then '{TOTAL}' else cast({s} as varchar) end as {s},
               count(*) as n,
               sum({a}) as amount
        from {relation}
        group by grouping sets ((cast({d} as date)), (cast({d} as date), {s}))
        having grouping({s}) = 1 or {s} is not null
        order by 1, grouping({s}) desc, 2
    """).df()
    # pandas reads DATE as a timestamp; keep calendar dates so the written totals stay DATE / YYYY-MM-DD.
    out[date] = pd.to_datetime(out[date]).dt.date
    if key:
        from .repair.verify import hash_total
        rows = con.execute(f"select cast({d} as date) as day, cast({_ident(key)} as varchar) as k, "
                           f"cast({a} as double) as v from {relation}").df()
        day_hash = {pd.Timestamp(day).date(): hash_total(g, "k", "v") for day, g in rows.groupby("day")}
        out["hash_total"] = [day_hash[day] if seg == TOTAL else float("nan") for day, seg in zip(out[date], out[segment])]
    if min_max or distinct:
        measures = ["min(cast({a} as double)) as min_amount, max(cast({a} as double)) as max_amount".format(a=a)] if min_max else []
        measures += [f"count(distinct {_ident(name)}) as {_ident('distinct_' + name)}" for name in distinct]
        per_day = con.execute(f"select cast({d} as date) as day, {', '.join(measures)} from {relation} group by 1").df()
        per_day["day"] = pd.to_datetime(per_day["day"]).dt.date
        per_day = per_day.set_index("day")
        for column in per_day.columns:
            out[column] = [float(per_day.at[day, column]) if seg == TOTAL else float("nan")
                           for day, seg in zip(out[date], out[segment])]
    return out


def build(*, db: str | None = None, table: str | None = None, facts_file: str | None = None,
          date: str = "txn_date", segment: str = "channel", amount: str = "amount",
          key: str | None = None, min_max: bool = False,
          distinct: tuple[str, ...] | list[str] = (), sheet: str | None = None,
          snowflake: str | None = None, days: int | None = None) -> pd.DataFrame:
    """Read the source table (a DuckDB table, a Snowflake table, a CSV/Parquet file or a workbook)
    and return its control totals."""
    if snowflake is not None:
        from .connectors.snowflake import totals_from_snowflake
        return totals_from_snowflake(table, date=date, segment=segment, amount=amount,
                                     days=days, connection=snowflake or None)
    if days is not None:
        raise ValueError("--days is only supported with --snowflake")
    con = duckdb.connect(db, read_only=True) if db else duckdb.connect()
    try:
        return control_totals(con, _relation(con, table if db else None, facts_file, sheet), date, segment, amount,
                              key, min_max, distinct)
    finally:
        con.close()


def _table_key(con: duckdb.DuckDBPyConnection, name: str) -> tuple[str, ...]:
    """*name* as (database, schema, table), lowercased, filling in the current database and schema."""
    parts = [part.lower() for part in name.split(".")]
    if len(parts) < 3:
        database, schema = con.execute("select current_database(), current_schema()").fetchone()
        parts = [database.lower(), schema.lower()][: 3 - len(parts)] + parts
    return tuple(parts)


def write_table(db: str, out_table: str, totals: pd.DataFrame, source_table: str | None = None) -> None:
    """Create or replace *out_table* in the DuckDB database with *totals*.

    An existing table is replaced only if it has the control-totals columns, so a mistyped name can't
    overwrite a fact table. *out_table* may never be *source_table*, even when the source happens to have
    the same columns as the totals.
    """
    con = duckdb.connect(db)
    try:
        if source_table and _table_key(con, out_table) == _table_key(con, source_table):
            raise ValueError(f"{out_table} is the --table the totals are read from; choose another --out-table")
        try:
            existing = con.execute(f"select * from {_quoted(out_table)} limit 0").df().columns.tolist()
        except duckdb.CatalogException:
            existing = None
        if existing is not None and existing != totals.columns.tolist():
            raise ValueError(f"{out_table} already exists and isn't a control-totals table (columns: "
                             f"{', '.join(map(str, existing))}); choose another --out-table")
        parts = out_table.split(".")
        if len(parts) > 1:
            con.execute(f"create schema if not exists {_quoted('.'.join(parts[:-1]))}")
        con.register("dataranger_totals", totals)
        con.execute(f"create or replace table {_quoted(out_table)} as select * from dataranger_totals")
    finally:
        con.close()


OUTPUT_FORMATS = {".csv": "(format csv, header true)", ".tsv": "(format csv, header true, delimiter '\t')",
                  ".parquet": "(format parquet)", ".pq": "(format parquet)",
                  # DuckDB's JSON writer puts one object per line, which read_ndjson_auto reads back.
                  ".jsonl": "(format json)", ".ndjson": "(format json)"}


def check_output_path(path: str) -> None:
    """Raise ValueError unless *path* ends in an extension `write_file` can write."""
    if Path(path).suffix.lower() not in OUTPUT_FORMATS:
        raise ValueError(f"unsupported output type for {path!r}: expected .csv, .tsv, .parquet, .pq, .jsonl or .ndjson")


def write_file(path: str, totals: pd.DataFrame) -> None:
    """Write *totals* as CSV, TSV, Parquet or JSON Lines, following the extension."""
    check_output_path(path)
    con = duckdb.connect()
    try:
        con.register("dataranger_totals", totals)
        con.execute(f"copy dataranger_totals to {_literal(path)} {OUTPUT_FORMATS[Path(path).suffix.lower()]}")
    finally:
        con.close()
