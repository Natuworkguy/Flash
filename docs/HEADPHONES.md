# Bose headphones on macOS

In Settings > Headphones, connect a supported Bose headset to the Mac in
System Settings first, then choose **Check again**. Flash uses the device's
Bluetooth control channel, not an emulated phone or a Bose cloud account.
The Bluetooth permission and crash-isolating helper are unchanged.

The mode selector appears first; the extra device controls load separately.
Only successfully read settings are presented. Adjust EQ sliders or select a
preset and then click **Apply EQ**. The app validates each band against the
headphones' own reported range, sends only changed bands, and reads them back.
Self Voice, Immersive Audio, multipoint and other supported changes are also
read back from the headphones. A missing property is not a zero or Off value.

For original QuietComfort Ultra headphones, Wind Block is editable only in an
existing, writable custom mode. Enabling it sets that mode's noise cancellation
to its maximum, as required by the first-generation wire format. The saved
mode name and prompt are retained. Second-generation Ultra uses the live
settings register. ActiveSense is shown read-only where observed; setting it
has not been verified, and known newer firmware rejects the automatic-CNC bit.
No startup-mode setting is added.

The Bluetooth section supports pairing mode, saved device names and state,
connecting/disconnecting another saved source, forgetting a saved source with
confirmation, multipoint, and the reported source. Direct routing is available
on the second-generation Ultra headphone protocol only. For first-generation
Ultra, connect the desired source and start playback on that device. Flash will
not disconnect or forget the Mac controlling the headset: use macOS Bluetooth
for that. If a control isn't reported, or the device doesn't acknowledge a
write, Flash won't pretend it succeeded.

Protocol references: [bosectl](https://github.com/aaronsb/bosectl) (MIT);
[QC Ultra captured protocol](https://github.com/docentYT/Bose-QuietComfort-Ultra-Protocol);
[AudioVek observed first-generation packets](https://github.com/airvzxf/audiovek).
No third-party implementation is bundled by this change.

## Testing

`python -m pytest tests/test_headphones.py tests/test_bose_controls.py`
checks the fixture protocol, readbacks, validation, helper isolation and
fragmented mode burst. To also exercise the actual Settings JavaScript with a
fixture device in Chromium, set `FLASH_HEADPHONE_TEST_CHROME` to the Chromium
binary and include `tests/test_headphones_ui.py`. These tests do not establish
that a particular physical headset or version of macOS accepts every command.
