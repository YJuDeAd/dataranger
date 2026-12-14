# Daily patrol from Dagster

[dataranger_patrol.py](dataranger_patrol.py) defines a Dagster `@asset`, `@asset_check`, and daily schedule (`Definitions` with `daily_patrol_schedule` at `06:17 UTC`):

- `dataranger_patrol` builds the demo DuckDB database from [`examples/scheduled/make_demo_db.py`](../scheduled/make_demo_db.py) (when `use_demo=True`) and runs `dataranger patrol ... --json --fail-on-escalate`. Unexpected errors raise `RuntimeError`.
- `patrol_escalation_check` passes on exit code `0` and returns `AssetCheckResult(passed=False, ...)` when DataRanger exits with code `2` (an incident needs a person).

Each run writes its reports to `<report dir>/<run date>/` (`dashboard.html`, `audit.jsonl`, `incidents.csv`, and `fixed_version.csv`).

## Run it on the demo data

No credentials are required to materialize the patrol locally:

```bash
python -m venv .venv && source .venv/bin/activate
pip install dagster dataranger
export DATARANGER_REPORT_DIR="$PWD/patrol-reports"
python examples/dagster/dataranger_patrol.py
```

The demo data has planted problems, so `patrol_escalation_check` fails and the script exits with code `2`, while the report folder is still written under `patrol-reports/<today>/`. On clean data the check passes and the script exits `0`.

To inspect the asset, check, and schedule in the Dagster UI:

```bash
dagster dev -f examples/dagster/dataranger_patrol.py
```

Or with the `dg` CLI:

```bash
dg dev -f examples/dagster/dataranger_patrol.py
```

## Point it at your own tables and run on a schedule

1. Set `use_demo=False` in `PatrolConfig` (via `run_config` in Dagster or by editing the defaults in `dataranger_patrol.py`) and pass your own `db_path`, `table`, `ref_table`, `manifest_table`, and `category`, or swap the CLI flags in `run_patrol` for `--snowflake` / `--dbt-model` as in the [scheduled example](../scheduled/README.md#point-it-at-real-tables).
2. Adjust `cron_schedule` on `daily_patrol_schedule` (default `17 6 * * *`, `06:17 UTC`) to run after your nightly load, and set `DATARANGER_REPORT_DIR` to a folder your Dagster worker can write to.
3. Enable `daily_patrol_schedule` in the Dagster UI (or run `dagster-daemon` alongside `dagster-webserver`) so the schedule triggers automatically.
