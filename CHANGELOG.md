# Changelog

## Unreleased

## 0.9.4 (2026-12-17)

Two new places DataRanger can work: it reads a Postgres database directly, and it can page PagerDuty when an incident needs a person. All nine changes below came from contributors outside the project. The engine is the same as 0.9.3: upgrading changes nothing about how a patrol detects, fixes or escalates.

- **Read from Postgres with `patrol --postgres`** (#196, #217, contributed by @devsoniclk). Install `dataranger[postgres]`, put the connection string in `DATARANGER_POSTGRES_URL` and patrol the tables where they are. The session is read-only, `--days` is pushed into the queries, and the connection string comes from an environment variable, never from a flag, so a password does not land in shell history or a job log. A password in a URL or a keyword/value connection string is scrubbed from errors. See `docs/postgres.md`.
- **`patrol --postgres` scrubs a password given as a URL query parameter** (#220, #221, contributed by @Abdulrhman-yaghi). A DSN such as `postgresql://user@host:5432/dbname?password=...` keeps its password out of connection and query errors, in its percent-encoded and decoded forms, as a password before the `@` already did.
- **Page PagerDuty when an incident needs a person** (#190, #222, contributed by @Abdulrhman-yaghi). Point `--notify-webhook` (or `DATARANGER_WEBHOOK`) at `https://events.pagerduty.com/v2/enqueue` and set `DATARANGER_PAGERDUTY_ROUTING_KEY` to send an Events API v2 trigger event whose summary names the table, counts the incidents and lists the partitions that need a person, cut to PagerDuty's 1,024-character limit. Its `dedup_key` is `dataranger:<table>`, so repeat runs update the one open alert instead of paging again. Without the key, nothing is sent, a note goes to stderr and the exit code stays as it is. The key is never printed. See the PagerDuty section of `docs/automation.md`.
- **Read gzip-compressed files** (#189, #206, contributed by @Wareeday). `patrol` and `totals` read `.csv.gz`, `.tsv.gz` and `.jsonl.gz` exports without unpacking them first.
- **Read Zstandard-compressed files** (#209, #218, contributed by @exitliqllm). The same for `.csv.zst`, `.tsv.zst` and `.jsonl.zst`. Other compression formats are refused with a message that lists what is supported.
- **`totals --out` writes JSON Lines** (#210, #215, contributed by @Moaz-Khur). Name the output `.jsonl` or `.ndjson` to get one JSON object per line, with the same columns as the CSV output, including the ones `--key`, `--extras` and `--distinct` add. `patrol --manifest-file` and `--compare-to` read it back with dates as dates.
- **`patrol --open`** (#188, #204, contributed by @KingEmma7). Open the dashboard in your browser after the patrol writes the report.
- **DuckDB scale benchmark suite and Cost and scale documentation** (#89, #199, contributed by @YJuDeAd). `benchmarks/scale/` adds a reproducible DuckDB scale benchmark (table-size scaling, broken-day scaling, and `--days` pruning across 3-repeat isolated subprocesses), and the `README.md` **Cost and scale** section documents measured medians and what `patrol` pushes down today.
- **Windows setup notes** (#195, #207, contributed by @YJuDeAd). PowerShell commands in Getting started, and a troubleshooting entry for the `running scripts is disabled on this system` error.

## 0.9.3 (2026-12-13)

A release shaped by contributors. Nine of the twelve changes below came from people outside the project, most of them in their first pull request, in answer to the starter issues. The engine is the same as 0.9.2: upgrading changes nothing about how a patrol detects, fixes or escalates.

- **Read JSON Lines** (#169, #179, contributed by @shivakumar777-web). `patrol` and `totals` now read `.jsonl` and `.ndjson` files as well as CSV, TSV and Parquet.
- **Google Chat webhooks** (#167, #180, contributed by @shivakumar777-web). `--notify-url` recognises Google Chat incoming webhooks and sends a plain-line message cut at 4,096 characters. The one-line summary of a table row now joins its cells with commas instead of a long dash.
- **`patrol --quiet`** (#168, #176, contributed by @Beehtrix). Prints nothing to stdout unless an incident needs review, for cron and CI logs. Notes and errors on stderr stay, and the exit code does not change.
- **`demo --open`** (#170, #178, contributed by @amirplop). Opens the generated dashboard in your browser.
- **Search box on the dashboard incident list** (#173, #183, contributed by @YJuDeAd). Filter by partition date, segment or problem name within the selected tab.
- **Link to an incident** (#191, #198, contributed by @KingEmma7). Select an incident and use **Copy link** to open the same report at that incident. Anyone using the link needs access to the report at the same address.
- **Download CSV on the dashboard** (#192, #201, contributed by @exitliqllm). Save the incidents in the selected tab that match your search, in the order shown. The file is built in your browser.
- **Daily patrol as a Prefect flow** (#171, #185, contributed by @YJuDeAd). `examples/prefect/dataranger_patrol.py` fails the flow run when an incident needs a person (exit code 2).
- **Daily patrol as a Dagster asset check** (#172, #186, contributed by @YJuDeAd). `examples/dagster/dataranger_patrol.py` fails the asset check when an incident needs a person.
- **Guide: running DataRanger next to existing monitoring** (#90, #184, contributed by @shivakumar777-web). Where a patrol fits beside dbt tests, Great Expectations and warehouse monitors.
- **Troubleshooting page** (#174, #181, contributed by @YJuDeAd) for the most common errors.
- **Reference page for exit codes and report files** (#193, #197, contributed by @Alberto7131).
- The documentation site now runs one deploy at a time, so two merges seconds apart no longer time out (#182).

## 0.9.2 (2026-12-10)

A documentation and examples release. The engine is the same as 0.9.1: upgrading changes nothing about how a patrol detects, fixes or escalates. What is new is on the documentation site and in the examples.

- **Ask Ranger Zero on the documentation site.** A helper in the corner of every page answers questions from the docs: how to install DataRanger, what a patrol does, how it fits Snowflake, dbt, GitHub Actions and MCP. It ranks the site's own paragraphs against the question in the browser and shows the best one with a link to its page, so it is not a language model, needs no server or key, and sends nothing anywhere. When the docs do not cover a question it says so and points to the FAQ and GitHub. The mascot stands in the lower-left corner. He is drawn in parts, so he blinks, looks toward the pointer, waves when he says his line about the page you land on, searches with a magnifying glass, smiles on an answer and looks worried when the docs have none. When you click him he says the page's line aloud, using a voice built into your device; a speaker button in the chat header turns the voice off. He never makes a sound before a click. A small x tucks him down to his hat; a click brings him back. People who ask their system for less motion get a still mascot that still says his line.
- The FAQ gained five entries that people ask and the docs did not answer in one place: whether DataRanger is free, what it works with, how well it works, who maintains it, and who Ranger Zero is.
- **A scheduled patrol on GitLab CI** (#103, #159, contributed by @devsoniclk). `examples/scheduled/gitlab-ci.yml` installs the released package, runs a patrol on a schedule or by hand, keeps the dashboard and audit log as job artifacts, and marks the job as a warning when an incident needs a person. It sits next to the GitHub Actions version, which is now pinned to the released package (#160).
- Test: a Snowflake apply that fails after one statement has succeeded rolls back and never commits (#157).

## 0.9.1 (2026-12-05)

Errors that cancel inside a day's sums are now caught, the `totals` command can write every control measure patrol reads, a note command for recording what a person checked, one control total per file from a glob, and a warning fix. Five of these changes came from people outside the project.

- **Fix: errors that cancel in the sums are no longer blessed** (#152). A reader of the dev.to tutorial, ontomato, pointed out that control totals made of counts and sums alone cannot tell two errors that cancel inside a day from a correct day: a wrong amount and a missing row, say, that net to zero. A duplicate whose first copy had the wrong amount could then be "fixed" by keeping the wrong copy, and the day would line up with the source. `dataranger totals --key COLUMN` now adds a `hash_total` to each whole-day row, and patrol uses it automatically, so a fix that only lines up the sums is no longer enough. It is opt-in and changes nothing for totals built without it. Totals built without `--key` still cannot see this case, and the tests document that. Per-segment hash totals and making `--key` the default in the tutorials and the GitHub Action are next.
- **`totals` can write the extra control measures** (#104, contributed by @sarankumar1325). `dataranger totals --extras min_max` adds `min_amount` and `max_amount`, `--distinct COLUMN` (repeatable) adds `distinct_<column>`, and `--extras hash_total` is the same as passing `--key`, which already added `hash_total`. They go on the whole-day (`*`) row, the columns `patrol` already reads, so a swap of two amounts, a sum that cancels out or an overwritten ID is reported without publishing the columns by hand. Without the flags the output is unchanged.
- **Record what a person checked** (#149, #150, contributed by @pulasahithi). `dataranger note --report DIR --partition DAY --checked "..." --decision released|kept|fixed-by-hand` appends one line to `resolutions.jsonl` in the report folder, with the partition, the decision, what was checked and a UTC timestamp. It never edits `audit.jsonl`, `incidents.csv` or `fixed_version.csv`, and refuses an empty `--checked`, a missing report, an unknown partition or one that was not escalated.
- **One control total per file, from a glob** (#106, contributed by @sarankumar1325). `dataranger totals --from-trailer "landing/payments_*.csv" --trailer-date-pattern "payments_{date:%Y%m%d}.csv"` reads each file's trailer and takes its business date from the file name, writing one row per file. Two files for the same date and segment, a name that doesn't fit the pattern, or a file with no readable trailer stops the run with the file named and nothing written. A single path with `--trailer-date` works as before. `examples/trailers` builds a three-day file with one command.
- **Fix: no RuntimeWarning on a table with no category column** (#146, #148, contributed by @Divyanshgupta2580). The mix check divided by zero when a column held a single value; it is now guarded.
- `snowflake_apply.statements()` takes a `target` table, the groundwork for replaying a verified fix on the table itself (#99). Contributed by @pulasahithi (#151).

## 0.9.0 (2026-11-30)

A team's own runbooks shown next to each incident, a playbook of rules for when a proven fix must still go to a person, a Snowflake clone that keeps the table's grants, and a documentation site.

- **Your runbooks, next to the incident** (#123, first step of #122). `patrol --runbooks FOLDER` reads a folder of fix procedures (`.docx`, `.pdf`, `.md`, `.txt`) and shows the matching sections, as written, on every incident that needs a person: in the dashboard, a `runbook` column in `incidents.csv`, the Markdown summary, `--json`, and the MCP patrol tools (`runbooks_dir`). It runs locally with keyword search, sends nothing anywhere, and changes no decision. A document that cannot be read is skipped with a note. PDFs need `pip install "dataranger[runbooks]"`; the other formats need nothing extra. A sample folder is in `examples/runbooks`.
- **Your own rules for when to ask a person** (#125). `patrol --playbook FILE` reads a team's restrictions: never fix automatically at month end or quarter end, on named dates, for a given problem or table, or when a fix would change more than a set number of rows or amount. A restriction can only turn an automatic fix into an escalation, never the reverse. A held fix stays out of `fixed_version.csv`, and the dashboard, `audit.jsonl`, `--json`, the Markdown summary and the MCP patrol tools (`playbook`) name the rule that held it. `.json` needs nothing extra; `.yml` needs `pip install "dataranger[runbooks]"`.
- **The Snowflake clone now carries the table's grants.** `write_fix_to_clone` clones with `COPY GRANTS`. A test on a real account showed that `ALTER TABLE ... SWAP WITH` keeps privileges with the table object, not the name, so a clone made without them would cut off every role that reads the table once it is swapped in. The same test showed a stream on the table stays with the old object after a swap, with no error; the swap step (#99) will check for streams. Details are on #99.
- Example: `examples/snowflake/try_safe_apply.py` runs the clone write and the clone check (#97, #98) on the Snowflake demo data and confirms the patrolled table is unchanged. Both steps have now run on a real Snowflake account, not only the DuckDB stand-in; the output is in `examples/snowflake/README.md`.
- The dashboard prints cleanly and saves well as a PDF: a white page whatever the system theme, no incident card cut across pages, the navigation and action buttons left out, and links written out as text. The `@media print` approach came from @HarshRajSinghania in #64.
- **A documentation site** at https://akshaysharma1088.github.io/dataranger/, built from `docs/` with MkDocs Material and deployed from `main`: quickstart, user guide, the Snowflake, dbt, Airflow, GitHub Actions and MCP pages, the benchmark write-up, and a small browser playground that illustrates how source totals decide between candidate fixes (it is a simulation, not the engine).
- **Ranger Zero**, a mascot for DataRanger. It is the logo and browser-tab icon of the documentation site, and the home page shows its four poses: scanning, repairing, verified and needs you.
- The patrol loop in the README and in `dataranger plan` said a language model diagnoses each incident and fills in the fix. A patrol has never called one: the alerts point to the candidate fixes, which come from a fixed menu of templates. A model is only tried as the proposer in the benchmark. The wording now says so and agrees with "What data leaves your machine".
- The benchmark write-up moved from the README to `docs/benchmarks.md`; the README keeps the headline table and a link. Two leftover working notes ("this branch adds", "detection so far") are gone.

## 0.8.0 (2026-11-26)

A fix to the hash-total check from 0.7.0, the first two of four steps toward safe apply on Snowflake, and two contributions from @areebaf29: Discord alerts and an Airflow example. If your control totals carry a `hash_total`, upgrade: 0.7.0 could miss a two-row swap on days with more than about 200 rows.

- **Fix: the hash total now decides the day** (#113). In 0.7.0 a `hash_total` in the control totals was compared as a fraction of its own value, so two amounts swapped between rows moved it by about one row's worth and stayed under the gate's threshold on any day with more than about 200 rows; a patrol reported such days as "no action needed". When a day's row count and amount match the control totals exactly, its hash total must now match exactly too. A swap on a day that is also short of late rows still cannot be seen.

- **Fix: optional control measures on warehouse sources** (#113). Snowflake, BigQuery, Postgres and dbt sources selected only `n` and `amount` from the control totals, so `hash_total`, `min_amount`, `max_amount` and `distinct_<column>` were ignored there. The control totals are now read whole. A `distinct_<column>` measure also follows your own column name (`distinct_cust_id` with `--reference cust_id`) instead of being skipped.

- **Check the Snowflake clone before any swap** (#98, second part of safe apply, #96). `snowflake_apply.verify_clone` reads the fixed days back from the clone and holds them to the control totals with the same gap rule and threshold as the patrol's gate. Given the patrol's fixed table, it also requires each day to hold exactly the rows the gate approved. A failed check drops the clone. Two read-only queries; nothing in `patrol` calls it yet.

- **Write a proven fix to a Snowflake clone** (#97, first part of safe apply, #96). `dataranger.connectors.snowflake_apply.write_fix_to_clone` clones the patrolled table and replays the fix on the clone as row-level statements, so columns the patrol never read stay as they were. The patrolled table is never written to, and nothing in `patrol` calls this yet: a patrol is still three `SELECT` statements. Fixes that reload rows from the source, and duplicate copies that differ only in a column the patrol did not read, are refused with a clear message.

- `--notify-webhook` supports Discord webhooks: the summary is sent as `{"content": ...}` and cut to Discord's 2,000 character limit. Contributed by @areebaf29.

- Example: a daily patrol as an Airflow DAG, in `examples/airflow`. Contributed by @areebaf29.

## 0.7.0 (2026-11-22)

Five fixes built from feedback on the launch post — thank you to everyone who commented, especially Sabarinathan Govindaraj and Lavanya Aalla, whose suggestions became two of them.

- **Flags undocumented tables and columns** (Sabarinathan Govindaraj). `patrol` now also checks how much of the source is actually documented — reading descriptions and owners from dbt's manifest, DuckDB's own comments, or Snowflake's `INFORMATION_SCHEMA`. The CLI summary, `metadata.csv` and the dashboard all show the coverage line; `--skip-metadata-check` turns it off.
- **Catches errors that reconcile at the totals level** (Lavanya Aalla). A row count and amount matching the source doesn't prove each row is right — two rows can swap values and the totals stay exactly the same. `residual()` now also checks optional extra control measures (`hash_total`, `distinct_<column>`, `min_amount`/`max_amount`) whenever a manifest publishes them; a manifest without them behaves exactly as before.
- **A lateness window for late-arriving records.** `patrol --lateness-days N` gives a day N days of grace before a shortfall against its control totals is reported as broken, since it may just be waiting on records that haven't landed yet. A shortfall inside the window is "still open" instead of an incident, and gets re-checked on the next patrol. Wired into the CLI, the dbt `meta.dataranger` block, and all four MCP server tools.
- **Control totals straight from a flat file's own trailer record.** `dataranger totals --from-trailer` reads one control total from a delivery file's own trailer line or a sidecar control file — delimited or fixed-width — which is stronger evidence than a totals table computed downstream, since the sender wrote it. `--compare-to` optionally checks it against computed totals.
- **Escalates an ambiguous tie instead of guessing.** When two candidate fixes both reconcile against the source equally well but leave the table in different states, the gate now escalates rather than silently picking one (`--allow-ambiguous-autofix` restores the old behavior). The dashboard shows the competing fixes side by side.
- `dataranger totals` builds the control totals `patrol` needs from the raw or landing table the facts are loaded from, for teams that don't keep such a table: `--db` with `--table`, or `--facts-file`, written with `--out` (CSV, TSV or Parquet) or `--out-table` (DuckDB), using the same `--date`, `--segment` and `--amount` flags.

## 0.6.0 (2026-11-18)

More warehouses for dbt projects, alerts where your team already works, and less to configure. All five changes below were contributed by @sarankumar1325.

- **dbt on Postgres.** `--dbt-model` now patrols models on a Postgres target. The session is opened read-only and named `dataranger`, the profile's `role` is applied, and psycopg 3 or psycopg2 both work. Install with `pip install "dataranger[dbt,postgres]"`.
- **dbt on BigQuery (experimental).** `--dbt-model` also patrols models on a BigQuery target, with `oauth`, `service-account` and `service-account-json` profiles. If the profile sets `maximum_bytes_billed`, every query carries that cap. BigQuery bills by bytes scanned, so use `--days` to keep the scan small. It has so far only run against a stand-in client, so please report what you see on a real project. Install with `pip install "dataranger[dbt,bigquery]"`.
- `patrol --threshold` must be from 0 to 0.5 (the calibration grid's range), and `calibrate --alpha` and `--delta` must be strictly between 0 and 1. Other values now stop with a short usage error (exit 2) instead of being accepted. An empty or header-only `--labels` file also gets a one-line error instead of a pandas traceback.
- `--dbt-model`: when neither the command line nor `meta.dataranger` sets the key, a `unique` test on one column of the model gives it. Likewise, a `relationships` test gives `reference`, `ref_key` and `ref_model`. Two tests of a kind on one model mean no guess, and a line on stderr says which setting to add. The order of preference is command line, `meta`, tests, defaults.
- `patrol --notify-webhook URL` (or `DATARANGER_WEBHOOK`) posts the patrol summary to a Slack or Teams incoming webhook (an Adaptive Card for Teams Workflows URLs) when an incident needs a person; `--notify-always` posts after every patrol. A failed post is a note on stderr and doesn't change the exit code, and the URL is never printed.

## 0.5.4 (2026-11-15)

- `python -m dataranger` now works, for when pip installs the `dataranger` command into a folder that is not on PATH (common on Windows).
- README: how DataRanger compares with tests, observability platforms and AI agents, and what data leaves your machine (none, in normal use).
- OpenSSF Best Practices passing badge. Added a security policy with private reporting and a 7-day first response, a code of conduct, and issue and pull request templates.
- `ruff` runs in CI on every change, and the CI and release workflows run with a read-only token by default.

## 0.5.3 (2026-11-15)

- Version number brought in line with the release tag. The `v0.5.2` tag (Zenodo 10.5281/zenodo.24240657) holds the same code but still reported 0.5.1, so its PyPI publish was refused; the release workflow now stops at once if the tag and the package version differ.

- `dataranger.repair.cells.certify_remainder` and `remainder_cutoff`: an exact certificate for cell repair on a finite table. Label a random sample of rows; with probability at least 1 - delta, at most a share alpha of the rows nobody labeled end with a wrong change. Checked by simulation in `tests/test_finite_population.py`.
- Real revisions of a public feed (`benchmarks/real_feed/`, `results/real_feed/`): the gate on three years of the Johns Hopkins COVID-19 US state reports, with 150 state-days adjudicated by hand.
- Benchmarks for the paper revision: certification per table on 1,000 held-out tables (`benchmarks/analyze_cluster.py`), escalation reasons and the harder mix certified per table (`benchmarks/analyze_cluster_extra.py`, `benchmarks/run_hard_cohort.py`), cell repair with the exact certificate (`benchmarks/run_cells2.py`), and the paper's table rows generated from the result files (`benchmarks/paper_tables.py`).

## 0.5.1 (2026-11-13)

- First PyPI release of the 0.5 line. The `v0.5.0` tag works for the GitHub Action, but its PyPI publish stopped at the release tests, which ran without the test dependencies. The release workflow now installs them the same way CI does.
- Snowflake: `SNOWFLAKE_PASSCODE` for multi-factor logins, a demo you can run on a trial account in `examples/snowflake`, and the connector's own `FutureWarning` no longer prints.

## 0.5.0 (2026-11-13)

DataRanger now reads from where the data lives and runs in CI.

- **Snowflake source.** `dataranger patrol --snowflake` reads a fact table, its reference table and control totals with three read-only queries. Credentials come from `SNOWFLAKE_*` environment variables or a named connection. Install with `pip install "dataranger[snowflake]"`.
- **dbt source.** `dataranger patrol --dbt-model fct_payments` patrols the table behind a dbt model, on DuckDB or Snowflake targets. The column mapping can live in the model's `meta: dataranger:` block. Install with `pip install "dataranger[dbt]"`. A runnable project is in `examples/dbt/`.
- **GitHub Action.** `uses: akshaysharma1088/dataranger@v0.5.0` runs a patrol in CI, writes a job summary, uploads the report and fails the job when an incident needs a person.
- `--days N` patrols only the most recent days, for every source.
- `--summary-md PATH` appends a Markdown summary of the patrol to a file.
- Two new MCP tools, `patrol_snowflake` and `patrol_dbt`.

## 0.4.2 (2026-11-12)

Clearer MCP tool definitions, so agents pick the right tool and use it correctly.

- Every tool now says what a patrol checks, when to use it instead of its siblings, what it reads and writes, and what it returns.
- Every parameter has its own description in the tool schema, and the patrol tools declare an output schema.
- Tools carry MCP hints: `get_incident` is marked read-only, and none are destructive or reach the network.
- Requires `mcp>=1.23`.

## 0.4.1 (2026-11-12)

- Listed in the official [MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.akshaysharma1088/dataranger`. Each release now publishes there automatically.
- `mcp` is now a core dependency, so `uvx dataranger mcp` runs the server with nothing to install first. `pip install "dataranger[mcp]"` still works.
- New Colab demo notebook with an "Open in Colab" badge in the README. (#44, thanks @KingEmma7)

## 0.4.0 (2026-11-12)

DataRanger now works as a guardrail for AI agents.

- **MCP server.** `dataranger mcp` lets Claude, Cursor, VS Code and other MCP clients patrol data before they trust it. Tools: `patrol_duckdb`, `patrol_files`, `get_incident` and `run_demo`. Inputs are opened read-only and nothing is written back. Install with `pip install "dataranger[mcp]"`.
- A wrong column mapping (for example `--key wrong_id`) now stops with a clear error that lists the table's columns, instead of being silently ignored. (#42, thanks @ompatil1906)
- New example: run a nightly patrol with GitHub Actions, in `examples/scheduled/`. (#38, thanks @KingEmma7)

## 0.3.0 (2026-11-11)

DataRanger's first community release: every change below came from outside contributors.

- `patrol` reads CSV, TSV and Parquet files, not only DuckDB tables. (#24, thanks @Hayabusa-YL)
- Schema-qualified table names such as `gold.payments` work with `patrol --db`. (#23, thanks @bfs2021)
- `patrol` prints the fixed / left alone / escalated breakdown, like `demo`. (#25, thanks @kunal-dangi)
- `patrol --json` prints a machine-readable summary, and `--fail-on-escalate` exits with code 2 when a person needs to look. (#27, thanks @Sarbajit-Sengupta)
- `calibrate` validates the labels file and reports bad verdicts with their spreadsheet row numbers. (#34, thanks @sarankumar1325)
- Reports and audit files are written as UTF-8 on every platform. (#33, thanks @jwalith4418-Mj)
- Each patrol also writes `incidents.csv`, one row per incident, for spreadsheet triage. (#36, thanks @Mnvv08)
- Tests for `calibrate` (#26, thanks @Sarbajit-Sengupta), and CI on Python 3.10 to 3.13 (#35, thanks @Mnvv08).

## 0.2.1 (2026-10-30)

- First public release on PyPI.
