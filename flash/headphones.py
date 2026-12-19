"""Bose QC Ultra 2 listening modes over macOS Bluetooth.

BMAP framing and mode identifiers informed by bosectl, MIT licensed,
Copyright (c) 2026 Aaron Bockelie, https://github.com/aaronsb/bosectl.
"""

import json
import os
import subprocess  # nosec B404 -- this module, run again on its own
import sys
import threading
import time
from functools import lru_cache

_lock = threading.Lock()
# Model ID: display name, RFCOMM channel, preset modes, custom-mode layout.
MODELS = {
    0x4066: ("Bose QuietComfort Ultra Headphones", 2, {0: "Quiet", 1: "Aware", 2: "Immersion"}, 47),
    0x4082: ("Bose QuietComfort Ultra Headphones (2nd Gen)", 2, {0: "Quiet", 1: "Aware", 2: "Immersion", 3: "Cinema"}, 48),
    0x4075: ("Bose QuietComfort Headphones", 8, {0: "Quiet", 1: "Aware"}, 47),
    0x4039: ("Bose QuietComfort 45", 8, {0: "Quiet", 1: "Aware"}, 47),
    0x402F: ("Bose QuietComfort Earbuds", 8, {0: "Quiet", 1: "Aware"}, 44),
    0x4062: ("Bose QuietComfort Ultra Earbuds (2nd Gen)", 2, {0: "Quiet", 1: "Aware", 2: "Immersion", 3: "Cinema"}, 48),
}


# First-generation Ultra also exposes BMAP on channel 1. Other models keep
# their documented channel; never scan arbitrary RFCOMM services.
# https://github.com/airvzxf/audiovek#quietcomfort-ultra-headphones
FALLBACK_CHANNELS = {0x4066: 1}
_RETRYABLE_OPEN = {0xE00002BC, 0xE00002C5, 0xE00002D5, 0xE00002D6, 0xE00002D8}


class HeadphoneError(Exception):
    pass


# CBManagerAuthorization: 3 is allowed. Anything else, and touching
# Bluetooth would have macOS end this process (it does so to an app that may
# not use Bluetooth), which shows "Python quit unexpectedly".
ALLOWED = 3


def _bluetooth_allowed():
    """macOS's word on whether this process may use Bluetooth, read without
    using Bluetooth: True, False, or None when it can't be read."""

    try:
        import objc

        objc.loadBundle("CoreBluetooth", {},
                        bundle_path="/System/Library/Frameworks/CoreBluetooth.framework")
        manager = objc.lookUpClass("CBManager")
        return int(manager.authorization()) == ALLOWED
    except Exception:  # noqa: BLE001 -- unknown is said as unknown
        return None


def _connected_addresses():
    """Whether a supported pair is connected, from System Information, which
    uses no Bluetooth of this process's own; None when it can't tell."""

    try:
        done = subprocess.run(  # nosec B603 B607 -- macOS's own tool
            ["/usr/sbin/system_profiler", "SPBluetoothDataType", "-json"],
            capture_output=True, text=True, timeout=20,
            stdin=subprocess.DEVNULL, check=False)
        found = json.loads(done.stdout)["SPBluetoothDataType"]
    except Exception:  # noqa: BLE001 -- unknown is said as unknown
        return None
    addresses = set()
    for place in found if isinstance(found, list) else []:
        for entry in place.get("device_connected") or []:
            for about in (entry.values() if isinstance(entry, dict) else []):
                if not isinstance(about, dict):
                    continue
                try:
                    vendor = int(str(about.get("device_vendorID", "")), 16)
                    product = int(str(about.get("device_productID", "")), 16)
                except ValueError:
                    continue
                if vendor in (0x05A7, 0x009E) and product in MODELS:
                    address = about.get("device_address")
                    addresses.add(address.lower().replace(":", "-") if address else "")
    return addresses


def _connected_here():
    addresses = _connected_addresses()
    return None if addresses is None else bool(addresses)


def _device():
    if sys.platform != "darwin":
        return None
    if _connected_here() is False:
        # Nothing to talk to: Bluetooth is never touched.
        return None
    if not _bluetooth_allowed():
        from . import macapp

        raise HeadphoneError(
            f"macOS hasn't let {macapp.holder()} use Bluetooth, so Flash left "
            "the headphones alone. Turn it on in System Settings > Privacy & "
            "Security > Bluetooth, then check again.")
    try:
        from IOBluetooth import IOBluetoothDevice
    except ImportError as exc:
        raise HeadphoneError("Bluetooth support is missing. Update Flash to install it.") from exc
    connected = _connected_addresses() or set()
    devices = list({d.addressString().lower().replace(":", "-"): d
                    for d in (IOBluetoothDevice.pairedDevices() or [])
                    if d.vendorID() in (0x05A7, 0x009E) and d.productID() in MODELS
                    and (d.isConnected() or d.addressString().lower().replace(":", "-") in connected)}.values())
    if len(devices) > 1:
        raise HeadphoneError("Connect one supported pair of headphones at a time.")
    return devices[0] if devices else None


