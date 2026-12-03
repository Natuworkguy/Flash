# pylint: disable=C0114,C0115,C0116,W0212,W0621
"""Signing in with a saved login: where logins come from, which pages may
have one typed in, and that the password never reaches the model."""

import json

import pytest

from flash import signin, tools, vault

PASSWORD = "c0rrect-H0rse!"  # nosec B105 -- a made-up test password

OP_LIST = [
    {"id": "gh1", "title": "GitHub", "vault": {"id": "v1"},
     "additional_information": "nathan",
     "urls": [{"primary": True, "href": "https://github.com/login"}]},
    {"id": "gh2", "title": "GitHub work", "vault": {"id": "v2"},
     "additional_information": "nathan-work",
     "urls": [{"href": "github.com"}]},
    {"id": "fake", "title": "Look-alike", "vault": {"id": "v1"},
     "additional_information": "nathan",
     "urls": [{"href": "https://evil-github.com"}]},
    {"id": "plain", "title": "No address", "vault": {"id": "v1"},
     "additional_information": "someone"},
]
OP_ITEM = {"id": "gh1", "fields": [
    {"id": "username", "type": "STRING", "purpose": "USERNAME",
     "value": "nathan"},
    {"id": "password", "type": "CONCEALED", "purpose": "PASSWORD",
     "value": PASSWORD},
]}
DUMP = """keychain: "/Users/n/Library/Keychains/login.keychain-db"
version: 512
class: "inet"
attributes:
    0x00000007 <blob>="example.com"
    "acct"<blob>="nathan@example.com"
    "ptcl"<uint32>="htps"
    "srvr"<blob>="example.com"
keychain: "/Users/n/Library/Keychains/login.keychain-db"
version: 512
class: "inet"
attributes:
    "acct"<blob>=0x6E617468616E32  "nathan2"
    "ptcl"<uint32>="htps"
    "srvr"<blob>="accounts.example.com"
keychain: "/Users/n/Library/Keychains/login.keychain-db"
version: 512
class: "genp"
attributes:
    "acct"<blob>="wifi"
    "svce"<blob>="example.com"
keychain: "/Users/n/Library/Keychains/login.keychain-db"
version: 512
class: "inet"
attributes:
    "acct"<blob>="other"
    "ptcl"<uint32>="htps"
    "srvr"<blob>="notexample.com"
"""


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in signin.SETTINGS.values():
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(vault, "_hidden", {})
    monkeypatch.setattr(signin, "_op", lambda: "/usr/local/bin/op")


@pytest.fixture
def calls(monkeypatch):
    """The programs signin runs, answered as 1Password and the Keychain
    would answer them."""

    seen = []
    answers = {}

    def run(argv, seconds):
        seen.append(list(argv))
        for start, answer in answers.items():
            if tuple(argv[1:1 + len(start)]) == start:
                return answer
        return 1, "", "[ERROR] unexpected"

    answers[("item", "list")] = (0, json.dumps(OP_LIST), "")
    answers[("item", "get")] = (0, json.dumps(OP_ITEM), "")
    answers[("dump-keychain",)] = (0, DUMP, "")
    answers[("find-internet-password",)] = (0, PASSWORD + "\n", "")
    monkeypatch.setattr(signin, "runner", {"run": run})
    return {"seen": seen, "answers": answers}


# --- Which pages a login fits --------------------------------------------


def test_a_login_fits_its_site_and_the_sites_parts_only():
    assert signin.covers("github.com", "https://github.com/login")
    assert signin.covers("https://www.github.com", "github.com")
    assert signin.covers("example.com", "accounts.example.com")
    assert not signin.covers("accounts.example.com", "example.com")
    assert not signin.covers("github.com", "evil-github.com")
    assert not signin.covers("github.com", "github.com.evil.test")
    assert not signin.covers("localhost", "localhost")
    assert not signin.covers("", "github.com")


def test_only_https_pages_get_a_password():
    assert signin.secure("https://github.com/login")
    assert not signin.secure("http://github.com/login")
    assert not signin.secure("file:///tmp/login.html")
    assert signin.host_of("https://WWW.GitHub.com:443/x") == "github.com"


# --- Settings -------------------------------------------------------------


def test_every_source_is_off_until_turned_on(monkeypatch):
    monkeypatch.setattr(signin, "mac", lambda: True)

    assert not signin.enabled()
    assert signin.sources_on() == []

    said = signin.set_source("1password", True)

    assert signin.enabled()
    assert [s["key"] for s in said["sources"] if s["on"]] == ["1password"]

    signin.set_source("1password", False)

    assert not signin.enabled()


def test_the_choice_is_kept_in_the_env_file():
    from pathlib import Path

    from flash import paths

    signin.set_source("1password", True)

    assert "SIGN_IN_1PASSWORD=1" in Path(paths.ENV_PATH).read_text(
        encoding="utf-8")


