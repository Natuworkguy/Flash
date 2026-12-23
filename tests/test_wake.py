"""Waking a sleeping robot from Flash, and a file a device fetches itself
(Flash Bot's firmware over Wi-Fi)."""

import json
import time

from flash import device_files, wake
from tests.test_web import request, server  # noqa: F401  (the fixture)

ROBOT = "FlashDevice/1.0 FlashBot/0.1"


def _robot(srv):
    key = srv.session.access.sign_in("10.0.4.45", "FlashDevice/1.0 Desk bot",
                                     "FlashBot/0.1", "bot")
    rid = srv.session.access.about(key)["id"]
    return key, rid, {"X-Flash-Device": key, "User-Agent": ROBOT}


def test_a_wake_waits_for_the_robot_to_check_and_is_taken_once():
    wake.ask("ab12", "update")
    assert wake.pending("ab12")["why"] == "update"
    taken = wake.take("ab12")
    assert taken["wake"] is True and taken["why"] == "update"
    assert 0 <= taken["ago"] < 5
    assert wake.take("ab12") == {"wake": False, "why": "", "ago": -1}


def test_wake_by_name_through_the_api_and_the_robot_takes_it(server):  # noqa: F811
    _key, rid, robot = _robot(server)
    status, body = request(server, "POST", "/api/wake", {"device": "desk bot"})
    assert status == 200, body
    assert json.loads(body) == {"device": rid, "asked": True}
    pending = json.loads(request(server, "POST", "/api/command",
                                 {"name": "device-wake-pending",
                                  "arg": rid})[1])
    assert pending == {"pending": True}
    status, body = request(server, "GET", "/api/wake", headers=robot,
                           token=False)
    assert status == 200 and json.loads(body)["wake"] is True
    assert json.loads(request(server, "GET", "/api/wake", headers=robot,
                              token=False)[1])["wake"] is False


def test_the_robot_fetches_its_firmware_from_flash(server, tmp_path):  # noqa: F811
    _key, rid, robot = _robot(server)
    firmware = tmp_path / "firmware.bin"
    firmware.write_bytes(b"\xe9" + b"x" * 50000)
    status, body = request(server, "POST", "/api/command", {
        "name": "device-file", "arg": "offer", "path": str(firmware),
        "device": rid})
    offered = json.loads(body)
    assert status == 200 and offered["size"] == 50001
    status, got = request(server, "GET", offered["path"], headers=robot,
                          token=False)
    assert status == 200 and got == firmware.read_bytes()
    # Said once the last of it is sent, which can be just after it's here.
    until = time.monotonic() + 5
    while not device_files.status(offered["key"])["fetched"]:
        assert time.monotonic() < until
        time.sleep(0.01)
    request(server, "POST", "/api/command", {
        "name": "device-file", "arg": "report", "key": offered["key"],
        "ok": True}, headers=robot, token=False)
    assert device_files.status(offered["key"])["result"] == {"ok": True,
                                                             "why": ""}


def test_only_the_device_it_was_for_gets_the_file(server, tmp_path):  # noqa: F811
    _robot(server)
    other = server.session.access.sign_in("10.0.0.8", "FlashDevice/1.0 Wrist",
                                          "watchOS")
    firmware = tmp_path / "f.bin"
    firmware.write_bytes(b"1234")
    offered = device_files.offer(str(firmware), "nobody")
    status, _ = request(server, "GET", offered["path"], token=False,
                        headers={"X-Flash-Device": other,
                                 "User-Agent": "FlashDevice/1.0 watchOS"})
    assert status == 404


def test_the_robot_needs_no_watch_and_a_watch_changes_nothing(server):  # noqa: F811
    # No watch paired: waking and updating the robot work on their own.
    _key, rid, robot = _robot(server)
    status, body = request(server, "POST", "/api/wake", {"device": ""})
    assert status == 200 and json.loads(body)["device"] == rid
    # A watch paired too: still the robot, and the watch never takes it.
    watch = server.session.access.sign_in("10.0.4.46", "FlashDevice/1.0 Wrist",
                                          "watchOS", "")
    status, body = request(server, "POST", "/api/wake", {"device": ""})
    assert status == 200 and json.loads(body)["device"] == rid
    on_watch = {"X-Flash-Device": watch,
                "User-Agent": "FlashDevice/1.0 watchOS"}
    assert json.loads(request(server, "GET", "/api/wake", headers=on_watch,
                              token=False)[1])["wake"] is False
    assert json.loads(request(server, "GET", "/api/wake", headers=robot,
                              token=False)[1])["wake"] is True
