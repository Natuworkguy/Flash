"""`/settings`: the web page's Settings, in the terminal.

The terminal's panel is drawn from one description (settings_panel) and
changes settings through the page's own commands. These keep the two in
step: every command the page's Settings uses has its setting here, every
command here is one the page's server answers, and a change made here is
the one the page then shows.
"""

import json
import re
import threading
import time
from pathlib import Path

import pytest
from rich.console import Console

from flash import settings_panel as sp
from flash import settings_view as sv
from flash import web

PAGE = Path(web.__file__).parent / "web" / "index.html"

# Where the page draws its Settings, and the parts of it each draws.
SETTINGS_DRAWN_BY = (
    "drawLookSettings", "drawInstructions", "computerAppLists",
    "signInSettings", "drawGeneral", "fillSystemOne", "fillNotifyRows",
    "fillRoundsRow", "fillAlwaysRow", "fillCheckinRows", "fillSparkModelRow",
    "drawExtensions", "drawSceneCards", "drawVoiceModels", "drawVoiceStyles",
    "drawVoiceStreaming",
    "renderLan", "renderTunnel", "drawDeveloper", "renderUpdates",
    "updateBranchRow", "drawCatalogs",
    "drawUsage", "drawRouting", "drawSecurity", "drawRules", "drawSecrets",
    "renderBrowsers", "drawEmail", "drawOpenMail", "drawProgressEmail",
    "drawEmailAccounts", "drawEmailForm", "drawConnectors", "drawSmartHome",
    "drawHomeAlerts", "drawSpeakers", "drawCalendarSettings",
    "drawAppleCalendar", "drawConnectorForm", "drawMemory", "drawRecall",
    "drawProfile", "drawDreams", "renderMemories",
)

# Commands the page's Settings uses that are not settings: reading a
# showcase, a JSON copy of a chat for a bug report, a provider's own
# sign-in flow that waits on codes typed in the page, and how far an
# extension's button has got.
NOT_SETTINGS = {
    "showcase", "chat-json", "email-signin", "email-signin-cancel",
    "extension-press-status",
    "connector-edit", "system-one-reviews", "update-cancel-wait",
}


def page_functions() -> dict[str, str]:
    source = PAGE.read_text(encoding="utf-8")
    starts = [(m.start(), m.group(1)) for m in re.finditer(
        r"^(?:async )?function (\w+)\s*\(", source, re.M)]
    bodies = {}
    for number, (at, name) in enumerate(starts):
        end = starts[number + 1][0] if number + 1 < len(starts) \
            else len(source)
        bodies[name] = source[at:end]
    return bodies


def page_commands() -> set[str]:
    bodies = page_functions()
    found: set[str] = set()
    for name in SETTINGS_DRAWN_BY:
        assert name in bodies, f"the page no longer has {name}"
        body = bodies[name]
        found |= set(re.findall(r"""command\(\s*["'`]([a-z][\w-]*)""",
                                body))
        # Switches drawn in a loop name their command as a string.
        found |= set(re.findall(r'"([a-z][a-z-]*-setting)"', body))
    return {n for n in found if not n.endswith("-")}


def web_knows(name: str) -> bool:
    return f'"{name}"' in Path(web.__file__).read_text(encoding="utf-8")


@pytest.fixture
def panel():
    return sp.Panel(sp._Here(web.Session(watch=False), False))


class Recording(sp.Panel):
    """Reads from a real Flash; changes are written down, not made."""

    def __init__(self, transport):
        super().__init__(transport)
        self.ran = []

    def run(self, name, arg="", **extra):
        self.ran.append((name, arg, extra))
        return {}


def sample(panel, setting):
    if setting.kind == "switch":
        return True
    if setting.kind == "choice":
        options = setting.options(panel)
        return options[-1][0] if options else ""
    if setting.kind == "number":
        return setting.low or 1
    if setting.kind == "form":
        return {f.name: "x" for f in setting.fields}
    if setting.kind == "action":
        return None
    return "words"


# --- in step with the page -------------------------------------------------


def test_every_setting_the_page_changes_is_here():
    ours = sp.commands()
    missing = sorted(page_commands() - ours - NOT_SETTINGS)
    assert not missing, (
        "The page's Settings use commands /settings doesn't: add their "
        f"settings to settings_panel.py: {missing}")


def test_every_command_here_is_one_the_page_answers(panel):
    seen = Recording(panel.transport)
    for _, _, setting in sp.everything(seen):
        if setting.write is None:
            continue
        try:
            setting.write(seen, sample(seen, setting))
        except sp.SettingError:
            pass
    ran = {name for name, _, _ in seen.ran}
    assert len(ran) > 60
    unknown = sorted(n for n in ran if not web_knows(n))
    assert not unknown, f"web.command has no {unknown}"


