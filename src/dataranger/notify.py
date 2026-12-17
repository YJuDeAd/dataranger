"""Post a patrol summary to a Slack, Microsoft Teams, Discord or Google Chat incoming webhook, or page PagerDuty."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TIMEOUT = 10  # seconds; a slow chat service must not hold up a nightly job

# Teams webhooks made with the Workflows app (the replacement for the retired Office 365
# connectors) are served from these hosts and want an Adaptive Card, not a bare "text".
TEAMS_WORKFLOW_HOSTS = (".logic.azure.com", ".powerplatform.com")

# Discord webhooks want {"content": ...} and refuse a message of more than 2,000 characters.
DISCORD_HOSTS = ("discord.com", "discordapp.com")
DISCORD_LIMIT = 2000

# Google Chat incoming webhooks want {"text": ...}, support *bold* (not Markdown tables),
# and enforce a 4,096-character limit per message.
GOOGLE_CHAT_HOSTS = ("chat.googleapis.com",)
GOOGLE_CHAT_LIMIT = 4096

# PagerDuty's Events API v2 wants a trigger event that carries a routing key, which is read from the
# environment because the URL alone is the same for every PagerDuty service. Its summary holds at most
# 1,024 characters.
PAGERDUTY_HOSTS = ("events.pagerduty.com", "events.eu.pagerduty.com")
PAGERDUTY_KEY_ENV = "DATARANGER_PAGERDUTY_ROUTING_KEY"
PAGERDUTY_SUMMARY_LIMIT = 1024
PAGERDUTY_DEDUP_KEY_LIMIT = 255

_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+$")


def _discord_content(text: str) -> str:
    """``text`` cut at a line break to fit Discord's limit, ending with a line that counts what was left out."""
    if len(text) <= DISCORD_LIMIT:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > DISCORD_LIMIT - 80:  # room for the closing line
            break
        kept.append(line)
        size += len(line) + 1
    left_out = 0
    for line in lines[len(kept):]:
        more = re.search(r"\|\s*\.\.\.\s*\|\s*(\d+) more", line)
        if more:
            left_out += int(more.group(1))
        elif line.startswith("| ") and not line.startswith("| Partition"):
            left_out += 1
    note = f"... {left_out} more partitions left out, see the report." if left_out else "... cut to fit Discord's limit."
    return "\n".join(kept) + "\n" + note


