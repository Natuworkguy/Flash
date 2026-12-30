# pylint: disable=C0114,C0116

from flash import focus, loop


def test_the_same_failure_twice_is_called_out_once():
    watch = focus.Watch()

    assert watch.saw("shell", {"command": "make"}, "(exit 2)\nno rule") == ""  # nosec
    said = watch.saw("shell", {"command": "make"}, "(exit 2)\nno rule")
    assert "failed the same way twice" in said  # nosec B101
    assert "(exit 2) no rule" in said  # nosec B101
    # Told once; a success in between starts it over.
    assert watch.saw("shell", {"command": "make"}, "(exit 2)\nno rule") == ""  # nosec
    assert watch.saw("read", {"path": "x"}, "ok") == ""  # nosec B101


def test_the_same_error_three_ways_is_called_out():
    watch = focus.Watch()
    said = [watch.saw("fetch", {"url": f"https://x/{i}"},
                      "Error: 403 Forbidden") for i in range(3)]

    assert said[:2] == ["", ""]  # nosec B101
    assert "3 times with the same error" in said[2]  # nosec B101


def test_a_no_from_the_user_is_no_wall():
    watch = focus.Watch()
    for _ in range(3):
        assert watch.saw("shell", {"command": "rm x"},  # nosec B101
                         "Blocked by user") == ""
    assert watch.done_nudge("Done.") == ""  # nosec B101


def test_done_over_a_failed_step_is_sent_back_once():
    watch = focus.Watch()
    watch.saw("shell", {"command": "pytest"}, "(exit 1)\n2 failed")

    assert "did not work" in watch.done_nudge("All fixed, the tests pass.")  # nosec
    assert watch.done_nudge("All fixed.") == ""  # nosec B101

    owned = focus.Watch()
    owned.saw("shell", {"command": "pytest"}, "(exit 1)\n2 failed")
    assert owned.done_nudge("Two tests still fail.") == ""  # nosec B101

    later = focus.Watch()
    later.saw("shell", {"command": "pytest"}, "(exit 1)\n2 failed")
    later.saw("shell", {"command": "pytest -x"}, "5 passed")
    assert later.done_nudge("Done, they pass.") == ""  # nosec B101


def test_an_app_built_but_never_opened_is_not_done():
    watch = focus.Watch()
    watch.saw("xcode", {"action": "build"}, "Built in 9 s.")
    assert "not been opened since" in watch.done_nudge(  # nosec B101
        "Done, your app works.")

    used = focus.Watch()
    used.saw("xcode", {"action": "build"}, "Built in 9 s.")
    used.saw("xcode", {"action": "use"}, "Done: Tap Add.")
    assert used.done_nudge("Done, it works.") == ""  # nosec B101

    changed = focus.Watch()
    changed.saw("xcode", {"action": "use"}, "Done: Tap Add.")
    changed.saw("edit", {"path": "App/ContentView.swift"}, "Edited")
    assert "changed" in changed.done_nudge("All fixed.")  # nosec B101

    other = focus.Watch()
    other.saw("edit", {"path": "App/ContentView.swift"}, "Edited")
    assert other.done_nudge("Done.") == ""  # nosec B101


def test_a_picture_does_not_mend_a_failed_build():
    watch = focus.Watch()
    watch.saw("xcode", {"action": "build"}, "Error: Build failed in 9 s.")
    watch.saw("xcode", {"action": "screenshot"}, "Attached x.png")
    assert "Build failed" in watch.done_nudge("Done.")  # nosec B101

    mended = focus.Watch()
    mended.saw("xcode", {"action": "build"}, "Error: Build failed in 9 s.")
    mended.saw("xcode", {"action": "check"}, "8 of 8 ways worked.")
    assert mended.done_nudge("Done.") == ""  # nosec B101


def test_off_with_the_setting(monkeypatch):
    monkeypatch.setenv("KEEP_AT_IT", "0")
    watch = focus.Watch()
    watch.saw("shell", {"command": "x"}, "Error: no")
    assert watch.saw("shell", {"command": "x"}, "Error: no") == ""  # nosec
    assert watch.done_nudge("Done.") == ""  # nosec B101


def test_the_loop_passes_the_nudges_on():
    replies = iter([
        loop.Reply(calls=[("shell", {"command": "make"})]),
        loop.Reply(calls=[("shell", {"command": "make"})]),
        loop.Reply(content="Done, it builds."),
        loop.Reply(content="It still fails: make has no rule for it."),
    ])
    asked = []

    def ask(messages, _tools):
        asked.append(list(messages))
        return next(replies)

    messages = [{"role": "user", "content": "build it"}]
    result = loop.run(messages, ask=ask,
                      call=lambda n, a: "(exit 2)\nmake: no rule",
                      check_code=False)

    assert result.reply.content.startswith("It still fails")  # nosec B101
    said = [m["content"] for m in messages if m["role"] in ("system", "user")]
    assert any("failed the same way twice" in s for s in said)  # nosec B101
    assert any("Never say something worked" in s for s in said)  # nosec B101


def test_a_song_turned_down_untried_is_sent_back_once():
    asked = [{"role": "user", "content": "Flash. Play, uh, that song."}]
    no = "I can\u2019t stream the copyrighted recording here."
    watch = focus.Watch()
    assert "play_music" in watch.music_nudge(no, asked)
    assert watch.music_nudge(no, asked) == ""

    tried = focus.Watch()
    tried.saw("play_music", {"query": "that song"}, "Error: nothing found")
    assert tried.music_nudge("I can't play it: nothing found.", asked) == ""

    other = [{"role": "user", "content": "Is this logo copyrighted?"}]
    assert focus.Watch().music_nudge("Yes, it is copyrighted.", other) == ""
