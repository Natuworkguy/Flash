# pylint: disable=C0114,C0115,C0116

from email.message import EmailMessage

import pytest

from flash import mail


@pytest.fixture(autouse=True)
def _here(tmp_path, monkeypatch):
    monkeypatch.setattr(mail, "_open_path",
                        lambda: tmp_path / "mail-open.json")


INSTALLED = [{"id": "outlook", "name": "Outlook"},
             {"id": "mail", "name": "Mail"}]


def test_html_mail_reads_as_markdown():
    html = ("<html><style>p{color:red}</style><body><h2>Hello</h2>"
            "<p>Your <b>order</b> shipped.</p>"
            "<ul><li>One</li><li>Two</li></ul>"
            "<p><a href='https://example.com/track'>Track it</a> or "
            "<a href='mailto:a@b.c'>write</a></p>"
            "<img src='x.png'></body></html>")
    text = mail._html_markdown(html)
    assert "## Hello" in text
    assert "Your **order** shipped." in text
    assert "- One" in text and "- Two" in text
    assert "[Track it](https://example.com/track)" in text
    assert "mailto" not in text and "color" not in text and "x.png" not in text


def test_a_preview_drops_quotes_signatures_and_long_links():
    text = ("Thanks, see you then.\n"
            "Details: https://example.com/" + "a" * 80 + "\n"
            "-- \nSam\n\nOn Mon, Dec 7, 2026 at 9:00 AM Sam wrote:\n> earlier")
    shown = mail.preview(text)
    assert shown.startswith("Thanks, see you then.")
    assert "[example.com](https://example.com/" in shown
    assert "Sam" not in shown and "earlier" not in shown


def test_a_long_preview_is_cut_at_a_word():
    shown = mail.preview("word " * 1000, most=50)
    assert len(shown) <= 51 and shown.endswith("…")


def test_a_message_with_only_html_previews_as_markdown():
    message = EmailMessage()
    message.set_content("<p>Hi <i>there</i></p>", subtype="html")
    assert mail._readable(message) == "Hi *there*"


def test_mail_opens_in_the_first_app_until_one_is_chosen():
    assert mail.open_settings()["mode"] == "all"
    assert mail.app_for("me@example.com", INSTALLED)["id"] == "outlook"
    assert mail.app_for("me@example.com", []) == {}


def test_one_app_for_every_account():
    mail.set_open_settings("all", "mail")
    assert mail.app_for("me@example.com", INSTALLED)["name"] == "Mail"


def test_each_account_can_pick_its_own_or_the_web():
    mail.set_open_settings("pick", "outlook", {"work@example.com": "mail",
                                               "me@example.com": "web"})
    assert mail.app_for("work@example.com", INSTALLED)["id"] == "mail"
    assert mail.app_for("me@example.com", INSTALLED) == {}
    assert mail.app_for("new@example.com", INSTALLED)["id"] == "outlook"


def test_the_web_for_everything():
    mail.set_open_settings("web")
    assert mail.app_for("me@example.com", INSTALLED) == {}


def test_an_unknown_mode_or_app_is_refused():
    with pytest.raises(mail.MailError):
        mail.set_open_settings("sometimes")
    with pytest.raises(mail.MailError):
        mail.set_open_settings("all", "notepad")
    with pytest.raises(mail.MailError):
        mail.set_open_settings("pick", "", {"me@example.com": "rm -rf"})


def test_an_app_that_is_not_installed_is_not_opened(monkeypatch):
    monkeypatch.setattr(mail, "_app_place", lambda entry: "")
    with pytest.raises(mail.MailError):
        mail.open_in_app("outlook", "abc@example.com")


def test_opening_passes_arguments_without_a_shell(monkeypatch):
    calls = []

    class Popen:
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))

    import subprocess
    monkeypatch.setattr(subprocess, "Popen", Popen)
    monkeypatch.setattr(mail, "_app_place",
                        lambda entry: "/Applications/Mail.app")
    monkeypatch.setattr("sys.platform", "darwin")
    assert mail.open_in_app("mail", "<abc@example.com>") == "message"
    args, kwargs = calls[0]
    assert isinstance(args, list) and not kwargs.get("shell")
    assert args[-1] == "message://%3Cabc@example.com%3E"
    calls.clear()
    assert mail.open_in_app("mail", "bad id; rm") == "inbox"
    assert len(calls[0][0]) == 3