def test_every_page_and_section_of_the_page_is_here():
    titles = {p.title for p in sp.PAGES}
    assert {"General", "Usage", "Memory", "Email", "Connectors",
            "Security", "Developer", "Extensions"} <= titles
    general = {s.title for s in sp.page("general").sections}
    for title in ("Appearance", "Background", "Custom instructions",
                  "Conversation", "System One", "Your computer", "Sandbox",
                  "Computer Use (Beta)", "Briefing", "Notifications",
                  "Sparks", "Voice", "Calls", "Voice models", "Network",
                  "Updates", "Health check"):
        assert title in general


def test_ids_are_unique(panel):
    ids = [s.id for _, _, s in sp.everything(panel)]
    assert len(ids) == len(set(ids))


# --- reading -------------------------------------------------------------


def test_every_setting_reads(panel):
    rows = sp.everything(panel)
    assert len(rows) > 100
    for page, section, setting in rows:
        assert setting.kind in sp.KINDS, setting.id
        words = setting.shows(panel)
        assert not words.startswith("couldn't"), (setting.id, words)


def test_browser_only_settings_say_so(panel):
    mic = sp.find(panel, "general.voice-print")
    assert mic.kind == "browser"
    assert mic.shows(panel) == "done in the page"
    with pytest.raises(sp.SettingError):
        mic.parse(panel, "on")


def test_find_takes_an_id_a_name_or_the_end_of_an_id(panel):
    assert sp.find(panel, "general.think-auto").id == "general.think-auto"
    assert sp.find(panel, "Think when it helps").id == "general.think-auto"
    assert sp.find(panel, "think-auto").id == "general.think-auto"
    assert sp.find(panel, "nothing like this") is None


def test_search_finds_settings_on_any_page(panel):
    found = [s.id for _, sec, s in sp.everything(panel)
             if sp.matches(s, sec, "quiet hours")]
    assert "general.quiet-hours" in found
    assert "connectors.home-alerts-quiet" in found


# --- changing -------------------------------------------------------------


def fresh(panel):
    """What a new look at the store says, as the page would see it."""

    return sp.Panel(sp._Here(web.Session(watch=False), False))


def test_a_switch_changed_here_is_changed_for_the_page(panel):
    think = sp.find(panel, "general.think-auto")
    assert think.value(panel) is True
    think.change(panel, think.parse(panel, "off"))
    again = fresh(panel)
    assert sp.find(again, "general.think-auto").value(again) is False
    assert again.info["think_auto"] is False


def test_choices_numbers_and_text_round_trip(panel):
    sp.find(panel, "general.compact").change(panel, True)
    amount = sp.find(panel, "general.compact-amount")
    amount.change(panel, amount.parse(panel, "Half"))
    sp.find(panel, "general.notify-limit").change(panel, "3/10")
    sp.find(panel, "general.quiet-hours").change(panel, "22-7")
    sp.find(panel, "general.instructions").change(panel, "Short answers.")
    sp.find(panel, "general.wake-sensitivity").change(panel, 70)

    again = fresh(panel)
    assert sp.find(again, "general.compact-amount").shows(again) == "Half"
    assert sp.find(again, "general.notify-limit").value(again) == "3/10"
    assert sp.find(again, "general.quiet-hours").value(again)
    assert sp.find(again, "general.instructions").value(again) \
        == "Short answers."
    assert sp.find(again, "general.wake-sensitivity").value(again) == 70


def test_lists_grow_rows_that_change_them(panel):
    sp.find(panel, "memory.add").change(panel, {"text": "Likes tea."})
    sp.find(panel, "security.secret-add").change(
        panel, {"name": "SERVICE_KEY", "value": "hidden"})

    fact = sp.find(panel, "memory.fact.1")
    assert fact.value(panel) == "Likes tea."
    fact.change(panel, "Likes green tea.")
    assert sp.find(panel, "memory.fact.1").value(panel) == "Likes green tea."
    sp.find(panel, "memory.fact.1.forget").change(panel, None)
    assert sp.find(panel, "memory.fact.1") is None

    secret = sp.find(panel, "SERVICE_KEY")
    assert secret.kind == "secret"
    assert secret.shows(panel) == "set"
    assert "hidden" not in secret.shows(panel)


