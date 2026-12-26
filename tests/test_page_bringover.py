# ruff: noqa: E501
# pylint: disable=C0114,C0115,C0116
"""The page's Import from another agent dialog: the agents found on
this computer listed, one picked and read, what it holds shown with
rules left unticked, and what is ticked sent to be kept."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
DOM = HERE / "page_dom.js"

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

STUBS = """
FakeNode.prototype.addEventListener = function (type, fn) { (this.on ||= {})[type] = fn; };
Object.defineProperty(FakeNode.prototype, "isConnected", { get() { return true; } });
const info = { home: "/home/me" };
const shortPath = (p) => p.replace("/home/me", "~");
let view = "chat", settingsTab = "general";
const drawPage = () => {};
const suggestFolders = () => {};
const richText = (node, text) => { node.textContent = text; };
const readBase64 = async () => "";
const api = async () => ({ id: "f".repeat(16) });
const closeForm = () => said.commands.push({ name: "closed" });
let submitForm = null, theForm = null;
function openForm(html, onSubmit) {
  theForm = el("form");
  theForm.innerHTML = html + '<div class="form-error"></div>';
  theForm.querySelector(".bo-browser").hidden = true;
  submitForm = () => onSubmit({}, theForm);
  return theForm;
}
said.answer = (name, arg, body) => {
  if (name === "bringover-scan") return { agents: [{ path: "/home/me/.otheragent", name: "otheragent", counts: { skills: 4, chats: 2, rules: 0 } }], labels: { skills: "Skills", chats: "Chats", rules: "Rules" } };
  if (name === "bringover-browse") return body.path === "/home/me/Downloads" ? {
    path: "/home/me/Downloads", parent: "/home/me",
    entries: [{ kind: "file", name: "export.zip", path: "/home/me/Downloads/export.zip" }],
  } : { path: "/home/me", parent: "/home", entries: [{ kind: "folder", name: "Downloads", path: "/home/me/Downloads" }] };
  if (name === "bringover-preview") return {
    counts: { memories: 0, chats: 2, skills: 4, rules: 2 },
    kinds: ["memories", "chats", "skills", "rules"],
    default: ["memories", "chats", "skills"],
    labels: { memories: "Memories", chats: "Chats", skills: "Skills", rules: "Rules" },
    sources: ["skills", "saved sessions"], notes: [],
    examples: { chats: ["Fix the build"], skills: ["deploy"], rules: ["allow: npm test"] },
  };
  if (name === "bringover") return { added: { chats: 2, skills: 4 }, known: {}, notes: [], said: "Brought over 2 chats and 4 skills." };
  return {};
};
"""


def run(script: str):
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("// Bringing over what another agent kept, not only")
    end = page.index("function markSide() {")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"), STUBS, page[start:end],
        f"(async () => {{ {script} }})().catch((e) => {{ "
        "console.log(JSON.stringify({ error: String(e && e.stack || e) }));"
        " });",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-e", code], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    assert "error" not in said, said.get("error")  # nosec B101
    return said


def test_agents_found_are_listed_and_one_is_read_then_kept():
    said = run("""
      await bringOver();
      const rows = theForm.querySelectorAll(".bo-agent");
      const listed = rows.map((r) => r.textContent);
      const submit = theForm.querySelector('[type="submit"]');
      const before = submit.disabled;
      await rows[0].onclick();
      await new Promise((r) => setTimeout(r, 0));
      const kinds = theForm.querySelectorAll("[data-kind]").map((b) => [b.dataset.kind, !!b.checked]);
      const counts = theForm.querySelectorAll(".bo-kind .count").map((n) => n.textContent);
      const kept = await submitForm();
      console.log(JSON.stringify({ listed, before, after: submit.disabled, kinds, counts, kept, commands: said.commands, toasts: said.toasts }));
    """)
    assert said["listed"] == ["otheragent~/.otheragent · 4 skills, 2 chats"]
    assert said["before"] is True
    assert said["after"] is False
    # Nothing found of a kind is not offered; rules are left unticked.
    assert said["kinds"] == [["chats", True], ["skills", True],
                             ["rules", False]]
    assert said["counts"] == ["2", "4", "2"]
    preview = [c for c in said["commands"] if c["name"] == "bringover-preview"]
    assert preview[0]["body"] == {"path": "/home/me/.otheragent"}
    kept = [c for c in said["commands"] if c["name"] == "bringover"][0]
    assert kept["body"] == {"path": "/home/me/.otheragent",
                            "kinds": ["chats", "skills"]}
    assert said["toasts"] == ["Brought over 2 chats and 4 skills."]
    assert said["kept"] is True


def test_browsing_to_export_reads_selected_file():
    said = run("""
      await bringOver();
      const browse = theForm.querySelector("[data-browse]");
      await browse.onclick();
      await theForm.querySelector(".bo-entries button").onclick();
      await theForm.querySelector(".bo-entries button").onclick();
      console.log(JSON.stringify({ commands: said.commands, typed: !!theForm.querySelector('[name="path"]') }))
    """)
    assert not said["typed"]
    preview = [c for c in said["commands"] if c["name"] == "bringover-preview"]
    assert preview[-1]["body"] == {"path": "/home/me/Downloads/export.zip"}


def test_browsing_can_choose_a_folder():
    said = run("""
      await bringOver();
      await theForm.querySelector("[data-browse]").onclick();
      await theForm.querySelector(".bo-entries button").onclick();
      await theForm.querySelector("[data-folder]").onclick();
      console.log(JSON.stringify({ commands: said.commands }))
    """)
    preview = [c for c in said["commands"] if c["name"] == "bringover-preview"]
    assert preview[-1]["body"] == {"path": "/home/me/Downloads"}
