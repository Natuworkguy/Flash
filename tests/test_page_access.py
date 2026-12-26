# ruff: noqa: E501
"""Settings, People: the owner says who may use what, and what is closed
leaves the page."""

# pylint: disable=C0114,C0115,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
DOM = HERE / "page_dom.js"

node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="needs node")

WORLD = r"""
let me = { team: true, id: "owner", role: "owner" }, team = [];
const openedFromElsewhere = true;
const sent = [], toasts = [];
let yes = true;
const command = async (name, arg, chat, more) => { sent.push([name, arg, more]); return {}; };
const toast = (t) => toasts.push(t);
const showFailure = (e) => toasts.push("failed: " + e.message);
const confirmPop = async () => yes;
const suggestFolders = () => {};
const ROLE_NAMES = {owner: "Owner", admin: "Admin", member: "Member"};
const PEOPLE = [{ id: "owner", name: "Nathan", role: "owner" },
  { id: "sam", name: "Sam", role: "member" }, { id: "ada", name: "Ada", role: "admin" }];
const ACCESS = {
  panels: [
    { id: "extensions", label: "Extensions", help: "View them.", member: true, on: { admin: true, member: true } },
    { id: "projects", label: "Projects", help: "Make them.", member: true, on: { admin: true, member: true } }],
  person: { sam: { projects: false } },
  folders: [{ id: "f1", path: "/office", who: "everyone", write: false },
    { id: "f2", path: "/office/acme", who: ["sam"], write: true }],
  extensions: [{ name: "crm", tools: 1, who: [] }], connectors: [],
  devices: [{ id: "d1", name: "Desk robot", shared: true }],
  voices: 0, voice_private: "ask",
};
const on = (box) => box.querySelectorAll(".access-opt").filter((b) => b.getAttribute("aria-checked") === "true").map((b) => b.textContent);
document.getElementById = (id) => document.body.querySelector("#" + id);
const press = async (box, name) => { await box.querySelectorAll(".access-opt").find((b) => b.textContent === name).onclick(); };
const rowOf = (body, name) => body.querySelectorAll(".access-row").find((r) => r.querySelector("b").textContent === name);
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    who = page.index("// Who may use what: the panels of each role")
    shut = page.index("function takeTeam(state) {")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"),
        "(async () => {",  # its own names, over the stand-in's
        WORLD,

        page[who:page.index("async function drawPeople(body)", who)],
        page[shut:page.index("const personName", shut)],
        script, "})();",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


@needs_node
def test_the_owner_sees_and_changes_who_has_what():
    said = run("""
      const body = document.createElement("div");
      let drawn = 0;
      drawAccess(body, ACCESS, PEOPLE, () => { drawn += 1; });
      const ext = rowOf(body, "Extensions"), projects = rowOf(body, "Projects");
      const names = ext.querySelectorAll(".access-opt").map((b) => b.textContent);
      await press(ext, "Admins");
      await press(projects, "Members");
      await press(rowOf(body, "/office"), "Sam");
      await press(rowOf(body, "/office/acme"), "Ada");
      await press(rowOf(body, "crm"), "Everyone");
      yes = false;
      await press(rowOf(body, "Desk robot"), "Only you");
      const kept = sent.length;
      yes = true;
      await press(rowOf(body, "Desk robot"), "Only you");
      console.log(JSON.stringify({ names, on: on(projects), sent, kept, drawn,
        folder: on(rowOf(body, "/office/acme")),
        voices: !!rowOf(body, "No voices linked yet") }));
    """)
    assert said["names"] == ["Admins", "Members"]  # read-only for members
    assert said["on"] == ["Admins", "Members"]
    assert said["folder"] == ["Sam", "Can change files too"]
    assert said["voices"]
    assert said["sent"] == [
        ["people-panel", "extensions", {"role": "admin", "on": False}],
        ["people-panel", "projects", {"role": "member", "on": False}],
        ["people-folder", "/office", {"who": ["sam"], "write": False}],
        ["people-folder", "/office/acme", {"who": ["sam", "ada"],
                                           "write": True}],
        ["people-use", "crm", {"kind": "extensions", "who": "everyone"}],
        ["device-shared", "d1", {"on": False}],
    ]
    assert said["kept"] == 5  # a no to "only yours" sent nothing


@needs_node
def test_a_folder_is_added_with_nobody_in_it_yet():
    said = run("""
      const body = document.createElement("div");
      drawAccess(body, ACCESS, PEOPLE, () => {});
      const form = body.querySelector("form");
      form.querySelector("input").value = "/clients";
      await form.onsubmit({ preventDefault() {} });
      console.log(JSON.stringify(sent));
    """)
    assert said == [["people-folder", "/clients", {"who": [],
                                                   "write": False}]]


@needs_node
def test_one_person_can_be_an_exception():
    said = run("""
      const box = drawPersonPanels(PEOPLE[1], ACCESS, () => {});
      const project = box.children.find((r) => r.querySelector("b").textContent === "Projects");
      const was = on(project);
      await press(project, "On");
      await press(project, "Like other members (on)");
      console.log(JSON.stringify({ was, rows: box.children.length, sent }));
    """)
    assert said["was"] == ["Off"] and said["rows"] == 4
    assert said["sent"] == [
        ["people-panel", "projects", {"person": "sam", "on": True}],
        ["people-panel", "projects", {"person": "sam", "on": None}]]


@needs_node
def test_a_closed_panel_is_gone_from_the_page():
    said = run("""
      for (const id of Object.keys(PANEL_ROWS)) {
        const b = document.createElement("button");
        b.setAttribute("id", id);
        document.body.appendChild(b);
      }
      const gone = () => Object.keys(PANEL_ROWS).filter((id) => document.getElementById(id).classList.contains("panel-shut"));
      takeTeam({ me: { team: true, role: "admin", panels: { extensions: false, settings: false } } });
      const admin = { gone: gone(), few: isMember() };
      takeTeam({ me: { team: true, role: "owner", panels: { extensions: true } } });
      const owner = { gone: gone(), few: isMember() };
      takeTeam({ me: { team: false, role: "owner", panels: { extensions: false } } });
      console.log(JSON.stringify({ admin, owner, alone: gone() }));
    """)
    assert said == {"admin": {"gone": ["extensions-btn"], "few": True},
                    "owner": {"gone": [], "few": False}, "alone": []}


@needs_node
def test_private_folder_and_path_privacy_controls():
    said = run('''
      const box = drawPersonPanels(PEOPLE[1], ACCESS, () => {});
      await press(rowOf(box, "Local files"), "Only their own folder");
      await press(rowOf(box, "Path privacy"), "Hide full paths");
      console.log(JSON.stringify(sent));
    ''')
    assert said == [
        ["people-file-access", "sam", {"own_only": True}],
        ["people-file-access", "sam", {"hide_paths": True}],
    ]
