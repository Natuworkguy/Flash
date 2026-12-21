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

## Live changes and volume-strip shortcut

While Settings > Headphones is visible, Flash keeps one crash-isolated,
read-only control connection. It reads again on notifications and on a short
polling interval, including changes from the headphones or Bose app. Slow
optional device-list and mode discovery runs less often. The lease ends seven
seconds after the view stops checking; a settings write releases the live
connection before using the existing isolated writer. Unapplied EQ slider
values are retained as a draft; **Reset draft** shows the actual device EQ.

The right-earcup press-and-hold shortcut is configurable where the device
reports supported actions. On the original QC Ultra this includes the normal
voice assistant (Siri on Apple devices), battery status, Spotify Tap, immersive
audio, or Off, depending on the reported flags. Normal volume swipes are
unchanged. A native Flash press event is not verified: do not assign an
undocumented action. The normal Siri option is not replaced by Flash.

To use **Ask Flash** through Siri on the Mac:

1. In Flash, set the slider shortcut to **Voice assistant (Siri)**.
2. In the Mac's Shortcuts app, make a shortcut named **Ask Flash** with a
   Run Shell Script action containing `flash --ask-voice`. If Flash isn't
   on the Shortcuts shell PATH, use the full path printed by `command -v flash`
   in Terminal instead. The Flash web UI must be running locally.
3. Hold the slider, then tell Siri to run Ask Flash. Flash only opens the
   microphone for that explicit request. A rising chime plays after the
   microphone opens, a distinct ping when the spoken request is understood,
   and a falling chime when the conversation ends. Existing wake settings
   are not changed. If a voice session or meeting already has the microphone,
   the shortcut refuses rather than starting a competing listener.

The CLI sends only an authenticated loopback request; the microphone-start
endpoint cannot be invoked by remote Flash clients or a Flash URL. This is an
optional Siri handoff, not a direct physical Flash button binding. Siri's own
behavior and Bluetooth observations still need testing with the actual Mac
and headphones.
