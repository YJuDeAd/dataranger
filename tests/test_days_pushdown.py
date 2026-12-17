from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import duckdb
import pandas as pd
import pytest

import dataranger.patrol as patrol_mod
from dataranger.bench import generate, inject
from dataranger.cli import main
from dataranger.connectors import sql
from dataranger.patrol import Mapping, from_duckdb, from_files, patrol


def _make_recent_case(seed: int = 7, n_days: int = 40):
    start = date.today() - timedelta(days=n_days - 1)
    return inject(generate(seed, "small", start=start, n_days=n_days))


def _write_duckdb(db_path: Path, facts: pd.DataFrame, refs: pd.DataFrame, manifest: pd.DataFrame) -> None:
    con = duckdb.connect(str(db_path))
    try:
        con.register("f", facts)
        con.register("r", refs)
        con.register("m", manifest)
        con.execute("create table facts as select * from f")
        con.execute("create table customers as select * from r")
        con.execute("create table manifest as select * from m")
    finally:
        con.close()


def _write_file(df: pd.DataFrame, path: Path, fmt: str) -> None:
    if fmt == "csv":
        df.to_csv(path, index=False)
    elif fmt == "tsv":
        df.to_csv(path, sep="\t", index=False)
    elif fmt == "jsonl":
        df.to_json(path, orient="records", lines=True, date_format="iso")
    elif fmt == "parquet":
        con = duckdb.connect()
        try:
            con.register("df", df)
            con.execute(f"copy df to '{path.as_posix()}' (format parquet)")
        finally:
            con.close()
    else:
        raise ValueError(fmt)


def test_from_duckdb_pushes_days_cutoff_down(tmp_path):
    case = _make_recent_case(seed=11, n_days=40)
    db = tmp_path / "w.duckdb"
    _write_duckdb(db, case.warehouse["transactions"], case.warehouse["customers"], case.manifest)

    since = sql.cutoff(7)
    facts, refs, man = from_duckdb(str(db), "facts", "customers", "manifest", days=7, date_col="txn_date")

    assert len(facts) < len(case.warehouse["transactions"])
    assert pd.to_datetime(facts["txn_date"]).dt.date.min() >= since
    assert len(man) < len(case.manifest)
    assert pd.to_datetime(man["txn_date"]).dt.date.min() >= since
    assert len(refs) == len(case.warehouse["customers"])


def test_cli_patrol_db_days_pushes_filter_before_post_filter(tmp_path, monkeypatch):
    case = _make_recent_case(seed=12, n_days=40)
    db = tmp_path / "w.duckdb"
    _write_duckdb(db, case.warehouse["transactions"], case.warehouse["customers"], case.manifest)

    seen_after_load = {}
    orig_from_duckdb = patrol_mod.from_duckdb

    def spy_from_duckdb(*args, **kwargs):
        facts, refs, man = orig_from_duckdb(*args, **kwargs)
        seen_after_load["facts_len"] = len(facts)
        seen_after_load["man_len"] = len(man)
        return facts, refs, man

    monkeypatch.setattr(patrol_mod, "from_duckdb", spy_from_duckdb)

    out = tmp_path / "out"
    rc = main([
        "patrol", "--db", str(db), "--table", "facts", "--ref-table", "customers",
        "--manifest-table", "manifest", "--category", "category", "--days", "7",
        "--skip-metadata-check", "--out", str(out),
    ])
    assert rc == 0
    since = sql.cutoff(7)
    expected_facts = case.warehouse["transactions"][
        pd.to_datetime(case.warehouse["transactions"]["txn_date"]).dt.date >= since
    ]
    expected_man = case.manifest[pd.to_datetime(case.manifest["txn_date"]).dt.date >= since]
    assert seen_after_load["facts_len"] == len(expected_facts)
    assert seen_after_load["man_len"] == len(expected_man)


