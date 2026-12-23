"""Headphones are checked in a helper process, so a crash there never takes
Flash down (searching Settings drew every tab, and the Bluetooth check
crashed Flash on a Mac)."""

import sys

import pytest

from flash import headphones


@pytest.fixture
def on_mac(monkeypatch, tmp_path):
    from flash import paths

    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.delenv(headphones.HELPER_ENV, raising=False)
    monkeypatch.setattr(paths, "FLASH_DIR", tmp_path)
    headphones._kept.clear()
    yield
    headphones._kept.clear()


def _helper_runs(monkeypatch, code):
    monkeypatch.setattr(headphones, "_helper_command",
                        lambda mode: [sys.executable, "-c", code])


def test_a_crashing_helper_is_an_error_not_a_crash(on_mac, monkeypatch):
    _helper_runs(
        monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)"
    )
    with pytest.raises(headphones.HeadphoneError, match="Flash kept running"):
        headphones.status()


def test_the_helpers_answer_and_its_errors_come_back(on_mac, monkeypatch):
    _helper_runs(
        monkeypatch, 'print(\'{"connected": false, "available": true}\')'
    )
    assert headphones.status() == {"connected": False, "available": True}
    _helper_runs(
        monkeypatch,
        'print(\'{"error": "Connect supported headphones and try again."}\')',
    )
    with pytest.raises(headphones.HeadphoneError, match="Connect supported"):
        headphones.status(1)


def test_a_bad_mode_is_refused_before_any_helper(on_mac, monkeypatch):
    _helper_runs(monkeypatch, "raise SystemExit('should not run')")
    with pytest.raises(headphones.HeadphoneError, match="isn't available"):
        headphones.status(99)


def test_the_helper_itself_answers_in_json(monkeypatch, capsys):
    monkeypatch.setattr(headphones, "_device", lambda: None)
    headphones.main([])
    assert (
        capsys.readouterr().out.strip()
        == '{"connected": false, "available": true}'
    )
    headphones.main(["2"])
    assert "Connect supported" in capsys.readouterr().out


def test_away_from_a_mac_nothing_runs():
    if sys.platform == "darwin":
        pytest.skip("on a Mac")
    assert headphones.status() == {"connected": False, "available": False}


def test_after_a_crash_it_waits_for_check_again(on_mac, monkeypatch):
    _helper_runs(
        monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGABRT)"
    )
    with pytest.raises(headphones.HeadphoneError, match="stopped trying"):
        headphones.status()
    assert headphones.crashed()
    # Drawing Settings again runs nothing: no second crash, no popup.
    _helper_runs(monkeypatch, "raise SystemExit('should not run')")
    with pytest.raises(
        headphones.HeadphoneError, match="crashed on this Mac before"
    ):
        headphones.status()
    _helper_runs(
        monkeypatch, 'print(\'{"connected": false, "available": true}\')'
    )
    assert headphones.status(again=True) == {
        "connected": False,
        "available": True,
    }
    assert not headphones.crashed()
    # A fresh answer is kept a little while, so Settings doesn't ask again.
    _helper_runs(monkeypatch, "raise SystemExit('should not run')")
    assert headphones.status() == {"connected": False, "available": True}
    headphones._kept.clear()


def test_bluetooth_is_left_alone_without_macos_allowing_it(monkeypatch):
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.setattr(headphones, "_connected_addresses", lambda: {"test"})
    monkeypatch.setattr(headphones, "_bluetooth_allowed", lambda: False)
    with pytest.raises(
        headphones.HeadphoneError, match="Privacy & Security > Bluetooth"
    ):
        headphones._device()


def test_with_no_headphones_connected_bluetooth_is_never_touched(monkeypatch):
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.setattr(headphones, "_connected_addresses", lambda: set())
    monkeypatch.setattr(headphones, "_bluetooth_allowed",
                        lambda: pytest.fail("Bluetooth was asked"))
    assert headphones._device() is None


