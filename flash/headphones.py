"""Bose QC Ultra 2 listening modes over macOS Bluetooth.

BMAP framing and mode identifiers informed by bosectl, MIT licensed,
Copyright (c) 2026 Aaron Bockelie, https://github.com/aaronsb/bosectl.
"""

import sys
from functools import lru_cache
import threading
import time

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


class HeadphoneError(Exception):
    pass


def _device():
    if sys.platform != "darwin":
        return None
    try:
        from IOBluetooth import IOBluetoothDevice
    except ImportError as exc:
        raise HeadphoneError("Bluetooth support is missing. Update Flash to install it.") from exc
    devices = [d for d in (IOBluetoothDevice.pairedDevices() or [])
               if d.vendorID() == 0x05A7 and d.productID() in MODELS and d.isConnected()]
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
            return self

        @objc.typedSelector(b"v@:@^vQ")
        def rfcommChannelData_data_length_(self, channel, data, length):
            self.data.put(bytes(data.as_buffer(length)))

        def rfcommChannelClosed_(self, channel):
            self.closed = True

    return Delegate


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
    delegate = _delegate_class().alloc().init()
    loop = NSRunLoop.currentRunLoop()

    def tick():
        loop.runMode_beforeDate_(NSDefaultRunLoopMode,
                                 NSDate.dateWithTimeIntervalSinceNow_(0.02))

    device.performSDPQuery_(None)
    until = time.monotonic() + 1.5
    while time.monotonic() < until:
        tick()
    status, channel = device.openRFCOMMChannelSync_withChannelID_delegate_(None, model[1], delegate)
    if status or channel is None:
        raise HeadphoneError(f"Couldn't open the headphones' Bluetooth control channel ({status}).")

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

    try:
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
        current = None
        for block, function, op, payload in request(3, 1):
            if block == 31 and function == 3 and op == 3 and payload:
                current = payload[0]
        if current is None:
            raise HeadphoneError("Couldn't read the headphones' current mode.")
        return {"connected": True, "name": model[0], "current": current,
                "modes": [{"id": key, "name": name} for key, name in sorted(modes.items())]}
    finally:
        channel.closeChannel()


def status(mode=None):
    with _lock:
        if sys.platform != "darwin":
            if mode is not None:
                raise HeadphoneError("Headphone controls are currently available on macOS.")
            return {"connected": False, "available": False}
        device = _device()
        if not device:
            if mode is not None:
                raise HeadphoneError("Connect supported headphones and try again.")
            return {"connected": False, "available": True}
        if mode is not None and (not isinstance(mode, int) or isinstance(mode, bool) or not 0 <= mode <= 10):
            raise HeadphoneError("That headphone mode isn't available.")
        return _exchange(device, mode)
