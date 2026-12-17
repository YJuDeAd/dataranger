import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from dataranger.bench import generate, inject
from dataranger.cli import main
from dataranger.notify import payload, post


@pytest.fixture
def webhook():
    """A local incoming-webhook stand-in that records each JSON body it gets."""
    received, status = [], {"code": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append({"type": self.headers["Content-Type"], "body": json.loads(body)})
            self.send_response(status["code"])
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/hooks/secret-token", received=received,
                          status=status)
    server.shutdown()
    server.server_close()


@pytest.fixture
def patrol_args(tmp_path):
    case = inject(generate(7, "small", n_days=40))
    for name, frame in (("facts", case.warehouse["transactions"]),
                        ("refs", case.warehouse["customers"]),
                        ("manifest", case.manifest)):
        frame.to_csv(tmp_path / f"{name}.csv", index=False)
    return ["patrol", "--facts-file", str(tmp_path / "facts.csv"),
            "--ref-file", str(tmp_path / "refs.csv"),
            "--manifest-file", str(tmp_path / "manifest.csv"),
            "--table", "gold.payments", "--out", str(tmp_path / "report")]


@pytest.fixture
def clean_patrol(tmp_path, monkeypatch):
    import dataranger.patrol as patrol_module

    monkeypatch.setattr(patrol_module, "from_files", lambda *args: (None, None, None))
    monkeypatch.setattr(patrol_module, "patrol",
                        lambda *args, **kwargs: SimpleNamespace(incidents=[], days=[1, 2], rows=10))
    monkeypatch.setattr(patrol_module, "write_outputs", lambda *args, **kwargs: None)
    return ["patrol", "--facts-file", "facts.csv", "--ref-file", "refs.csv",
            "--manifest-file", "manifest.csv", "--table", "gold.payments", "--out", str(tmp_path)]


def test_escalation_posts_the_summary(webhook, patrol_args, capsys):
    assert main(patrol_args + ["--notify-webhook", webhook.url]) == 0
    assert len(webhook.received) == 1
    message = webhook.received[0]
    assert message["type"] == "application/json"
    text = message["body"]["text"]
    assert set(message["body"]) == {"text"}
    assert "gold.payments" in text and "need a person" in text and "### Needs a person" in text
    assert "secret-token" not in capsys.readouterr().err


def test_webhook_is_read_from_the_environment(webhook, patrol_args, monkeypatch):
    monkeypatch.setenv("DATARANGER_WEBHOOK", webhook.url)
    assert main(patrol_args + ["--fail-on-escalate"]) == 2
    assert len(webhook.received) == 1


def test_clean_patrol_posts_nothing_unless_always(webhook, clean_patrol):
    assert main(clean_patrol + ["--notify-webhook", webhook.url]) == 0
    assert webhook.received == []
    assert main(clean_patrol + ["--notify-webhook", webhook.url, "--notify-always"]) == 0
    assert len(webhook.received) == 1
    assert "Nothing needs a person." in webhook.received[0]["body"]["text"]


def test_no_webhook_posts_nothing(webhook, clean_patrol, monkeypatch):
    monkeypatch.delenv("DATARANGER_WEBHOOK", raising=False)
    assert main(clean_patrol + ["--notify-always"]) == 0
    assert webhook.received == []


@pytest.mark.parametrize("fail_on_escalate, expected_code", [(False, 0), (True, 2)])
def test_failed_post_is_a_note_and_keeps_the_exit_code(webhook, patrol_args, capsys, fail_on_escalate,
                                                       expected_code):
    webhook.status["code"] = 500
    args = patrol_args + ["--notify-webhook", webhook.url, "--json"]
    if fail_on_escalate:
        args.append("--fail-on-escalate")
    assert main(args) == expected_code
    captured = capsys.readouterr()
    json.loads(captured.out)  # --json output stays clean
    assert "could not post to the webhook: HTTP 500" in captured.err
    assert "secret-token" not in captured.err and "127.0.0.1" not in captured.err


def test_post_never_names_the_url():
    # Port 9 (discard) on localhost refuses the connection in a test environment.
    reason = post("http://127.0.0.1:9/hooks/secret-token", "hi", timeout=2)
    assert reason and "secret-token" not in reason and "127.0.0.1" not in reason
    assert post("ftp://example.com/hook", "hi") == "the webhook URL must start with https:// (or http://)"


@pytest.mark.parametrize("url", ["http://[", "https://[::1/hooks/x"])
def test_malformed_url_is_a_short_failure_not_a_traceback(url):
    reason = post(url, "hi")
    assert reason == "ValueError"
    assert "hooks" not in reason


@pytest.mark.parametrize("url", ["https://hooks.slack.com/services/T/B/x",
                                 "https://example.webhook.office.com/webhookb2/x"])
def test_slack_and_classic_teams_get_bare_text(url):
    assert payload(url, "3 need a person") == {"text": "3 need a person"}


