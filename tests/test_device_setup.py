"""Setting up a device plugged into this computer: its Wi-Fi and a sign-in,
handed to its extension's helper once, with the password never in an event."""

import json
import threading

import pytest

from flash import device_setup, devices, web


@pytest.fixture
def server():
    srv = web.Server(0)
    thread = threading.Thread(target=srv.serve_forever,
                              kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def robot(server, tmp_path, monkeypatch):
    from flash import extensions

    folder = tmp_path / "bot"
    folder.mkdir()
    (folder / "flash-extension.json").write_text(json.dumps({
        "name": "bot", "description": "A robot",
        "device": {"label": "Flash Bot", "matches": ["robot"],
                   "usb_setup": True},
    }), encoding="utf-8")
    ext = extensions.load(folder)
    monkeypatch.setattr(extensions, "installed", lambda: [ext])
    monkeypatch.setattr(extensions, "find",
                        lambda name: ext if name == "bot" else None)
    session = server.session
    monkeypatch.setattr(session, "lan", True, raising=False)
    monkeypatch.setattr(session, "port", 7433, raising=False)
    monkeypatch.setattr(web, "lan_addresses", lambda every=False: ["10.0.0.2"])
    monkeypatch.setattr(session.pairing, "announce", lambda port: None)
    heard = []
    publish = session.hub.publish
    monkeypatch.setattr(session.hub, "publish",
                        lambda event: (heard.append(event), publish(event)))
    return heard


def offer(server, **body):
    return web.command(server.session, {
        "name": "device-setup", "arg": "offer", "extension": "bot",
        "wifi": "Home", "password": "hunter22", **body})


def test_the_devices_page_offers_it(server, robot):
    page = web.command(server.session, {"name": "devices"})
    bot = next(g for g in page["groups"] if g["extension"] == "bot")
    assert bot["usb_setup"] is True  # nosec B101


def test_the_helper_takes_it_once_and_the_event_has_no_password(server, robot):
    key = offer(server)["key"]
    [event] = [e for e in robot if e.get("type") == "extension-signal"]
    assert event["name"] == "bot" and event["signal"] == "usb-setup"  # nosec B101
    assert event["data"] == {"key": key}  # nosec B101
    assert "hunter22" not in json.dumps(robot)  # nosec B101

    given = web.command(server.session,
                        {"name": "device-setup", "arg": "take", "key": key})
    assert given["wifi"] == "Home" and given["password"] == "hunter22"  # nosec B101
    assert given["server"] == "http://10.0.0.2:7433"  # nosec B101
    assert given["code"] == server.session.pairing.live()["bot"]["code"]  # nosec B101
    with pytest.raises(ValueError, match="gone"):
        web.command(server.session,
                    {"name": "device-setup", "arg": "take", "key": key})

    web.command(server.session, {"name": "device-setup", "arg": "report",
                                 "key": key, "state": "done",
                                 "line": "Paired. It's restarting."})
    said = web.command(server.session,
                       {"name": "device-setup", "arg": "status", "key": key})
    assert said == {"known": True, "state": "done",
                    "line": "Paired. It's restarting."}  # nosec B101


def test_a_page_or_a_device_cant_take_the_password(server, robot, monkeypatch):
    key = offer(server)["key"]
    with pytest.raises(ValueError, match="helper"):
        web.command(server.session,
                    {"name": "device-setup", "arg": "take", "key": key},
                    "a-page")
    monkeypatch.setattr(server.session, "_device_id", lambda key: "robot1")
    with pytest.raises(ValueError, match="paired device"):
        web.command(server.session,
                    {"name": "device-setup", "arg": "take", "key": key},
                    "a-robot")
    # still there for the helper
    assert web.command(server.session, {"name": "device-setup", "arg": "take",
                                         "key": key})["wifi"] == "Home"  # nosec B101


def test_it_needs_flash_on_the_network_and_a_wifi_name(server, robot,
                                                        monkeypatch):
    with pytest.raises(ValueError, match="Wi-Fi's name"):
        offer(server, wifi=" ")
    monkeypatch.setattr(server.session, "lan", False, raising=False)
    with pytest.raises(ValueError, match="network"):
        offer(server)
    assert "bot" not in server.session.pairing.live()  # nosec B101


def test_only_an_extension_that_says_so_can(server, robot):
    with pytest.raises(ValueError, match="over USB"):
        offer(server, extension="tv")


def test_an_old_setup_runs_out(monkeypatch):
    made = device_setup.offer("bot", "Home", "pw", "http://10.0.0.2:1",
                              "123456")
    monkeypatch.setattr(device_setup.time, "time",
                        lambda: 10 ** 12)
    assert device_setup.take(made["key"]) is None  # nosec B101
    assert device_setup.status(made["key"])["known"] is False  # nosec B101


def test_the_wifi_this_computer_is_on():
    mac = "Current Wi-Fi Network: Home 5G\n"
    assert devices.current_wifi(mac) == "Home 5G"  # nosec B101
    assert devices.current_wifi("no:Other\nyes:Home\n") == "Home"  # nosec B101
    away = "You are not associated with an AirPort network."
    assert devices.current_wifi(away) == ""  # nosec B101


def wait_for(check, seconds=3.0):
    import time

    until = time.time() + seconds
    while time.time() < until:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_the_password_can_come_from_this_computer_not_the_page(
        server, robot, monkeypatch):
    gate = threading.Event()

    def saved(wifi):
        gate.wait(2)
        assert wifi == "Home"  # nosec B101
        return "from-keychain"

    monkeypatch.setattr(devices, "wifi_password", saved)
    key = web.command(server.session, {
        "name": "device-setup", "arg": "offer", "extension": "bot",
        "wifi": "Home", "password": "ignored", "from_computer": True})["key"]
    # nothing for the helper until this computer has given it
    assert not [e for e in robot if e.get("type") == "extension-signal"]  # nosec B101
    with pytest.raises(ValueError, match="gone"):
        web.command(server.session,
                    {"name": "device-setup", "arg": "take", "key": key})
    gate.set()
    assert wait_for(lambda: [e for e in robot  # nosec B101
                             if e.get("type") == "extension-signal"])
    given = web.command(server.session,
                        {"name": "device-setup", "arg": "take", "key": key})
    assert given["password"] == "from-keychain"  # nosec B101
    assert "from-keychain" not in json.dumps(robot)  # nosec B101


def test_a_password_this_computer_wont_give_says_so(server, robot,
                                                    monkeypatch):
    def refused(wifi):
        raise ValueError("This computer didn't give the password for Home.")

    monkeypatch.setattr(devices, "wifi_password", refused)
    key = web.command(server.session, {
        "name": "device-setup", "arg": "offer", "extension": "bot",
        "wifi": "Home", "from_computer": True})["key"]
    assert wait_for(lambda: web.command(  # nosec B101
        server.session, {"name": "device-setup", "arg": "status",
                         "key": key})["state"] == "failed")
    assert not [e for e in robot if e.get("type") == "extension-signal"]  # nosec B101


def test_nothing_secret_stays_once_it_is_over():
    made = device_setup.offer("bot", "Home", "pw", "http://10.0.0.2:1",
                              "123456")
    device_setup.report(made["key"], "failed", "No robot.")
    assert device_setup.take(made["key"]) is None  # nosec B101
    rec = device_setup._setups[made["key"]]
    assert rec["password"] == "" and rec["code"] == ""  # nosec B101


def test_reading_the_saved_password_runs_no_shell(monkeypatch):
    ran = []

    class Done:
        returncode, stdout = 0, "secret\n"

    monkeypatch.setattr(devices.sys, "platform", "darwin")
    monkeypatch.setattr(devices.subprocess, "run",
                        lambda cmd, **k: ran.append((cmd, k)) or Done())
    assert devices.wifi_password("Home; rm -rf /") == "secret"  # nosec B101
    cmd, kwargs = ran[0]
    assert cmd[-3:] == ["-a", "Home; rm -rf /", "-w"]  # nosec B101
    assert not kwargs.get("shell")  # nosec B101