@pytest.mark.parametrize("vendor", ["0x05A7", "0x009E"])
def test_system_information_finds_a_supported_pair(monkeypatch, vendor):
    said = {
        "SPBluetoothDataType": [
            {
                "device_connected": [
                    {
                        "Mouse": {
                            "device_vendorID": "0x004C",
                            "device_productID": "0x0269",
                        }
                    },
                    {
                        "QC Ultra": {
                            "device_vendorID": vendor,
                            "device_productID": "0x4082",
                        }
                    },
                ]
            }
        ]
    }

    class Done:
        stdout = __import__("json").dumps(said)

    monkeypatch.setattr(headphones.subprocess, "run", lambda *a, **k: Done())
    assert headphones._connected_here() is True
    said["SPBluetoothDataType"][0]["device_connected"].pop()
    Done.stdout = __import__("json").dumps(said)
    assert headphones._connected_here() is False
    Done.stdout = "not json"
    assert headphones._connected_here() is None


def test_system_connected_address_overrides_stale_iobluetooth(monkeypatch):
    from types import SimpleNamespace

    device = SimpleNamespace(vendorID=lambda: 0x009E, productID=lambda: 0x4066,
                             isConnected=lambda: False,
                             addressString=lambda: "BC-87-FA-25-4C-CD")
    monkeypatch.setattr(headphones.sys, "platform", "darwin")
    monkeypatch.setattr(headphones, "_connected_addresses",
                        lambda: {"bc-87-fa-25-4c-cd"})
    monkeypatch.setattr(headphones, "_bluetooth_allowed", lambda: True)
    monkeypatch.setitem(
        sys.modules,
        "IOBluetooth",
        SimpleNamespace(
            IOBluetoothDevice=SimpleNamespace(
                pairedDevices=lambda: [device, device]
            )
        ),
    )
    assert headphones._device() is device


class FakeBose:
    def __init__(self, product, outcomes):
        self.product = product
        self.outcomes = iter(outcomes)
        self.clock = 0
        self.events = []
        self.discovering = None
        self.connected = True

    def productID(self):
        return self.product

    def isConnected(self):
        return self.connected

    def performSDPQuery_(self, delegate):
        self.events.append("starting SDP")
        self.discovering = delegate
        return 0

    def tick(self):
        self.clock += .05
        if self.discovering and self.clock > 1.6:
            self.discovering.sdp_status = 0
            self.discovering = None
            self.events.append("SDP finished")

    def openRFCOMMChannelSync_withChannelID_delegate_(
        self, unused, port, delegate
    ):
        self.events.append(port)
        outcome = next(self.outcomes)
        if callable(outcome):
            return outcome(delegate)
        return outcome


def test_qc_ultra_waits_for_sdp_and_can_use_its_alternate_port(monkeypatch):
    from types import SimpleNamespace

    channel = object()
    device = FakeBose(0x4066, [(-536870212, None), (0, channel)])
    monkeypatch.setattr(headphones.time, "monotonic", lambda: device.clock)
    result, _, alternate = headphones._open_control(
        device, lambda: SimpleNamespace(sdp_status=None), device.tick)
    assert device.events == ["starting SDP", "SDP finished", 2, 1]
    assert result is channel and alternate


@pytest.mark.parametrize("product, port", [(0x4082, 2), (0x4075, 8)])
def test_other_models_retry_only_their_documented_port(
    monkeypatch, product, port
):
    from types import SimpleNamespace

    channel = object()
    device = FakeBose(product, [(-536870212, None), (0, channel)])
    monkeypatch.setattr(headphones.time, "monotonic", lambda: device.clock)
    result, _, alternate = headphones._open_control(
        device, lambda: SimpleNamespace(sdp_status=None), device.tick)
    assert device.events == ["starting SDP", "SDP finished", port, port]
    assert result is channel and not alternate


def test_permanent_rejection_does_not_try_another_port(monkeypatch):
    from types import SimpleNamespace

    device = FakeBose(0x4066, [(0xE00002E2, None)])  # kIOReturnNotPermitted
    monkeypatch.setattr(headphones.time, "monotonic", lambda: device.clock)
    with pytest.raises(headphones.HeadphoneError, match="Check again"):
        headphones._open_control(
            device, lambda: SimpleNamespace(sdp_status=None), device.tick
        )
    assert device.events == ["starting SDP", "SDP finished", 2]


