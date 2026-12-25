"""Software that pairs with Flash (an app, not a device of its own) is
listed apart on the Devices page: when it says so as it pairs, or when
the extension that owns it says its device is an app."""

from types import SimpleNamespace

import pytest

from flash import extensions


def test_device_kind_defaults_to_device():
    assert extensions._device({"label": "Watch"}, "watch").kind == "device"


def test_device_kind_can_be_an_app():
    assert extensions._device({"kind": "app"}, "desk").kind == "app"


@pytest.mark.parametrize("kind", ["robot", "App", 3])
def test_device_kind_refuses_others(kind):
    with pytest.raises(extensions.ExtensionError):
        extensions._device({"kind": kind}, "desk")


def _session(listed):
    access = SimpleNamespace(
        listing=lambda current, watching, only=None: listed
    )
    pairing = SimpleNamespace(live=lambda: {})
    return SimpleNamespace(pairing=pairing, access=access, port=7433,
                           hub=SimpleNamespace(owners=lambda: set()),
                           addresses=lambda: [], lan=False)


def _ext(name, kind="device", link=""):
    return SimpleNamespace(name=name, description="", ui=None,
                           device=extensions.Device(label=name, kind=kind,
                                                    pair_link=link))


def _paired(id_, ext="", said="", app=False):
    return {"id": id_, "paired": True, "extension": ext, "said": said,
            "app": app}


def test_an_extensions_app_is_listed_with_the_apps(monkeypatch):
    from flash import web

    monkeypatch.setattr(extensions, "installed", lambda: [
        _ext("desk", kind="app", link="desk://pair?code={code}"),
        _ext("watch")])
    page = web.devices_page(_session([_paired("a", ext="desk"),
                                      _paired("b", ext="watch")]), "")
    assert [b["id"] for b in page["apps"]] == ["a"]
    assert page["apps"][0]["software"] is True
    assert [b["id"] for g in page["groups"] for b in g["devices"]] == ["b"]
    assert page["other"] == []


def test_one_that_said_it_is_an_app_is_listed_with_the_apps(monkeypatch):
    from flash import web

    monkeypatch.setattr(extensions, "installed", lambda: [])
    page = web.devices_page(_session([_paired("a", app=True),
                                      _paired("b")]), "")
    assert [b["id"] for b in page["apps"]] == ["a"]
    assert [b["id"] for b in page["other"]] == ["b"]


def test_an_app_is_never_claimed_as_a_device(monkeypatch):
    from flash import web

    # the watch extension's words would match it, but it said it is an app
    monkeypatch.setattr(extensions, "installed", lambda: [
        SimpleNamespace(name="watch", description="", ui=None,
                        device=extensions.Device(label="Watch",
                                                 matches=["Tool"]))])
    page = web.devices_page(_session([_paired("a", said="Tool", app=True)]),
                            "")
    assert [b["id"] for b in page["apps"]] == ["a"]
    assert page["groups"][0]["devices"] == []


def test_sign_in_keeps_that_it_is_an_app():
    from flash import web

    access = web.Access()
    access.sign_in("127.0.0.1", "FlashDevice/1.0 Tool Desk", "Tool", app=True)
    access.sign_in("127.0.0.1", "FlashDevice/1.0 Wrist", "watchOS")
    listed = {b["device"]: b["app"] for b in access.listing("", set())}
    assert listed == {"Tool Desk": True, "Wrist": False}


def test_a_devices_extension_lists_its_pages_with_their_addresses(monkeypatch):
    from flash import web

    panels = [SimpleNamespace(id="face", label="Face", icon="smile"),
              SimpleNamespace(id="moves", label="Moves", icon="")]
    ext = SimpleNamespace(
        name="bot",
        description="",
        ui=SimpleNamespace(panels=panels),
        device=extensions.Device(label="Bot"),
    )
    monkeypatch.setattr(extensions, "installed", lambda: [ext])
    group = web.devices_page(_session([]), "")["groups"][0]
    assert group["panel"] == "face"
    assert group["pages"] == [
        {
            "id": "face",
            "label": "Face",
            "icon": "smile",
            "route": "/x/bot/face",
        },
        {"id": "moves", "label": "Moves", "icon": "", "route": "/x/bot/moves"},
    ]
    assert web.PAGE_PATHS.match(group["pages"][1]["route"])


def test_pairing_shows_local_ips_even_with_remote_address(monkeypatch):
    from flash import web

    session = _session([])
    session.lan = True
    session.port = 8433
    session.addresses = lambda: [
        "https://flash.example.com", "http://100.64.1.3:8433",
        "http://192.168.1.25:8433", "http://10.0.0.8:8433",
    ]
    monkeypatch.setattr(extensions, "installed", lambda: [_ext("watch")])
    monkeypatch.setattr(web, "lan_addresses", lambda: [
        "100.64.1.3", "192.168.1.25", "10.0.0.8", "192.168.1.25",
        "127.0.0.1", "169.254.1.9", str(web.ipaddress.IPv4Address(0)), "bad",
    ])
    page = web.devices_page(session, "")
    assert page["local_addresses"] == [
        "http://192.168.1.25:8433", "http://10.0.0.8:8433",
    ]
    assert page["addresses"] == session.addresses()


def test_local_ip_is_not_advertised_when_lan_is_off(monkeypatch):
    from flash import web

    monkeypatch.setattr(web, "lan_addresses", lambda: ["192.168.1.25"])
    assert web.pairing_local_addresses(_session([])) == []


def test_pairing_without_lan_ip_does_not_offer_loopback(monkeypatch):
    from flash import web

    session = _session([])
    session.lan = True
    monkeypatch.setattr(web, "lan_addresses", lambda: ["127.0.0.1"])
    assert web.pairing_local_addresses(session) == []
