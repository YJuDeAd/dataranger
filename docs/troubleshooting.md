# Troubleshooting

Common CLI errors and unexpected patrol outcomes, what they mean, and how to fix them.

## Column mapping does not exist

```text
facts table has no column 'wrong_id' (--key); columns are: payment_id, customer_id, booking_date, channel, amount
```

**What it means.** One of `--key`, `--date`, `--segment`, `--amount`, `--reference`, `--ref-key`, or `--category` names a column that is not present in the table or file. DataRanger checks the facts table, reference table, and control totals before running any patrol logic and lists the available columns in the error message.

**How to fix it.** Pass the exact column names from your table or file:

```bash
dataranger patrol --facts-file payments.csv --ref-file customers.csv \
    --manifest-file control_totals.csv \
    --key payment_id --reference customer_id --ref-key customer_id \
    --date booking_date --segment channel --amount amount
```

If your control totals (manifest) use different date or segment column names than your facts table, rename them to match `--date` and `--segment`.

## Unsupported file type passed to `--facts-file`

```text
patrol: unsupported file type for 'facts.xlsx': expected .csv, .tsv, .parquet, .pq, .jsonl or .ndjson; gzip: .csv.gz, .tsv.gz, .jsonl.gz or .ndjson.gz; Zstandard: .csv.zst, .tsv.zst, .jsonl.zst or .ndjson.zst
```

**What it means.** The file loader infers the format from the file extension and only supports `.csv`, `.tsv`, `.parquet`, `.pq`, `.jsonl` and `.ndjson`, plus gzip (`.csv.gz`, `.tsv.gz`, `.jsonl.gz`, `.ndjson.gz`) and Zstandard (`.csv.zst`, `.tsv.zst`, `.jsonl.zst`, `.ndjson.zst`) for the text formats. A bare `.gz` or `.zst` does not say what is inside.

**How to fix it.** Export or convert the file (for example, an Excel workbook or a single JSON document) to CSV, TSV, Parquet, or JSON Lines (one JSON object per line), then pass the converted path to `--facts-file`, `--ref-file`, or `--manifest-file`. Decompress `.bz2`, `.xz` or externally compressed Parquet files first.

## Unsupported file type passed to `totals --out`

```text
totals: unsupported output type for 'totals.json': expected .csv, .tsv, .parquet, .pq, .jsonl or .ndjson
```

**What it means.** `totals` picks the output format from the extension of `--out`, and stops before reading any data when it doesn't know the extension. A single JSON document (`.json`) and compressed outputs are not written.

**How to fix it.** Name the output with one of the listed extensions, for example `--out control_totals.jsonl` for JSON Lines (one JSON object per line).

## Missing or incomplete control totals

If you omit the control-totals source (`--manifest-file` or `--manifest-table`), `patrol` exits immediately:

```text
usage: dataranger [-h] [--version]
                  {plan,mcp,bench,demo,patrol,totals,calibrate,note} ...
dataranger: error: patrol: missing --manifest-file for the file source
```

If you provide control totals that do not cover every patrolled date, `patrol` runs but escalates every uncovered day:

```text
1 incidents: 0 fixed, 0 checked and left alone, 1 for you. Report: out/dashboard.html
```

In `incidents.csv`, those uncovered dates appear with `reconcile_gap`, `escalate`, and an `inf` residual:

```text
partition,problems,decision,action,tier,residual
2026-11-02,reconcile_gap,escalate,none,auto,inf
```

**What it means.** DataRanger verifies every candidate fix against the source's control totals (`n` and `amount` per date and segment, plus `*` for the whole day). Without a control-totals row for a date, no fix can be verified, so the residual is infinite (`inf`) and the partition is escalated to a person.

**How to fix it.** Generate control totals from your upstream or raw table using `dataranger totals` with the same column flags, then pass the result to `patrol`:

```bash
dataranger totals --facts-file raw_payments.parquet --out control_totals.csv \
    --date booking_date --segment channel --amount amount --key payment_id
```