def test_the_keychain_is_only_on_a_mac(monkeypatch):
    monkeypatch.setattr(signin, "mac", lambda: False)
    monkeypatch.setenv("SIGN_IN_KEYCHAIN", "1")

    assert not signin.turned_on("keychain")
    shown = {s["key"]: s for s in signin.status()["sources"]}
    assert shown["keychain"]["ready"] is False
    assert shown["keychain"]["on"] is False


def test_settings_say_how_to_set_up_1password(monkeypatch):
    monkeypatch.setattr(signin, "_op", lambda: None)

    shown = {s["key"]: s for s in signin.status()["sources"]}

    assert shown["1password"]["ready"] is False
    assert "Install the 1Password CLI" in shown["1password"]["note"]


def test_an_unknown_source_is_refused():
    with pytest.raises(signin.SignInError):
        signin.set_source("lastpass", True)


# --- 1Password ------------------------------------------------------------


def test_1password_logins_are_found_for_the_page(monkeypatch, calls):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")

    found, problems = signin.logins("github.com")

    assert problems == []
    assert [(f.account, f.title, f.ref) for f in found] == [
        ("nathan", "GitHub", ("gh1", "v1")),
        ("nathan-work", "GitHub work", ("gh2", "v2")),
    ]
    # Listing asks only for logins, and never for a password.
    assert calls["seen"] == [["/usr/local/bin/op", "item", "list",
                              "--categories", "Login", "--format", "json"]]


def test_a_1password_login_is_read_only_when_asked(monkeypatch, calls):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    found, _ = signin.logins("github.com")

    username, password = signin.secret(found[0])

    assert (username, password) == ("nathan", PASSWORD)
    assert calls["seen"][-1] == ["/usr/local/bin/op", "item", "get", "gh1",
                                 "--format", "json", "--vault", "v1"]


@pytest.mark.parametrize("err, said", [
    ("[ERROR] 2026/12/03 10:00:00 You are not currently signed in.",
     "Integrate with 1Password CLI"),
    ("[ERROR] 2026/12/03 10:00:00 authorization prompt dismissed",
     "turned down"),
])
def test_1password_says_what_went_wrong(monkeypatch, calls, err, said):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    calls["answers"][("item", "list")] = (1, "", err)

    found, problems = signin.logins("github.com")

    assert found == []
    assert said in problems[0]


# --- The Keychain ---------------------------------------------------------


def test_keychain_logins_are_read_from_its_listing(monkeypatch, calls):
    monkeypatch.setattr(signin, "mac", lambda: True)
    monkeypatch.setenv("SIGN_IN_KEYCHAIN", "1")

    found, _ = signin.logins("accounts.example.com")

    assert [(f.host, f.account) for f in found] == [
        ("example.com", "nathan@example.com"),
        ("accounts.example.com", "nathan2"),
    ]


def test_a_keychain_password_is_asked_of_macos(monkeypatch, calls):
    monkeypatch.setattr(signin, "mac", lambda: True)
    monkeypatch.setenv("SIGN_IN_KEYCHAIN", "1")
    found, _ = signin.logins("example.com")

    assert signin.secret(found[0]) == ("nathan@example.com", PASSWORD)
    assert calls["seen"][-1] == [
        signin.SECURITY, "find-internet-password", "-s", "example.com",
        "-a", "nathan@example.com", "-w"]


def test_a_keychain_no_is_a_no(monkeypatch, calls):
    monkeypatch.setattr(signin, "mac", lambda: True)
    monkeypatch.setenv("SIGN_IN_KEYCHAIN", "1")
    calls["answers"][("find-internet-password",)] = (
        128, "", "security: User canceled the operation.")
    found, _ = signin.logins("example.com")

    with pytest.raises(signin.SignInError, match="not to hand over"):
        signin.secret(found[0])


def test_a_source_switched_off_since_is_not_read(monkeypatch, calls):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    found, _ = signin.logins("github.com")
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "0")

    with pytest.raises(signin.SignInError, match="off"):
        signin.secret(found[0])
    assert all(c[1:3] != ["item", "get"] for c in calls["seen"])


def test_a_login_is_picked_by_its_username():
    found = [signin.Login("1password", "github.com", a, t, ())
             for a, t in (("nathan", "GitHub"), ("nathan-work", "Work"))]

    assert [f.account for f in signin.pick(found, "Nathan")] == ["nathan"]
    assert [f.account for f in signin.pick(found, "work")] == [
        "nathan-work"]
    assert signin.pick(found, "") == found
    assert signin.pick(found, "someone") == []


# --- Hidden from everything a tool says -----------------------------------


