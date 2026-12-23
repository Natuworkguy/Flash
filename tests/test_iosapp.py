"""New iPhone apps: the project Flash writes, and what it says is missing
or can't be signed. No Mac needed."""

import json
import os
import plistlib
import re
import struct
import zlib

import pytest

from flash import iosapp

FREE = {"IDEProvisioningTeamByIdentifier": {"me@example.com": [
    {"teamID": "ABCDE12345", "teamName": "Sam Lee (Personal Team)",
     "isFreeProvisioningTeam": True, "teamType": "Personal Team"}]}}
PAID = {"IDEProvisioningTeams": {"me@example.com": [
    {"teamID": "PAID123456", "teamName": "Sam Lee",
     "isFreeProvisioningTeam": False, "teamType": "Individual"},
    {"teamID": "ABCDE12345", "teamName": "Sam Lee (Personal Team)",
     "isFreeProvisioningTeam": True}]}}


@pytest.fixture(autouse=True)
def no_settings(monkeypatch):
    monkeypatch.delenv(iosapp.PREFIX_SETTING, raising=False)
    monkeypatch.delenv(iosapp.TEAM_SETTING, raising=False)


def read_project(text):
    """An Xcode project file as Python has it: enough of a reader to know
    that every piece names pieces that are there."""

    at = text.index("{")
    token = re.compile(r'\s*("(?:[^"\\]|\\.)*"|[A-Za-z0-9_./]+|[{}()=;,])')

    def take():
        nonlocal at
        m = token.match(text, at)
        assert m, text[at:at + 60]
        at = m.end()
        return m[1]

    def value(first):
        if first == "{":
            out = {}
            while (key := take()) != "}":
                assert take() == "="
                out[key.strip('"')] = value(take())
                assert take() == ";"
            return out
        if first == "(":
            items = []
            while (one := take()) != ")":
                items.append(value(one))
                assert take() == ","
            return items
        return first[1:-1].replace('\\"', '"') if first[0] == '"' else first

    return value(take())


def make(tmp_path, name="Water log", **more):
    return iosapp.new_project(name, tmp_path, "com.me", **more)


def test_a_name_becomes_swifts_and_the_bundle_ids():
    assert iosapp.type_name("water log 2") == "WaterLog2"
    assert iosapp.type_name("2048") == "App2048"
    assert iosapp.bundle_id("Water log", "com.me") == "com.me.waterlog"
    with pytest.raises(iosapp.AppError):
        iosapp.type_name("???")


def test_the_prefix_is_a_setting_then_xcodes_own_then_a_guess(monkeypatch):
    prefs = {"IDETemplateOptions": {"bundleIdentifierPrefix": "com.last"}}
    assert iosapp.bundle_prefix(prefs) == "com.last"
    assert re.fullmatch(r"com\.[a-z0-9]+", iosapp.bundle_prefix({}))
    monkeypatch.setenv(iosapp.PREFIX_SETTING, "com.mine")
    assert iosapp.bundle_prefix(prefs) == "com.mine"
    # Written with a place for the name, as people do.
    assert iosapp.fit_prefix("com.mine.{app}") == "com.mine"
    assert iosapp.fit_prefix("com.mine.{app}.widgets") == "com.mine"
    for bad in ("mine", "com mine", "com..x", "-com.x"):
        with pytest.raises(iosapp.AppError):
            iosapp.fit_prefix(bad)


def test_every_piece_of_the_project_is_there(tmp_path):
    made = make(tmp_path)
    text = (made["project"] / "project.pbxproj").read_text()
    data = read_project(text)
    objects = data["objects"]
    assert data["rootObject"] in objects and data["objectVersion"] == "77"
    names = re.findall(r"\b[0-9A-F]{24}\b", text)
    assert names and set(names) <= set(objects)
    targets = {o["name"]: o for o in objects.values()
               if o["isa"] == "PBXNativeTarget"}
    assert set(targets) == {"WaterLog", "WaterLogTests", "WaterLogUITests"}
    for target in targets.values():
        [folder] = target["fileSystemSynchronizedGroups"]
        # The folder it reads is really there, with a Swift file in it.
        where = made["folder"] / objects[folder]["path"]
        assert list(where.glob("*.swift"))
    scheme = (made["project"] / "xcshareddata" / "xcschemes"
              / "WaterLog.xcscheme").read_text()
    for name in targets:
        assert scheme.count(f'BlueprintName = "{name}"') >= 2
    assert set(re.findall(r'BlueprintIdentifier = "(\w+)"', scheme)) == {
        k for k, o in objects.items() if o["isa"] == "PBXNativeTarget"}


