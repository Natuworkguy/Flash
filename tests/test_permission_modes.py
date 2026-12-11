# pylint: disable=C0114,C0116

import threading

from flash import agent, theme, tools, web


def test_one_chat_s_mode_holds_on_its_turn_alone(monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", True)
    monkeypatch.setattr(tools, "ultra_allowed", lambda: False)
    assert tools.auto_mode() is True  # nosec B101
    with tools.mode_for_turn("ask"):
        assert tools.auto_mode() is False  # nosec B101
        assert tools.turn_mode() == "ask"  # nosec B101
        # Another thread, another chat: Flash's mode there.
        seen = []
        other = threading.Thread(target=lambda: seen.append(tools.auto_mode()))
        other.start()
        other.join()
        assert seen == [True]  # nosec B101
    assert tools.auto_mode() is True and tools.turn_mode() == ""  # nosec B101


def test_careful_and_ultra_for_one_chat(monkeypatch):
    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", False)
    monkeypatch.setattr(tools, "ultra_allowed", lambda: True)
    with tools.mode_for_turn("careful"):
        assert tools.auto_mode() and tools.careful_mode()  # nosec B101
        assert not tools.ultra_auto()  # nosec B101
    with tools.mode_for_turn("ultra"):
        assert tools.auto_mode() and tools.ultra_auto()  # nosec B101
    # Not allowed in Settings: UltraAuto is only Auto.
    monkeypatch.setattr(tools, "ultra_allowed", lambda: False)
    with tools.mode_for_turn("ultra"):
        assert tools.auto_mode() and not tools.ultra_auto()  # nosec B101


def test_a_sub_agent_works_in_its_chat_s_mode(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "_run", lambda entry: seen.append(
        tools.turn_mode()))
    before = set(agent._agents)
    try:
        with tools.mode_for_turn("ask"):
            agent.start("look around")
        for _ in range(100):
            if seen:
                break
            threading.Event().wait(0.02)
        assert seen == ["ask"]  # nosec B101
    finally:
        # Never left listed for the tests after this one.
        with agent._lock:
            for key in set(agent._agents) - before:
                agent._agents.pop(key, None)


def test_a_chat_keeps_its_own_mode():
    chat = web.Chat(id="c1", mode="careful")

    assert chat.summary()["mode"] == "careful"  # nosec B101
    assert web.Chat.restore(chat.saved()).mode == "careful"  # nosec B101
    assert web.Chat.restore({"id": "c2", "mode": "nonsense"}).mode == ""


def test_the_chat_mode_command(monkeypatch):
    from flash import ai

    session = web.Session()
    session.hub = web.Hub()
    chat = session.chat(web.command(session, {"name": "new"})["chat"])

    said = web.command(session, {"name": "chat-mode", "arg": "ask",
                                 "chat": chat.id})
    assert said["mode"] == "ask" and chat.mode == "ask"  # nosec B101
    monkeypatch.setattr(ai.Config, "ultra_allowed", False)
    try:
        web.command(session, {"name": "chat-mode", "arg": "ultra",
                              "chat": chat.id})
    except ValueError as exc:
        assert "not allowed" in str(exc)  # nosec B101
    else:
        raise AssertionError("UltraAuto was taken before it was allowed")
    web.command(session, {"name": "chat-mode", "arg": "", "chat": chat.id})
    assert chat.mode == ""  # nosec B101


def test_with_nobody_there_an_ask_is_a_no_when_switched_on(monkeypatch):
    lines = []
    with theme.capture_tool_output(lambda *a: lines.append(a)):
        monkeypatch.setattr(theme, "deny_unattended", lambda: True)
        assert theme.remote_answer("Run it?") == "n"  # nosec B101
        monkeypatch.setattr(theme, "deny_unattended", lambda: False)
        assert theme.remote_answer("Run it?") is None  # nosec B101
    # With someone there (the terminal), the switch changes nothing.
    monkeypatch.setattr(theme, "deny_unattended", lambda: True)
    assert theme.remote_answer("Run it?") is None  # nosec B101


def test_the_switch_is_kept():
    said = web.command(None, {"name": "deny-unattended", "arg": "on"})
    assert said["deny_unattended"] is True  # nosec B101
    assert theme.deny_unattended()  # nosec B101
    web.command(None, {"name": "deny-unattended", "arg": "off"})
    assert not theme.deny_unattended()  # nosec B101
