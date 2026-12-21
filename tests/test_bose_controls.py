"""Fixture-level tests for BMAP packets observed on hardware."""

import pytest

from flash import bose_controls as bose
from flash import headphones

MAC = bytes.fromhex("0123456789ab")
PHONE = bytes.fromhex("aabbccddeeff")
OTHER = bytes.fromhex("112233445566")


def slot(
    index, name, editable=False, active=False, wind=False, spatial=0, length=47
):
    out = bytearray(length)
    out[:6] = bytes((index, 0, 11, int(editable), 1, 1))
    out[6 : 6 + len(name)] = name.encode()
    out[42:47] = bytes((6, int(active), spatial, 1, int(wind)))
    if length == 48:
        out[47] = 1
    return bytes(out)


class Fixture:
    def __init__(self, product=bose.ULTRA):
        self.requests = []
        self.values = [0, -2, 3]
        self.current = 3
        self.modes = {
            1: slot(1, "Aware", active=True),
            3: slot(3, "Work", editable=True),
        }
        self.sidetone, self.spatial, self.multipoint, self.pairing = 2, 0, 7, 0
        self.live = bytes((4, 0, 1, 0, 1))
        self.shortcut = 3
        self.shortcut_mask = bytes.fromhex("0009400a")
        self.devices = {
            MAC: (3, "Mac"),
            PHONE: (1, "Phone"),
            OTHER: (0, "Tablet"),
        }
        self.source = PHONE
        self.product = product
        self.ack_without_change = False
        self.no_answer = set()

    def eq(self):
        return bytes(
            v
            for i, value in enumerate(self.values)
            for v in (246, 10, value & 255, i)
        )

    def request(self, fn, operation, payload=b"", *, block, timeout):
        self.requests.append((block, fn, operation, payload))
        key = (block, fn)
        if key in self.no_answer:
            raise headphones.HeadphoneUnavailable("No reply")
        if operation != 1 and not self.ack_without_change:
            if key == (1, 7):
                assert len(payload) == 2
                v, band = payload
                self.values[band] = v if v < 128 else v - 256
            elif key == (1, 9):
                assert payload[:2] == bytes((0x80, 9))
                self.shortcut = payload[2]
            elif key == (1, 11):
                assert payload[0] == 1
                self.sidetone = payload[1]
            elif key == (5, 15):
                self.spatial = payload[0]
            elif key == (1, 10):
                self.multipoint = 6 | payload[0]
            elif key == (4, 8):
                self.pairing = payload[0]
            elif key == (31, 6):
                assert len(payload) == 39
                new = bytearray(self.modes[payload[0]])
                new[:3] = payload[:3]
                new[6:38] = payload[3:35]
                new[42:45] = payload[35:38]
                new[46] = payload[38]
                self.modes[payload[0]] = bytes(new)
            elif key == (31, 10):
                self.live = payload
            elif key in ((4, 1), (4, 2), (4, 3), (4, 12)):
                addr = payload[1:] if fn in (1, 12) else payload
                assert addr in self.devices
                _, name = self.devices[addr]
                if fn == 3:
                    del self.devices[addr]
                elif fn == 12:
                    assert payload[0] == 0x82
                    self.source = addr
                else:
                    self.devices[addr] = (int(fn == 1), name)
            else:
                pytest.fail(f"Unexpected write: {key}")
        if key == (31, 6):
            data = self.modes[payload[0]]
        elif key == (4, 4):
            data = b"\x03" + b"".join(self.devices)
        elif key == (4, 5):
            status, name = self.devices[payload]
            data = payload + bytes((status, 2, 3)) + name.encode()
        else:
            data = {
                (0, 5): b"1.6.7+g6ebabd2",
                (1, 2): b"\x01Milo QC Ultra",
                (2, 2): bytes((80, 255, 255, 0)),
                (1, 7): self.eq(),
                (1, 11): bytes((1, self.sidetone, 15)),
                (1, 9): bytes((0x80, 9, self.shortcut)) + self.shortcut_mask,
                (1, 10): bytes((self.multipoint,)),
                (5, 15): bytes((self.spatial,)),
                (31, 3): bytes((self.current,)),
                (31, 10): self.live,
                (4, 8): bytes((self.pairing,)),
                (5, 1): b"\0\x0f\x01" + self.source,
                (4, 1): payload[-6:],
                (4, 2): payload[-6:],
                (4, 3): payload[-6:],
                (4, 12): payload[-6:],
            }.get(key)
        if data is None:
            return [(block, fn, 4, b"\x04")]
        return [(block, fn, 6 if operation == 5 else 3, data)]

    @property
    def controls(self):
        return bose.Controls(
            self.product, self.request, headphones.HeadphoneUnavailable
        )

    @property
    def writes(self):
        return [r for r in self.requests if r[2] != 1]


