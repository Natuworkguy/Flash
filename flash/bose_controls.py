"""Read and change verified Bose BMAP controls on a connected headset.

Wire facts: https://github.com/aaronsb/bosectl (MIT), and observed QC Ultra
frames documented in the docentYT/Bose-QuietComfort-Ultra-Protocol project
and airvzxf/audiovek on GitHub. No third-party implementation vendored.
Do not send undocumented opcodes, write read-only preset slots, or synthesize
success from locally cached values. ActiveSense writes are not verified.
"""

import re

ULTRA = 0x4066
ULTRA2 = 0x4082
ULTRA2_EARBUDS = 0x4062
ULTRA2_MODELS = {ULTRA2, ULTRA2_EARBUDS}
# Connection writes below are documented for QC Ultra/2's BMAP family.
CONNECTION_MODELS = {ULTRA, ULTRA2}
EQ_NAMES = {0: "Bass", 1: "Midrange", 2: "Treble"}
# Bose encodes high as 1 and low as 3, not ascending loudness.
SELF_VOICE = {0: "Off", 1: "High", 2: "Medium", 3: "Low"}
IMMERSIVE = {0: "Off", 1: "Still", 2: "Motion"}
# Native right-earcup press-and-hold mappings; normal volume gestures are
# not programmable. These are headset actions, not arbitrary host events.
SHORTCUTS = {
    1: "Voice assistant (Siri)",
    3: "Battery level",
    14: "Off",
    16: "Spotify Tap",
    19: "Immersive Audio",
}
SHORTCUT_MODELS = {ULTRA, ULTRA2, 0x4039}
ACTIONS = {
    "details",
    "shortcut",
    "eq",
    "self_voice",
    "immersive",
    "wind_block",
    "multipoint",
    "pairing",
    "connect",
    "disconnect",
    "forget",
    "source",
}


class ControlError(ValueError):
    """The device rejected or couldn't confirm a requested control."""


def validate(action, value=None):
    if not isinstance(action, str) or action not in ACTIONS:
        raise ControlError("Unknown headphone control.")
    if action == "details":
        if value is not None:
            raise ControlError("Invalid headphone details request.")
    elif action == "eq":
        if (
            not isinstance(value, list)
            or len(value) != 3
            or any(type(v) is not int or not -10 <= v <= 10 for v in value)
        ):
            raise ControlError("Choose three EQ levels from -10 to 10.")
    elif action in ("self_voice", "immersive", "shortcut"):
        choices = {
            "self_voice": SELF_VOICE,
            "immersive": IMMERSIVE,
            "shortcut": SHORTCUTS,
        }[action]
        if type(value) is not int or value not in choices:
            raise ControlError("Choose a supported audio setting.")
    elif action in ("wind_block", "multipoint", "pairing"):
        if type(value) is not bool:
            raise ControlError("Choose on or off.")
    elif not isinstance(value, str) or not re.fullmatch(
        r"[0-9A-Fa-f]{12}", value
    ):
        raise ControlError("Choose a saved Bluetooth device.")


def _status(request, block, fn, payload=b"", operation=1, timeout=1.0):
    frames = request(fn, operation, payload, block=block, timeout=timeout)
    for b, f, op, data in frames:
        if (b, f) != (block, fn):
            continue
        if op == 4:
            raise ControlError("The headphones rejected this control.")
        if op in (3, 6):
            return data
    raise ControlError("The headphones didn't confirm this setting.")


def _eq(data):
    if len(data) != 12:
        raise ControlError("Unknown equalizer layout.")
    bands = {}
    for i in range(0, 12, 4):
        low, high, current, band = data[i : i + 4]
        low, high, current = (
            v if v < 128 else v - 256 for v in (low, high, current)
        )
        if (
            band not in EQ_NAMES
            or band in bands
            or not -10 <= low <= current <= high <= 10
        ):
            raise ControlError("Unknown equalizer range.")
        bands[band] = {
            "id": band,
            "name": EQ_NAMES[band],
            "min": low,
            "max": high,
            "value": current,
        }
    return [bands[i] for i in range(3)]


def _one(data, choices):
    if not data or data[0] not in choices:
        raise ControlError("Unknown headset response.")
    return data[0]


def _sidetone(data):
    if len(data) < 2 or data[0] != 1 or data[1] not in SELF_VOICE:
        raise ControlError("Unknown self-voice response.")
    return data[1]