def test_parse_understands_what_people_type(panel):
    think = sp.find(panel, "general.think-auto")
    assert think.parse(panel, "yes") is True
    assert think.parse(panel, "Off") is False
    assert think.parse(panel, "") is (not think.value(panel))
    with pytest.raises(sp.SettingError):
        think.parse(panel, "maybe")

    visuals = sp.find(panel, "general.visuals")
    assert visuals.parse(panel, "less") == "less"
    assert visuals.parse(panel, "Mo") == "more"
    with pytest.raises(sp.SettingError):
        visuals.parse(panel, "lots")

    sp.find(panel, "general.spark-rounds-limit").change(panel, True)
    rounds = sp.find(panel, "general.spark-rounds")
    assert rounds.parse(panel, "20") == 20
    with pytest.raises(sp.SettingError):
        rounds.parse(panel, "500")


def test_what_needs_the_server_says_so_without_one(panel):
    lan = sp.find(panel, "general.lan")
    assert lan.locked(panel)
    with pytest.raises(sp.SettingError, match="web page"):
        lan.change(panel, True)


def test_a_refusal_comes_back_as_words(panel):
    with pytest.raises(sp.SettingError):
        sp.find(panel, "general.loader").change(panel, "no-such-loader")


# --- the remote web page ----------------------------------------------------


def test_a_running_web_page_is_changed_through_its_api(tmp_path):
    server = web.Server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        remote = sp.Panel(sp._Remote(server.url))
        assert remote.served
        think = sp.find(remote, "general.think-auto")
        think.change(remote, False)
        assert server.session.state(lite=True)["status"]["think_auto"] \
            is False
        with pytest.raises(sp.SettingError):
            sp.find(remote, "general.loader").change(remote, "nope")
    finally:
        server.shutdown()
        server.server_close()


# --- the terminal -----------------------------------------------------------


def printed(monkeypatch, call):
    record = Console(record=True, width=120)
    monkeypatch.setattr(sv, "console", record)
    import flash.theme as theme

    monkeypatch.setattr(theme, "console", record)
    call()
    return record.export_text()


def test_get_and_set_by_words(panel, monkeypatch):
    said = printed(monkeypatch, lambda: sv.command(
        "set general.visuals less", panel, can_draw=False))
    assert "Rich answers: Less" in said
    said = printed(monkeypatch, lambda: sv.command(
        "set Think when it helps off", panel, can_draw=False))
    assert "Think when it helps: off" in said
    said = printed(monkeypatch, lambda: sv.command(
        "get think-auto", panel, can_draw=False))
    assert "off" in said and "[general.think-auto]" in said


def test_without_a_terminal_it_prints_the_pages(panel, monkeypatch):
    said = printed(monkeypatch, lambda: sv.command("", panel,
                                                   can_draw=False))
    for title in ("General", "Memory", "Connectors", "Security"):
        assert title in said
    said = printed(monkeypatch, lambda: sv.command("email", panel,
                                                   can_draw=False))
    assert "Progress by email" in said and "Sparks" not in said


def test_unknown_settings_are_told_not_raised(panel, monkeypatch):
    said = printed(monkeypatch, lambda: sv.command(
        "set nothing-like-it on", panel, can_draw=False))
    assert "No setting" in said


def test_pages_leave_room_between_their_parts(panel):
    view = sv.View(panel)
    view.rows = sv.load(view)
    view.loading = False
    rows, _ = sv.render_rows(view, 100)
    titles = [i for i, line in enumerate(rows)
              if line and line[0][0] == "bold"]
    assert len(titles) > 5
    for at in titles[1:]:
        assert rows[at - 1] == [], "a section touches the one above it"
    head = sv.render_head(view)
    assert head[1] == [] and head[-1] == []


def test_the_panel_runs_with_keys(panel, monkeypatch):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    views = []

    class Seen(sv.View):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            views.append(self)

    monkeypatch.setattr(sv, "View", Seen)
    before = sp.find(panel, "general.think-auto").value(panel)
    with create_pipe_input() as keys, \
            create_app_session(input=keys, output=DummyOutput()):
        def until(ready):
            end = time.monotonic() + 30
            while not (views and ready(views[0])) \
                    and time.monotonic() < end:
                time.sleep(0.05)

        def found(view):
            row = sv.current(view)
            return row and row.setting \
                and row.setting.id == "general.think-auto"

        def press():
            until(lambda v: v.rows and not v.loading)
            keys.send_text("/think when")
            until(lambda v: v.query == "think when" and found(v))
            keys.send_text("\r")
            until(lambda v: not v.searching)
            keys.send_text(" ")
            until(lambda v: v.said)
            keys.send_text("q")

        threading.Thread(target=press, daemon=True).start()
        sv.run(panel)
    panel.forget()
    assert sp.find(panel, "general.think-auto").value(panel) is not before


# ------------------------------------------- what the page kept per browser