@pytest.mark.parametrize("fmt", ["csv", "tsv", "parquet", "jsonl"])
def test_from_files_and_cli_push_days_cutoff_for_all_formats(tmp_path, monkeypatch, fmt):
    case = _make_recent_case(seed=12, n_days=40)
    f_path = tmp_path / f"facts.{fmt}"
    r_path = tmp_path / f"refs.{fmt}"
    m_path = tmp_path / f"manifest.{fmt}"
    _write_file(case.warehouse["transactions"], f_path, fmt)
    _write_file(case.warehouse["customers"], r_path, fmt)
    _write_file(case.manifest, m_path, fmt)

    since = sql.cutoff(7)
    facts, refs, man = from_files(str(f_path), str(r_path), str(m_path), days=7, date_col="txn_date")
    assert len(facts) < len(case.warehouse["transactions"])
    assert pd.to_datetime(facts["txn_date"]).dt.date.min() >= since
    assert len(man) < len(case.manifest)
    assert pd.to_datetime(man["txn_date"]).dt.date.min() >= since
    assert len(refs) == len(case.warehouse["customers"])

    seen = {}
    orig_from_files = patrol_mod.from_files

    def spy_from_files(*args, **kwargs):
        f_df, r_df, m_df = orig_from_files(*args, **kwargs)
        seen["facts_len"] = len(f_df)
        seen["man_len"] = len(m_df)
        return f_df, r_df, m_df

    monkeypatch.setattr(patrol_mod, "from_files", spy_from_files)
    rc = main([
        "patrol", "--facts-file", str(f_path), "--ref-file", str(r_path),
        "--manifest-file", str(m_path), "--category", "category", "--days", "7",
        "--out", str(tmp_path / f"out_{fmt}"),
    ])
    assert rc == 0
    assert seen["facts_len"] == len(facts)
    assert seen["man_len"] == len(man)


@pytest.mark.parametrize("days", [7, 14, 30])
def test_pushdown_matches_post_load_filtering_on_demo_data(tmp_path, days):
    case = _make_recent_case(seed=7, n_days=40)
    db = tmp_path / "demo.duckdb"
    _write_duckdb(db, case.warehouse["transactions"], case.warehouse["customers"], case.manifest)

    mp = Mapping()
    full_facts, full_refs, full_man = from_duckdb(str(db), "facts", "customers", "manifest")
    post_facts, post_man = sql.filter_days(full_facts, full_man, mp, days)
    expected = patrol(post_facts, full_refs, post_man, mp, table="facts")

    push_facts, push_refs, push_man = from_duckdb(str(db), "facts", "customers", "manifest", days=days, date_col=mp.date)
    actual = patrol(push_facts, push_refs, push_man, mp, table="facts")

    assert actual.days == expected.days
    assert actual.rows == expected.rows
    assert len(actual.incidents) == len(expected.incidents)
    for inc_a, inc_e in zip(actual.incidents, expected.incidents):
        assert inc_a["partition"] == inc_e["partition"]
        assert inc_a["decision"] == inc_e["decision"]
        assert inc_a.get("detectors") == inc_e.get("detectors")
        assert inc_a.get("applied") == inc_e.get("applied")
        assert inc_a.get("chosen") == inc_e.get("chosen")
    pd.testing.assert_frame_equal(actual.fixed_table, expected.fixed_table)


def test_missing_date_column_skips_pushdown_cleanly(tmp_path):
    no_date = pd.DataFrame({"txn_id": [1, 2], "amount": [10.0, 20.0]})
    refs = pd.DataFrame({"customer_id": [101]})
    man = pd.DataFrame({"channel": ["*"], "n": [2], "amount": [30.0]})

    db = tmp_path / "nodate.duckdb"
    _write_duckdb(db, no_date, refs, man)
    f_db, r_db, m_db = from_duckdb(str(db), "facts", "customers", "manifest", days=7, date_col="txn_date")
    assert len(f_db) == 2 and len(r_db) == 1 and len(m_db) == 1

    f_csv, r_csv, m_csv = tmp_path / "f.csv", tmp_path / "r.csv", tmp_path / "m.csv"
    no_date.to_csv(f_csv, index=False)
    refs.to_csv(r_csv, index=False)
    man.to_csv(m_csv, index=False)
    f_fl, r_fl, m_fl = from_files(str(f_csv), str(r_csv), str(m_csv), days=7, date_col="txn_date")
    assert len(f_fl) == 2 and len(r_fl) == 1 and len(m_fl) == 1


def test_invalid_days_raises_value_error(tmp_path):
    df = pd.DataFrame({"txn_id": [1], "txn_date": [date.today().isoformat()], "amount": [10.0]})
    f_csv = tmp_path / "f.csv"
    df.to_csv(f_csv, index=False)
    with pytest.raises(ValueError, match="days must be 1 or more"):
        from_files(str(f_csv), str(f_csv), str(f_csv), days=0)