def _shortcut(data):
    # First-gen 01 09 status is 80 09 <action> 00 09 40 0a;
    # the mask is big endian (bits 1, 3, 14, 16, 19). Newer firmware
    # may omit some actions. Don't offer arbitrary action IDs.
    if len(data) not in (7, 11) or data[0] != 0x80 or data[1] not in (5, 9):
        raise ControlError("Unknown headphone shortcut layout.")
    mask = int.from_bytes(data[3:7], "big")
    # A newer response may also mark advertised actions unavailable.
    unavailable = int.from_bytes(data[7:11], "big") if len(data) == 11 else 0
    allowed = [i for i in SHORTCUTS if (mask & ~unavailable) & (1 << i)]
    if not allowed:
        raise ControlError("No supported shortcut actions were reported.")
    return {
        "button": data[0],
        "event": data[1],
        "action": data[2],
        "choices": [{"id": i, "name": SHORTCUTS[i]} for i in allowed],
    }


def _multipoint(data):
    if len(data) != 1 or data[0] & 2 == 0 or data[0] & ~7:
        raise ControlError("Multipoint is not reported by this headset.")
    return {"enabled": bool(data[0] & 1), "editable": bool(data[0] & 4)}


def _text(data):
    name = data.rstrip(b"\0").decode("utf-8", "replace")
    if not name or len(name) > 128 or any(ord(c) < 32 for c in name):
        raise ControlError("Unknown device information.")
    return name


def _battery(product, data):
    if product == ULTRA2_EARBUDS:
        if len(data) % 4:
            raise ControlError("Unknown earbud battery response.")
        cells = {
            data[i + 3]: data[i]
            for i in range(0, len(data), 4)
            if data[i] <= 100
        }
        return {
            name: cells[i]
            for i, name in ((1, "Right"), (2, "Left"), (3, "Case"))
            if i in cells
        }
    # The original QC earbuds also use component readings; don't guess.
    if product == 0x402F:
        raise ControlError("Battery layout not verified for these earbuds.")
    if not data or data[0] > 100:
        raise ControlError("Unknown battery response.")
    return {"Headphones": data[0]}


def _address_list(data):
    if not data or data[0] > 3 or (len(data) - 1) % 6 or len(data) > 49:
        raise ControlError("Unknown saved-device layout.")
    addresses = [data[i : i + 6] for i in range(1, len(data), 6)]
    if len(set(addresses)) != len(addresses):
        raise ControlError("Invalid saved-device list.")
    return addresses


def _device_info(address, data):
    if len(data) < 9 or data[:6] != address:
        raise ControlError("Unmatched saved-device reply.")
    flags = data[6]
    connection = flags & 3
    if connection not in (0, 1, 3):
        raise ControlError("Unknown connection state.")
    offset = 10 if flags & 4 else 9
    name = _text(data[offset:])
    return {
        "id": address.hex(),
        "name": name,
        "connected": connection != 0,
        "this_device": connection == 3,
    }


def _active_source(data):
    if len(data) == 9 and data[2] == 1:
        return data[3:].hex()
    if len(data) >= 3 and data[2] in (0, 2):
        return None
    raise ControlError("Unknown audio source.")


def _mode_slot(data, slot, product):
    size = 47 if product == ULTRA else 48
    if (
        len(data) != size
        or data[0] != slot
        or data[42] > 10
        or data[43] > 1
        or data[44] > 2
        or data[46] > 1
    ):
        raise ControlError("Unknown listening-mode configuration.")
    return data


def _live(data):
    if (
        len(data) != 5
        or data[0] > 10
        or data[1] > 1
        or data[2] > 2
        or data[3] > 1
        or data[4] > 1
    ):
        raise ControlError("Unknown live audio configuration.")
    return data


