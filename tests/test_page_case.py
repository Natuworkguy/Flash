# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

# Flash's own app around the page, with its voice mode and its commands
# stood in for; "did" is all that happened, in order.
WORLD = """
const did = [], prefs = { "case-on": "on" }, voice = { on: false }, sparkCall = { on: false };
let paired = [{ name: "Buds", model: 8240 }];
const pref = (key, other) => prefs[key] ?? other;
const headApp = () => true, headTell = (what, more = {}) => did.push({ tell: what, ...more });
const startVoice = async () => { voice.on = true; did.push("voice"); }, endVoice = () => { voice.on = false; did.push("ended"); };
const stopReading = () => did.push("hush"), toast = (text) => did.push({ toast: text });
const command = async (name, arg, chat, body) => {
  if (name === "new") return { chat: "c1" };
  if (arg === "music") { did.push("music"); return {}; }
  if (arg === "seen") { did.push({ seen: body.did }); return {}; }
  return { paired, said: "60%" };
};
const api = async (path, body) => { did.push({ sent: body.text, to: body.chat }); };
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const lid = (what, both = true) => caseSaid({ what: "case", did: what, both, model: 8240, signal: -50, lid: "open", charging: false });
const show = (what) => { console.log(JSON.stringify(what)); process.exit(0); };
"""


def run(script):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("const CASE_NEAR =")
    end = page.index("// Settings, Connectors, Headphones. Only in", start)
    done = subprocess.run(  # nosec B603
        [node, "-"],
        input=WORLD + page[start:end] + f"(async () => {{{script}}})();",
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True, timeout=60,
    )
    return json.loads(done.stdout)


def _did(script):
    """What was done, without the sightings handed over."""

    return run(script + "; show(did.filter((d) => !d.seen));")


def test_it_watches_for_the_paired_models_alone():
    asked = {"tell": "case", "on": True, "ask": True, "models": [8240],
             "near": -65}
    assert run("await caseKeep(true); show(did);") == [asked]
    assert run("prefs['case-near'] = 'room'; await caseKeep(); show(did);"
               ) == [{**asked, "ask": False, "near": -85}]
    off = [{"tell": "case", "on": False}]
    assert run("prefs['case-on'] = 'off'; await caseKeep(); show(did);") == off
    assert run("paired = []; await caseKeep(); show([...did, headCase.status]);"
               ) == [*off, "none"]


def test_a_snap_starts_voice_mode_and_ends_it():
    assert _did("lid('closed'); lid('snapped'); await wait(5); lid('closed'); lid('snapped'); await wait(2400)"
                ) == ["voice", "ended"]


def test_putting_them_away_stops_flash_talking():
    assert _did("voice.on = true; lid('closed'); await wait(2400)") == [
        "ended", "hush"]
    # Taken out, and the case closed after: they are being worn.
    assert _did("voice.on = true; lid('closed', false); await wait(2400)") == []


def test_with_no_snap_to_wait_for_it_is_at_once():
    assert _did("prefs['case-snap'] = 'off'; lid('closed'); await wait(5)"
                ) == ["hush"]


def test_opening_it_does_nothing_until_picked():
    assert _did("lid('opened'); await wait(5)") == []
    assert _did("prefs['case-open'] = 'ask:Read me my day'; lid('opened'); await wait(5)") == [
        {"sent": "Read me my day", "to": "c1"},
        {"toast": "Asked Flash: Read me my day"}]
    assert _did("prefs['case-open'] = 'music'; lid('opened'); prefs['case-open'] = 'show'; lid('opened'); await wait(5)"
                ) == ["music", {"tell": "show"}]


def test_a_call_with_a_spark_is_left_alone():
    assert _did("sparkCall.on = voice.on = true; lid('snapped'); lid('closed'); await wait(2400)"
                ) == []


def test_turned_off_it_does_nothing():
    assert run("prefs['case-on'] = 'off'; lid('snapped'); await wait(5); show(did);"
               ) == []
