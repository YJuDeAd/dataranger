"""Search, incident links and CSV downloads in the dashboard incident queue."""
from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess

import pytest

from dataranger.cli import main
from dataranger.report import render


def _sample_incidents():
    return [
        {
            "partition": "2026-10-28",
            "decision": "auto-fixed",
            "detectors": ["scale_shift", "reconcile_gap"],
            "table_level": False,
            "context": {
                "alerts": [{"detector": "scale_shift", "channel": "ach"}],
                "channels": {
                    "ach": {"rows": 10, "source_rows": 10, "amount": 5000.0, "source_amount": 50.0},
                    "card": {"rows": 20, "source_rows": 20, "amount": 100.0, "source_amount": 100.0},
                },
            },
            "chosen": {"fix": "rescale(channel=ach, factor=0.01)", "residual": 0.0, "tier": "auto"},
            "candidates": [],
        },
        {
            "partition": "2026-11-23",
            "decision": "escalate",
            "detectors": ["duplicate_keys", "reconcile_gap"],
            "table_level": False,
            "context": {
                "alerts": [{"detector": "duplicate_keys", "extra_rows": 20}],
                "channels": {
                    "ach": {"rows": 10, "source_rows": 10, "amount": 50.0, "source_amount": 50.0},
                    "card": {"rows": 30, "source_rows": 10, "amount": 300.0, "source_amount": 100.0},
                },
            },
            "chosen": None,
            "candidates": [],
        },
        {
            "partition": "2026-11-25",
            "decision": "escalate",
            "detectors": ["mix_rise", "reconcile_gap"],
            "table_level": False,
            "context": {
                "alerts": [{"detector": "mix_rise", "column": "category", "value": "travel"}],
                "channels": {},
            },
            "chosen": None,
            "candidates": [],
        },
    ]


def test_dashboard_has_accessible_search_box_and_print_hide():
    html = render(_sample_incidents(), title="Patrol", run_date="2026-11-26")

    tablist_pos = html.index('role="tablist"')
    search_pos = html.index('id="search"')
    list_pos = html.index('id="list"')
    assert tablist_pos < search_pos < list_pos

    input_tag = html[html.index("<input", tablist_pos):html.index(">", search_pos) + 1]
    assert 'type="search"' in input_tag
    assert 'aria-label="' in input_tag

    print_block = html[html.index("@media print{"):]
    print_block = print_block[:print_block.index("</style>")]
    assert ".search-wrap{display:none}" in print_block
    search_wrap = html[search_pos:html.index("</div>", search_pos)]
    assert 'id="download" disabled>Download CSV</button>' in search_wrap
    assert "No incidents match." in html


def test_demo_dashboard_includes_search_field(tmp_path):
    assert main(["demo", "--out", str(tmp_path)]) == 0
    html = (tmp_path / "dashboard.html").read_text(encoding="utf-8")
    assert 'id="search"' in html
    assert 'aria-label="Filter incidents' in html


