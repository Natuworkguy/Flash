"""What flash --web opens: a tab in the browser, or Flash's own app."""

import pytest

from flash import settings_panel as sp
from flash import web


@pytest.fixture
def opened(monkeypatch):
    said = []
    monkeypatch.setattr(web.webbrowser, "open", lambda url: said.append(
        ("browser", url)))
    monkeypatch.setattr(web, "_mac_app", lambda: said.append(("mac", "")) or
                        True)
    monkeypatch.setattr(web, "_app_window", lambda url: said.append(
        ("window", url)) or True)
    return said


def test_the_browser_is_the_default(opened, monkeypatch):
    monkeypatch.delenv(web.WEB_OPENS_SETTING, raising=False)
    web.open_web("http://x")
    assert opened == [("browser", "http://x")]


@pytest.mark.parametrize("platform,way", [("darwin", "mac"),
                                          ("linux", "window"),
                                          ("win32", "window")])
def test_the_app_when_asked(opened, monkeypatch, platform, way):
    monkeypatch.setenv(web.WEB_OPENS_SETTING, "app")
    monkeypatch.setattr(web.sys, "platform", platform)
    web.open_web("http://x")
    assert [w for w, _ in opened] == [way]


def test_no_app_falls_back_to_the_browser(opened, monkeypatch):
    monkeypatch.setenv(web.WEB_OPENS_SETTING, "app")
    monkeypatch.setattr(web.sys, "platform", "linux")
    monkeypatch.setattr(web, "_app_window", lambda url: False)
    web.open_web("http://x")
    assert opened == [("browser", "http://x")]


def test_the_setting_round_trips_through_the_page_and_settings():
    session = web.Session(watch=False)
    assert web.command(session, {"name": "web-opens"})["opens"] == "browser"
    assert web.command(session, {"name": "web-opens",
                                 "arg": "app"})["opens"] == "app"
    assert web.command(session, {"name": "web-opens"})["opens"] == "app"
    panel = sp.Panel(sp._Here(session, False))
    setting = sp.find(panel, "general.web-opens")
    assert setting.value(panel) == "app"
    setting.change(panel, "browser")
    assert sp.Panel(sp._Here(session, False)).read(
        "web-opens")["opens"] == "browser"
