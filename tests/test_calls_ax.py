"""Run the actual JXA tree logic against synthetic macOS call windows.

No telephone calls or Accessibility permission changes are made.
"""

import json
import shutil
import subprocess

import pytest

from flash import calls

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")

# Model System Events' batched property queries and whose() selectors.
# Every button action is recorded rather than performed.
AX = r"""
const apps = JSON.parse(process.argv[1]);
const pressed = [];
const props = ["role", "name", "description", "title", "subrole", "value"];
function action(a, label) {
  return {name: () => a, description: () => a,
    perform: () => pressed.push(label + ":" + a)};
}
function node(row) {
  const obj = {};
  for (const p of props) obj[p] = () => row[p] || "";
  obj.actions = () => (row.actions || []).map((a) =>
    action(a, row.id || row.name || row.description));
  obj.actions.byName = (a) => {
    if (!(row.actions || []).includes(a)) throw Error("not supported");
    return action(a, row.id || row.name || row.description);
  };
  Object.defineProperty(obj, "uiElements", {
    get: () => collection(row.children || [])});
  return obj;
}
function collection(rows) {
  const fn = () => rows.map(node);
  for (const p of props) Object.defineProperty(fn, p, {
    value: () => rows.map((r) => r[p] || ""), configurable: true});
  Object.defineProperty(fn, "uiElements", {get: () =>
    collection(rows.flatMap((r) => r.children || []))});
  fn.whose = (by) => collection(rows.filter((r) =>
    Object.entries(by).every(([k,v]) => r[k] === v)));
  return fn;
}
function Application() {
  return {uiElementsEnabled: () => true,
    processes: {name: () => Object.keys(apps),
                byName: (p) => ({windows: collection(apps[p])})}};
}
"""


def run_js(script, apps, names=(), want=""):
    # JXA's run() returns the selected action or JSON state.
    source = AX + script + r"""
const args = JSON.parse(process.argv[2]);
const result = run(args);
console.log(JSON.stringify({result, pressed}));
"""
    p = subprocess.run([NODE, "-e", source, json.dumps(apps),
                        json.dumps([json.dumps(names), want])],
                       text=True, capture_output=True, check=True, timeout=5)
    return json.loads(p.stdout)


def window(*children, **attrs):
    return {"role": "AXWindow", "children": list(children), **attrs}


def button(name="", description="", title="", ident="button"):
    return {"role": "AXButton", "name": name, "description": description,
            "title": title, "id": ident, "actions": ["AXPress"]}


def static(value):
    return {"role": "AXStaticText", "value": value}


def state(apps):
    return json.loads(run_js(calls._STATE, apps)["result"])


def test_active_phone_call_even_with_generic_button_name():
    got = state({"Phone": [window(button("button", "End FaceTime Audio Call"),
                                  static("00:12"))]})
    assert got["live"] and got["connected"] and not got["ringing"]


def test_notification_window_action_detects_live_call():
    got = state(
        {
            "NotificationCenter": [
                window(
                    static("Calling…"),
                    subrole="AXNotificationCenterAlert",
                    actions=["Name:End Call"],
                )
            ]
        }
    )
    assert got["live"] and got["ringing"] and not got["connected"]


def test_unrelated_clock_does_not_count_as_pickup():
    got = state({"NotificationCenter": [window(static("12:30"))],
                 "Phone": [window(button(title="Hang Up"),
                                  static("Calling…"))]})
    assert got["live"] and got["ringing"] and not got["connected"]


def test_outgoing_confirmation_matches_recipient_not_phone_history():
    prompt = window(static("Click to Call"), static("Ann"), button(
        "button", description="Call", ident="actual"))
    history = window(static("Ann"), button("Call", ident="history"))
    got = run_js(
        calls._PRESS,
        {"NotificationCenter": [prompt], "Phone": [history]},
        ["Call"],
        "ann",
    )
    assert got["pressed"] == ["actual:AXPress"]
    unrelated = run_js(calls._PRESS, {"Phone": [history]}, ["Call"], "ann")
    assert unrelated["pressed"] == []


def test_click_call_on_unrelated_or_ambiguous_alert_is_not_attempted():
    other = window(static("Other"), button("Call"))
    ambiguous = window(static("Ann"), button("Call"), button("Call"))
    assert run_js(calls._PRESS, {"NotificationCenter": [other, ambiguous]},
                  ["Call"], "ann")["pressed"] == []


def test_formatted_number_can_match_the_confirmation():
    prompt = window(static("+1 (555) 010-2000"), button(title="Call"))
    got = run_js(calls._PRESS, {"NotificationCenter": [prompt]}, ["Call"],
                 "ann\n+15550102000")
    assert len(got["pressed"]) == 1