def test_the_settings_page_saves_where_mail_opens(monkeypatch):
    from flash import web

    monkeypatch.setattr(mail, "desktop_apps", lambda: INSTALLED)
    got = web.command(web.Session(), {
        "name": "email-open", "mode": "pick", "app": "outlook",
        "accounts": {"me@example.com": "web"}})
    assert got["email"]["apps"] == INSTALLED
    assert got["email"]["open"] == {"mode": "pick", "app": "outlook",
                                    "accounts": {"me@example.com": "web"}}
    with pytest.raises(ValueError):
        web.command(web.Session(), {"name": "email-open", "mode": "nope"})


def test_a_briefing_email_card_reads_well_and_names_its_app(monkeypatch):
    import time

    from flash import briefing, computer

    now = time.time()
    monkeypatch.setattr(mail, "configured", lambda: True)
    monkeypatch.setattr(computer, "allowed", lambda kind: False)
    monkeypatch.setattr(mail, "addresses", lambda: ["me@example.com"])
    monkeypatch.setattr(mail, "desktop_apps", lambda: INSTALLED)
    long = "**Hello** " + "word " * 300
    monkeypatch.setattr(mail, "inbox", lambda **kw: [
        {"uid": "7", "from": "Ada <ada@example.com>", "subject": "Lunch?",
         "snippet": "short", "preview": long, "at": now - 30,
         "account": "me@example.com", "message_id": "abc@example.com",
         "attachments": 2}])
    [card] = [c for c in briefing.cards(None, now=now) if c["kind"] == "email"]
    assert card["markdown"] is True
    assert card["body"].startswith("**Hello**")
    assert len(card["body"]) > 1000
    assert card["app"] == {"id": "outlook", "name": "Outlook"}
    assert (card["message_id"], card["attachments"]) == ("abc@example.com", 2)


@pytest.mark.parametrize("address", [
    "me@proton.me", "me@protonmail.com", "ME@PROTONMAIL.CH", "me@pm.me",
])
def test_proton_opens_on_web_regardless_of_global_desktop_app(address):
    mail.set_open_settings("all", "mail")
    assert mail.app_for(address, INSTALLED) == {}
    assert mail.opener("", {"address": address}) == {
        "link": mail.PROTON_WEB, "service": "Proton Mail", "opens": "inbox",
    }


def test_custom_domain_proton_account_keeps_web(monkeypatch):
    address = "me@mydomain.example"
    account = {"address": address, "provider": "proton"}
    monkeypatch.setattr(mail, "_raw_accounts", lambda: [account])
    mail.set_open_settings("pick", "mail", {address: "mail"})
    assert mail.app_for(address, INSTALLED) == {}
    assert mail.app_for("other@mydomain.example", INSTALLED)["id"] == "mail"
    assert mail._shown(account)["web_only"] is True
    assert mail.opener("", account)["link"] == mail.PROTON_WEB
    link = "https://mail.proton.me/u/0/inbox/message"
    assert mail.opener("", account, link) == {
        "link": link, "service": "Proton Mail", "opens": "message",
    }
    assert (mail.opener("", account, "https://unrelated.example/")["link"]
            == mail.PROTON_WEB)


def test_proton_provider_card_uses_web_instead_of_apple_mail(monkeypatch):
    import time

    from flash import briefing, computer

    account = {"address": "me@proton.me", "provider": "proton"}
    now = time.time()
    monkeypatch.setattr(mail, "configured", lambda: True)
    monkeypatch.setattr(computer, "allowed", lambda kind: False)
    monkeypatch.setattr(mail, "addresses", lambda: [account["address"]])
    monkeypatch.setattr(mail, "_raw_accounts", lambda: [account])
    monkeypatch.setattr(mail, "desktop_apps",
                        lambda: [{"id": "mail", "name": "Mail"}])
    monkeypatch.setattr(mail, "_call", lambda *a, **kw: {"messages": [{
        "uid": "abc", "subject": "Hello", "at": now - 30, "unread": True,
    }]})
    monkeypatch.setattr(mail, "inbox", lambda **kw: mail._provider_inbox(
        account, True, "", 5, "INBOX"))
    [card] = [c for c in briefing.cards(None, now=now) if c["kind"] == "email"]
    assert card["app"] == {}
    assert card["link"] == mail.PROTON_WEB
    assert card["service"] == "Proton Mail" and card["opens"] == "inbox"
