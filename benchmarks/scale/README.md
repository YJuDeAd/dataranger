# DuckDB Scale & Cost Benchmark

Measures DataRanger's end-to-end `patrol` wall time (broken down by load, `--days` filter, patrol/verify, and report write) and peak OS RSS memory against synthetic DuckDB payments tables.

## Setup

Install `psutil` into your Python environment (kept outside `dataranger`'s package dependencies):

```bash
pip install -r benchmarks/scale/requirements.txt
```

## Running

Full benchmark (3 isolated subprocess runs per configuration, reporting medians):

```bash
python benchmarks/scale/run_scale_benchmark.py
```

Quick smoke check (1M and 5M rows, 1 run):

```bash
python benchmarks/scale/run_scale_benchmark.py --quick
```

Results are written to `benchmarks/scale/results.json`.

## Sweeps

1. **Table size scaling** (3 broken days across 30 daily partitions, 5 segments): `1M`, `5M`, `10M`, `50M`, `100M`, and `250M` rows. Stops upward scaling if a tier hits OOM or the local RSS guard (`--ram-guard-gb`, default `13.5` GB).
2. **Broken-day scaling & `--days` pruning** (`10M` rows across 30 days): `0`, `1`, `3`, `7`, and `15` broken days (full 30-day patrol), plus `3` broken days with `--days 7`.