def test_what_changes_is_in_plain_text(tmp_path):
    made = make(tmp_path, signs={"id": "ABCDE12345"})
    text = (made["folder"] / "App.xcconfig").read_text()
    assert "APP_BUNDLE_ID = com.me.waterlog\n" in text
    assert "INFOPLIST_KEY_CFBundleDisplayName = Water log\n" in text
    assert "DEVELOPMENT_TEAM = ABCDE12345\n" in text
    assert iosapp.has_team(made["folder"])
    # Nothing set twice: a line in the project would win over the file.
    project = (made["project"] / "project.pbxproj").read_text()
    for key in re.findall(r"^([A-Z_]+) =", text, re.M):
        assert f"\t{key} =" not in project, key


def test_an_app_nobody_signs_yet(tmp_path):
    assert not iosapp.has_team(make(tmp_path)["folder"])


def test_nothing_is_written_over(tmp_path):
    make(tmp_path)
    with pytest.raises(iosapp.AppError, match="already there"):
        make(tmp_path)


def test_a_quote_in_the_name_is_still_swift(tmp_path):
    made = make(tmp_path, name='The "Big" App')
    code = (made["folder"] / "TheBigApp" / "ContentView.swift").read_text()
    assert '.navigationTitle("The \\"Big\\" App")' in code


def test_the_icon_is_whole_and_has_no_transparency(tmp_path):
    made = make(tmp_path)
    where = iosapp.icon_set(made["folder"])
    said = json.loads((where / "Contents.json").read_text())
    png = (where / said["images"][0]["filename"]).read_bytes()
    wide, high, bits, colour = struct.unpack(">IIBB", png[16:26])
    assert (wide, high, bits, colour) == (1024, 1024, 8, 2)
    size = struct.unpack(">I", png[33:37])[0]
    rows = zlib.decompress(png[41:41 + size])
    assert len(rows) == 1024 * (1024 * 3 + 1)
    # White at the ring, the app's own colour in its middle.
    middle = rows[512 * 3073 + 1 + 512 * 3:][:3]
    ring = rows[512 * 3073 + 1 + (512 + 240) * 3:][:3]
    assert ring == b"\xff\xff\xff" and middle != ring


def test_a_picture_for_the_icon_is_checked_and_made_flat(tmp_path):
    made = make(tmp_path)
    asked = []

    def run(argv, seconds):
        asked.append(argv)
        if "-g" in argv:
            return f"pixelWidth: {side}\n  pixelHeight: 1024\n", "", 0
        with open(argv[-1], "wb") as f:
            f.write(b"new")
        return "", "", 0

    side = 1024
    icon = iosapp.use_icon(made["folder"], tmp_path / "mine.png", run)
    assert icon.read_bytes() == b"new"
    assert [p.name for p in icon.parent.glob("*.*")
            if p.suffix != ".json"] == ["AppIcon.png"]
    assert "jpeg" in asked[1]
    side = 700
    with pytest.raises(iosapp.AppError, match="square"):
        iosapp.use_icon(made["folder"], tmp_path / "mine.png", run)


def test_a_free_account_is_told_apart_and_a_paid_one_comes_first(
    monkeypatch,
):
    assert iosapp.team({}) is None
    assert iosapp.team(FREE)["free"] is True
    assert iosapp.team(PAID)["id"] == "PAID123456"
    monkeypatch.setenv(iosapp.TEAM_SETTING, "ABCDE12345")
    assert iosapp.team(PAID)["free"] is True


def test_what_a_free_account_cant_do_is_said_before(tmp_path):
    made = make(tmp_path)
    folder = made["folder"]
    assert "sign in" in iosapp.phone_notes(folder, None)
    assert iosapp.phone_notes(folder, iosapp.team(PAID)) == ""
    said = iosapp.phone_notes(folder, iosapp.team(FREE))
    assert "7 days" in said and "This project asks for" not in said
    with (folder / "App.entitlements").open("wb") as f:
        plistlib.dump({
            "aps-environment": "development",
            "com.apple.developer.icloud-services": ["CloudKit"],
            "com.apple.developer.icloud-container-identifiers": [],
            # A free account signs this one.
            "com.apple.security.application-groups": ["group.x"]}, f)
    said = iosapp.phone_notes(folder, iosapp.team(FREE))
    assert "asks for push notifications, iCloud:" in said
    assert "group" not in said


