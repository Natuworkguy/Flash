"""Waking a sleeping robot from Flash, and a file a device fetches itself
(Flash Bot's firmware over Wi-Fi)."""

import json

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
    assert wake.take("ab12") == {"wake": True, "why": "update"}
    assert wake.take("ab12") == {"wake": False, "why": ""}


def test_wake_by_name_through_the_api_and_the_robot_takes_it(server):  # noqa: F811
    _key, rid, robot = _robot(server)
    status, body = request(server, "POST", "/api/wake", {"device": "desk bot"})
    assert status == 200, body
    assert json.loads(body) == {"device": rid, "asked": True}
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
    assert device_files.status(offered["key"])["fetched"]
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