@pytest.mark.parametrize("url", [
    "https://prod-12.westus.logic.azure.com:443/workflows/abc/triggers/manual/paths/invoke?sig=x",
    "https://default1234.56.environment.api.powerplatform.com/powerautomate/automations/direct/x",
])
def test_teams_workflows_get_an_adaptive_card_with_the_same_text(url):
    body = payload(url, "| table |\n3 need a person")
    assert body["type"] == "message"
    (attachment,) = body["attachments"]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    card = attachment["content"]
    assert card["type"] == "AdaptiveCard"
    assert card["body"] == [{"type": "TextBlock", "text": "| table |\n3 need a person", "wrap": True}]


@pytest.mark.parametrize("url", ["https://discord.com/api/webhooks/1/abc", "https://discordapp.com/api/webhooks/1/abc",
                                 "https://ptb.discord.com/api/webhooks/1/abc"])
def test_discord_gets_content_not_text(url):
    assert payload(url, "3 need a person") == {"content": "3 need a person"}


def test_discord_summary_over_the_limit_is_cut_at_a_line_break_with_a_count():
    rows = [f"| 2026-01-{day:02d} | nulls | dedupe |" for day in range(1, 31)] * 3
    text = "\n".join(["## DataRanger patrol", "", "| Partition | Problems | Best-supported fix |", "|---|---|---|"] + rows)
    assert len(text) > 2000
    content = payload("https://discord.com/api/webhooks/1/abc", text)["content"]
    assert set(payload("https://discord.com/api/webhooks/1/abc", text)) == {"content"}
    assert len(content) <= 2000
    body, last = content.rsplit("\n", 1)
    assert all(line in text.splitlines() for line in body.splitlines())
    kept = sum(line.startswith("| 2026") for line in body.splitlines())
    assert last == f"... {len(rows) - kept} more partitions left out, see the report."


def test_slack_payload_is_not_shortened():
    text = "x\n" * 3000
    assert payload("https://hooks.slack.com/services/T/B/x", text) == {"text": text}


def test_google_chat_renders_plain_lines_without_table_pipes():
    url = "https://chat.googleapis.com/v1/spaces/AAAA/messages?key=k&token=t"
    text = "\n".join([
        "## DataRanger patrol: `payments`",
        "",
        "**2 incidents** across 2 days: **1 need a person**.",
        "",
        "### Needs a person",
        "",
        "| Partition | Problems | Best-supported fix |",
        "|---|---|---|",
        "| 2026-03-01 | nulls | dedupe |",
    ])
    body = payload(url, text)
    assert set(body) == {"text"}
    rendered = body["text"]
    assert "|" not in rendered
    assert "*DataRanger patrol: `payments`*" in rendered
    assert "*2 incidents* across 2 days: *1 need a person*." in rendered
    assert "- 2026-03-01, nulls, dedupe" in rendered


def test_google_chat_summary_over_the_limit_is_cut_at_a_line_break_with_a_count():
    url = "https://chat.googleapis.com/v1/spaces/AAAA/messages?key=k&token=t"
    rows = [f"| 2026-01-{day:02d} | missing_rows, nulls | dedupe_by_key |" for day in range(1, 31)] * 5
    text = "\n".join(["## DataRanger patrol", "", "| Partition | Problems | Best-supported fix |", "|---|---|---|"] + rows)
    body = payload(url, text)
    assert set(body) == {"text"}
    rendered = body["text"]
    assert len(rendered) <= 4096
    assert "|" not in rendered
    head, last = rendered.rsplit("\n", 1)
    kept = sum(line.startswith("- 2026-01-") for line in head.splitlines())
    assert kept > 0
    assert last == f"... {len(rows) - kept} more partitions left out, see the report."


PAGERDUTY_URL = "https://events.pagerduty.com/v2/enqueue"
ROUTING_KEY = "R0UT1NGKEY0123456789abcdefABCDEF"


@pytest.fixture
def pagerduty(monkeypatch):
    """Stands in for PagerDuty's Events API: records each request ``post`` would send to it."""
    sent = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"status": "success"}'

    def urlopen(request, timeout):
        sent.append({"url": request.full_url, "type": request.get_header("Content-type"),
                     "body": json.loads(request.data)})
        return Response()

    monkeypatch.setattr("dataranger.notify.urllib.request.urlopen", urlopen)
    monkeypatch.setenv("DATARANGER_PAGERDUTY_ROUTING_KEY", ROUTING_KEY)
    return sent


def test_pagerduty_gets_a_trigger_event_with_the_routing_key(pagerduty, patrol_args, capsys):
    assert main(patrol_args + ["--notify-webhook", PAGERDUTY_URL]) == 0
    (request,) = pagerduty
    assert request["url"] == PAGERDUTY_URL and request["type"] == "application/json"
    body = request["body"]
    assert body["routing_key"] == ROUTING_KEY and body["event_action"] == "trigger"
    event = body["payload"]
    assert event["severity"] == "error" and event["source"] == "gold.payments"
    assert event["summary"].startswith("DataRanger patrol of gold.payments: ")
    assert "need a person" in event["summary"] and "Needs a person: " in event["summary"]
    assert "**" not in event["summary"] and "|" not in event["summary"]
    assert "### Needs a person" in event["custom_details"]["patrol summary"]
    captured = capsys.readouterr()
    assert ROUTING_KEY not in captured.out + captured.err


