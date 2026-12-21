"""DataRanger command line: demo, patrol, totals, calibrate, bench, plan and mcp."""
import argparse
import os
import sys

from . import __version__
from .completion import RENDERERS, SHELLS
from ._file_formats import INPUT_FORMATS

STAGES = [
    ("Detect", "rules and statistics find the problem; no LLM"),
    ("Diagnose", "the alerts that fired point to the possible causes; no LLM"),
    ("Propose fix", "candidate fixes from a fixed menu of templates; no LLM in a patrol"),
    ("Verify", "pipeverify checks the fix against source data, on a copy"),
    ("Gate", "apply as a new version if proven and low risk; otherwise escalate"),
    ("Report", "every decision lands on the dashboard and the audit log"),
]


def _bounded_float(name, low, high, *, include_low):
    """argparse type: a float in (low, high) or [low, high], with a short message saying what is allowed."""
    allowed = f"{'from' if include_low else 'strictly between'} {low:g} {'to' if include_low else 'and'} {high:g}"

    def parse(text):
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number {allowed}, got {text!r}") from None
        ok = (low <= value <= high) if include_low else (low < value < high)
        if not ok:  # also rejects nan
            raise argparse.ArgumentTypeError(f"{name} must be {allowed}, got {text}")
        return value

    return parse


# The calibration grid in repair/gate.py ends at 0.5, so a larger threshold was never certified.
gate_threshold = _bounded_float("threshold", 0.0, 0.5, include_low=True)
probability = {name: _bounded_float(name, 0.0, 1.0, include_low=False) for name in ("alpha", "delta")}


def print_summary(res, out, json_output=False, metadata_report=None, quiet=False):
    n = {d: sum(r["decision"] == d for r in res.incidents)
         for d in ("auto-fixed", "no action needed", "escalate", "still open")}
    if json_output:
        import json
        from pathlib import Path

        payload = {"incidents": len(res.incidents), "auto_fixed": n["auto-fixed"],
                  "no_action": n["no action needed"], "escalate": n["escalate"],
                  "report": str(Path(out) / "dashboard.html")}
        if n["still open"]:
            payload["still_open"] = n["still open"]
        if metadata_report is not None:
            payload["metadata"] = metadata_report.to_dict()
        held = [r for r in res.incidents if r.get("restricted_by")]
        if held:
            payload["held_by_playbook"] = [{"partition": r["partition"], "rule": r["restricted_by"]["rule"]} for r in held]
        if any("runbooks" in r for r in res.incidents):
            payload["runbooks"] = [{"partition": r.get("partition") or "table-level",
                                    "matches": [{k: h[k] for k in ("file", "heading", "page")} for h in r["runbooks"]]}
                                   for r in res.incidents if r.get("runbooks")]
        print(json.dumps(payload))
        return
    if quiet and not (n["escalate"] or n["still open"]):
        return  # a nightly job wants an empty log when no incident needs a person
    still_open = f", {n['still open']} still waiting on late data" if n["still open"] else ""
    print(f"{len(res.incidents)} incidents: {n['auto-fixed']} fixed, {n['no action needed']} checked and left alone, "
          f"{n['escalate']} for you{still_open}. Report: {out}/dashboard.html")
    held = sum(bool(r.get("restricted_by")) for r in res.incidents)
    if held:
        print(f"{held} proven fix{'es were' if held != 1 else ' was'} held for a person by your playbook.")
    if metadata_report is not None:
        print(metadata_report.coverage_line())


def duckdb_error():
    """DuckDB's base exception class, imported only when a command needs it."""
    import duckdb
    return duckdb.Error