def _frames(data):
    frames = []
    offset = 0
    while offset + 4 <= len(data):
        block, function, op, length = data[offset:offset + 4]
        end = offset + 4 + length
        if end > len(data):
            raise HeadphoneError("The headphones sent an incomplete response.")
        frames.append((block, function, op & 15, data[offset + 4:end]))
        offset = end
    if offset != len(data):
        raise HeadphoneError("The headphones sent an incomplete response.")
    return frames


@lru_cache(maxsize=1)
def _delegate_class():
    import objc
    from Foundation import NSObject
    from queue import Queue

    class Delegate(NSObject):
        def init(self):
            self = objc.super(Delegate, self).init()
            if self is not None:
                self.data = Queue()
                self.closed = False
                self.sdp_status = None
            return self

        @objc.typedSelector(b"v@:@i")
        def sdpQueryComplete_status_(self, device, status):
            self.sdp_status = status

        @objc.typedSelector(b"v@:@^vQ")
        def rfcommChannelData_data_length_(self, channel, data, length):
            self.data.put(bytes(data[:length] if isinstance(data, bytes) else data.as_buffer(length)))

        def rfcommChannelClosed_(self, channel):
            self.closed = True

    return Delegate


def _open_control(device, new_delegate, tick):
    """Wait for macOS to finish SDP, then open only this model's BMAP ports."""
    product = device.productID()
    primary = MODELS[product][1]
    discovery = new_delegate()
    if device.performSDPQuery_(discovery) == 0:
        until = time.monotonic() + 2.5
        while discovery.sdp_status is None and time.monotonic() < until:
            tick()
    # If SDP is unavailable, try the known model channel anyway: macOS may
    # already have the service cached. Use a fresh delegate for each attempt.
    candidates = (primary, FALLBACK_CHANNELS.get(product, primary))
    for index, channel_id in enumerate(candidates):
        if not device.isConnected() and device.addressString().lower().replace(":", "-") not in (_connected_addresses() or set()):
            raise HeadphoneError("The headphones disconnected. Reconnect them in Mac Bluetooth, then choose Check again.")
        delegate = new_delegate()
        status, channel = device.openRFCOMMChannelSync_withChannelID_delegate_(None, channel_id, delegate)
        if status == 0 and channel is not None:
            return channel, delegate, channel_id != primary
        if channel is not None:
            channel.closeChannel()
        if index == 0 and (not status or (status & 0xFFFFFFFF) in _RETRYABLE_OPEN):
            until = time.monotonic() + 0.25
            while time.monotonic() < until:
                tick()
            continue
        break
    raise HeadphoneError(
        f"Couldn't open the headphones' Bluetooth control channel ({status}). "
        "If the Bose app or another headphone-control app is open, quit it and choose Check again. "
        "Keep the headphones connected in Mac Bluetooth."
    )


def _exchange(device, selected=None):
    import objc
    from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop
    from queue import Empty

    objc.registerMetaDataForSelector(
        b"IOBluetoothDevice", b"openRFCOMMChannelSync:withChannelID:delegate:",
        dict(arguments={2: dict(type=objc._C_PTR + objc._C_ID,
                                type_modifier=objc._C_OUT),
                        3: dict(type=objc._C_USHT), 4: dict(type=objc._C_ID)}))
    model = MODELS[device.productID()]
    delegate_cls = _delegate_class()
    loop = NSRunLoop.currentRunLoop()

    def tick():
        loop.runMode_beforeDate_(NSDefaultRunLoopMode,
                                 NSDate.dateWithTimeIntervalSinceNow_(0.02))

    channel, delegate, alternate = _open_control(device, lambda: delegate_cls.alloc().init(), tick)

    def request(function, operation, payload=b"", drain=False, block=31):
        while not delegate.data.empty():
            delegate.data.get_nowait()
        packet = bytes((block, function, operation, len(payload))) + payload
        status = channel.writeSync_length_(packet, len(packet))
        if status:
            raise HeadphoneError(f"Couldn't send the headphone command ({status}).")
        deadline = time.monotonic() + 4
        last = None
        received = b""
        while time.monotonic() < deadline:
            tick()
            try:
                while True:
                    received += delegate.data.get_nowait()
                    last = time.monotonic()
            except Empty:
                pass
            if delegate.closed:
                raise HeadphoneError("The headphones disconnected.")
            if last and time.monotonic() - last >= (0.6 if drain else 0.2):
                break
        if not received:
            raise HeadphoneError("The headphones didn't answer.")
        return _frames(received)

    def read_mode():
        for block, function, op, payload in request(3, 1):
            if block == 31 and function == 3 and op == 3 and payload:
                return payload[0]
        raise HeadphoneError("Couldn't read the headphones' current mode.")

    try:
        if alternate:
            # Prove the alternate endpoint speaks BMAP before sending a write.
            read_mode()
        if device.productID() == 0x4039:
            request(1, 1, block=0)
        if selected is not None:
            replies = request(3, 5, bytes((selected, 0)))
            if not any(b == 31 and f == 3 and op in (6, 7) for b, f, op, _ in replies):
                raise HeadphoneError("The headphones didn't accept the mode change.")
        modes = dict(model[2])
        if device.productID() == 0x4066:
            # First-generation Ultra enumerates slots with individual GETs.
            responses = []
            for slot in range(10):
                responses.extend(request(6, 1, bytes((slot,))))
        else:
            responses = request(1, 5, drain=True)
        for block, function, op, payload in responses:
            if block == 31 and function == 6 and op == 3 and len(payload) >= model[3]:
                name = payload[6:38].split(b"\0", 1)[0].decode("utf-8", "replace")
                if payload[4] and name and name != "None":
                    modes[payload[0]] = name
        current = read_mode()
        return {"connected": True, "name": model[0], "current": current,
                "modes": [{"id": key, "name": name} for key, name in sorted(modes.items())]}
    finally:
        channel.closeChannel()