@pytest.mark.parametrize("speaks_bmap", [True, False])
def test_alternate_endpoint_is_validated_before_mode_change(
    monkeypatch, speaks_bmap
):
    from queue import Queue
    from types import SimpleNamespace

    requests = []
    closed = []

    def accepted(delegate):
        def write(data, length):
            assert len(data) == length
            function, operation = data[1:3]
            requests.append((function, operation))
            if function == 3 and operation == 1:
                response = (
                    bytes((31, 3, 3, 1, 1))
                    if speaks_bmap
                    else bytes((7, 3, 3, 1, 1))
                )
            elif function == 3 and operation == 5:
                response = bytes((31, 3, 6, 0))
            else:
                response = bytes((31, 6, 3, 0))
            delegate.data.put(response)
            return 0

        return 0, SimpleNamespace(
            writeSync_length_=write, closeChannel=lambda: closed.append(True)
        )

    device = FakeBose(0x4066, [(-536870212, None), accepted])
    monkeypatch.setattr(headphones.time, "monotonic", lambda: device.clock)
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(
        registerMetaDataForSelector=lambda *a: None,
        _C_PTR=b"^", _C_ID=b"@", _C_OUT=b"o", _C_USHT=b"S"))
    date = SimpleNamespace(dateWithTimeIntervalSinceNow_=lambda _: None)
    loop = SimpleNamespace(runMode_beforeDate_=lambda *a: device.tick())
    monkeypatch.setitem(
        sys.modules,
        "Foundation",
        SimpleNamespace(
            NSDate=date,
            NSDefaultRunLoopMode=None,
            NSRunLoop=SimpleNamespace(currentRunLoop=lambda: loop),
        ),
    )
    delegate_cls = SimpleNamespace(
        alloc=lambda: SimpleNamespace(
            init=lambda: SimpleNamespace(
                sdp_status=None, data=Queue(), closed=False
            )
        )
    )
    monkeypatch.setattr(headphones, "_delegate_class", lambda: delegate_cls)
    monkeypatch.setattr(headphones, "_device", lambda: device)
    if speaks_bmap:
        assert headphones._status_here(1)["current"] == 1
        assert requests[:2] == [(3, 1), (3, 5)]
        assert requests.count((3, 5)) == 1
    else:
        with pytest.raises(headphones.HeadphoneError, match="current mode"):
            headphones._status_here(1)
        assert requests == [(3, 1)]
    assert closed == [True]


@pytest.mark.parametrize("missing_slot", [False, True])
def test_bulk_mode_burst_and_fragmented_frames_finish_without_idle_wait(
    monkeypatch, missing_slot
):
    from queue import Queue
    from types import SimpleNamespace

    requests, closed = [], []

    def accepted(delegate):
        def write(packet, length):
            requests.append(tuple(packet[:3]))
            assert length == len(packet)
            if missing_slot and packet == bytes((31, 6, 1, 1, 9)):
                return 0  # firmware simply ignores an empty slot
            assert packet == bytes((31, 1, 5, 0))
            burst = bytearray((31, 1, 7, 0, 31, 3, 3, 1, 3))
            for index in range(9 if missing_slot else 10):
                payload = bytearray(47)
                name = ("Work" if index == 3 else "None").encode()
                payload[0] = index
                payload[4] = int(index == 3)
                payload[6:6 + len(name)] = name
                burst.extend(bytes((31, 6, 3, 47)) + payload)
            burst.extend(bytes((31, 1, 6, 0)))
            # The real delegate can receive arbitrary RFCOMM boundaries.
            for offset in range(0, len(burst), 7):
                delegate.data.put(bytes(burst[offset:offset + 7]))
            return 0

        return 0, SimpleNamespace(writeSync_length_=write,
                                  closeChannel=lambda: closed.append(True))

    device = FakeBose(0x4066, [accepted])
    monkeypatch.setattr(headphones.time, "monotonic", lambda: device.clock)
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(
        registerMetaDataForSelector=lambda *a: None,
        _C_PTR=b"^", _C_ID=b"@", _C_OUT=b"o", _C_USHT=b"S"))
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(
        NSDate=SimpleNamespace(dateWithTimeIntervalSinceNow_=lambda _: None),
        NSDefaultRunLoopMode=None, NSRunLoop=SimpleNamespace(
            currentRunLoop=lambda: SimpleNamespace(
                runMode_beforeDate_=lambda *a: device.tick()))))
    monkeypatch.setattr(headphones, "_delegate_class", lambda: SimpleNamespace(
        alloc=lambda: SimpleNamespace(init=lambda: SimpleNamespace(
            sdp_status=None, data=Queue(), closed=False))))
    got = headphones._exchange(device)
    assert got["current"] == 3
    assert got["modes"][-1] == {"id": 3, "name": "Work"}
    assert requests == (
        [(31, 1, 5), (31, 6, 1)] if missing_slot else [(31, 1, 5)]
    )
    assert device.clock < (2.8 if missing_slot else 1.7)  # no fixed idle drain
    assert closed == [True]


