# Postgres integration

```bash
pip install "dataranger[postgres]"
export DATARANGER_POSTGRES_URL="postgresql://ranger:password@localhost:5432/shop"
dataranger patrol --postgres --table transactions --ref-table customers \
    --manifest-table control_totals --key txn_id --reference customer_id \
    --date txn_date --segment channel --amount amount --days 45
```

DataRanger runs three `SELECT` statements and nothing else. The session is opened with `default_transaction_read_only=on` and `application_name=dataranger`, so the server refuses a write even for a superuser, and only the mapped columns are selected.

## Credentials

The DSN comes from the environment, never from a flag value, so a password cannot land in shell history or in a job log:

- `DATARANGER_POSTGRES_URL` is the default, holding a libpq URL such as `postgresql://user:password@host:5432/dbname`.
- `--postgres PATROL_DSN` reads the variable named there instead, so two environments can coexist.
- A variable that is unset or empty fails with one line naming it, not a traceback, and the DSN's password is scrubbed from connection errors before anything is printed.

## The window and the tables

`--days` is pushed into the facts and control-totals queries as `where <date column> >= '<cutoff>'::date`, so a table partitioned on that column is read only for the window; nothing is read whole and filtered afterwards. Table names may be qualified, such as `public.transactions`, and column names are matched without regard to case.

## What is different from the other sources

Postgres has no comment-based metadata reader here, so the metadata check that `--db` and `--snowflake` run is skipped on this path. To patrol the table behind a dbt Postgres target instead, see [dbt](dbt.md), which reads the connection from `profiles.yml`.

## Tests

The tests stub the driver, so they run without a server. The tests that need a real one are skipped unless `DATARANGER_POSTGRES_TEST_URL` points at a reachable database.
