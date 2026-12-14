# Frequently asked questions

**Do I need an LLM or API key?** No. Normal patrols use deterministic rules and templates. Language models are optional benchmark proposers.

**Does a patrol overwrite my warehouse?** Default patrols produce proposed fixed versions and audit reports rather than overwriting source tables. See [security](privacy.md).

**Do matching totals prove each row is correct?** No. Aggregate equality cannot detect all row-level errors. See the [user guide](guide.md) for optional evidence and limitations.

**What if the CLI is not recognized on Windows?** Try `python -m dataranger`. For common CLI errors and fixes, see the [troubleshooting guide](troubleshooting.md).

**Does BigQuery work?** Experimental; the README notes testing with a stand-in client.

**Can I reproduce results?** See [benchmarks](benchmarks.md) and [citation information](research.md).

**Is DataRanger free?** Yes. It is open source under the MIT license. Install it with `pip install dataranger`; no account is needed.

**What does it work with?** Snowflake, dbt, DuckDB, and CSV, TSV, Parquet and JSON Lines files, on Python 3.10 or later. It runs from the command line, GitHub Actions, Airflow, Docker or as an MCP server. BigQuery is experimental.

**How well does it work?** On the DQ-Repair benchmark (6,600 incidents) the calibrated policy handled 58.6% of incidents without a person and left a wrong fix in 0.56%. These are author-reported results, not production guarantees. See [benchmarks](benchmarks.md).

**Who maintains it?** Akshay Sharma, with fixes and features from outside contributors. Ask questions in [GitHub Discussions](https://github.com/akshaysharma1088/dataranger/discussions).

**Who is Ranger Zero?** The DataRanger mascot, and the helper in the corner of this site. It searches these pages in your browser and shows the passage that fits your question. It is not a language model, and nothing you type is sent anywhere.