@pytest.mark.parametrize("log, word", [
    ('error: Signing for "App" requires a development team.', "Accounts"),
    ("error: Personal development teams, including \"Sam\", do not support "
     "the Push Notifications capability.", "free Apple account"),
    ("Unable to launch com.me.app because it has an invalid code signature, "
     "inadequate entitlements or its profile has not been explicitly "
     "trusted by the user.", "VPN & Device Management"),
    ("error: iOS 27.2 is not installed. Please download and install the "
     "platform from Xcode > Settings > Components.", "setup"),
    ("ld: write() failed, errno=28: No space left on device", "disk"),
])
def test_what_went_wrong_is_put_plainly(log, word):
    [said] = iosapp.hints(log)
    assert word in said


def test_an_ordinary_error_gets_no_made_up_meaning():
    assert iosapp.hints("/u/A.swift:1:1: error: cannot find 'x' in scope"
                        ) == []


RUNTIMES = json.dumps({"runtimes": [
    {"name": "watchOS 27.0", "platform": "watchOS", "isAvailable": True,
     "identifier": "com.apple.CoreSimulator.SimRuntime.watchOS-27-0"}]})
WITH_PHONE = json.dumps({"runtimes": [
    {"name": "iOS 27.0", "platform": "iOS", "isAvailable": True,
     "identifier": "com.apple.CoreSimulator.SimRuntime.iOS-27-0"}]})


def tools(first=0, runtimes=WITH_PHONE, version=("Xcode 27.2", "", 0)):
    def run(argv, seconds):
        if "-version" in argv:
            return version
        if "-checkFirstLaunchStatus" in argv:
            return "", "", first
        return runtimes, "", 0
    return run


def whats(**given):
    given.setdefault("room", 200.0)
    given.setdefault("apps", ["/Applications/Xcode.app"])
    run = given.pop("run", tools())
    return iosapp.missing(given.pop("system", "mac"), run, **given)


def test_what_is_missing_is_named_with_its_step():
    assert whats() == []
    [mac] = whats(system="linux")
    assert mac["what"] == "a Mac"
    [xcode] = whats(apps=[])
    assert xcode["what"] == "Xcode" and "App Store" in xcode["step"]
    assert xcode["whose"] == "user"
    [sim] = whats(run=tools(runtimes=RUNTIMES))
    assert sim["what"] == "an iPhone simulator" and sim["whose"] == "flash"
    [sim] = whats(run=tools(runtimes=RUNTIMES), room=9.0)
    assert "Free some space first" in sim["step"]
    [first] = whats(run=tools(first=69))
    assert "Open Xcode once" in first["step"]
    [room] = whats(room=2.0)
    assert room["what"] == "disk space" and "2.0 GB" in room["step"]
    [licence] = whats(run=tools(version=(
        "", "You have not agreed to the Xcode license agreements.", 69)))
    assert licence["whose"] == "user" and "license" in licence["step"]


@pytest.mark.parametrize("command", [
    "xcodebuild -downloadPlatform iOS",
    "cd x && xcodebuild -downloadAllPlatforms",
    "xcodes install 27.2", "mas install 497799835",
    "sudo xcodebuild -license accept", "xcode-select --install",
    "xcrun simctl runtime add ios.dmg"])
def test_commands_that_install_xcode_or_a_simulator_are_known(command):
    assert iosapp.installs(command)


@pytest.mark.parametrize("command", [
    "xcodebuild -version", "xcrun simctl list", "brew install ripgrep",
    "xcode-select -p", "xcrun simctl install booted App.app"])
def test_other_commands_are_not(command):
    assert not iosapp.installs(command)


def test_the_settings_are_kept_and_checked(monkeypatch):
    from flash import ai, xcode

    kept = {}
    monkeypatch.setattr(ai, "set_config_var",
                        lambda k, v: (kept.update({k: v}),
                                      os.environ.update({k: v})))
    monkeypatch.setattr(xcode, "available", lambda: True)
    monkeypatch.setattr(iosapp, "xcode_prefs", lambda: PAID)
    said = iosapp.choose("prefix", "com.mine.{app}")
    assert said["prefix"] == "com.mine" and said["own"]
    assert iosapp.choose("team", "ABCDE12345")["team"] == "ABCDE12345"
    with pytest.raises(iosapp.AppError):
        iosapp.choose("prefix", "nope")
    with pytest.raises(iosapp.AppError):
        iosapp.choose("team", "x; rm")
    monkeypatch.setattr(xcode, "available", lambda: False)
    assert iosapp.settings() == {"mac": False}
