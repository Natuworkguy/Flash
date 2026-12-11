"""Apple's own models as Flash's @apple provider, on a Mac that has them."""

import json
import subprocess
from pathlib import Path

from flash import apple_models, providers


def _mac(monkeypatch, tmp_path, version="27.0"):
    monkeypatch.setattr(apple_models.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(apple_models.platform, "mac_ver",
                        lambda: (version, ("", "", ""), ""))
    monkeypatch.setattr(apple_models.shutil, "which",
                        lambda name: "/usr/bin/swiftc")
    monkeypatch.setattr(apple_models, "_target",
                        lambda: tmp_path / "flash-apple-model")
    monkeypatch.setattr(apple_models, "_built", None)
    built = []

    def run(argv, **kw):
        if argv[0] == "/usr/bin/swiftc":
            built.append(argv)
            Path(argv[argv.index("-o") + 1]).write_bytes(b"binary")
            return subprocess.CompletedProcess(argv, 0, "", "")
        asked = json.loads(kw["input"])
        if asked["action"] == "models":
            said = {"models": [
                {"name": "on-device", "platform": "macos",
                 "available": True, "capabilities": ["completion"]}]}
        else:
            said = {"message": {"role": "assistant", "content": "Hello."},
                    "done": True}
        return subprocess.CompletedProcess(argv, 0, json.dumps(said), "")

    monkeypatch.setattr(apple_models.subprocess, "run", run)
    return built


def test_only_a_mac_new_enough_offers_them(monkeypatch, tmp_path):
    _mac(monkeypatch, tmp_path, "26.1")
    assert apple_models.offered()  # nosec B101
    monkeypatch.setattr(apple_models.platform, "mac_ver",
                        lambda: ("15.5", ("", "", ""), ""))
    assert not apple_models.offered()  # nosec B101
    monkeypatch.setattr(apple_models.platform, "system", lambda: "Linux")
    assert not apple_models.offered()  # nosec B101


def test_the_helper_is_built_once(monkeypatch, tmp_path):
    built = _mac(monkeypatch, tmp_path, "26.1")
    apple_models.build()
    assert len(built) == 1  # nosec B101
    assert "-parse-as-library" in built[0]  # nosec B101


def test_they_are_models_like_any_other_with_a_macos_note(
        monkeypatch, tmp_path):
    _mac(monkeypatch, tmp_path)
    monkeypatch.setattr(providers.extensions, "providers", lambda: [])
    monkeypatch.setattr(providers.llamacpp, "url", lambda: "")
    monkeypatch.setattr(providers, "_saved_models", lambda: {})
    providers.forget_models()
    listed = providers.refresh_models("apple")
    assert [m["name"] for m in listed] == ["on-device"]  # nosec B101
    notes = providers.notes()
    assert notes["@apple/on-device"]["platform"] == "macos"  # nosec B101
    answer = providers.chat("@apple/on-device",
                            [{"role": "user", "content": "Hi"}])
    assert answer.message.content == "Hello."  # nosec B101
    providers.forget_models()


def test_a_helper_that_wont_build_is_listed_with_why(monkeypatch, tmp_path):
    _mac(monkeypatch, tmp_path)

    def fails():
        raise apple_models.AppleModelError("No Swift here.")

    monkeypatch.setattr(apple_models, "build", fails)
    listed = list(apple_models.lines({"action": "models"}))
    assert listed[0]["models"][0]["name"] == "on-device"  # nosec B101
    assert listed[0]["models"][0]["available"] is False  # nosec B101
    assert listed[0]["models"][0]["why"] == "No Swift here."  # nosec B101
    said = list(apple_models.lines({"action": "chat", "messages": []}))
    assert said == [{"error": "No Swift here.", "status": 503}]  # nosec B101
