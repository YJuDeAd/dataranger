"""DuckDB scale and cost benchmark for DataRanger (Issue #89).

Runs each configuration in a fresh child subprocess (3 repeats by default) to
measure median wall time (broken down by stage), peak OS RSS memory via psutil,
and OOM/RAM-guard failure thresholds without heap reuse or caching across runs.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import duckdb
import psutil

DEFAULT_RAM_GUARD_GB = 13.5
N_DAYS = 30
SEGMENTS = ("card", "ach", "wire", "p2p", "wallet")
CATEGORIES = ("grocery", "fuel", "travel", "dining", "utilities", "retail", "health")

SWEEP1_SIZES = [1_000_000, 5_000_000, 10_000_000, 50_000_000, 100_000_000, 250_000_000]
SWEEP2_CONFIGS = [
    {"broken_days": 0, "days_flag": None, "label": "0 broken (full 30d)"},
    {"broken_days": 1, "days_flag": None, "label": "1 broken (full 30d)"},
    {"broken_days": 3, "days_flag": None, "label": "3 broken (full 30d)"},
    {"broken_days": 7, "days_flag": None, "label": "7 broken (full 30d)"},
    {"broken_days": 15, "days_flag": None, "label": "15 broken (full 30d)"},
    {"broken_days": 3, "days_flag": 7, "label": "3 broken (--days 7)"},
]


def _broken_day_offsets(k: int) -> list[int]:
    """Deterministic day offsets in [0, N_DAYS - 1], with at least one in the last 7 days when k >= 1."""
    if k <= 0:
        return []
    # Spread across 30 days, always including day 28 (2 days ago) first so --days 7 sees an incident.
    pool = [28, 14, 5, 25, 19, 10, 2, 27, 22, 17, 12, 8, 4, 29, 24, 21, 16, 11, 7, 1]
    if k <= len(pool):
        return sorted(pool[:k])
    return list(range(N_DAYS - k, N_DAYS))


def generate_dataset(db_path: Path, n_rows: int, broken_days: int, seed: int = 42) -> dict:
    """Generate a synthetic payments DuckDB database using vectorized DuckDB SQL."""
    if db_path.exists():
        db_path.unlink()
    end_day = date.today()
    start_day = end_day - timedelta(days=N_DAYS - 1)
    n_customers = max(5_000, min(500_000, n_rows // 20))
    offsets = _broken_day_offsets(broken_days)
    broken_dates = [(start_day + timedelta(days=off)).isoformat() for off in offsets]

    t0 = time.perf_counter()
    con = duckdb.connect(str(db_path))
    try:
        con.execute("SET threads = 4")
        con.execute(
            f"""
            CREATE TABLE customers AS
            SELECT (i + 1)::BIGINT AS customer_id
            FROM range(0, {n_customers}) t(i);
            """
        )
        con.execute(
            f"""
            CREATE TABLE transactions AS
            SELECT
                (i + 1)::BIGINT AS txn_id,
                ((i * 2654435761 + {seed}) % {n_customers} + 1)::BIGINT AS customer_id,
                (DATE '{start_day.isoformat()}' + ((i % {N_DAYS})::INTEGER))::DATE AS txn_date,
                CASE ((i // {N_DAYS}) % 5)
                    WHEN 0 THEN 'card'
                    WHEN 1 THEN 'ach'
                    WHEN 2 THEN 'wire'
                    WHEN 3 THEN 'p2p'
                    ELSE 'wallet'
                END AS channel,
                CASE ((i // ({N_DAYS} * 5)) % 7)
                    WHEN 0 THEN 'grocery'
                    WHEN 1 THEN 'fuel'
                    WHEN 2 THEN 'travel'
                    WHEN 3 THEN 'dining'
                    WHEN 4 THEN 'utilities'
                    WHEN 5 THEN 'retail'
                    ELSE 'health'
                END AS category,
                ROUND(20.0 + ((i * 1103515245 + 12345) % 50000) / 100.0, 2)::DOUBLE AS amount
            FROM range(0, {n_rows}) t(i);
            """
        )
        # Build control_totals from the clean source before injecting defects.
        con.execute(
            """
            CREATE TABLE control_totals AS
            SELECT txn_date, channel, COUNT(*)::BIGINT AS n, ROUND(SUM(amount), 2)::DOUBLE AS amount
            FROM transactions
            GROUP BY txn_date, channel
            UNION ALL
            SELECT txn_date, '*' AS channel, COUNT(*)::BIGINT AS n, ROUND(SUM(amount), 2)::DOUBLE AS amount
            FROM transactions
            GROUP BY txn_date;
            """
        )

        # Inject deterministic defects on the selected broken days.
        for idx, d_str in enumerate(broken_dates):
            if idx % 2 == 0:
                # Scale shift (100x) on channel='card' -> detected as scale_shift, fixed by rescale(0.01, card).
                con.execute(
                    f"""
                    UPDATE transactions
                    SET amount = ROUND(amount * 100.0, 2)
                    WHERE txn_date = DATE '{d_str}' AND channel = 'card';
                    """
                )
            else:
                # Duplicate keys (5% of rows on that day) -> detected as duplicate_keys, fixed by dedupe.
                con.execute(
                    f"""
                    INSERT INTO transactions
                    SELECT txn_id, customer_id, txn_date, channel, category, amount
                    FROM transactions
                    WHERE txn_date = DATE '{d_str}' AND ((txn_id // {N_DAYS}) % 20 = 0);
                    """
                )
        actual_rows = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    finally:
        con.close()

    return {
        "gen_s": round(time.perf_counter() - t0, 3),
        "actual_rows": int(actual_rows),
        "broken_dates": broken_dates,
        "db_bytes": db_path.stat().st_size if db_path.exists() else 0,
    }


def run_worker(db_path: Path, out_dir: Path, days_flag: int | None) -> dict:
    """Execute one isolated DataRanger patrol on `db_path` and print JSON metrics."""
    from dataranger.connectors import sql
    from dataranger.patrol import DEFAULT_LAMBDA, Mapping, from_duckdb, patrol, write_outputs

    mp = Mapping()
    t_start = time.perf_counter()

    # Stage 1: DuckDB full-table read (matches cli.py patrol --db path).
    t0 = time.perf_counter()
    facts, refs, man = from_duckdb(str(db_path), "transactions", "customers", "control_totals")
    load_s = time.perf_counter() - t0

    # Stage 2: In-memory --days filter.
    t0 = time.perf_counter()
    facts, man = sql.filter_days(facts, man, mp, days_flag)
    filter_s = time.perf_counter() - t0
    rows_scanned = int(len(facts))

    # Stage 3: Detect, propose, verify, gate.
    t0 = time.perf_counter()
    res = patrol(facts, refs, man, mp, lam=DEFAULT_LAMBDA, table="transactions")
    patrol_s = time.perf_counter() - t0

    # Stage 4: Write outputs (audit.jsonl, incidents.csv, fixed_version.csv, dashboard.html).
    t0 = time.perf_counter()
    write_outputs(res, out_dir, "DataRanger scale benchmark", table="transactions")
    write_s = time.perf_counter() - t0

    total_s = time.perf_counter() - t_start

    auto_fixed = sum(1 for r in res.incidents if r.get("decision") == "auto-fixed")
    no_action = sum(1 for r in res.incidents if r.get("decision") == "no action needed")
    escalated = sum(1 for r in res.incidents if r.get("decision") == "escalate")

    proc = psutil.Process()
    mem = proc.memory_info()
    peak_bytes = getattr(mem, "peak_wset", mem.rss)

    return {
        "status": "OK",
        "rows_scanned": rows_scanned,
        "load_s": round(load_s, 3),
        "filter_s": round(filter_s, 3),
        "patrol_s": round(patrol_s, 3),
        "write_s": round(write_s, 3),
        "total_s": round(total_s, 3),
        "peak_rss_mb": round(peak_bytes / (1024 ** 2), 1),
        "incidents": len(res.incidents),
        "auto_fixed": auto_fixed,
        "no_action": no_action,
        "escalated": escalated,
    }


def run_isolated_patrol(db_path: Path, days_flag: int | None, ram_guard_gb: float) -> dict:
    """Spawn a fresh child subprocess for one patrol run and monitor its OS RSS."""
    out_dir = Path(tempfile.mkdtemp(prefix="dr_scale_out_"))
    cmd = [sys.executable, str(Path(__file__).resolve()), "--worker", "--db", str(db_path), "--out", str(out_dir)]
    if days_flag is not None:
        cmd.extend(["--days", str(days_flag)])

    ram_guard_bytes = int(ram_guard_gb * (1024 ** 3))
    peak_rss_bytes = 0
    peak_commit_bytes = 0
    killed_for_ram = False
    kill_reason = ""

    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ps_proc = psutil.Process(proc.pid)

    try:
        while proc.poll() is None:
            try:
                procs = [ps_proc] + ps_proc.children(recursive=True)
                rss = 0
                wset = 0
                commit = 0
                for p in procs:
                    try:
                        mem = p.memory_info()
                        rss += mem.rss
                        wset += getattr(mem, "peak_wset", mem.rss)
                        commit += max(getattr(mem, "vms", 0), getattr(mem, "private", 0), getattr(mem, "peak_pagefile", 0))
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                peak_rss_bytes = max(peak_rss_bytes, rss, wset)
                peak_commit_bytes = max(peak_commit_bytes, commit)
                if rss > ram_guard_bytes or commit > ram_guard_bytes:
                    killed_for_ram = True
                    kill_reason = "RSS" if rss > ram_guard_bytes else "commit/VMS"
                    for child in ps_proc.children(recursive=True):
                        try:
                            child.kill()
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            pass
                    proc.kill()
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            time.sleep(0.025)
        stdout, stderr = proc.communicate(timeout=30)
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)

    wall_s = round(time.perf_counter() - t0, 3)

    if killed_for_ram:
        return {
            "status": f"OOM ({kill_reason} guard > {ram_guard_gb:.1f} GB)",
            "total_s": wall_s,
            "peak_rss_mb": round(peak_rss_bytes / (1024 ** 2), 1),
            "peak_commit_mb": round(peak_commit_bytes / (1024 ** 2), 1),
        }

    if proc.returncode != 0:
        err_tail = (stderr or stdout or "").strip().splitlines()[-3:]
        err_msg = " | ".join(err_tail)
        is_oom = any(k in err_msg.lower() for k in ("memoryerror", "out of memory", "unable to allocate"))
        return {
            "status": f"OOM ({err_msg[:80]})" if is_oom else f"Failed (rc={proc.returncode}: {err_msg[:80]})",
            "total_s": wall_s,
            "peak_rss_mb": round(peak_rss_bytes / (1024 ** 2), 1),
            "peak_commit_mb": round(peak_commit_bytes / (1024 ** 2), 1),
        }

    for line in reversed(stdout.strip().splitlines()):
        if line.startswith("{"):
            data = json.loads(line)
            data["peak_rss_mb"] = max(data.get("peak_rss_mb", 0.0), round(peak_rss_bytes / (1024 ** 2), 1))
            data["peak_commit_mb"] = round(peak_commit_bytes / (1024 ** 2), 1)
            return data

    return {
        "status": "Failed (no JSON output)",
        "total_s": wall_s,
        "peak_rss_mb": round(peak_rss_bytes / (1024 ** 2), 1),
        "peak_commit_mb": round(peak_commit_bytes / (1024 ** 2), 1),
    }


def _median_or_none(values: list[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def run_config(n_rows: int, broken_days: int, days_flag: int | None, repeats: int, ram_guard_gb: float, label: str) -> dict:
    """Generate data once for a config, run `repeats` isolated patrols, and compute medians."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="dr_scale_db_"))
    db_path = tmp_dir / "warehouse.duckdb"
    try:
        gen_info = generate_dataset(db_path, n_rows=n_rows, broken_days=broken_days)
        runs = []
        for r in range(1, repeats + 1):
            print(f"  [{label}] run {r}/{repeats} (rows={gen_info['actual_rows']:,}, broken={broken_days}, days={days_flag})...", flush=True)
            res = run_isolated_patrol(db_path, days_flag=days_flag, ram_guard_gb=ram_guard_gb)
            runs.append(res)
            print(f"    -> {res['status']} | total={res.get('total_s')}s | peak_rss={res.get('peak_rss_mb')} MB", flush=True)
            if res["status"] != "OK":
                break
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    ok_runs = [x for x in runs if x["status"] == "OK"]
    if len(ok_runs) == repeats:
        return {
            "label": label,
            "target_rows": n_rows,
            "actual_rows": gen_info["actual_rows"],
            "broken_days": broken_days,
            "days_flag": days_flag,
            "db_mb": round(gen_info["db_bytes"] / (1024 ** 2), 1),
            "gen_s": gen_info["gen_s"],
            "status": "OK",
            "median_total_s": _median_or_none([x["total_s"] for x in ok_runs]),
            "median_load_s": _median_or_none([x["load_s"] for x in ok_runs]),
            "median_filter_s": _median_or_none([x["filter_s"] for x in ok_runs]),
            "median_patrol_s": _median_or_none([x["patrol_s"] for x in ok_runs]),
            "median_write_s": _median_or_none([x["write_s"] for x in ok_runs]),
            "median_peak_rss_mb": _median_or_none([x["peak_rss_mb"] for x in ok_runs]),
            "median_peak_commit_mb": _median_or_none([x["peak_commit_mb"] for x in ok_runs if "peak_commit_mb" in x]),
            "rows_scanned": ok_runs[0]["rows_scanned"],
            "incidents": ok_runs[0]["incidents"],
            "auto_fixed": ok_runs[0]["auto_fixed"],
            "escalated": ok_runs[0]["escalated"],
            "runs": runs,
        }

    failed = runs[-1]
    return {
        "label": label,
        "target_rows": n_rows,
        "actual_rows": gen_info["actual_rows"],
        "broken_days": broken_days,
        "days_flag": days_flag,
        "db_mb": round(gen_info["db_bytes"] / (1024 ** 2), 1),
        "gen_s": gen_info["gen_s"],
        "status": failed["status"],
        "median_total_s": failed.get("total_s"),
        "median_peak_rss_mb": failed.get("peak_rss_mb"),
        "median_peak_commit_mb": failed.get("peak_commit_mb"),
        "runs": runs,
    }


def collect_metadata() -> dict:
    import dataranger
    mem_total_gb = round(psutil.virtual_memory().total / (1024 ** 3), 2)
    return {
        "dataranger_version": dataranger.__version__,
        "duckdb_version": duckdb.__version__,
        "python_version": platform.python_version(),
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "cpu": platform.processor(),
        "logical_cpus": os.cpu_count(),
        "ram_gb": mem_total_gb,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--db", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--days", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--repeats", type=int, default=3, help="Runs per configuration (default: 3)")
    parser.add_argument("--ram-guard-gb", type=float, default=DEFAULT_RAM_GUARD_GB, help="Kill child if RSS exceeds this GB")
    parser.add_argument("--quick", action="store_true", help="Run a small 1M/5M smoke sweep with 1 repeat")
    parser.add_argument("--resume", action="store_true", help="Resume from existing --output-json, skipping completed labels")
    parser.add_argument("--output-json", type=Path, default=Path(__file__).resolve().parent / "results.json")
    args = parser.parse_args(argv)

    if args.worker:
        try:
            res = run_worker(args.db, args.out, args.days)
            print(json.dumps(res), flush=True)
            return 0
        except MemoryError:
            print("MemoryError during worker execution", file=sys.stderr)
            return 137

    meta = collect_metadata()
    repeats = 1 if args.quick else args.repeats
    sizes = [1_000_000, 5_000_000] if args.quick else SWEEP1_SIZES
    sweep2_cfgs = SWEEP2_CONFIGS[:2] if args.quick else SWEEP2_CONFIGS
    sweep2_rows = 1_000_000 if args.quick else 10_000_000

    sweep1: list[dict] = []
    sweep2: list[dict] = []
    if args.resume and args.output_json.exists():
        existing = json.loads(args.output_json.read_text(encoding="utf-8"))
        sweep1 = existing.get("sweep1", [])
        sweep2 = existing.get("sweep2", [])

    def _save() -> None:
        payload = {"metadata": meta, "repeats": repeats, "ram_guard_gb": args.ram_guard_gb, "sweep1": sweep1, "sweep2": sweep2}
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("=== Environment ===")
    print(json.dumps(meta, indent=2))

    print("\n=== Sweep 1: Table size scaling (3 broken days across 30 days) ===")
    done1 = {r["label"]: r for r in sweep1}
    for n_rows in sizes:
        label = f"{n_rows // 1_000_000}M rows"
        if label in done1:
            print(f"  [{label}] already in results.json ({done1[label]['status']}), skipping.", flush=True)
            if done1[label]["status"] != "OK":
                break
            continue
        row_res = run_config(n_rows, broken_days=3, days_flag=None, repeats=repeats, ram_guard_gb=args.ram_guard_gb, label=label)
        sweep1.append(row_res)
        _save()
        if row_res["status"] != "OK":
            print(f"Stopping Sweep 1 upward scale at {label}: {row_res['status']}")
            break

    print(f"\n=== Sweep 2: Broken-day scaling + --days pruning ({sweep2_rows // 1_000_000}M rows, 30 days) ===")
    done2 = {r["label"] for r in sweep2}
    for cfg in sweep2_cfgs:
        if cfg["label"] in done2:
            print(f"  [{cfg['label']}] already in results.json, skipping.", flush=True)
            continue
        row_res = run_config(
            sweep2_rows,
            broken_days=cfg["broken_days"],
            days_flag=cfg["days_flag"],
            repeats=repeats,
            ram_guard_gb=args.ram_guard_gb,
            label=cfg["label"],
        )
        sweep2.append(row_res)
        _save()

    _save()
    print(f"\nSaved results to {args.output_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