def _run_dashboard(checks, fragment="", *, incidents=None):
    html = render(_sample_incidents() if incidents is None else incidents, title="Patrol", run_date="2026-11-26")
    data_json = html.split('<script type="application/json" id="data">')[1].split("</script>")[0]
    js_code = html.split(f'<script type="application/json" id="data">{data_json}</script><script>')[1].split(
        "</script>"
    )[0]

    harness = """
const DATA_TEXT = %s;
function makeEl(id) {
  return {
    id, value: '', innerHTML: '', textContent: '', dataset: {}, classList: { add(){}, remove(){} },
    attrs: {}, listeners: {},
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
    querySelectorAll() { return []; },
    querySelector() { return { textContent: '' }; },
    scrollIntoView() {},
  };
}
const els = {
  data: { textContent: DATA_TEXT },
  search: makeEl('search'),
  download: makeEl('download'),
  list: makeEl('list'),
  summary: makeEl('summary'),
  path: makeEl('path'),
  t0: makeEl('t0'),
  t1: makeEl('t1'),
  detail: makeEl('detail'),
  toast: makeEl('toast'),
};
const tabBtns = ['escalate', 'fixed', 'benign', 'open', 'all'].map(t => {
  const b = makeEl('tab-' + t);
  b.dataset = { tab: t };
  return b;
});
global.document = {
  getElementById: id => els[id] || makeEl(id),
  querySelectorAll: sel => sel === '[data-tab]' ? tabBtns : [],
};
const location = new URL('file:///report/dashboard.html' + %s);
const history = { replaceState(state, title, url) { location.href = url; } };
const events = {};
let scrolled = false;
document.querySelector = () => ({scrollIntoView() { scrolled = true; }});
global.window = { location, history, addEventListener(name, fn) { events[name] = fn; },
                  matchMedia: () => ({ matches: false }) };
%s
function visibleItems() {
  return (els.list.innerHTML.match(/class="item"/g) || []).length;
}
function assert(cond, msg) { if (!cond) throw new Error(msg); }
""" % (json.dumps(data_json), json.dumps(fragment), js_code)

    proc = subprocess.run(["node", "-e", harness + checks], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_dashboard_search_filters_by_date_segment_problem_and_tab():
    _run_dashboard("""

// Default tab is 'escalate' (2 incidents: 2026-11-23 card, 2026-11-25 travel)
assert(visibleItems() === 2, 'initial escalate count: ' + visibleItems());

// Filter by date within escalate tab
els.search.value = '2026-11-23';
els.search.listeners.input[0]();
assert(visibleItems() === 1, 'date filter count');

// Filter by segment ('ach' is only on 'fixed' tab, so escalate tab shows empty message)
els.search.value = 'ach';
els.search.listeners.input[0]();
assert(visibleItems() === 0, 'ach not in escalate');
assert(els.list.innerHTML.includes('No incidents match.'), 'empty state text');

// Switch to 'fixed' tab: 'ach' now matches 1 incident
tabBtns.find(b => b.dataset.tab === 'fixed').onclick();
assert(visibleItems() === 1, 'ach in fixed tab');

// Switch to 'all' tab and filter by problem name ('duplicate')
tabBtns.find(b => b.dataset.tab === 'all').onclick();
els.search.value = 'duplicate';
els.search.listeners.input[0]();
assert(visibleItems() === 1, 'problem filter in all tab');

// Escape clears the search and restores all 3 incidents in 'all' tab
els.search.listeners.keydown[0]({ key: 'Escape' });
assert(els.search.value === '', 'escape cleared value');
assert(visibleItems() === 3, 'all 3 restored after clear');
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_incident_link_opens_the_right_tab_and_tracks_selection():
    _run_dashboard("""
assert(tabBtns.find(b => b.dataset.tab === 'fixed').attrs['aria-selected'], 'fixed tab');
assert(els.list.innerHTML.includes('data-i="0" aria-current="true"'), 'first incident selected');
const heading = '<h2>' + fmtDate('2026-10-28') + '</h2>';
assert(els.detail.innerHTML.includes(heading) && scrolled, 'linked detail in view');
assert(els.detail.innerHTML.includes('>Copy link</button>'), 'copy button');
select(2, true);
assert(location.href === 'file:///report/dashboard.html#incident=2', 'trail replaces fragment');
select(1);
assert(location.hash === '#incident=1', 'list replaces fragment');
location.hash = '#incident=0';
events.hashchange();
assert(els.detail.innerHTML.includes(heading), 'follow a new link in the same page');
""", fragment="#incident=0")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("fragment", ["#gate", "#incident=", "#incident=-1", "#incident=0x", "#incident=3"])
def test_invalid_incident_link_keeps_default_selection(fragment):
    _run_dashboard("""
assert(els.list.innerHTML.includes('data-i="1" aria-current="true"'), 'default incident');
assert(visibleItems() === 2 && !scrolled, 'default tab without scrolling');
""", fragment=fragment)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_copy_link_includes_the_default_selection():
    _run_dashboard("""
let copied;
window.navigator = { clipboard: { writeText(text) { copied = text; } } };
copyLink().then(() => {
  assert(copied === 'file:///report/dashboard.html#incident=1', 'copy default selection');
  assert(els.toast.textContent === 'Link copied', 'announce success');
  clearTimeout(els.toast._t);
});
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("with_runbooks", [False, True])
def test_csv_download_uses_visible_rows_and_quotes_spreadsheet_cells(with_runbooks):
    incidents = _sample_incidents()
    awkward = 'scale, "é"\r\nshift'
    if with_runbooks:
        incidents[0]["runbooks"] = [{"file": "ops.pdf", "heading": "Totals", "page": 3}, {"file": "other.md"}]
    incidents[0]["chosen"]["action"] = awkward
    incidents[1]["detectors"] = ["=1", "duplicate_keys"]
    incidents[2]["detectors"] = ["+2"]
    incidents[2]["chosen"] = {"action": "-3", "tier": "@four", "fix": "none()"}
    output = _run_dashboard("""
const button = els.download;
const files = [];
document.createElement = tag => ({click() {
  assert(tag === 'a', 'temporary link');
  files.push([this.download, this.href]);
}});
URL.createObjectURL = blob => blob;
URL.revokeObjectURL = () => {};
global.setTimeout = fn => fn();
assert(!button.disabled, 'initial download');
button.onclick();
els.search.value = 'ach';
els.search.listeners.input[0]();
assert(button.disabled, 'no matches');
tabBtns.find(b => b.dataset.tab === 'fixed').onclick();
assert(!button.disabled, 'matching tab');
button.onclick();
tabBtns.find(b => b.dataset.tab === 'all').onclick();
button.onclick();
Promise.all(files.map(async ([name, blob]) => [name, await blob.text()]))
  .then(result => console.log(JSON.stringify(result)));
""", incidents=incidents)
    needs, fixed, filtered = json.loads(output)
    assert [needs[0], fixed[0], filtered[0]] == ["incidents-needs-you.csv", "incidents-fixed.csv", "incidents-all.csv"]
    header = ["partition", "problems", "decision", "action", "tier", "residual"]
    if with_runbooks:
        header.append("runbook")
    no_hit = [""] if with_runbooks else []
    first_hit = ['ops.pdf, "Totals", page 3'] if with_runbooks else []
    assert list(csv.reader(io.StringIO(needs[1], newline=""))) == [
        header,
        ["2026-11-23", "'=1; duplicate_keys", "escalate", "", "", "", *no_hit],
        ["2026-11-25", "'+2", "escalate", "'-3", "'@four", "", *no_hit],
    ]
    assert filtered[1] == fixed[1]
    assert list(csv.reader(io.StringIO(fixed[1], newline=""))) == [
        header, ["2026-10-28", "scale_shift; reconcile_gap", "auto-fixed", awkward, "auto", "0", *first_hit],
    ]
