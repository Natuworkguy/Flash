# pylint: disable=C0114,C0116

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
DOM = Path(__file__).parent / "page_dom.js"

node = shutil.which("node")
needs_node = pytest.mark.skipif(node is None, reason="needs node")

# What the renderer leans on that these tests do not look at.
WORLD = """
const codeBlock = (lang, body) => `<pre>${esc(body)}</pre>`;
const uiBlock = () => "";
const diagramBlock = () => "";
const extBlockOf = () => null;
const extBlockHtml = () => "";
const table = () => "";
const list = (items) => `<ul>${items.map((i) => `<li>${inline(
  i.replace(/^\\s*[-*+]\\s+/, ""))}</li>`).join("")}</ul>`;
const packagesIn = () => [];
const installWidget = () => el("div", "");
const s1RateButtons = () => el("span", "");
function slideBox(card) { return card; }
function draw(html) { const box = el("div", "", html); return box; }
"""


def _slice(page: str, start: str, end: str) -> str:
    return page[page.index(start):page.index(end)]


def run(script: str):
    """What SCRIPT prints as JSON, run in node after the page's Markdown
    and tool output code."""

    page = PAGE.read_text(encoding="utf-8")
    code = "\n".join([
        DOM.read_text(encoding="utf-8"),
        WORLD,
        _slice(page, "// A leaf directive, ::name", "// A ```mermaid block"),
        _slice(page, "function markdownBody(text)",
               "// Small helpers"),
        _slice(page, "function addResult(", "// What a tool showed the"),
        f"(async () => {{ {script} }})().catch((e) => {{ "
        "console.log(JSON.stringify({ error: String(e && e.stack || e) }));"
        " });",
    ])
    # Through stdin: on Windows a command line this long is refused.
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    said = json.loads(done.stdout)
    assert "error" not in said, said.get("error")  # nosec B101
    return said


def cards(text: str):
    return run(f"""
      const box = draw(markdownBody({json.dumps(text)}));
      console.log(JSON.stringify({{
        cards: box.querySelectorAll(".directive").map((c) => ({{
          kind: c.querySelector(".kind").textContent,
          title: (c.querySelector(".title") || {{}}).textContent || "",
          fields: c.querySelectorAll(".fields > span").map(
            (f) => f.textContent),
          cls: c.className,
        }})),
        chips: box.querySelectorAll(".directive-chip").map(
          (c) => c.textContent),
        text: box.textContent,
      }}));
    """)


@needs_node
def test_a_directive_line_is_drawn_as_a_card():
    said = cards('::browser-complete{title="Encountered Device Hub access '
                 'restriction"}')

    assert said["cards"] == [{  # nosec B101
        "kind": "browser complete",
        "title": "Encountered Device Hub access restriction",
        "fields": [], "cls": "directive warn",
    }]
    assert "::" not in said["text"]  # nosec B101
    assert "{" not in said["text"]  # nosec B101


@needs_node
def test_its_other_fields_show_under_the_title():
    said = cards("I looked.\n\n::step-done{title='Opened the page' "
                 'url="https://example.org/a" tries=2 quiet}\n\nThen more.')

    assert said["cards"] == [{  # nosec B101
        "kind": "step done", "title": "Opened the page",
        "fields": ["urlhttps://example.org/a", "tries2"],
        "cls": "directive ok",
    }]
    assert said["text"].startswith("I looked.")  # nosec B101
    assert said["text"].endswith("Then more.")  # nosec B101


@needs_node
def test_several_on_one_line_are_each_a_card():
    said = cards('::note{title="One"} ::note{title="Two \\"quoted\\""}')

    assert [c["title"] for c in said["cards"]] == [  # nosec B101
        "One", 'Two "quoted"']


@needs_node
def test_one_inside_a_sentence_is_a_small_chip():
    said = cards('It stopped at ::browser-blocked{title="the login page"} '
                 "and waited.")

    assert said["cards"] == []  # nosec B101
    assert said["chips"] == ["browser blockedthe login page"]  # nosec B101
    assert said["text"] == ("It stopped at browser blockedthe login page "
                            "and waited.")  # nosec B101


@needs_node
def test_in_code_it_stays_as_written():
    said = cards('Write `::note{title="x"}` like this:\n\n```\n'
                 '::note{title="y"}\n```')

    assert said["cards"] == [] and said["chips"] == []  # nosec B101
    assert '::note{title="x"}' in said["text"]  # nosec B101
    assert '::note{title="y"}' in said["text"]  # nosec B101


@needs_node
def test_one_still_streaming_in_waits_as_a_card():
    said = cards('Working.\n::browser-complete{title="Encoun')

    assert said["cards"][0]["kind"] == "browser complete"  # nosec B101
    assert "waiting" in said["cards"][0]["cls"]  # nosec B101
    assert "::" not in said["text"]  # nosec B101


@needs_node
def test_text_that_only_looks_like_one_is_left_alone():
    said = cards("Use std::vector{1, 2} here, or a::b.")

    assert said["cards"] == [] and said["chips"] == []  # nosec B101
    assert said["text"] == "Use std::vector{1, 2} here, or a::b."  # nosec


@needs_node
def test_a_tools_output_shows_its_directives_as_cards():
    said = run("""
      const card = el("div", "block tool running",
        '<button class="head"><span class="label">ext</span>'
        + '<span class="summary"></span></button>');
      addResult(card, '::browser-complete{title="Encountered Device Hub '
        + 'access restriction"}\\nThe device window is open.');
      console.log(JSON.stringify({
        summary: card.querySelector(".summary").textContent,
        cards: texts(card, ".directive .title"),
        body: texts(card, ".body"),
      }));
    """)

    assert said == {  # nosec B101
        "summary": "Encountered Device Hub access restriction",
        "cards": ["Encountered Device Hub access restriction"],
        "body": ["The device window is open."],
    }


@needs_node
def test_a_tools_plain_output_is_as_it_was():
    said = run("""
      const card = el("div", "block tool running",
        '<button class="head"><span class="label">ls</span>'
        + '<span class="summary"></span></button>');
      addResult(card, "a.txt\\nb::c{d}.txt");
      console.log(JSON.stringify({
        summary: card.querySelector(".summary").textContent,
        cards: card.querySelectorAll(".directive").length,
        body: texts(card, ".body"),
      }));
    """)

    assert said == {"summary": "a.txt", "cards": 0,  # nosec B101
                    "body": ["a.txt\nb::c{d}.txt"]}
