# Scheduled patrols and CI

## Where it runs

<p align="center">
  <img src="https://raw.githubusercontent.com/akshaysharma1088/dataranger/main/docs/assets/runs-where-your-data-lives.jpg" alt="DataRanger reads from Snowflake, dbt models, DuckDB and files, and runs from the command line, a GitHub Action or an AI agent" width="820">
</p>

DataRanger reads from Snowflake, dbt models, DuckDB and files, and runs from the command line, a GitHub Action or an AI agent. Whatever the source, a patrol is three `SELECT` statements: nothing is written back.

A scheduled patrol can run with `--quiet`: it prints nothing to stdout when no incident needs a person, and prints the usual summary when one escalates, so a nightly log stays empty unless the job needs a look. Notes and errors still go to stderr, the exit code does not change, and `--quiet` cannot be combined with `--json`. See the [exit codes and report files reference](reference.md) for how to handle exit codes and `--json` output in CI.

To run it on a schedule, see the [GitHub Actions example](https://github.com/akshaysharma1088/dataranger/blob/main/examples/scheduled/README.md), the [Airflow DAG example](https://github.com/akshaysharma1088/dataranger/blob/main/examples/airflow/README.md), the [Prefect flow example](https://github.com/akshaysharma1088/dataranger/blob/main/examples/prefect/README.md) and the [Dagster asset example](https://github.com/akshaysharma1088/dataranger/blob/main/examples/dagster/README.md).

## GitHub Action

Run a patrol in CI, after a load or on a schedule. The action writes the result to the job summary, uploads the report, and fails the job when an incident needs a person.

```yaml
- uses: akshaysharma1088/dataranger@v0.9.3
  with:
    snowflake: "true"
    table: ANALYTICS.GOLD.PAYMENTS
    ref-table: ANALYTICS.GOLD.CUSTOMERS
    manifest-table: ANALYTICS.OPS.CONTROL_TOTALS
    key: payment_id
    date: booking_date
    days: "45"
  env:
    SNOWFLAKE_ACCOUNT: ${{ secrets.SNOWFLAKE_ACCOUNT }}
    SNOWFLAKE_USER: ${{ secrets.SNOWFLAKE_USER }}
    SNOWFLAKE_PASSWORD: ${{ secrets.SNOWFLAKE_PASSWORD }}
    SNOWFLAKE_ROLE: READER
    SNOWFLAKE_WAREHOUSE: XS
```

After `dbt build`, one line is enough when the mapping is in the model's `meta` block:

```yaml
- uses: akshaysharma1088/dataranger@v0.9.3
  with:
    dbt-model: fct_payments
```

The same inputs work for DuckDB (`db`, `table`, `ref-table`, `manifest-table`) and files (`facts-file`, `ref-file`, `manifest-file`). Set `fail-on-escalate: "false"` to report without failing. The outputs `incidents`, `auto-fixed`, `no-action`, `escalate` and `report` are available to later steps. All inputs are listed in [action.yml](https://github.com/akshaysharma1088/dataranger/blob/main/action.yml).

## Airflow

Use the [daily patrol DAG example](https://github.com/akshaysharma1088/dataranger/tree/main/examples/airflow). Begin with a read-only connection and review generated reports before considering changes to production workflows.

## Prefect

Use the [daily patrol flow example](https://github.com/akshaysharma1088/dataranger/tree/main/examples/prefect). Begin with a read-only connection and review generated reports before considering changes to production workflows.

## Dagster

Use the [daily patrol asset example](https://github.com/akshaysharma1088/dataranger/tree/main/examples/dagster). Begin with a read-only connection and review generated reports before considering changes to production workflows.

## Webhook notifications

Pass `--notify-webhook URL` (or set `DATARANGER_WEBHOOK`) to post the patrol summary to chat whenever an incident needs a person. Add `--notify-always` to also post when nothing needs a person.

Supported incoming webhooks (detected automatically from the URL host):

- **Slack** and classic **Microsoft Teams** connectors (`{"text": ...}`)
- **Microsoft Teams Workflows** (`.logic.azure.com`, `.powerplatform.com`; sent as an Adaptive Card)
- **Discord** (`discord.com`, `discordapp.com`; sent as `{"content": ...}`, cut at 2,000 characters)
- **Google Chat** (`chat.googleapis.com`; sent as `{"text": ...}` with plain-line formatting instead of Markdown tables, cut at 4,096 characters)