def _open_dashboard(out, *, protect_stdout=False):
    """Open the finished report, without making browser availability a requirement."""
    import webbrowser
    from contextlib import ExitStack, redirect_stdout
    from pathlib import Path

    dashboard = Path(out).resolve() / "dashboard.html"
    try:
        with ExitStack() as stack:
            if protect_stdout and sys.stdout is not None:
                # Browser launchers can also write through the stdout inherited by child processes.
                sys.stdout.flush()
                sink = stack.enter_context(open(os.devnull, "w"))
                saved_stdout = os.dup(1)
                stack.callback(os.close, saved_stdout)
                os.dup2(sink.fileno(), 1)
                stack.callback(os.dup2, saved_stdout, 1)
                stack.enter_context(redirect_stdout(sink))
            opened = webbrowser.open(dashboard.as_uri())
    except (webbrowser.Error, OSError, ValueError, IndexError):
        # webbrowser can also fail while parsing a malformed BROWSER command.
        opened = False
    if not opened and sys.stderr is not None:
        print(f"Could not open a browser; open {dashboard} manually.", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    """The command line parser.

    Built in one place so the shell completion scripts can read it: `dataranger completion`
    renders its word lists from this parser, so a new option needs no second edit.
    """
    parser = argparse.ArgumentParser(prog="dataranger", description=__doc__)
    parser.add_argument("--version", action="version", version=f"dataranger {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("plan", help="show the patrol loop DataRanger will run")
    sub.add_parser("mcp", help="run DataRanger as an MCP server for AI agents (stdio)")
    b = sub.add_parser("bench", help="generate a DQ-Repair case and run the detectors on it")
    b.add_argument("--size", choices=["small", "medium", "large"], default="small")
    b.add_argument("--seed", type=int, default=1)
    dm = sub.add_parser("demo", help="patrol a generated table with planted problems and write the report")
    dm.add_argument("--out", default="dataranger-demo")
    dm.add_argument("--seed", type=int, default=7)
    dm.add_argument("--open", action="store_true", help="open the generated dashboard in your browser")
    dm.add_argument("--runbooks", metavar="FOLDER", default=None,
                    help="a folder of fix procedures to show next to the incidents (try examples/runbooks)")
    pt = sub.add_parser("patrol", help="patrol your own tables: DuckDB, CSV/Parquet files, Snowflake, Postgres, "
                                       "MySQL, MariaDB or dbt models")
    src = pt.add_argument_group("DuckDB, Snowflake, Postgres or MySQL source")
    src.add_argument("--db", help="DuckDB database file")
    src.add_argument("--snowflake", nargs="?", const="", metavar="CONNECTION",
                     help="read from Snowflake; optionally name a connection from ~/.snowflake/connections.toml, "
                          "otherwise SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER and friends are used")
    src.add_argument("--postgres", nargs="?", const="", metavar="ENV_VAR",
                     help="read from Postgres; the DSN comes from DATARANGER_POSTGRES_URL, or from the "
                          "environment variable named here, and is never a flag value")
    src.add_argument("--mysql", nargs="?", const="", metavar="ENV_VAR",
                     help="read from MySQL or MariaDB; the URL comes from DATARANGER_MYSQL_URL, or from the "
                          "environment variable named here, and is never a flag value")
    src.add_argument("--table", help="facts table (default report title when files are used)")
    src.add_argument("--ref-table", help="reference (customers) table")
    src.add_argument("--manifest-table", help="control totals: date, segment ('*' = total), n, amount")
    files = pt.add_argument_group("file source")
    files.add_argument("--facts-file", help=f"facts as {INPUT_FORMATS}")
    files.add_argument("--ref-file", help=f"reference (customers) as {INPUT_FORMATS}")
    files.add_argument("--manifest-file", help=f"control totals as {INPUT_FORMATS}")
    files.add_argument("--sheet", help="worksheet to read from an .xlsx workbook (default: the first sheet)")
    dbt = pt.add_argument_group("dbt source")
    dbt.add_argument("--dbt-model", help="dbt fact model to patrol; column mapping can live in its meta.dataranger block")
    dbt.add_argument("--dbt-project-dir", default=".", help="folder with dbt_project.yml (default: current folder)")
    dbt.add_argument("--dbt-ref-model", help="dbt model of the reference table (or meta.dataranger.ref_model)")
    dbt.add_argument("--dbt-manifest-model", help="dbt model of the control totals (or meta.dataranger.manifest_model)")
    dbt.add_argument("--dbt-target", help="dbt target to read from (default: the profile's default)")
    dbt.add_argument("--dbt-profiles-dir", help="folder with profiles.yml (default: DBT_PROFILES_DIR, the project, ~/.dbt)")
    pt.add_argument("--key", default=None, help="primary key column of the facts (default: txn_id)")
    pt.add_argument("--reference", default=None, help="facts column that points to the reference table (default: customer_id)")
    pt.add_argument("--ref-key", default=None, help="key column of the reference table (default: customer_id)")
    pt.add_argument("--date", default=None, help="partition date column (default: txn_date)")
    pt.add_argument("--segment", default=None, help="segment column, such as channel (default: channel)")
    pt.add_argument("--category", default=None, help="optional categorical column")
    pt.add_argument("--amount", default=None, help="amount column (default: amount)")
    pt.add_argument("--days", type=int, default=None, help="patrol only the last N days (recommended for warehouses)")
    pt.add_argument("--threshold", type=gate_threshold, default=None,
                    help="gate threshold, from 0 to 0.5 (default: benchmark-calibrated)")
    pt.add_argument("--lateness-days", type=int, default=None, metavar="N", help=(
        "a day that is short of its control totals stays 'still open' -- neither auto-fixed nor "
        "escalated -- for N days after it occurs, instead of reporting a late-arriving load as broken "
        "(default: 0, or meta.dataranger.lateness_days for a dbt source)"))
    pt.add_argument("--allow-ambiguous-autofix", action="store_true", help=(
        "apply the smallest-residual fix even when another candidate reconciles equally well but "
        "leaves different data, instead of escalating the ambiguous tie (previous behavior)"))
    pt.add_argument("--skip-metadata-check", action="store_true",
                    help="skip the read-only check for columns and tables with no business definition")
    pt.add_argument("--playbook", metavar="FILE", default=None, help=(
        "your team's own restrictions (.yml or .json), such as never fixing month-end days automatically. "
        "A restriction can only send a proven fix to a person, never the reverse"))
    pt.add_argument("--runbooks", metavar="FOLDER", default=None, help=(
        "a folder of your fix procedures (.docx, .pdf, .md, .txt): each incident that needs a person shows "
        "the matching sections as written. Runs locally and changes no decision. PDFs need the runbooks extra"))
    pt.add_argument("--out", default="dataranger-report")
    pt.add_argument("--open", action="store_true", help="open the generated dashboard in your browser")
    pt.add_argument("--json", action="store_true", help="print only a machine-readable JSON summary")
    pt.add_argument("--quiet", action="store_true", help=(
        "print nothing to stdout unless an incident needs review (for cron and CI logs); "
        "notes and errors on stderr stay, and the exit code does not change"))
    pt.add_argument("--summary-md", metavar="PATH", help="also append a Markdown summary to this file (for CI job summaries)")
    pt.add_argument("--fail-on-escalate", action="store_true", help="exit with code 2 if any incident needs review")
    pt.add_argument("--notify-webhook", metavar="URL", default=None,
                    help="post a summary to this Slack, Teams, Discord, Google Chat, Mattermost or Rocket.Chat "
                         "incoming webhook, or page "
                         "PagerDuty (needs DATARANGER_PAGERDUTY_ROUTING_KEY), when an incident needs a person "
                         "(default: DATARANGER_WEBHOOK)")
    pt.add_argument("--notify-always", action="store_true",
                    help="with a webhook, also post when nothing needs a person; on PagerDuty this resolves the "
                         "table's open alert")
    tt = sub.add_parser("totals", help="build control totals for patrol from the raw table, or from a trailer")
    tsrc = tt.add_argument_group("source (the raw or landing table the facts are loaded from)")
    tsrc.add_argument("--db", help="DuckDB database file")
    tsrc.add_argument("--snowflake", nargs="?", const="", metavar="CONNECTION",
                      help="read from Snowflake; optionally name a connection from ~/.snowflake/connections.toml, "
                           "otherwise SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER and friends are used")
    tsrc.add_argument("--table", help="source table in the DuckDB or Snowflake database")
    tsrc.add_argument("--facts-file", help=f"source as {INPUT_FORMATS}")
    tsrc.add_argument("--sheet", help="worksheet to read from an .xlsx workbook (default: the first sheet)")
    tt.add_argument("--date", default="txn_date", help="partition date column (default: txn_date)")
    tt.add_argument("--segment", default="channel", help="segment column, such as channel (default: channel)")
    tt.add_argument("--amount", default="amount", help="amount column (default: amount)")
    tt.add_argument("--days", type=int, default=None, help="compute totals only for the last N days (for --snowflake)")
    tt.add_argument("--key", help="primary key column; adds a hash total to each day so errors that cancel in the "
                                  "sums are still caught (patrol picks it up from the totals)")
    tt.add_argument("--extras", metavar="LIST", help="more control measures on each whole-day row, comma-separated: "
                    "hash_total (needs --key; --key alone adds it too) and min_max (min_amount and max_amount)")
    tt.add_argument("--distinct", metavar="COLUMN", action="append", default=[],
                    help="add distinct_<COLUMN>, the day's distinct count of this column, to each whole-day row "
                         "(repeat for more columns)")
    tr = tt.add_argument_group("source: a delivery file's trailer or a sidecar control file (issue #86)")
    tr.add_argument("--from-trailer", metavar="PATH", help="read one control total from this file's trailer line; a glob such as \"landing/payments_*.csv\" reads one per file (needs --trailer-date-pattern)")
    tr.add_argument("--trailer-date", metavar="DATE", help="business date the trailer's total covers (this or --trailer-date-pattern is required with --from-trailer)")
    tr.add_argument("--trailer-date-pattern", metavar="PATTERN",
                    help="take the business date from each file name, e.g. 'payments_{date:%%Y%%m%%d}.csv' (formats: %%Y %%y %%m %%d)")
    tr.add_argument("--trailer-segment", default="*", help="segment the trailer's total covers (default: '*', the whole day)")
    tr.add_argument("--trailer-count-field", metavar="FIELD", default="0",
                    help="which field holds the row count: a 0-based delimited field index, or start:end for fixed-width (default: 0)")
    tr.add_argument("--trailer-amount-field", metavar="FIELD", default="1",
                    help="which field holds the amount: a 0-based delimited field index, or start:end for fixed-width (default: 1)")
    tr.add_argument("--trailer-delimiter", default=",", help="field delimiter for a delimited trailer (default: ',')")
    tr.add_argument("--trailer-record-type-field", metavar="FIELD",
                    help="field that marks the trailer line among data rows (0-based index, or start:end for fixed-width); "
                         "omit to use the file's last non-blank line")
    tr.add_argument("--trailer-record-type-value", metavar="VALUE", help="value --trailer-record-type-field must equal")
    tr.add_argument("--compare-to", metavar="PATH", help="a totals file (from --table) to check the trailer against; "
                                                          "disagreement is reported and fails the command")
    tout = tt.add_argument_group("output (one of)")
    tout.add_argument("--out", metavar="PATH", help="write the totals to a .csv, .tsv, .parquet or .jsonl/.ndjson file")
    tout.add_argument("--out-table", help="create or replace this table in the --db database")
    cb = sub.add_parser("calibrate", help="choose the gate threshold from your own reviewed incidents")
    cb.add_argument("--audit", nargs="+", required=True, help="audit.jsonl files from past patrols")
    cb.add_argument("--labels", required=True, help="CSV with partition, verdict (right or wrong): was the chosen fix right?")
    cb.add_argument("--alpha", type=probability["alpha"], default=0.01,
                    help="highest share of wrong auto-fixes to allow, between 0 and 1 (default: 0.01)")
    cb.add_argument("--delta", type=probability["delta"], default=0.05,
                    help="chance the guarantee fails, between 0 and 1 (default: 0.05)")
    nt = sub.add_parser("note", help="record what was checked when resolving an escalated incident")
    nt.add_argument("--report", default="dataranger-report",
                    help="report folder containing incidents.csv (default: dataranger-report)")
    nt.add_argument("--partition", required=True, help="partition date of the escalated incident")
    nt.add_argument("--checked", required=True, help="what the hold was checked against")
    nt.add_argument("--decision", required=True, choices=["released", "kept", "fixed-by-hand"],
                    help="resolution decision (released, kept, or fixed-by-hand)")
    cp = sub.add_parser("completion", help="print a shell completion script for bash or zsh")
    cp.add_argument("shell", choices=list(SHELLS), help="shell to print the script for")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "calibrate":
        import json
        import pandas as pd
        from .repair.gate import calibrate
        try:
            lab = pd.read_csv(args.labels, dtype=str, keep_default_na=False)
        except pd.errors.EmptyDataError:
            lab = pd.DataFrame()
        if lab.empty:
            parser.error(f"{args.labels} has no reviewed incidents; add rows with partition and verdict (right or wrong).")
        missing = [col for col in ("partition", "verdict") if col not in lab.columns]
        if missing:
            raise SystemExit(f"{args.labels}: missing column(s) {', '.join(missing)}; "
                             "the labels CSV needs partition and verdict (right or wrong).")
        verdicts = lab["verdict"].str.strip().str.lower()
        bad = verdicts[~verdicts.isin(["right", "wrong"])]
        if len(bad):
            # Row numbers count the header as row 1, as a spreadsheet shows them.
            shown = ", ".join(f"row {i + 2}: {lab['verdict'][i]!r}" for i in bad.index[:5])
            more = f" and {len(bad) - 5} more" if len(bad) > 5 else ""
            raise SystemExit(f"{args.labels}: verdict must be right or wrong, got {shown}{more}.")
        verdict = dict(zip(lab["partition"].str.strip(), verdicts.eq("right")))
        recs = []
        for f in args.audit:
            with open(f, encoding="utf-8") as audit:
                for line in audit:
                    r = json.loads(line)
                    c = r.get("chosen")
                    if r["table_level"] or not c or str(r["partition"]) not in verdict:
                        continue
                    c["correct"] = verdict[str(r["partition"])]
                    recs.append({"table_level": False, "candidates": [c]})
        lam = calibrate(recs, args.alpha, args.delta)
        if lam < 0:
            print(f"{len(recs)} labeled incidents are not enough to certify alpha={args.alpha}; keep escalating.")
        else:
            print(f"threshold {lam:.4f} keeps wrong auto-fixes at or below {args.alpha:.1%} "
                  f"with {1 - args.delta:.0%} confidence ({len(recs)} labeled incidents). Use --threshold {lam:.4f}.")
        return 0
    if args.command == "totals":
        from pathlib import Path
        from .totals import build, check_output_path, write_file, write_table
        if args.from_trailer:
            import pandas as pd

            from .totals import TrailerFormat, _parse_field_spec, compare_trailer_to_computed, \
                control_totals_from_trailers, read_totals_file
            if args.db or args.snowflake is not None or args.table or args.facts_file:
                parser.error("totals: --from-trailer is its own source; don't also give --db/--table, --snowflake or --facts-file")
            if args.extras or args.distinct:
                parser.error("totals: --extras and --distinct are for totals built from a table or file, not --from-trailer")
            if args.days is not None:
                parser.error("totals: --days is only supported with --snowflake")
            if args.trailer_date and args.trailer_date_pattern:
                parser.error("totals: give --trailer-date or --trailer-date-pattern, not both")
            if not args.trailer_date and not args.trailer_date_pattern:
                parser.error("totals: --from-trailer needs --trailer-date (or --trailer-date-pattern)")
            if args.trailer_date and any(c in args.from_trailer for c in "*?["):
                parser.error("totals: a --from-trailer glob needs --trailer-date-pattern; --trailer-date would put every file on one day")
            if bool(args.out) == bool(args.out_table):
                parser.error("totals: give --out PATH or --out-table NAME")
            if args.out_table and not args.db:
                parser.error("totals: --out-table writes to the --db database; with --from-trailer use --out")
            if bool(args.trailer_record_type_field) != bool(args.trailer_record_type_value):
                parser.error("totals: --trailer-record-type-field needs --trailer-record-type-value, and the reverse")
            try:
                if args.out:
                    check_output_path(args.out)
                fmt = TrailerFormat(
                    count_field=_parse_field_spec(args.trailer_count_field),
                    amount_field=_parse_field_spec(args.trailer_amount_field),
                    delimiter=args.trailer_delimiter,
                    record_type_field=_parse_field_spec(args.trailer_record_type_field) if args.trailer_record_type_field else None,
                    record_type_value=args.trailer_record_type_value)
                totals = control_totals_from_trailers(args.from_trailer, fmt, args.trailer_date,
                                                      args.trailer_date_pattern, args.trailer_segment)
                if args.compare_to:
                    computed = read_totals_file(args.compare_to)
                    disagree = compare_trailer_to_computed(totals, computed)
                    if len(disagree):
                        raise SystemExit(f"totals: the trailer disagrees with {args.compare_to} on "
                                         f"{len(disagree)} row(s):\n{disagree.to_string(index=False)}")
                if args.out:
                    write_file(args.out, totals)
                else:
                    write_table(args.db, args.out_table, totals)
            except (ValueError, duckdb_error()) as e:
                raise SystemExit(f"totals: {e}") from None
            print(f"{len(totals)} control-total row(s) read from the trailer{'s' if len(totals) > 1 else ''} of "
                  f"{args.from_trailer} and written to "
                  f"{args.out or args.out_table}. Use them with patrol's --manifest-{'file' if args.out else 'table'}.")
            return 0
        from .totals import EXTRAS
        extras = [e.strip() for e in (args.extras or "").split(",") if e.strip()]
        unknown = [e for e in extras if e not in EXTRAS]
        if unknown:
            parser.error(f"totals: --extras {', '.join(unknown)}: expected {' or '.join(EXTRAS)}")
        if "hash_total" in extras and not args.key:
            parser.error("totals: --extras hash_total needs --key, the primary key column to hash")
        sources = [name for name, on in (("--db", bool(args.db)),
                                         ("--snowflake", args.snowflake is not None),
                                         ("--facts-file", bool(args.facts_file))) if on]
        if len(sources) != 1:
            parser.error("totals: give --db with --table, or --facts-file, or --snowflake with --table, or --from-trailer")
        if (args.db or args.snowflake is not None) and not args.table:
            parser.error(f"totals: {'--db' if args.db else '--snowflake'} needs --table")
        if args.table and not (args.db or args.snowflake is not None):
            parser.error("totals: --table needs --db or --snowflake; for a file use --facts-file")
        if bool(args.out) == bool(args.out_table):
            parser.error("totals: give --out PATH or --out-table NAME")
        if args.out_table and not args.db:
            parser.error("totals: --out-table writes to the --db database; with --facts-file or --snowflake use --out")
        if args.snowflake is not None and (args.key or extras or args.distinct):
            parser.error("totals: --key, --extras and --distinct are not yet supported with --snowflake")
        if args.days is not None and args.snowflake is None:
            parser.error("totals: --days is only supported with --snowflake")
        try:
            if args.out:
                check_output_path(args.out)
                if args.facts_file and Path(args.out).resolve() == Path(args.facts_file).resolve():
                    parser.error("totals: --out is the --facts-file; write the totals to another file")
            totals = build(db=args.db, table=args.table, facts_file=args.facts_file,
                           date=args.date, segment=args.segment, amount=args.amount, key=args.key,
                           min_max="min_max" in extras, distinct=args.distinct, sheet=args.sheet,
                           snowflake=args.snowflake, days=args.days)
            if args.out:
                write_file(args.out, totals)
            else:
                write_table(args.db, args.out_table, totals, source_table=args.table)
        except (ValueError, duckdb_error()) as e:
            raise SystemExit(f"totals: {e}") from None
        days = totals[args.date].nunique()
        print(f"{len(totals)} control-total rows for {days} day(s) written to {args.out or args.out_table}. "
              f"Use them with patrol's --manifest-{'file' if args.out else 'table'}.")
        return 0
    if args.command == "demo":
        from pathlib import Path
        from .bench import generate, inject
        from .patrol import Mapping, patrol, write_outputs
        from datetime import date, timedelta
        case = inject(generate(args.seed, "small", start=date.today() - timedelta(days=60)))
        res = patrol(case.warehouse["transactions"], case.warehouse["customers"],
                     case.manifest.rename(columns={"channel": "channel"}), Mapping(),
                     source_facts=case.source["transactions"])
        if args.runbooks:
            from . import runbooks
            try:
                notes = runbooks.attach(res.incidents, args.runbooks, table="demo.payments_daily")
            except ValueError as e:
                raise SystemExit(f"demo: {e}") from None
            for note in notes:
                print(f"dataranger: note: {note}", file=sys.stderr)
        write_outputs(res, Path(args.out), "DataRanger demo patrol", table="demo.payments_daily")
        print_summary(res, args.out)
        if args.open:
            _open_dashboard(args.out)
        return 0
    if args.command == "patrol":
        from pathlib import Path
        from .connectors import sql
        from .patrol import DEFAULT_LAMBDA, Mapping, from_duckdb, from_files, patrol, write_outputs
        if args.quiet and args.json:
            parser.error("patrol: --quiet and --json both control stdout; use one")
        table_given = [args.table, args.ref_table, args.manifest_table]
        file_given = [args.facts_file, args.ref_file, args.manifest_file]
        chosen = [name for name, on in (("--db", bool(args.db)), ("--snowflake", args.snowflake is not None),
                                        ("--postgres", args.postgres is not None),
                                        ("--mysql", args.mysql is not None),
                                        ("--dbt-model", bool(args.dbt_model)),
                                        ("--facts-file/--ref-file/--manifest-file", any(file_given))) if on]
        if len(chosen) > 1:
            parser.error(f"patrol: use one source, not both: {' and '.join(chosen)}")
        if not chosen:
            parser.error("patrol: give --db, --snowflake, --postgres or --mysql with "
                         "--table/--ref-table/--manifest-table, "
                         "or --facts-file/--ref-file/--manifest-file, or --dbt-model")
        given = {"key": args.key, "reference": args.reference, "date": args.date, "segment": args.segment,
                 "category": args.category, "amount": args.amount, "ref_key": args.ref_key}
        mp = Mapping(**{"category": None, **{k: v for k, v in given.items() if v is not None}})
        dbt_lateness = None
        meta_report = None
        try:
            if args.dbt_model:
                from .connectors.dbt import find_node, from_dbt, load_manifest, model_settings
                facts, refs, man, mp, table = from_dbt(
                    args.dbt_project_dir, args.dbt_model, mapping_overrides=given, ref_model=args.dbt_ref_model,
                    manifest_model=args.dbt_manifest_model, target=args.dbt_target,
                    profiles_dir=args.dbt_profiles_dir, days=args.days)
                try:
                    dbt_lateness = model_settings(find_node(load_manifest(args.dbt_project_dir), args.dbt_model)).get("lateness_days")
                except ValueError:
                    dbt_lateness = None
                # no metadata reader for Postgres: the check is skipped, and the docs say so
                if not args.skip_metadata_check and args.postgres is None:
                    from . import metadata as metamod
                    from .connectors.dbt import metadata_nodes
                    try:
                        meta_report = metamod.from_dbt(metadata_nodes(args.dbt_project_dir, args.dbt_model,
                                                                       ref_model=args.dbt_ref_model))
                    except ValueError:
                        meta_report = None
            elif args.snowflake is not None or args.db or args.postgres is not None or args.mysql is not None:
                source = ("--db" if args.db else "--postgres" if args.postgres is not None
                          else "--mysql" if args.mysql is not None else "--snowflake")
                missing = [n for n, v in zip(("--table", "--ref-table", "--manifest-table"), table_given) if not v]
                if missing:
                    parser.error(f"patrol: missing {', '.join(missing)} for the {source} source")
                table = args.table
                if args.db:
                    facts, refs, man = from_duckdb(args.db, args.table, args.ref_table, args.manifest_table,
                                                   args.days, mp.date)
                    facts, man = sql.filter_days(facts, man, mp, args.days)
                elif args.postgres is not None:
                    from .connectors.postgres import from_postgres
                    facts, refs, man = from_postgres(args.table, args.ref_table, args.manifest_table, mp,
                                                     days=args.days, dsn_env=args.postgres or None)
                elif args.mysql is not None:
                    from .connectors.mysql import from_mysql
                    facts, refs, man = from_mysql(args.table, args.ref_table, args.manifest_table, mp,
                                                  days=args.days, url_env=args.mysql or None)
                else:
                    from .connectors.snowflake import from_snowflake
                    facts, refs, man = from_snowflake(args.table, args.ref_table, args.manifest_table, mp,
                                                      days=args.days, connection=args.snowflake or None)
                # no metadata reader for Postgres or MySQL: the check is skipped, and the docs say so
                if not args.skip_metadata_check and args.postgres is None and args.mysql is None:
                    from . import metadata as metamod
                    try:
                        tables = [t for t in (args.table, args.ref_table) if t]
                        meta_report = metamod.from_duckdb(args.db, tables) if args.db else \
                            metamod.from_snowflake(tables, connection=args.snowflake or None)
                    except Exception:
                        meta_report = None
            else:
                missing = [n for n, v in zip(("--facts-file", "--ref-file", "--manifest-file"), file_given) if not v]
                if missing:
                    parser.error(f"patrol: missing {', '.join(missing)} for the file source")
                # only pass `sheet` when it was asked for, so a caller that stubs from_files keeps working
                workbook_sheet = {"sheet": args.sheet} if args.sheet else {}
                facts, refs, man = from_files(args.facts_file, args.ref_file, args.manifest_file,
                                              args.days, mp.date, **workbook_sheet)
                facts, man = sql.filter_days(facts, man, mp, args.days)
                table = args.table or Path(args.facts_file).stem
        except ValueError as e:
            raise SystemExit(f"patrol: {e}") from None
        if facts is not None and not len(facts):
            raise SystemExit("patrol: the facts table has no rows" + (f" in the last {args.days} days" if args.days else ""))
        lateness_days = args.lateness_days if args.lateness_days is not None else int(dbt_lateness or 0)
        rules = None
        if args.playbook:
            from .restrictions import load
            try:
                rules = load(args.playbook)
            except ValueError as e:
                raise SystemExit(f"patrol: {e}") from None
        res = patrol(facts, refs, man, mp, lam=args.threshold if args.threshold is not None else DEFAULT_LAMBDA,
                     lateness_days=lateness_days, detect_ties=not args.allow_ambiguous_autofix,
                     restrictions=rules, table=table)
        if args.runbooks:
            from . import runbooks
            try:
                notes = runbooks.attach(res.incidents, args.runbooks, table=table)
            except ValueError as e:
                raise SystemExit(f"patrol: {e}") from None
            for note in notes:  # a document that cannot be read is a note, never a failed patrol
                print(f"dataranger: note: {note}", file=sys.stderr)
        write_outputs(res, Path(args.out), f"DataRanger patrol: {table}", table=table, metadata_report=meta_report)
        if args.summary_md:
            from .summary import markdown
            with open(args.summary_md, "a", encoding="utf-8") as f:
                f.write(markdown(res, table, report=str(Path(args.out) / "dashboard.html")))
        print_summary(res, args.out, json_output=args.json, metadata_report=meta_report, quiet=args.quiet)
        escalated = any(r["decision"] == "escalate" for r in res.incidents)
        webhook = args.notify_webhook or os.environ.get("DATARANGER_WEBHOOK")
        if webhook and (escalated or args.notify_always):
            from .notify import post
            from .summary import markdown
            failed = post(webhook, markdown(res, table, report=str(Path(args.out) / "dashboard.html")))
            if failed:  # a note only: the patrol itself worked, so the exit code stays as it is
                print(f"dataranger: note: could not post to the webhook: {failed}", file=sys.stderr)
        if args.open:
            _open_dashboard(args.out, protect_stdout=args.json or args.quiet)
        return 2 if args.fail_on_escalate and escalated else 0
    if args.command == "bench":
        from .bench import detect, generate, inject, score
        inst = generate(args.seed, args.size)
        case = inject(inst)
        s = score(detect(case.warehouse, inst.days), case.issues)
        for r in s["issues"]:
            status = ("flagged (decoy: leave alone)" if r["flagged"] else "not flagged") if r["decoy"] else \
                ("caught" if r["caught"] else "missed")
            print(f"{r['issue']} {r['kind']:<15} {status}")
        print(f"false alarms on clean partitions: {len(s['false_alarms'])}")
        return 0
    if args.command == "mcp":
        from .mcp_server import main as mcp_main
        mcp_main()
        return 0
    if args.command == "note":
        import json
        from datetime import datetime, timezone
        from pathlib import Path
        import pandas as pd

        checked = args.checked.strip()
        if not checked:
            raise SystemExit("note: --checked must not be empty.")
        report_dir = Path(args.report)
        incidents_path = report_dir / "incidents.csv"
        if not incidents_path.is_file():
            raise SystemExit(f"note: {incidents_path} does not exist; run patrol or demo first.")
        incidents = pd.read_csv(incidents_path, dtype=str, keep_default_na=False)
        partition = args.partition.strip()
        matches = incidents[incidents["partition"].str.strip() == partition]
        if matches.empty:
            raise SystemExit(f"note: unknown partition {partition!r} in {incidents_path}.")
        if not (matches["decision"].str.strip() == "escalate").any():
            decisions = ", ".join(sorted(set(matches["decision"].str.strip())))
            raise SystemExit(f"note: partition {partition!r} was not escalated (decision: {decisions}).")
        entry = {
            "partition": partition,
            "decision": args.decision,
            "checked": checked,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        resolutions_path = report_dir / "resolutions.jsonl"
        with open(resolutions_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        print(f"Recorded {args.decision} note for {partition} in {resolutions_path}.")
        return 0
    if args.command == "plan":
        for i, (name, what) in enumerate(STAGES, 1):
            print(f"{i}. {name}: {what}")
        return 0
    if args.command == "completion":
        print(RENDERERS[args.shell](parser), end="")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