def _format_google_chat_lines(text: str) -> list[tuple[str, bool, int]]:
    """Convert Markdown summary text into Google Chat lines: (line, is_partition_row, overflow_count)."""
    out: list[tuple[str, bool, int]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if _TABLE_SEP_RE.match(stripped):
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if cells and cells[0] == "Partition":
                continue
            more = re.match(r"^(\d+) more", cells[1]) if len(cells) >= 2 and cells[0] == "..." else None
            if more:
                out.append((f"... {cells[1]}", False, int(more.group(1))))
                continue
            non_empty = [c for c in cells if c]
            if non_empty:
                line = "- " + ", ".join(non_empty)
                line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
                out.append((line, True, 0))
            continue
        heading = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if heading:
            out.append((f"*{heading.group(1)}*", False, 0))
            continue
        converted = re.sub(r"\*\*(.+?)\*\*", r"*\1*", raw)
        out.append((converted, False, 0))
    return out


def _google_chat_text(text: str) -> str:
    """Format ``text`` for Google Chat (no raw Markdown tables) and cut at a line break to fit its 4,096-char limit."""
    formatted = _format_google_chat_lines(text)
    rendered = "\n".join(line for line, _, _ in formatted)
    if len(rendered) <= GOOGLE_CHAT_LIMIT:
        return rendered
    kept: list[str] = []
    size = 0
    for line, _, _ in formatted:
        if size + len(line) + 1 > GOOGLE_CHAT_LIMIT - 80:  # room for the closing line
            break
        kept.append(line)
        size += len(line) + 1
    left_out = 0
    for _, is_partition, overflow in formatted[len(kept):]:
        if overflow:
            left_out += overflow
        elif is_partition:
            left_out += 1
    note = (
        f"... {left_out} more partitions left out, see the report."
        if left_out
        else "... cut to fit Google Chat's limit."
    )
    return "\n".join(kept) + "\n" + note


def _pagerduty_summary(text: str) -> tuple[str, str]:
    """The table name and a one-line summary of ``text``: the incident counts, then the partitions that need a
    person, cut at a partition to fit PagerDuty's limit with a count of what was left out."""
    table, counts, partitions, left_out = "", "", [], 0
    for raw in text.splitlines():
        line = raw.strip()
        title = re.match(r"^##\s+DataRanger patrol:\s*(.+)$", line)
        if title:
            table = title.group(1).strip("` ")
        elif line.startswith("**") and " incidents** " in line:
            counts = line.replace("**", "")
        elif line.startswith("|") and not _TABLE_SEP_RE.match(line):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 2 or cells[0] == "Partition":
                continue
            more = re.match(r"^(\d+) more", cells[1]) if cells[0] == "..." else None
            if more:
                left_out += int(more.group(1))
            else:
                partitions.append(f"{cells[0]} ({cells[1]})")
    head = f"DataRanger patrol of {table}: {counts}" if table else (counts or "DataRanger patrol")
    if not partitions and not left_out:
        return table, head[:PAGERDUTY_SUMMARY_LIMIT]
    kept: list[str] = []
    for part in partitions:
        if len(head) + len(" Needs a person: ") + len("; ".join(kept + [part])) > PAGERDUTY_SUMMARY_LIMIT - 80:
            break
        kept.append(part)
    left_out += len(partitions) - len(kept)
    summary = head + (" Needs a person: " + "; ".join(kept) + "." if kept else "")
    if left_out:
        summary += f" ... {left_out} more partitions left out, see the report."
    return table, summary[:PAGERDUTY_SUMMARY_LIMIT]


def _pagerduty_event(text: str, routing_key: str) -> dict:
    """An Events API v2 trigger event for the summary ``text``. Its severity is ``error`` when an incident needs
    a person and ``info`` for a ``--notify-always`` post about a patrol where nothing does. Its ``dedup_key`` is
    the same for every patrol of a table, so a scheduled patrol updates the one open alert instead of opening a
    new one on each run."""
    table, summary = _pagerduty_summary(text)
    severity = "info" if "Nothing needs a person." in text else "error"
    dedup_key = f"dataranger:{table}" if table else "dataranger"
    return {"routing_key": routing_key, "event_action": "trigger",
            "dedup_key": dedup_key[:PAGERDUTY_DEDUP_KEY_LIMIT],
            "payload": {"summary": summary, "source": table or "dataranger", "severity": severity,
                        "component": "dataranger", "custom_details": {"patrol summary": text}}}


def _is_pagerduty(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in PAGERDUTY_HOSTS


def payload(url: str, text: str) -> dict:
    """The JSON body for ``url``: ``{"text": text}`` for Slack and classic Teams webhooks,
    ``{"content": text}`` for Discord (cut to its 2,000 character limit), ``{"text": ...}``
    with plain-line formatting for Google Chat (``chat.googleapis.com``, cut to 4,096 characters),
    an Adaptive Card message holding the same text for a Teams Workflows webhook, and an Events API v2
    trigger event for PagerDuty (``events.pagerduty.com``), with the routing key from
    ``DATARANGER_PAGERDUTY_ROUTING_KEY``. Raises ValueError for a PagerDuty URL when that key is not set."""
    host = (urlsplit(url).hostname or "").lower()
    if host in PAGERDUTY_HOSTS:
        routing_key = os.environ.get(PAGERDUTY_KEY_ENV, "").strip()
        if not routing_key:
            raise ValueError(f"{PAGERDUTY_KEY_ENV} is not set")
        return _pagerduty_event(text, routing_key)
    if host in DISCORD_HOSTS or host.endswith(tuple("." + h for h in DISCORD_HOSTS)):
        return {"content": _discord_content(text)}
    if host in GOOGLE_CHAT_HOSTS or host.endswith(tuple("." + h for h in GOOGLE_CHAT_HOSTS)):
        return {"text": _google_chat_text(text)}
    if not host.endswith(TEAMS_WORKFLOW_HOSTS):
        return {"text": text}
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.4", "body": [{"type": "TextBlock", "text": text, "wrap": True}]}
    return {"type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


def post(url: str, text: str, timeout: float = TIMEOUT) -> str | None:
    """POST the summary as JSON (see ``payload``).

    Returns None on success, else a short reason. The reason never includes the URL: a webhook URL is a secret,
    and so is a PagerDuty routing key, which is never part of the reason either.
    """
    try:
        if urlsplit(url).scheme not in ("http", "https"):
            return "the webhook URL must start with https:// (or http://)"
        if _is_pagerduty(url) and not os.environ.get(PAGERDUTY_KEY_ENV, "").strip():
            return f"set {PAGERDUTY_KEY_ENV} to the routing key of a PagerDuty service; nothing was sent"
        request = urllib.request.Request(
            url, data=json.dumps(payload(url, text)).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - scheme checked above
            response.read()
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except urllib.error.URLError as e:
        return f"could not connect ({type(e.reason).__name__})"
    except (OSError, ValueError) as e:  # timeouts, malformed URLs such as "http://["
        return type(e).__name__
    return None