class Controls:
    def __init__(self, product, request, optional_error):
        self.product = product
        self.request = request
        self.optional_errors = (ControlError, optional_error)

    def get(self, block, fn, payload=b""):
        return _status(self.request, block, fn, payload)

    def write(self, block, fn, data, operation=2, timeout=2.0):
        return _status(self.request, block, fn, data, operation, timeout)

    def optional(self, state, key, read):
        try:
            state[key] = read()
        except self.optional_errors:
            # An absent field means unsupported or unanswered, not zero.
            pass

    def slot(self, index):
        return _mode_slot(
            self.get(31, 6, bytes((index,))), index, self.product
        )

    def current(self):
        return _one(self.get(31, 3), set(range(11)) | {255})

    def paired(self):
        devices = []
        for addr in _address_list(self.get(4, 4)):
            try:
                devices.append(_device_info(addr, self.get(4, 5, addr)))
            except self.optional_errors:
                # No actions without confirmed connection state.
                devices.append(
                    {
                        "id": addr.hex(),
                        "name": "Bluetooth device " + addr.hex()[-4:].upper(),
                        "connected": None,
                        "this_device": None,
                    }
                )
        return devices

    def noise(self):
        if self.product == ULTRA:
            # Only an existing user mode can be edited safely on first gen.
            current = self.current()
            result = {"active_sense_editable": False}
            self.optional(
                result, "active_sense", lambda: bool(self.slot(1)[43])
            )
            if current != 255:
                mode = self.slot(current)
                result.update(
                    wind_block=bool(mode[46]),
                    wind_editable=3 <= current <= 9
                    and mode[3] == 1
                    and mode[4] == 1
                    and mode[43] == 0,
                )
            return result
        if self.product in ULTRA2_MODELS:
            data = _live(self.get(31, 10))
            return {
                "wind_block": bool(data[3]),
                "wind_editable": not bool(data[1]),
                "active_sense_editable": False,
                "immersive": data[2],
            }
        raise ControlError("Noise controls aren't verified for this headset.")

    def details(self, known=None):
        """Full discovery, or fast refresh of fields known to exist."""
        result = {"product_id": f"{self.product:04X}"}

        def read(key, get):
            if known is None or key in known:
                self.optional(result, key, get)

        if known is None:
            read("firmware", lambda: _text(self.get(0, 5)))
            read("device_name", lambda: _text(self.get(1, 2)[1:]))
        read("battery", lambda: _battery(self.product, self.get(2, 2)))
        read("eq", lambda: _eq(self.get(1, 7)))
        read("self_voice", lambda: _sidetone(self.get(1, 11)))
        read("multipoint", lambda: _multipoint(self.get(1, 10)))
        if self.product in SHORTCUT_MODELS:
            read("shortcut", lambda: _shortcut(self.get(1, 9)))
        if self.product == ULTRA:
            read("immersive", lambda: _one(self.get(5, 15), IMMERSIVE))
        read("noise", self.noise)
        if "noise" in result and "immersive" in result["noise"]:
            result["immersive"] = result["noise"]["immersive"]
        if self.product in CONNECTION_MODELS:
            read("pairing", lambda: bool(_one(self.get(4, 8), (0, 1))))
            if known is None:
                read("devices", self.paired)
            read("source", lambda: _active_source(self.get(5, 1)))
            result["can_route"] = self.product == ULTRA2 and "source" in result
        return result

    def _change_noise(self, action, value):
        if self.product == ULTRA and action == "immersive":
            old = _one(self.get(5, 15), IMMERSIVE)
            if old != value:
                self.write(5, 15, bytes((value,)))
            if _one(self.get(5, 15), IMMERSIVE) != value:
                raise ControlError("Immersive Audio change wasn't confirmed.")
            return {"immersive": value, "current": self.current()}
        if self.product == ULTRA and action == "wind_block":
            current = self.current()
            if not 3 <= current <= 9:
                raise ControlError(
                    "Wind Block can only change in an existing custom mode."
                )
            data = self.slot(current)
            if data[3] != 1 or data[4] != 1 or data[43] != 0:
                raise ControlError("This mode cannot be safely edited.")
            if bool(data[46]) != value:
                # Keep slot, prompt bytes and name. First-gen writes have
                # no ANC-enable field. Wind requires maximum ANC.
                payload = (
                    data[:3]
                    + data[6:38]
                    + bytes(
                        (0 if value else data[42], 0, data[44], int(value))
                    )
                )
                self.write(31, 6, payload)
            after = self.slot(current)
            if (
                after[:3] != data[:3]
                or after[6:38] != data[6:38]
                or bool(after[46]) != value
            ):
                raise ControlError("Wind Block change wasn't confirmed.")
            return {"noise": self.noise()}
        if self.product in ULTRA2_MODELS:
            data = bytearray(_live(self.get(31, 10)))
            if data[1]:
                # Never silently turn auto-CNC off.
                raise ControlError(
                    "Cannot safely edit this configuration "
                    "while ActiveSense is on."
                )
            idx = 2 if action == "immersive" else 3
            if data[idx] != int(value):
                data[idx] = int(value)
                self.write(31, 10, bytes(data))
            after = _live(self.get(31, 10))
            if after[idx] != int(value):
                raise ControlError("Audio change wasn't confirmed.")
            return {
                "noise": self.noise(),
                "immersive": after[2],
                "current": self.current(),
            }
        raise ControlError("This audio setting isn't verified for this model.")

    def change(self, action, value):
        validate(action, value)
        if action == "details":
            return self.details()
        if action == "shortcut":
            if self.product not in SHORTCUT_MODELS:
                raise ControlError(
                    "Shortcut remapping isn't verified for this model."
                )
            old = _shortcut(self.get(1, 9))
            if value not in {item["id"] for item in old["choices"]}:
                raise ControlError(
                    "This headphone shortcut does not support that action."
                )
            if old["action"] != value:
                self.write(1, 9, bytes((old["button"], old["event"], value)))
            after = _shortcut(self.get(1, 9))
            if (
                after["action"] != value
                or after["button"] != old["button"]
                or after["event"] != old["event"]
            ):
                raise ControlError("Shortcut change wasn't confirmed.")
            return {"shortcut": after}
        if action == "eq":
            bands = _eq(self.get(1, 7))
            if any(
                not b["min"] <= v <= b["max"] for b, v in zip(bands, value)
            ):
                raise ControlError(
                    "An EQ level is outside the headphones' reported range."
                )
            # Validate every band before writing; send only changes.
            for b, v in zip(bands, value):
                if b["value"] != v:
                    _eq(self.write(1, 7, bytes((v & 255, b["id"]))))
            bands = _eq(self.get(1, 7))
            if [b["value"] for b in bands] != value:
                raise ControlError(
                    "The headphones didn't confirm every EQ level."
                )
            return {"eq": bands}
        if action == "self_voice":
            if _sidetone(self.get(1, 11)) != value:
                self.write(1, 11, bytes((1, value)))
            if _sidetone(self.get(1, 11)) != value:
                raise ControlError("Self Voice change wasn't confirmed.")
            return {"self_voice": value}
        if action == "multipoint":
            setting = _multipoint(self.get(1, 10))
            if not setting["editable"]:
                raise ControlError(
                    "Multipoint can't be changed on this firmware."
                )
            if setting["enabled"] != value:
                self.write(1, 10, bytes((int(value),)))
            result = _multipoint(self.get(1, 10))
            if result["enabled"] != value:
                raise ControlError("Multipoint change wasn't confirmed.")
            return {"multipoint": result, "refresh_devices": True}
        if action in ("wind_block", "immersive"):
            return self._change_noise(action, value)
        if self.product not in CONNECTION_MODELS:
            raise ControlError(
                "Connection changes aren't verified for this headset."
            )
        if action == "pairing":
            if bool(_one(self.get(4, 8), (0, 1))) != value:
                self.write(4, 8, bytes((int(value),)), operation=5)
            if bool(_one(self.get(4, 8), (0, 1))) != value:
                raise ControlError("Pairing mode change wasn't confirmed.")
            return {"pairing": value, "refresh_devices": True}
        addr = bytes.fromhex(value)
        addresses = _address_list(self.get(4, 4))
        target = (
            _device_info(addr, self.get(4, 5, addr))
            if addr in addresses
            else None
        )
        if not target or target["connected"] is None:
            raise ControlError(
                "That device is no longer confirmed "
                "in the headphones' pairing list."
            )
        # Keep the current control connection intact.
        if target["this_device"] and action in ("disconnect", "forget"):
            raise ControlError(
                "Use Mac Bluetooth settings to disconnect or forget this Mac."
            )
        if action == "source":
            if self.product != ULTRA2 or not target["connected"]:
                raise ControlError(
                    "Direct routing isn't verified for this device. "
                    "Connect it and start playback there."
                )
            self.write(4, 12, b"\x82" + addr, operation=5, timeout=5)
            active = _active_source(self.get(5, 1))
            if active != addr.hex():
                raise ControlError(
                    "The source change wasn't confirmed. "
                    "Start playback on that device."
                )
            return {"source": active}
        fn = {"connect": 1, "disconnect": 2, "forget": 3}[action]
        # The device can take seconds to establish an audio link. Expect a
        # result and always re-read saved devices before reporting success.
        payload = (b"\0" if action == "connect" else b"") + addr
        if action == "forget" or (action == "connect") != target["connected"]:
            self.write(4, fn, payload, operation=5, timeout=10)
        after = self.paired()
        found = next((d for d in after if d["id"] == addr.hex()), None)
        if action == "forget":
            confirmed = found is None
        else:
            confirmed = found is not None and found["connected"] is (
                action == "connect"
            )
        if not confirmed:
            raise ControlError(
                "The headphones didn't confirm the connection change."
            )
        result = {"devices": after}
        self.optional(result, "source", lambda: _active_source(self.get(5, 1)))
        return result
