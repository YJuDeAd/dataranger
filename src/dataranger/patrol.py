"""Run the patrol loop on your own data.

Inputs: a DuckDB database (or CSV) with a fact table partitioned by date, a reference table, and
the source's control totals (manifest). Column names are mapped to DataRanger's internal ones.
Outputs, all next to each other in an output folder:
  * fixed partitions written as a NEW table version (the input is never modified)
  * audit.jsonl, one line per incident with evidence and decision
  * dashboard.html, the morning report: what broke, what was fixed, what needs a person
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from ._file_formats import INPUT_FORMATS
from .bench.inject import Case
from .bench.tables import Instance
from .connectors import sql
from .repair import fixes as F
from .repair.agent import run
from .repair.gate import select

# Threshold calibrated on the DQ-Repair benchmark for alpha = 1% (per-channel control totals).
# Recalibrate on your own labeled decisions with `dataranger calibrate` as soon as you have them.
DEFAULT_LAMBDA = 0.0135

INTERNAL = ("txn_id", "customer_id", "txn_date", "channel", "category", "amount")


@dataclass
class Mapping:
    key: str = "txn_id"
    reference: str = "customer_id"
    date: str = "txn_date"
    segment: str = "channel"
    category: str | None = "category"
    amount: str = "amount"
    ref_key: str = "customer_id"

    def _require_columns(self, df: pd.DataFrame, required: list[tuple[str, str]], table_label: str) -> None:
        """Raise SystemExit if any mapped column is missing from *df*."""
        missing = [(name, flag) for name, flag in required if name not in df.columns]
        if not missing:
            return
        names = ", ".join(repr(n) for n, _ in missing)
        flags = ", ".join(f for _, f in missing)
        available = ", ".join(map(str, df.columns.tolist()))
        raise SystemExit(
            f"{table_label} has no column {names} ({flags}); columns are: {available}"
        )

    def validate_facts(self, df: pd.DataFrame) -> None:
        required = [
            (self.key, "--key"),
            (self.reference, "--reference"),
            (self.date, "--date"),
            (self.segment, "--segment"),
            (self.amount, "--amount"),
        ]
        if self.category:
            required.append((self.category, "--category"))
        self._require_columns(df, required, "facts table")

    def validate_refs(self, df: pd.DataFrame) -> None:
        self._require_columns(df, [(self.ref_key, "--ref-key")], "reference table")

    def validate_manifest(self, df: pd.DataFrame) -> None:
        required = [
            (self.date, "--date"),
            (self.segment, "--segment"),
            ("n", "n"),
            ("amount", "--amount / amount"),
        ]
        self._require_columns(df, required, "control totals (manifest)")

    def to_internal(self, df: pd.DataFrame) -> pd.DataFrame:
        self.validate_facts(df)
        m = {self.key: "txn_id", self.reference: "customer_id", self.date: "txn_date",
             self.segment: "channel", self.amount: "amount"}
        if self.category:
            m[self.category] = "category"
        out = df.rename(columns=m)
        if "category" not in out:
            out["category"] = "all"
        out["txn_date"] = pd.to_datetime(out["txn_date"]).dt.date
        return out[list(INTERNAL)]

    def totals_to_internal(self, manifest: pd.DataFrame) -> pd.DataFrame:
        """Control totals with DataRanger's internal names. A `distinct_<column>` measure names one of the
        user's columns (distinct_cust_id for --reference cust_id), so it is renamed along with them; left
        as it was, it would match no column and be skipped without a word."""
        self.validate_manifest(manifest)
        internal = {self.key: "txn_id", self.reference: "customer_id", self.segment: "channel"}
        if self.category:
            internal[self.category] = "category"
        internal = {str(k).lower(): v for k, v in internal.items()}
        names = {self.date: "txn_date", self.segment: "channel"}
        for c in manifest.columns:
            low = str(c).lower()
            if low.startswith("distinct_"):
                names[c] = "distinct_" + internal.get(low[len("distinct_"):], low[len("distinct_"):])
        man = manifest.rename(columns=names).copy()
        man["txn_date"] = pd.to_datetime(man["txn_date"]).dt.date
        return man

    def to_user(self, df: pd.DataFrame) -> pd.DataFrame:
        m = {"txn_id": self.key, "customer_id": self.reference, "txn_date": self.date,
             "channel": self.segment, "amount": self.amount}
        if self.category:
            m["category"] = self.category
        else:
            df = df.drop(columns=["category"])
        return df.rename(columns=m)


@dataclass
class PatrolResult:
    incidents: list[dict] = field(default_factory=list)
    fixed_table: pd.DataFrame | None = None
    days: list = field(default_factory=list)
    lam: float = DEFAULT_LAMBDA
    rows: int = 0


def patrol(facts: pd.DataFrame, refs: pd.DataFrame, manifest: pd.DataFrame, mapping: Mapping,
           lam: float = DEFAULT_LAMBDA, source_facts: pd.DataFrame | None = None, retention_days: int = 14,
           lateness_days: int = 0, detect_ties: bool = True, restrictions: list | None = None,
           table: str | None = None) -> PatrolResult:
    """Detect, propose, verify and gate. `manifest` has columns date, segment ('*' for the total), n, amount.

    `lateness_days` (issue #85): a day that is short of its control totals stays "still open" -- neither
    auto-fixed nor escalated -- for this many days after it occurs, instead of being reported as an
    incident; see `repair.agent.run`. `detect_ties` (issue #91): escalate when two or more candidate
    fixes reconcile equally well but leave different data, instead of silently picking one; see
    `repair.gate.select`. `restrictions` (issue #125): a team's own rules for when a proven fix must still
    go to a person; they can only turn an automatic fix into an escalation. `table` is the table's name, for
    restrictions that name one."""
    mapping.validate_facts(facts)
    mapping.validate_refs(refs)
    mapping.validate_manifest(manifest)
    t = mapping.to_internal(facts)
    cust = refs.rename(columns={mapping.ref_key: "customer_id"})[["customer_id"]]
    man = mapping.totals_to_internal(manifest)
    days = sorted(pd.date_range(min(t["txn_date"]), max(t["txn_date"])).date)
    src = mapping.to_internal(source_facts) if source_facts is not None else t.iloc[:0]
    inst = Instance(seed=0, size="user", days=days, customers=cust, source_txn=src)
    case = Case(instance=inst, source={"transactions": src, "customers": cust},
                warehouse={"transactions": t, "customers": cust}, issues=[], manifest=man)
    recs = run(case, retention_days=retention_days if source_facts is not None else -10**6,
              lateness_days=lateness_days)
    fixed = t.copy()
    for r in recs:
        if r.get("late_open"):
            r["decision"] = "still open"
            r["chosen"] = None
            continue
        r["decision"] = "escalate"
        if r["table_level"]:
            continue
        c = select(r, detect_ties=detect_ties)
        if c and not c.get("ambiguous_tie") and c["tier"] == "auto" and c["residual"] <= lam:
            r["decision"] = "no action needed" if c["action"] == "none" else "auto-fixed"
            r["applied"] = c["fix"]
            if c["action"] != "none":
                d = pd.Timestamp(r["partition"]).date()
                part = fixed[fixed["txn_date"] == d]
                sp = src[src["txn_date"] == d] if len(src) else None
                fx = _parse(c["fix"])
                new = F.apply(fx, part, sp, cust)
                held = _restricted(restrictions, table, d, r, part, new)
                if held is not None:  # the fix is proven, but the team's own rule says a person decides
                    r["decision"] = "escalate"
                    r.pop("applied", None)
                    r["restricted_by"] = {"restriction": held.number, "rule": held.describe()}
                else:
                    fixed = pd.concat([fixed[fixed["txn_date"] != d], new], ignore_index=True)
        r["chosen"] = c
    return PatrolResult(recs, mapping.to_user(fixed.sort_values(["txn_date", "txn_id"], ignore_index=True)),
                        days=[d.isoformat() for d in days], lam=lam, rows=len(t))


def _restricted(restrictions, table, day, rec, before: pd.DataFrame, after: pd.DataFrame):
    """The first restriction that stops this proven fix from running on its own, or None."""
    if not restrictions:
        return None
    from .restrictions import first_that_applies
    b, a = before.drop_duplicates("txn_id"), after.drop_duplicates("txn_id")
    both = b.merge(a, on="txn_id", suffixes=("_b", "_a"))
    repriced = int((both["amount_b"].round(6) != both["amount_a"].round(6)).sum())
    return first_that_applies(
        restrictions, table=table, day=day, detectors=rec.get("detectors") or [],
        rows_changed=abs(len(before) - len(after)) + repriced,
        amount_changed=float(after["amount"].sum()) - float(before["amount"].sum()))


def _parse(s: str) -> F.Fix:
    action, _, args = s.partition("(")
    params = {}
    for kv in filter(None, args.rstrip(")").split(", ")):
        k, v = kv.split("=", 1)
        try:
            params[k] = float(v) if k in ("factor", "share") else (int(v) if k == "to" else v)
        except ValueError:
            params[k] = v
    return F.make(action, **params)


def write_outputs(res: PatrolResult, out: Path, title: str = "DataRanger patrol report", table: str = "transactions",
                  metadata_report=None) -> None:
    from .report import render
    out.mkdir(parents=True, exist_ok=True)
    if metadata_report is not None:
        pd.DataFrame(metadata_report.to_rows()).to_csv(out / "metadata.csv", index=False)
    with open(out / "audit.jsonl", "w", encoding="utf-8") as f:
        for r in res.incidents:
            clean = lambda c: {k: v for k, v in c.items() if k != "correct"} if c else c  # drop benchmark-only truth
            rec = {k: v for k, v in r.items() if k not in ("candidates", "kinds", "chosen")}
            rec |= {"chosen": clean(r.get("chosen")), "candidates": [clean(c) for c in r["candidates"]]}
            f.write(json.dumps(rec, default=str) + "\n")
    rows = []
    for r in res.incidents:
        chosen = r.get("chosen") or {}
        partition = "(whole table)" if r.get("table_level") else r.get("partition")
        rows.append({"partition": partition, "problems": "; ".join(r.get("detectors") or []),
                     "decision": r["decision"], "action": chosen.get("action"),
                     "tier": chosen.get("tier"), "residual": chosen.get("residual")})
    columns = ["partition", "problems", "decision", "action", "tier", "residual"]
    if any("runbooks" in r for r in res.incidents):  # only when the patrol ran with --runbooks
        from .runbooks import label
        for row, r in zip(rows, res.incidents):
            row["runbook"] = label(r["runbooks"][0]) if r.get("runbooks") else None
        columns.append("runbook")
    pd.DataFrame(rows, columns=columns).to_csv(out / "incidents.csv", index=False)
    if res.fixed_table is not None:
        res.fixed_table.to_csv(out / "fixed_version.csv", index=False)
    meta = {"table": table, "days": res.days, "lambda": res.lam, "rows": res.rows, "alpha": 0.01}
    if metadata_report is not None:
        meta["metadata"] = metadata_report.to_dict()
    (out / "dashboard.html").write_text(render(res.incidents, title, run_date=date.today().isoformat(), meta=meta), encoding="utf-8")


def _quoted(name: str) -> str:
    """Quote each dot-separated part of a table name, so `gold.payments` reads as
    schema `gold` table `payments` instead of one identifier."""
    return ".".join('"' + part.replace('"', '""') + '"' for part in name.split("."))


def _quoted_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _is_pushdown_date_type(col_type: str) -> bool:
    t = col_type.upper()
    return t in ("DATE", "TIMESTAMP", "TIMESTAMPTZ") or t.startswith(("TIMESTAMP ", "TIMESTAMP_"))


def _can_pushdown(
    con: duckdb.DuckDBPyConnection,
    sources: list[tuple[str, list]],
    date_col: str,
) -> bool:
    """True only when every source has *date_col* with a native DATE or TIMESTAMP type."""
    for source_sql, params in sources:
        desc = con.execute(f"select * from {source_sql} limit 0", params).description
        cols = {d[0]: str(d[1]).upper() for d in desc}
        col_type = cols.get(date_col)
        if col_type is None or not _is_pushdown_date_type(col_type):
            return False
    return True


def _read_source(
    con: duckdb.DuckDBPyConnection,
    source_sql: str,
    params: list,
    date_col: str,
    since: date | None,
) -> pd.DataFrame:
    if since is not None:
        return con.execute(f"select * from {source_sql} where {_quoted_ident(date_col)} >= ?", [*params, since]).df()
    return con.execute(f"select * from {source_sql}", params).df()


def from_duckdb(
    db: str,
    table: str,
    ref_table: str,
    manifest_table: str,
    days: int | None = None,
    date_col: str = "txn_date",
    today: date | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    since = sql.cutoff(days, today)
    con = duckdb.connect(db, read_only=True)
    try:
        facts_sql, man_sql = _quoted(table), _quoted(manifest_table)
        push = since if (since is not None and _can_pushdown(con, [(facts_sql, []), (man_sql, [])], date_col)) else None
        return (
            _read_source(con, facts_sql, [], date_col, push),
            con.execute(f"select * from {_quoted(ref_table)}").df(),
            _read_source(con, man_sql, [], date_col, push),
        )
    finally:
        con.close()


def _reader_for(path: str) -> str:
    """The DuckDB reader for *path*, picked from its extension.

    DuckDB reads gzip and Zstandard directly. Strip one compression suffix
    only to choose the reader; DuckDB still receives the original path.
    """
    name = Path(path)
    compressed = name.suffix.lower() in (".gz", ".zst")
    suffix = Path(name.stem).suffix.lower() if compressed else name.suffix.lower()
    if suffix in (".csv", ".tsv"):
        return "read_csv_auto"
    if suffix in (".jsonl", ".ndjson"):
        return "read_ndjson_auto"
    if suffix in (".parquet", ".pq") and not compressed:
        return "read_parquet"
    raise ValueError(f"unsupported file type for {path!r}: expected {INPUT_FORMATS}")


def from_files(
    facts: str,
    refs: str,
    manifest: str,
    days: int | None = None,
    date_col: str = "txn_date",
    today: date | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Read facts, refs and manifest straight from CSV, Parquet or JSON Lines files.

    Mirrors from_duckdb for people who export a few files before they have a
    database to point at. The reader follows the extension: .csv/.tsv go through
    DuckDB's ``read_csv_auto``, .parquet/.pq through ``read_parquet``, and
    .jsonl/.ndjson through ``read_ndjson_auto``. CSV, TSV and JSON Lines files
    can also end in .gz or .zst (for example payments.csv.zst).
    """
    since = sql.cutoff(days, today)
    con = duckdb.connect()
    try:
        facts_sql, refs_sql, man_sql = (f"{_reader_for(p)}(?)" for p in (facts, refs, manifest))
        push = (
            since
            if (since is not None and _can_pushdown(con, [(facts_sql, [facts]), (man_sql, [manifest])], date_col))
            else None
        )
        return (
            _read_source(con, facts_sql, [facts], date_col, push),
            con.execute(f"select * from {refs_sql}", [refs]).df(),
            _read_source(con, man_sql, [manifest], date_col, push),
        )
    finally:
        con.close()