def test_first_gen_details_and_actual_readbacks():
    f = Fixture()
    result = f.controls.details()
    assert result["battery"] == {"Headphones": 80}
    assert result["firmware"] == "1.6.7+g6ebabd2"
    assert result["eq"][1]["value"] == -2
    assert result["self_voice"] == 2
    assert result["noise"] == {
        "active_sense": True,
        "active_sense_editable": False,
        "wind_block": False,
        "wind_editable": True,
    }
    assert result["source"] == PHONE.hex()
    assert result["devices"][0]["this_device"]
    assert f.writes == []  # detection must not make changes


def test_eq_validates_every_band_then_changes_only_selected_values():
    f = Fixture()
    assert [
        b["value"] for b in f.controls.change("eq", [5, -2, -4])["eq"]
    ] == [5, -2, -4]
    assert f.writes == [(1, 7, 2, b"\x05\x00"), (1, 7, 2, b"\xfc\x02")]
    before = list(f.writes)
    with pytest.raises(bose.ControlError):
        f.controls.change("eq", [0, 0, 11])
    assert f.writes == before


@pytest.mark.parametrize(
    "action,value,packet",
    [
        ("self_voice", 3, (1, 11, 2, b"\x01\x03")),
        ("immersive", 2, (5, 15, 2, b"\x02")),
        ("multipoint", False, (1, 10, 2, b"\x00")),
        ("pairing", True, (4, 8, 5, b"\x01")),
    ],
)
def test_actual_control_commands(action, value, packet):
    f = Fixture()
    result = f.controls.change(action, value)
    assert f.writes == [packet]
    assert result[action] == (
        {"enabled": False, "editable": True}
        if action == "multipoint"
        else value
    )


def test_first_gen_wind_preserves_slot_and_other_settings():
    f = Fixture()
    initial = f.modes[3]
    result = f.controls.change("wind_block", True)
    assert f.writes == [
        (31, 6, 2, initial[:3] + initial[6:38] + bytes((0, 0, 0, 1)))
    ]
    assert result["noise"]["wind_block"]
    assert f.modes[3][:3] == initial[:3]
    assert f.modes[3][6:38] == initial[6:38]
    f.current = 1  # never rewrite the Aware preset
    with pytest.raises(bose.ControlError, match="custom mode"):
        f.controls.change("wind_block", True)
    assert len(f.writes) == 1


def test_second_generation_live_controls_preserve_unrelated_fields():
    f = Fixture(bose.ULTRA2)
    assert f.controls.change("wind_block", True)["noise"]["wind_block"]
    assert f.writes[-1] == (31, 10, 2, bytes((4, 0, 1, 1, 1)))
    assert f.controls.change("immersive", 2)["immersive"] == 2
    assert f.writes[-1] == (31, 10, 2, bytes((4, 0, 2, 1, 1)))
    f.live = bytes((4, 1, 1, 0, 1))
    with pytest.raises(bose.ControlError, match="ActiveSense"):
        f.controls.change("wind_block", True)
    assert len(f.writes) == 2