def test_a_hidden_password_is_hidden_however_a_page_sends_it():
    vault.hide(PASSWORD)
    sent = ("password=c0rrect-H0rse%21&next=%2F "
            '{"password": "c0rrect-H0rse!"} c0rrect-H0rse!')

    shown = vault.scrub(sent)

    assert "c0rrect-H0rse" not in shown
    assert shown.count("[hidden]") == 3


# --- The tool -------------------------------------------------------------


@pytest.fixture
def page(monkeypatch):
    """An open browser page on github.com's sign-in, and what the tool
    asks, types and shows."""

    from flash import browser, theme

    seen = {"asked": [], "typed": [], "url": "https://github.com/login"}
    monkeypatch.setattr(tools, "page_is_open", lambda: True)
    monkeypatch.setattr(tools, "page_where", lambda: (seen["url"], "Sign in"))
    monkeypatch.setattr(tools, "_page_report",
                        lambda headline, **_: headline)
    monkeypatch.setattr(theme, "someone_to_ask", lambda: True)
    monkeypatch.setattr(browser, "taken", lambda: False)

    def allows(question, ask_why=False):
        seen["asked"].append(question)
        return seen.get("answer", True)

    def sign_in(host, username, password, wait_ms=0):
        seen["typed"].append((host, username, password))
        if seen.get("fails"):
            raise browser.PageProblem(f"page said no to {password}")
        return "Typed the username and the password and sent the form."

    monkeypatch.setattr(tools, "_user_allows", allows)
    monkeypatch.setattr(browser, "sign_in", sign_in)
    return seen


def test_the_tool_is_offered_only_when_a_source_is_on(monkeypatch):
    names = lambda: {t["function"]["name"]  # noqa: E731
                     for t in tools.available_tools()}

    assert "sign_in" not in names()

    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")

    assert "sign_in" in names()


def test_signing_in_asks_first_and_never_shows_the_password(
        monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")

    said = tools.sign_in(account="nathan")

    assert page["asked"] == [
        "Sign in to github.com as nathan, with the password saved in "
        "1Password?"]
    assert page["typed"] == [("github.com", "nathan", PASSWORD)]
    assert PASSWORD not in said
    assert "Typed the username and the password" in said


def test_a_no_types_nothing_and_reads_no_password(monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    page["answer"] = False

    said = tools.sign_in(account="nathan")

    assert "said no" in said
    assert page["typed"] == []
    assert all(c[1:3] != ["item", "get"] for c in calls["seen"])


def test_several_logins_are_named_without_asking(monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")

    said = tools.sign_in()

    assert "nathan (1Password)" in said and "nathan-work" in said
    assert page["asked"] == [] and page["typed"] == []


def test_no_login_for_the_site_says_so(monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    page["url"] = "https://gitlab.com/users/sign_in"

    said = tools.sign_in()

    assert "No login for gitlab.com is saved in 1Password" in said
    assert page["asked"] == []


def test_a_page_not_on_https_gets_nothing(monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    page["url"] = "http://github.com/login"

    said = tools.sign_in(account="nathan")

    assert said.startswith("Error:") and "https" in said
    assert page["asked"] == [] and calls["seen"] == []


def test_it_is_off_until_turned_on(calls, page):
    said = tools.sign_in(account="nathan")

    assert "Settings, Sign-in" in said
    assert calls["seen"] == []


def test_nobody_there_means_no_sign_in(monkeypatch, calls, page):
    from flash import theme

    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    monkeypatch.setattr(theme, "someone_to_ask", lambda: False)

    said = tools.sign_in(account="nathan")

    assert "Nobody is here" in said
    assert calls["seen"] == [] and page["typed"] == []


def test_a_failed_fill_never_repeats_the_password(monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    page["fails"] = True

    said = tools.sign_in(account="nathan")

    assert "Did not sign in" in said
    assert PASSWORD not in said


def test_whatever_a_tool_says_later_has_it_hidden(monkeypatch, calls, page):
    monkeypatch.setenv("SIGN_IN_1PASSWORD", "1")
    tools.sign_in(account="nathan")

    shown = tools._from_outside(f"POST /session login=nathan&password="
                                f"{PASSWORD}", "a web page")

    assert PASSWORD not in shown


# --- Web commands ---------------------------------------------------------


def test_settings_turn_each_source_on_and_off(monkeypatch):
    from flash import web

    monkeypatch.setattr(signin, "mac", lambda: True)
    session = web.Session()

    said = web.command(session, {"name": "sign-in-set",
                                 "source": "keychain", "on": True})

    assert {s["key"]: s["on"] for s in said["sources"]} == {
        "1password": False, "keychain": True}
    assert web.command(session, {"name": "sign-in-sources"}) == said
    with pytest.raises(ValueError):
        web.command(session, {"name": "sign-in-set", "source": "nope",
                              "on": True})