@pytest.mark.parametrize("url", [PAGERDUTY_URL, "https://events.eu.pagerduty.com/v2/enqueue"])
def test_pagerduty_payload_for_a_patrol_where_nothing_needs_a_person(url, monkeypatch):
    monkeypatch.setenv("DATARANGER_PAGERDUTY_ROUTING_KEY", ROUTING_KEY)
    text = "## DataRanger patrol: `gold.payments`\n\n**0 incidents** across 2 days and 10 rows: " \
           "0 fix proven safe, 0 checked and left alone, **0 need a person**.\n\nNothing needs a person.\n"
    event = payload(url, text)["payload"]
    assert event["severity"] == "info"
    assert event["summary"] == ("DataRanger patrol of gold.payments: 0 incidents across 2 days and 10 rows: "
                                "0 fix proven safe, 0 checked and left alone, 0 need a person.")


@pytest.mark.parametrize("fail_on_escalate, expected_code", [(False, 0), (True, 2)])
def test_pagerduty_without_a_routing_key_is_a_note_and_sends_nothing(pagerduty, patrol_args, capsys, monkeypatch,
                                                                    fail_on_escalate, expected_code):
    monkeypatch.delenv("DATARANGER_PAGERDUTY_ROUTING_KEY")
    args = patrol_args + ["--notify-webhook", PAGERDUTY_URL, "--json"]
    if fail_on_escalate:
        args.append("--fail-on-escalate")
    assert main(args) == expected_code
    assert pagerduty == []
    captured = capsys.readouterr()
    json.loads(captured.out)  # --json output stays clean
    assert ("could not post to the webhook: set DATARANGER_PAGERDUTY_ROUTING_KEY to the routing key of a "
            "PagerDuty service; nothing was sent") in captured.err


def test_a_failed_pagerduty_post_never_shows_the_routing_key(monkeypatch):
    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 400, f"bad key {ROUTING_KEY}", None, None)

    monkeypatch.setattr("dataranger.notify.urllib.request.urlopen", refused)
    monkeypatch.setenv("DATARANGER_PAGERDUTY_ROUTING_KEY", ROUTING_KEY)
    assert post(PAGERDUTY_URL, "## DataRanger patrol: `t`\n") == "HTTP 400"


def test_pagerduty_summary_over_the_limit_is_cut_at_a_partition_with_a_count(monkeypatch):
    monkeypatch.setenv("DATARANGER_PAGERDUTY_ROUTING_KEY", ROUTING_KEY)
    problems = "missing_rows, nulls, duplicate_keys, late_rows, amount_outliers"
    rows = [f"| 2026-01-{day:02d} | {problems} | dedupe_by_key |" for day in range(1, 21)]  # 20, the most markdown() lists
    text = "\n".join(["## DataRanger patrol: `gold.payments`", "",
                      "**140 incidents** across 90 days and 1,000,000 rows: 0 fix proven safe, "
                      "0 checked and left alone, **140 need a person**.", "", "### Needs a person", "",
                      "| Partition | Problems | Best-supported fix |", "|---|---|---|"] + rows
                     + ["| ... | 120 more in the report | |"])
    summary = payload(PAGERDUTY_URL, text)["payload"]["summary"]
    assert len(summary) <= 1024
    kept = summary.count("2026-01-")
    assert 0 < kept < len(rows)
    assert f"Needs a person: 2026-01-01 ({problems}); 2026-01-02 ({problems})" in summary
    assert summary.endswith(f" ... {140 - kept} more partitions left out, see the report.")


def test_repeat_patrols_of_a_table_send_the_same_pagerduty_dedup_key(pagerduty, patrol_args):
    other_table = [arg if arg != "gold.payments" else "gold.refunds" for arg in patrol_args]
    for args in (patrol_args, patrol_args, other_table):
        assert main(args + ["--notify-webhook", PAGERDUTY_URL]) == 0
    first, second, other = (request["body"]["dedup_key"] for request in pagerduty)
    assert first == second == "dataranger:gold.payments"
    assert other == "dataranger:gold.refunds"


def test_pagerduty_dedup_key_falls_back_to_a_fixed_value_without_a_table(monkeypatch):
    monkeypatch.setenv("DATARANGER_PAGERDUTY_ROUTING_KEY", ROUTING_KEY)
    assert payload(PAGERDUTY_URL, "Nothing needs a person.\n")["dedup_key"] == "dataranger"


def test_pagerduty_does_not_change_the_other_payloads(monkeypatch):
    monkeypatch.setenv("DATARANGER_PAGERDUTY_ROUTING_KEY", ROUTING_KEY)
    assert payload("https://hooks.slack.com/services/T/B/x", "hi") == {"text": "hi"}
    assert payload("https://discord.com/api/webhooks/1/abc", "hi") == {"content": "hi"}
    assert payload("https://chat.googleapis.com/v1/spaces/AAAA/messages?key=k", "hi") == {"text": "hi"}
    assert payload("https://pagerduty.example.com/v2/enqueue", "hi") == {"text": "hi"}