def test_connect_disconnect_forget_and_working_source_readback():
    f = Fixture()
    result = f.controls.change("connect", OTHER.hex())
    assert any(
        d["id"] == OTHER.hex() and d["connected"] for d in result["devices"]
    )
    assert f.writes[-1] == (4, 1, 5, b"\0" + OTHER)
    assert (
        f.controls.change("disconnect", PHONE.hex())["devices"][1]["connected"]
        is False
    )
    assert f.writes[-1] == (4, 2, 5, PHONE)
    assert all(
        d["id"] != PHONE.hex()
        for d in f.controls.change("forget", PHONE.hex())["devices"]
    )
    assert f.writes[-1] == (4, 3, 5, PHONE)
    with pytest.raises(bose.ControlError, match="this Mac"):
        f.controls.change("forget", MAC.hex())
    with pytest.raises(bose.ControlError, match="no longer confirmed"):
        f.controls.change("connect", PHONE.hex())
    assert len(f.writes) == 3


def test_route_only_when_supported_and_connected():
    f = Fixture(bose.ULTRA2)
    assert f.controls.change("source", MAC.hex()) == {"source": MAC.hex()}
    assert f.writes == [(4, 12, 5, b"\x82" + MAC)]
    f = Fixture()
    with pytest.raises(bose.ControlError, match="Direct routing"):
        f.controls.change("source", MAC.hex())
    assert not f.writes


def test_missing_or_rejected_values_not_invented():
    f = Fixture()
    f.no_answer = {(1, 7), (1, 11), (2, 2)}
    result = f.controls.details()
    assert not {"eq", "self_voice", "battery"} & result.keys()
    f.no_answer.clear()
    f.ack_without_change = True
    with pytest.raises(bose.ControlError, match="confirm"):
        f.controls.change("immersive", 2)
    with pytest.raises(bose.ControlError, match="confirm"):
        f.controls.change("eq", [1, 0, 0])


@pytest.mark.parametrize(
    "action,value",
    [
        ("startup_mode", True),
        ("active_sense", True),
        ([], None),
        ("eq", [True, 0, 0]),
        ("pairing", "yes"),
        ("forget", "invalid"),
    ],
)
def test_unapproved_or_invalid_controls_rejected(action, value):
    with pytest.raises(bose.ControlError):
        bose.validate(action, value)


def test_web_route_forwards_validated_action(monkeypatch):
    from flash import web

    calls = []

    def control(action, value=None, again=False):
        calls.append((action, value, again))
        return {"self_voice": 2}

    monkeypatch.setattr(headphones, "control", control)
    assert web.command(
        None,
        {"name": "headphones-control", "action": "self_voice", "value": 2},
    ) == {"self_voice": 2}
    assert calls == [("self_voice", 2, False)]


def test_volume_strip_shortcut_uses_reported_big_endian_mask():
    f = Fixture()
    result = f.controls.details()["shortcut"]
    assert {item["id"] for item in result["choices"]} == {1, 3, 14, 16, 19}
    assert result["action"] == 3
    assert f.controls.change("shortcut", 19)["shortcut"]["action"] == 19
    assert f.writes == [(1, 9, 2, bytes((0x80, 9, 19)))]
    f.shortcut_mask = bytes.fromhex("00004002")
    with pytest.raises(bose.ControlError, match="does not support"):
        f.controls.change("shortcut", 16)
    assert len(f.writes) == 1


def test_unknown_shortcut_events_are_not_writable():
    with pytest.raises(bose.ControlError):
        bose._shortcut(bytes.fromhex("8004030009400a"))
    f = Fixture()
    f.ack_without_change = True
    with pytest.raises(bose.ControlError, match="wasn't confirmed"):
        f.controls.change("shortcut", 1)


def test_shortcut_unavailable_mask_is_respected():
    mask = (1 << 1) | (1 << 3) | (1 << 19)
    blocked = 1 << 19
    result = bose._shortcut(
        b"\x80\x09\x01" + mask.to_bytes(4, "big") + blocked.to_bytes(4, "big"))
    assert result["action"] == 1
    assert [choice["id"] for choice in result["choices"]] == [1, 3]


def test_slot_ten_is_not_advertised_as_editable_wind_block():
    f = Fixture()
    f.current = 10
    f.modes[10] = slot(10, "Reserved", editable=True)
    assert not f.controls.noise()["wind_editable"]