For DuckDB, write to a table with `--out-table` instead of `--out`, and pass it to `patrol` with `--manifest-table`. See [Getting started](getting-started.md) for details on building independent control totals.

## Missing optional warehouse dependency

```text
The Snowflake source needs the Snowflake connector: pip install "dataranger[snowflake]"
```

**What it means.** The base `dataranger` package includes DuckDB and file support, while warehouse connectors such as Snowflake and BigQuery are optional extras so the core install stays small.

**How to fix it.** Install the matching optional extra in the same Python environment:

```bash
pip install "dataranger[snowflake]"
```

For BigQuery (experimental), install `"dataranger[bigquery]"`, or for PDF/YAML runbook support, install `"dataranger[runbooks]"`.

## dbt model not found or missing `manifest.json`

If dbt has not built or parsed the project yet:

```text
patrol: target\manifest.json not found. Run `dbt build` (or `dbt parse`) in the project first, so dbt writes target/manifest.json.
```

If `manifest.json` exists, but the model name does not match any node in it:

```text
patrol: dbt model 'fct_payments' not found in the manifest. Models and seeds: fct_orders
```

**What it means.** `dataranger patrol --dbt-model ...` reads model metadata, tests, and relation names from dbt's compiled `target/manifest.json` rather than parsing SQL files directly. Either `target/manifest.json` has not been generated in `--dbt-project-dir`, or the model name passed to `--dbt-model` is misspelled or not in the manifest.

**How to fix it.** Run `dbt parse` or `dbt build` inside your dbt project directory first, verify `--dbt-project-dir` points to the folder containing `dbt_project.yml`, and pass one of the model or seed names listed in the error message:

```bash
dbt parse
dataranger patrol --dbt-model fct_orders --dbt-project-dir .
```

See the [dbt integration guide](dbt.md) for configuring `meta.dataranger` blocks and profiles.

## Every incident is escalated on a first run

```text
1 incidents: 0 fixed, 0 checked and left alone, 1 for you. Report: out/dashboard.html
```

If you try to calibrate before enough incidents have been reviewed:

```text
1 labeled incidents are not enough to certify alpha=0.01; keep escalating.
```

**What it means.** Escalating on a first run is expected behavior, not a failure. DataRanger only applies a fix automatically when it is an `auto`-tier template, has no ambiguous tie, is not held by a playbook rule, and leaves a residual within the calibrated gate threshold. Fixes such as `quarantine`, `trim`, and `remap` always escalate to a person, and any pipeline with uncalibrated or strict thresholds will send incidents for human review until enough reviewed decisions certify a threshold on your own data.

**How to fix it.** Open `dashboard.html` in the report folder to inspect the evidence and candidates for each escalated partition, record your reviews in a `reviewed.csv` file (`partition,verdict` with `right` or `wrong`), and run `dataranger calibrate` once you have enough labeled incidents (about 60 for `--alpha 0.05` or 300 for `--alpha 0.01`):

```bash
dataranger calibrate --audit report/audit.jsonl --labels reviewed.csv --alpha 0.01
```

Then pass the printed `--threshold` value to subsequent `dataranger patrol` runs.

## PowerShell blocks `Activate.ps1` (`running scripts is disabled on this system`)

```text
.\.venv\Scripts\Activate.ps1 : File C:\path\to\dataranger\.venv\Scripts\Activate.ps1 cannot be loaded because running scripts is disabled on this system. For more information, see about_Execution_Policies at https://go.microsoft.com/fwlink/?LinkID=135170.
    + CategoryInfo          : SecurityError: (:) [], PSSecurityException
    + FullyQualifiedErrorId : UnauthorizedAccess
```

**What it means.** Windows PowerShell's default execution policy (`Restricted`) blocks running `.ps1` scripts, including a Python virtual environment's `Activate.ps1`.

**How to fix it.** Bypass the execution policy for the current PowerShell session only, then activate the virtual environment:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Using `-Scope Process` only affects the active terminal window and leaves your system-wide execution policy unchanged. See [Getting started](getting-started.md) for other Windows PowerShell differences (`` ` `` line continuation, `$env:VAR = "..."`, and quoting paths with spaces).
