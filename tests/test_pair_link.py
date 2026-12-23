"""An app that pairs itself through its own link: the manifest's
"pair_link", the code Flash hands it, and no setup place on Devices."""

from types import SimpleNamespace

import pytest

from flash import extensions


def test_pair_link_takes_an_apps_own_link():
    device = extensions._device(
        {"label": "Desk", "pair_link": "desk://pair?address={address}&code={code}"},
        "desk")
    assert device.pair_link == "desk://pair?address={address}&code={code}"


@pytest.mark.parametrize("link", [
    "https://example.com/pair?code={code}", "javascript://{code}",
    "file:///tmp/{code}", "desk://pair", "desk://pair?code={code} x",
])
def test_pair_link_refuses_others(link):
    with pytest.raises(extensions.ExtensionError):
        extensions._device({"pair_link": link}, "desk")


def _session(paired_ext=""):
    codes = []

    class Pairing:
        def start(self, ext):
            codes.append(ext)
            return {"code": "123456", "expires": 0, "extension": ext}

        def live(self):
            return {}

    listed = (
        [{"id": "a", "paired": True, "extension": paired_ext}]
        if paired_ext
        else []
    )
    access = SimpleNamespace(
        listing=lambda current, watching, only=None: listed
    )
    return SimpleNamespace(pairing=Pairing(), access=access, port=7433,
                           hub=SimpleNamespace(owners=lambda: set()),
                           addresses=lambda: [], lan=False), codes


def _ext(name, link):
    return SimpleNamespace(
        name=name,
        description="",
        ui=None,
        device=extensions.Device(label=name, pair_link=link),
    )


def test_auto_pair_hands_the_app_a_code(monkeypatch):
    from flash import web

    opened = []
    monkeypatch.setattr(web, "open_app_link", opened.append)
    monkeypatch.setattr(extensions, "installed", lambda: [
        _ext("desk", "desk://pair?address={address}&code={code}"),
        _ext("watch", "")])
    session, codes = _session()
    web.auto_pair(session)
    assert codes == ["desk"]
    assert opened == ["desk://pair?address=http%3A%2F%2F127.0.0.1%3A7433&code=123456"]


def test_auto_pair_skips_one_already_paired(monkeypatch):
    from flash import web

    opened = []
    monkeypatch.setattr(web, "open_app_link", opened.append)
    monkeypatch.setattr(extensions, "installed", lambda: [
        _ext("desk", "desk://pair?code={code}")])
    session, codes = _session(paired_ext="desk")
    web.auto_pair(session)
    assert not opened and not codes


def test_devices_page_has_no_place_for_one_that_pairs_itself(monkeypatch):
    from flash import web

    monkeypatch.setattr(extensions, "installed", lambda: [
        _ext("desk", "desk://pair?code={code}"), _ext("watch", "")])
    session, _ = _session(paired_ext="desk")
    page = web.devices_page(session, "")
    assert [g["extension"] for g in page["groups"]] == ["watch"]
    assert [b["id"] for b in page["other"]] == ["a"]