def test_advanced_control_uses_same_crash_isolation(on_mac, monkeypatch):
    _helper_runs(monkeypatch, 'print(\'{"eq": []}\')')
    assert headphones.control("details", again=True) == {"eq": []}
    _helper_runs(
        monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)"
    )
    with pytest.raises(headphones.HeadphoneError, match="Flash kept running"):
        headphones.control("eq", [0, 0, 0])
    assert headphones.crashed()
    with pytest.raises(headphones.HeadphoneError, match="crashed on this Mac"):
        headphones.control("details")


def test_live_cache_uses_confirmed_snapshot_and_clears_when_disconnected(
    on_mac, monkeypatch
):
    from flash import headphone_live
    headphones._details_kept.clear()
    basic = {"connected": True, "current": 1, "modes": []}
    details = {"battery": {"Headphones": 55}}
    monkeypatch.setattr(
        headphone_live,
        "snapshot",
        lambda env: {"state": "live", "basic": basic, "details": details},
    )
    headphones.live()
    assert headphones.status() == basic
    assert headphones.control("details") == details
    monkeypatch.setattr(headphone_live, "snapshot",
                        lambda env: {"state": "disconnected"})
    headphones.live()
    assert not headphones._kept
    assert not headphones._details_kept


def test_invalid_nonobject_helper_answer_is_not_treated_as_device(
    on_mac, monkeypatch
):
    _helper_runs(monkeypatch, 'print("[]")')
    with pytest.raises(headphones.HeadphoneError, match="invalid response"):
        headphones.status()


@pytest.mark.parametrize("configured", [False, True])
def test_mode_change_rejects_empty_custom_slots(monkeypatch, configured):
    from queue import Queue
    from types import SimpleNamespace

    requests = []

    def accepted(delegate):
        def write(packet, length):
            requests.append(tuple(packet[:3]))
            fn, op = packet[1:3]
            if (fn, op) == (6, 1):
                payload = bytearray(47)
                payload[0] = 3
                payload[4] = int(configured)
                payload[6:10] = b"Work" if configured else b"None"
                delegate.data.put(bytes((31, 6, 3, 47)) + payload)
            elif (fn, op) == (3, 5):
                delegate.data.put(bytes((31, 3, 6, 0)))
            elif (fn, op) == (1, 5):
                burst = bytearray()
                for idx in range(10):
                    payload = bytearray(47)
                    payload[0] = idx
                    burst.extend(bytes((31, 6, 3, 47)) + payload)
                delegate.data.put(bytes(burst) + bytes((31, 1, 6, 0)))
            elif (fn, op) == (3, 1):
                delegate.data.put(bytes((31, 3, 3, 1, 3)))
            return 0

        return 0, SimpleNamespace(
            writeSync_length_=write, closeChannel=lambda: None
        )

    device = FakeBose(0x4066, [accepted])
    monkeypatch.setattr(headphones.time, "monotonic", lambda: device.clock)
    monkeypatch.setitem(
        sys.modules,
        "objc",
        SimpleNamespace(
            registerMetaDataForSelector=lambda *a: None,
            _C_PTR=b"^",
            _C_ID=b"@",
            _C_OUT=b"o",
            _C_USHT=b"S",
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "Foundation",
        SimpleNamespace(
            NSDate=SimpleNamespace(
                dateWithTimeIntervalSinceNow_=lambda _: None
            ),
            NSDefaultRunLoopMode=None,
            NSRunLoop=SimpleNamespace(
                currentRunLoop=lambda: SimpleNamespace(
                    runMode_beforeDate_=lambda *a: device.tick()
                )
            ),
        ),
    )
    monkeypatch.setattr(
        headphones,
        "_delegate_class",
        lambda: SimpleNamespace(
            alloc=lambda: SimpleNamespace(
                init=lambda: SimpleNamespace(
                    sdp_status=None, data=Queue(), closed=False
                )
            )
        ),
    )
    if configured:
        assert headphones._exchange(device, 3)["current"] == 3
        assert requests.count((31, 3, 5)) == 1
    else:
        with pytest.raises(
            headphones.HeadphoneError, match="no longer available"
        ):
            headphones._exchange(device, 3)
        assert (31, 3, 5) not in requests