def test_page_prefs_round_trip_through_the_command(panel):
    sp.find(panel, "general.theme").change(panel, "light")
    sp.find(panel, "general.palette").change(panel, "ocean")
    sp.find(panel, "general.size").change(panel, "xl")
    sp.find(panel, "general.chess-pieces").change(panel, "metal")
    sp.find(panel, "general.voice-look").change(panel, "companion")
    sp.find(panel, "general.model-tree").change(panel, True)
    sp.find(panel, "general.tree-bare").change(panel, False)
    sp.find(panel, "general.hidden-models").change(panel, "b, a,,a")
    sp.find(panel, "general.wake-page").change(panel, True)
    sp.find(panel, "developer.mode").change(panel, True)
    again = sp.Panel(sp._Here(web.Session(watch=False), False))
    kept = again.info["page_prefs"]
    assert kept["theme"] == "light"
    assert json.loads(kept["look"])["palette"] == "ocean"
    assert json.loads(kept["look"])["size"] == "xl"
    assert kept["chess-style"] == "metal"
    assert kept["voice-look"] == "companion"
    assert kept["model-tree"] == "1" and kept["tree-bare"] == "0"
    assert json.loads(kept["hidden-models"]) == ["a", "b"]
    assert kept["wake"] == "on" and kept["developer"] == "1"
    assert sp.find(again, "general.size").value(again) == "xl"
    assert sp.find(again, "general.hidden-models").value(again) == "a, b"
    assert sp.find(again, "general.tree-bare").value(again) is False


def test_colors_follow_the_background_keeps_the_palette_to_go_back_to(panel):
    sp.find(panel, "general.palette").change(panel, "grape")
    sp.find(panel, "general.background-colors").change(panel, True)
    look = sp._look(panel)
    assert look["syncScene"] is True and look["beforeScene"] == "grape"
    sp._set_look(panel, palette="sunset")
    sp.find(panel, "general.background-colors").change(panel, False)
    look = sp._look(panel)
    assert look["syncScene"] is False and look["palette"] == "grape"


def test_page_prefs_refuse_what_the_page_cant_use(panel):
    with pytest.raises(sp.SettingError):
        sp.find(panel, "general.accent").change(panel, "red")
    with pytest.raises(ValueError):
        web.command(web.Session(watch=False),
                    {"name": "page-prefs", "arg": "set", "key": "nope",
                     "value": "1"})
    sp.find(panel, "general.accent").change(panel, "#4F8EF7")
    assert sp._look(panel)["accent"] == "#4f8ef7"


def test_the_page_shares_the_keys_flash_keeps():
    page = (Path(web.__file__).parent / "web" / "index.html").read_text(
        encoding="utf-8")
    found = re.search(r"const SHARED_PREFS = \[([^\]]*)\]", page)
    assert found
    keys = re.findall(r'"([^"]+)"', found.group(1))
    from flash import page_prefs
    assert sorted(keys) == sorted(page_prefs.KEYS)
    # Every one the page saves goes through savePref, so Flash hears it.
    for key in keys:
        assert f'pref("{key}"' in page or key == "developer", key
    assert 'savePref("developer"' in page


# --- for a phone -------------------------------------------------------------


def test_a_phone_reads_every_page_through_one_command():
    session = web.Session(watch=False)
    listed = web.command(session, {"name": "settings-panel", "arg": "pages"})
    assert [p["id"] for p in listed["pages"]] == [p.id for p in sp.PAGES]
    for each in listed["pages"]:
        page = web.command(session, {"name": "settings-panel", "arg": "page",
                                     "page": each["id"]})
        assert page["title"] == each["title"]
        json.dumps(page)
        for section in page["sections"]:
            for row in section["settings"]:
                assert row["kind"] in sp.KINDS
                if row["kind"] == "secret":
                    assert isinstance(row["value"], bool)
                if row["kind"] == "choice":
                    assert isinstance(row["options"], list)


def test_a_phone_changes_a_setting_and_gets_the_page_back():
    session = web.Session(watch=False)
    done = web.command(session, {
        "name": "settings-panel", "arg": "set", "page": "general",
        "id": "general.think-auto", "value": False})
    assert done["said"]
    rows = [r for s in done["page"]["sections"] for r in s["settings"]]
    think = next(r for r in rows if r["id"] == "general.think-auto")
    assert think["value"] is False
    again = sp.Panel(sp._Here(session, True))
    assert sp.find(again, "general.think-auto").value(again) is False


def test_a_phone_is_told_what_it_cant_change():
    session = web.Session(watch=False)
    with pytest.raises(ValueError):
        web.command(session, {"name": "settings-panel", "arg": "set",
                              "page": "general", "id": "no.such.thing",
                              "value": True})