# Bluetooth is asked in a process of its own: Apple's Bluetooth framework,
# loaded into Flash and called from a request's thread while other requests
# run (the Settings search draws every tab at once), could take the whole of
# Flash down with it. A helper that crashes only fails this one answer.
HELPER_ENV = "FLASH_HEADPHONES_HERE"
HELPER_TIMEOUT = 30
# After the helper crashes, Flash doesn't run it again by itself: each crash
# is a macOS popup. Only Check again tries once more.
CRASHED = "headphones-crashed"
# A check is kept this long, so drawing Settings again doesn't run another.
KEEP = 20.0
_kept = {}


def _crash_mark():
    from .paths import FLASH_DIR

    return FLASH_DIR / CRASHED


def crashed():
    return _crash_mark().exists()


def status(mode=None, again=False):
    if sys.platform != "darwin":
        if mode is not None:
            raise HeadphoneError("Headphone controls are currently available on macOS.")
        return {"connected": False, "available": False}
    if mode is not None and (not isinstance(mode, int) or isinstance(mode, bool) or not 0 <= mode <= 10):
        raise HeadphoneError("That headphone mode isn't available.")
    if os.environ.get(HELPER_ENV) == "1":
        return _status_here(mode)
    with _lock:
        if again:
            _kept.clear()
            _crash_mark().unlink(missing_ok=True)
        elif crashed():
            raise HeadphoneError(
                "Checking for headphones crashed on this Mac before, so Flash "
                "stopped trying. Check again tries once more.")
        if mode is None and _kept and time.monotonic() - _kept["at"] < KEEP:
            return dict(_kept["said"])
        _kept.clear()
        said = _ask_helper(mode)
        _kept.update(at=time.monotonic(), said=dict(said))
        return said


def _helper_command(mode):
    return [sys.executable, "-m", "flash.headphones", json.dumps(mode)]


def _ask_helper(mode):
    package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, HELPER_ENV: "1",
           "PYTHONPATH": os.pathsep.join(p for p in (package_root, os.environ.get("PYTHONPATH", "")) if p)}
    try:
        done = subprocess.run(  # nosec B603 -- this module, with a mode number
            _helper_command(mode), capture_output=True, text=True, env=env,
            timeout=HELPER_TIMEOUT, stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired as exc:
        raise HeadphoneError("The headphones didn't answer in time. Try again.") from exc
    except OSError as exc:
        raise HeadphoneError(f"Couldn't check for headphones ({exc}).") from exc
    if done.returncode < 0 or not done.stdout.strip():
        mark = _crash_mark()
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(f"{time.time():.0f} {done.returncode}\n")
        raise HeadphoneError("Checking for headphones failed on this Mac, so Flash stopped "
                             "trying. Flash kept running; Check again tries once more.")
    try:
        said = json.loads(done.stdout.strip().splitlines()[-1])
    except ValueError as exc:
        raise HeadphoneError("The headphone check gave an answer Flash couldn't read.") from exc
    if isinstance(said, dict) and said.get("error"):
        raise HeadphoneError(str(said["error"]))
    return said


def _status_here(mode=None):
    with _lock:
        device = _device()
        if not device:
            if mode is not None:
                raise HeadphoneError("Connect supported headphones and try again.")
            return {"connected": False, "available": True}
        return _exchange(device, mode)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        mode = json.loads(args[0]) if args else None
        print(json.dumps(_status_here(mode)))
    except HeadphoneError as exc:
        print(json.dumps({"error": str(exc)}))
    except Exception as exc:  # noqa: BLE001 -- said back to Flash, never raised there
        print(json.dumps({"error": f"Checking for headphones failed ({exc})."}))


if __name__ == "__main__":
    main()
