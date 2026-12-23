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
        raise AssertionError(f"ran {argv}")

    def helper(path, asked, timeout):
        if asked["action"] == "models":
            said = {"models": [
                {"name": "on-device", "platform": "macos",
                 "available": True, "capabilities": ["completion"]}]}
        else:
            said = {"message": {"role": "assistant", "content": "Hello."},
                    "done": True}
        return json.dumps(said), ""

    monkeypatch.setattr(apple_models.subprocess, "run", run)
    monkeypatch.setattr(apple_models, "_run_helper", helper)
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


def test_a_missing_helper_never_breaks_a_chat(monkeypatch, tmp_path):
    monkeypatch.setattr(apple_models.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(apple_models.platform, "mac_ver",
                        lambda: ("26.1", ("", "", ""), "arm64"))
    monkeypatch.setattr(apple_models, "SOURCE", tmp_path / "gone.swift")
    monkeypatch.setattr(apple_models, "_built", None)
    providers.forget_models()

    # Still listed, as not available here, with why.
    assert apple_models.offered()  # nosec B101
    [listed] = list(apple_models.lines({"action": "models"}))
    model = listed["models"][0]
    assert model["available"] is False  # nosec B101
    assert "missing from this install" in model["why"]  # nosec B101
    # Asked to chat, it says so, as an error, not a crash.
    [said] = list(apple_models.lines({"action": "chat"}))
    assert "missing" in said["error"]  # nosec B101
    providers.forget_models()


def test_every_swift_helper_goes_in_the_install():
    import ast
    from pathlib import Path

    root = Path(apple_models.__file__).parent
    text = (root.parent / "pyproject.toml").read_text(encoding="utf-8")
    # The list by itself: Python 3.10 has nothing that reads TOML.
    table = text.split("[tool.setuptools.package-data]", 1)[1]
    listed = table.split("flash = ", 1)[1]
    kept = ast.literal_eval(listed[:listed.index("\n]") + 2])
    for source in root.glob("*.swift"):
        assert any(Path(source.name).match(pattern) for pattern in kept), \
            source.name  # nosec B101


def test_a_long_chat_is_cut_to_fit_the_window():
    huge = "x" * 50000
    messages = [{"role": "system", "content": huge},
                *[{"role": "user" if i % 2 else "assistant",
                   "content": f"turn {i} " + "y" * 3000} for i in range(10)],
                {"role": "tool", "content": "z" * 9000},
                {"role": "user", "content": "Call my mom and say hi"}]
    chars = (apple_models.CONTEXT_TOKENS
             - apple_models.ANSWER_TOKENS) * apple_models.CHARS_PER_TOKEN

    fitted = apple_models.fit(messages, chars)

    assert sum(len(m["content"]) for m in fitted) <= chars  # nosec B101
    # Flash's own long prompt gives way to a short one.
    assert fitted[0]["content"] == apple_models.SHORT_SYSTEM  # nosec B101
    # The question always goes, last and whole.
    assert fitted[-1] == {"role": "user",  # nosec B101
                          "content": "Call my mom and say hi"}
    # The newest of the rest come first; the oldest give way.
    assert "turn 9" in fitted[-3]["content"]  # nosec B101
    assert not any("turn 0 " in m["content"] for m in fitted)  # nosec B101


def test_too_long_is_cut_again_not_asked_again(monkeypatch, tmp_path):
    monkeypatch.setattr(apple_models, "build", lambda: tmp_path / "helper")
    sent = []

    def helper(path, asked, timeout):
        sent.append(sum(len(m["content"]) for m in asked["messages"]))
        said = {"error": "The Apple model could not answer: The session's "
                         "transcript exceeded the model's context size."}
        return json.dumps(said), ""

    monkeypatch.setattr(apple_models, "_run_helper", helper)
    messages = [{"role": "user", "content": "w " * 8000}
                for _ in range(6)]

    said = list(apple_models.lines({"action": "chat", "model": "on-device",
                                    "messages": messages}))

    # Asked twice, the second time smaller; then said, not retried.
    assert len(sent) == 2 and sent[1] < sent[0]  # nosec B101
    assert said[0]["status"] == 413  # nosec B101
    assert not providers.transient(providers.ResponseError(  # nosec B101
        said[0]["error"], said[0]["status"]))
