# Running DataRanger next to existing monitoring

DataRanger is designed to sit beside the monitoring and data-quality tools you already run, not replace them.

- **Read-only by default.** A patrol runs `SELECT` statements, tests candidate repairs on an in-memory copy, and writes any proposed fix to `fixed_version.csv` alongside `dashboard.html`. A patrol never writes to your warehouse.
- **No direct source-system connection.** DataRanger never queries the upstream ERP, mainframe, or vendor database. It only needs the source's control totals (row count and amount sum per day and segment) as a table, a file, or a dbt model.

## Where DataRanger fits

Most monitoring tools (dbt tests, Soda, Great Expectations, Monte Carlo, Elementary) answer **"did something break?"** They flag a row-count drop, a spike in nulls, a duplicate key, or a freshness miss, and page an engineer.

DataRanger starts at the next step: **"which repair actually reconciles with the source?"** It tests candidate fixes on a copy of the affected partition and checks each result against the source's control totals. Only fixes that pass the calibrated gate are marked proven; ambiguous or structural failures escalate to a person with the evidence attached.

Your existing monitors stay unchanged and keep alerting as before.

## Starting small on one table

Pick one high-value table (for example, `fct_payments`) and run a bounded, read-only patrol over the last few days. Nothing in your existing alerting pipeline changes:

```bash
dataranger patrol \
  --facts-file payments.parquet \
  --ref-file customers.parquet \
  --manifest-file control_totals.csv \
  --days 7 \
  --out patrol-report
```

Open `patrol-report/dashboard.html` in a browser to inspect every incident, every candidate fix DataRanger tried, and the gap against the source's control totals. When you are ready to point at a warehouse or dbt project instead of exported files, swap the file flags for `--db` / `--snowflake` or `--dbt-model`:

```bash
dataranger patrol --dbt-model fct_payments --days 7 --out patrol-report
```

## Sources that cannot be queried directly

Many landing zones receive files from systems you cannot query directly: mainframe extracts, third-party vendor drops, SFTP deliveries, or tables owned by another team. DataRanger supports two ways to build control totals without touching the source system:

1. **From a delivery file's own trailer record** (see [issue #86](https://github.com/akshaysharma1088/dataranger/issues/86)). If the upstream extract already includes a footer or sidecar control line with row count and total amount, parse it directly into a control-totals file:

   ```bash
   dataranger totals \
     --from-trailer incoming/payments_20260315.csv \
     --trailer-delimiter "," \
     --trailer-count-field 1 \
     --trailer-amount-field 2 \
     --trailer-record-type-field 0 \
     --trailer-record-type-value TRL \
     --trailer-date 2026-03-15 \
     --out control_totals.csv
   ```

2. **From the raw landing file or staging table** (see [issue #62](https://github.com/akshaysharma1088/dataranger/issues/62)). If the source sends raw files (`.csv`, `.tsv`, `.parquet`, `.jsonl`, or `.ndjson`) without a trailer, compute control totals once at landing before downstream transformations run:

   ```bash
   dataranger totals \
     --facts-file landing/payments.jsonl \
     --date txn_date \
     --segment channel \
     --amount amount \
     --out control_totals.csv
   ```

You can also pass `--compare-to` with `--from-trailer` to flag a mismatch between the vendor's trailer and the rows actually delivered before the patrol even runs.

## Routing results into existing CI and chat

Use `--fail-on-escalate` in CI or scheduled jobs so the step exits with code `2` only when an incident needs a person, and `--notify-webhook` to send the summary to the Slack, Microsoft Teams, Discord, or Google Chat channel your team already monitors:

```bash
dataranger patrol \
  --dbt-model fct_payments \
  --days 7 \
  --quiet \
  --fail-on-escalate \
  --notify-webhook "$DATARANGER_WEBHOOK" \
  --out patrol-report
```

With `--quiet`, clean patrols print nothing to stdout and send no webhook message unless you also pass `--notify-always`.

To page your on-call rotation instead, point `--notify-webhook` at PagerDuty's Events API and set `DATARANGER_PAGERDUTY_ROUTING_KEY`; see [PagerDuty](automation.md#pagerduty).

## Worked examples

### 1. After a `dbt test` failure

Suppose your nightly dbt run fails a `unique` or `not_null` test on `fct_payments`:

```bash
dbt test --select fct_payments
# FAIL 1 not_null_fct_payments_amount [FAIL 42 in 0.41s]
```

Run a read-only patrol on the same model to see whether a provable repair reconciles the affected day against `control_totals`:

```bash
dataranger patrol \
  --dbt-model fct_payments \
  --days 7 \
  --out patrol-report
```

`patrol-report/dashboard.html` shows which partitions failed, whether a candidate repair matches the source totals, and writes the verified copy to `patrol-report/fixed_version.csv` for review.

### 2. After a Soda or Great Expectations alert

Suppose Soda (`soda scan`) or Great Expectations alerts in Slack that `ANALYTICS.GOLD.PAYMENTS` failed a volume or sum check on yesterday's load:

```text
[Soda] FAIL: row_count > 1000 on ANALYTICS.GOLD.PAYMENTS (actual: 942)
```

Follow up with a targeted Snowflake patrol over the recent window, posting escalations back to the same channel without touching the production table:

```bash
dataranger patrol \
  --snowflake \
  --table ANALYTICS.GOLD.PAYMENTS \
  --ref-table ANALYTICS.GOLD.CUSTOMERS \
  --manifest-table ANALYTICS.OPS.CONTROL_TOTALS \
  --key payment_id \
  --date booking_date \
  --days 7 \
  --fail-on-escalate \
  --notify-webhook "$DATARANGER_WEBHOOK" \
  --out patrol-report
```

If the missing rows or duplicate batch can be reconciled cleanly against `ANALYTICS.OPS.CONTROL_TOTALS`, DataRanger attaches the verified diff; if rows are genuinely missing from the warehouse load, it escalates with the exact partition gap instead of guessing a repair.
