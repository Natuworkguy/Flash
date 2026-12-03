"""Windows that ask agents to keep out, and Computer Use keeping out."""

import json

import pytest

from flash import agentguard, computeruse


@pytest.fixture
def lists(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(
        "flash.notify._saved",
        lambda k: "Payroll App" if k == agentguard.SETTING else "")
    (tmp_path / "agent-control").mkdir()
    (tmp_path / "agent-control" / "deny.json").write_text(
        json.dumps({"apps": ["com.example.bank"], "titles": ["tax return"]}))


def test_what_opts_out(lists):
    assert agentguard.refused({"app": "Safari", "title": "Bank [no agents]"})
    assert agentguard.refused({"app": "1Password 8", "title": "Vault"})
    assert agentguard.refused({"app": "Bank", "bundle": "com.example.bank"})
    assert agentguard.refused({"app": "Preview", "title": "Tax Return.pdf"})
    assert agentguard.refused({"app": "Payroll App", "title": "x"})
    assert agentguard.refused({"app": "Safari", "title": "News"}) == ""


def test_computer_use_stops_before_an_opted_out_window(monkeypatch):
    monkeypatch.setattr(agentguard, "window",
                        lambda kind, at=None: {"app": "Notes",
                                               "title": "keys [no agents]"})
    with pytest.raises(computeruse.UseError, match="no agents"):
        computeruse._check_window("type", {"text": "hi"})
    monkeypatch.setattr(agentguard, "window",
                        lambda kind, at=None: {"app": "Notes", "title": "x"})
    computeruse._check_window("type", {"text": "hi"})


# --- the user's two lists, in Settings --------------------------------------


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """No shared file, and both lists empty, kept in a test env file."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    # Set, not deleted, so whatever a test sets is taken away after it.
    for name in (agentguard.SETTING, agentguard.ONLY_SETTING):
        monkeypatch.setenv(name, "")


def test_with_no_lists_any_app_may_be_worked(settings):
    assert agentguard.refused({"app": "Device Hub", "title": "x"}) == ""
    assert agentguard.lists()["only"] == []


def test_only_the_apps_listed_may_be_worked(settings):
    agentguard.set_lists(only="Device Hub, com.apple.Safari")

    assert agentguard.refused({"app": "Device Hub", "title": "x"}) == ""
    assert agentguard.refused({"app": "Safari",
                               "bundle": "com.apple.safari"}) == ""
    why = agentguard.refused({"app": "Terminal", "title": "zsh"})
    assert "Terminal is not on the list" in why
    assert "Settings, Computer Use" in why


def test_with_only_some_apps_an_unknown_window_is_refused(settings,
                                                          monkeypatch):
    monkeypatch.setattr(agentguard, "window", lambda kind, at=None: {})
    assert agentguard.check("linux") == ""

    agentguard.set_lists(only=["Notes"])

    assert "cannot tell which app" in agentguard.check("linux")
    assert "cannot tell which app" in agentguard.refused(
        {"app": "", "bundle": "", "title": "x"})


def test_the_only_list_never_lets_in_what_else_keeps_out(settings):
    agentguard.set_lists(only=["1Password 8", "Notes"], never=["Notes"])

    assert "password manager" in agentguard.refused({"app": "1Password 8"})
    assert "keep out of" in agentguard.refused({"app": "Notes"})
    assert "no agents" in agentguard.refused(
        {"app": "Notes", "title": "Keys [no agents]"})


def test_the_never_list_keeps_apps_out(settings):
    agentguard.set_lists(never="Messages\nMail")

    assert "keep out of" in agentguard.refused({"app": "Mail"})
    assert agentguard.refused({"app": "Notes"}) == ""


def test_names_are_trimmed_and_kept_once(settings):
    said = agentguard.set_lists(only=["  Device   Hub ", "device hub",
                                      "", "Notes,", "x" * 300])

    assert said["only"] == ["Device Hub", "Notes", "x" * 100]
    assert said["never"] == []


def test_a_list_left_out_is_left_as_it_is(settings):
    agentguard.set_lists(only=["Notes"], never=["Mail"])
    said = agentguard.set_lists(never=[])

    assert said == {**said, "only": ["Notes"], "never": []}


def test_the_shared_files_apps_are_listed_beside_them(tmp_path, settings):
    (tmp_path / "agent-control").mkdir()
    (tmp_path / "agent-control" / "deny.json").write_text(
        json.dumps({"apps": ["com.example.bank"]}))

    said = agentguard.lists()

    assert said["file_apps"] == ["com.example.bank"]
    assert said["file"].endswith("deny.json")


def test_computer_use_stops_outside_the_only_list(settings, monkeypatch):
    agentguard.set_lists(only=["Device Hub"])
    monkeypatch.setattr(agentguard, "window",
                        lambda kind, at=None: {"app": "Finder", "title": "x"})

    with pytest.raises(computeruse.UseError,
                       match="Finder is not on the list"):
        computeruse._check_window("click", {})
    monkeypatch.setattr(agentguard, "window",
                        lambda kind, at=None: {"app": "Device Hub",
                                               "title": "iPhone"})
    computeruse._check_window("click", {})


def test_the_page_reads_and_changes_both_lists(settings):
    from flash import web

    session = web.Session()
    said = web.command(session, {"name": "computer-use-apps-set",
                                 "only": ["Device Hub"],
                                 "never": "Mail, Messages"})

    assert said["only"] == ["Device Hub"]
    assert said["never"] == ["Mail", "Messages"]
    assert web.command(session, {"name": "computer-use-apps"}) == said
