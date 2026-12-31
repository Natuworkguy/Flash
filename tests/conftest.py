# pylint: disable=C0114,C0116

import os
import pathlib
import platform
import sys
import types

import pytest

from flash import (
    ai,
    briefing,
    calls,
    connectors,
    design,
    extensions,
    filesearch,
    heyflash,
    instructions,
    learning,
    mail,
    meeting,
    memory,
    notify,
    paths,
    progress_mail,
    repl_input,
    screenglow,
    sessions,
    showcase,
    siri,
    skills,
    skilltrials,
    sparkcalls,
    sparks,
    systemone,
    terminal,
    tools,
    usermodel,
    voice,
    waits,
    workspace,
)


class _ThisSystem(types.ModuleType):
    """os, with this machine's own name whatever a test calls it."""

    name = os.name

    def __getattr__(self, attribute):
        return getattr(os, attribute)


@pytest.fixture(autouse=True)
def paths_are_this_systems(monkeypatch):
    """A test may give os another system's name to try what Flash does
    there. Path goes by that name too, and cannot make the other system's
    kind of path, so it keeps this machine's."""

    monkeypatch.setattr(pathlib, "os", _ThisSystem("os"), raising=False)


@pytest.fixture(autouse=True)
def a_plain_mac(monkeypatch):
    """Run on a new Mac, tests don't meet the model built into it or the
    listening only its chip runs. Their own tests put those back."""

    if sys.platform == "darwin":
        monkeypatch.setattr(platform, "mac_ver", lambda *_a, **_k: (
            "15.5", ("", "", ""), "x86_64"))
        monkeypatch.setattr(platform, "machine", lambda: "x86_64")


@pytest.fixture(autouse=True)
def apples_apps_left_alone(monkeypatch):
    """Run on a Mac, tests add nothing to its Reminders and are offered
    none of its shortcuts: their own tests turn those on, with stand-ins."""

    monkeypatch.setenv("FLASH_APPLE_REMINDERS", "off")
    monkeypatch.setenv("FLASH_SHORTCUTS", "off")


@pytest.fixture(autouse=True)
def settings_go_back():
    """A setting a test changes through Flash goes into os.environ too:
    it ends with the test, not in the next one."""

    before = dict(os.environ)
    yield
    for name in set(os.environ) - set(before):
        del os.environ[name]
    for name, value in before.items():
        if os.environ.get(name) != value:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def outside_vscode(monkeypatch):
    """Tests never drive the developer's real VS Code.

    Run from VS Code's terminal, TERM_PROGRAM=vscode would let any test
    that reaches a write confirmation open a real diff tab.
    """

    monkeypatch.delenv("TERM_PROGRAM", raising=False)


_SHELL_SETTINGS = ("MODEL_TITLES", "ULTRA_AUTO", "ULTRA_AUTO_ALLOWED",
                   "SPARK_DEFAULT_MODEL", "FLASH_UPDATE_BRANCH",
                   "FLASH_DEV_BUILDS", "FLASH_CATALOGS")


@pytest.fixture(autouse=True)
def no_store_or_branch_reads(monkeypatch, tmp_path_factory):
    """Tests never reach GitHub for the store's catalogs or the list of
    Flash's branches: catalogs come from the copy that ships, and the
    branches are main and dev. Their own tests put the real ones back."""

    from flash import (
        extensions as exts,  # pylint: disable=import-outside-toplevel
    )
    from flash import store, updater  # pylint: disable=import-outside-toplevel

    def offline(url):
        raise store.StoreError("offline in tests")

    monkeypatch.setattr(store, "_fetch", offline)
    monkeypatch.setattr(store, "_fetch_raw", offline)
    monkeypatch.setattr(store, "KEPT_DIR", tmp_path_factory.mktemp("store"))
    exts.set_newer({})
    monkeypatch.setattr(updater, "remote_branches", lambda: ["main", "dev"])
    store.forget()

    # Nor for a repository's archive, when a test's git could not look
    # GitHub up: githubget's own tests stand in for GitHub's answers.
    from flash import githubget  # pylint: disable=import-outside-toplevel

    def no_archive(url, accept):
        raise OSError("offline in tests")

    monkeypatch.setattr(githubget, "_open", no_archive)
    # Nor run the developer's own login shell for its network settings.
    from flash import netenv  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(netenv, "_read_shell", dict)
    monkeypatch.setattr(netenv, "_shell_cache", None)


@pytest.fixture(autouse=True)
def no_developer_settings(monkeypatch):
    """Tests never see the developer's own Flash settings.

    flash/ai.py loads the real ~/.flash/settings.env into os.environ at import,
    before any fixture runs, and the shell may export Flash settings too.
    Either turns on features (chat titles, ultra auto) tests do not expect.
    """

    from dotenv import dotenv_values  # pylint: disable=import-outside-toplevel

    names = set(_SHELL_SETTINGS) | set(dotenv_values(ai.ENV_PATH))
    for name in names:
        monkeypatch.delenv(name, raising=False)
    # Model titles are on for everyone else, but here each one would take
    # a scripted reply meant for the chat; their own tests turn them on.
    monkeypatch.setenv("MODEL_TITLES", "0")
    # Computer Use plays its plain, instant way in tests; the human way is
    # tested on its own.
    monkeypatch.setenv("COMPUTER_USE_HUMAN", "0")
    # Config read those settings at import; read them again without them.
    ai.Config.refresh()


@pytest.fixture(autouse=True)
def shifts_on_the_keepers_thread(monkeypatch):
    """The keeper runs a due shift in a process of its own (shiftproc.py);
    tests that watch the keeper stand in for the shift in this one, and the
    tests of the processes turn them back on."""

    monkeypatch.setenv("FLASH_SHIFT_PROCESSES", "0")
    # What one test's failed shift processes taught a keeper is not the
    # next test's.
    monkeypatch.setattr(sparks, "_procs_failed", 0)
    monkeypatch.setattr(sparks, "_in_thread", set())


_OPENERS = {"open", "xdg-open", "start", "explorer"}


@pytest.fixture(autouse=True)
def nothing_opens_on_screen(monkeypatch):
    """No test opens a file, app, or browser window on the developer's
    screen, even one that forgets to mock its viewer. Tests that check
    an opener patch it themselves, which still wins over this."""

    import subprocess  # pylint: disable=import-outside-toplevel
    import webbrowser  # pylint: disable=import-outside-toplevel

    for name in ("open", "open_new", "open_new_tab"):
        monkeypatch.setattr(webbrowser, name, lambda *a, **k: True)
    monkeypatch.setattr(os, "startfile", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(tools, "_open_in_viewer", lambda path: "")

    real_popen = subprocess.Popen

    class NoOpeners(real_popen):  # pylint: disable=too-few-public-methods
        """Popen that refuses `open` and its kin."""

        def __init__(self, args, *rest, **kwargs):
            first = args if isinstance(args, str) else (list(args) or [""])[0]
            if os.path.basename(str(first).split()[0] if first else "") \
                    in _OPENERS:
                raise AssertionError(
                    f"a test tried to open something on screen: {args!r}")
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", NoOpeners)


@pytest.fixture(autouse=True)
def no_system_clock(monkeypatch):
    """No test sets a timer in the developer's own clock (the Mac's Clock,
    a system timer, a Windows alarm): timers stay Flash's own unless a
    test turns this on with a stand-in for the system."""

    from flash import sysclock  # pylint: disable=import-outside-toplevel

    monkeypatch.setenv(sysclock.SETTING, "off")
    sysclock.forget()


@pytest.fixture(autouse=True)
def no_siri_helper(monkeypatch):
    """No test starts the Siri voice helper on the developer's Mac: there
    are no Siri voices unless a test says which."""

    monkeypatch.setattr(siri, "voices", lambda refresh=False: [])


@pytest.fixture(autouse=True)
def no_calendar_reader(monkeypatch):
    """No test builds or runs the Mac calendar reader: Apple Calendar is
    read through the faked osascript unless a test stands in a reader."""

    from flash import calendars  # pylint: disable=import-outside-toplevel

    def none():
        raise calendars._NoReader("not in tests")

    monkeypatch.setattr(calendars, "_reader", none)


@pytest.fixture(autouse=True)
def no_folder_memory(monkeypatch):
    """The terminal's loop turns a folder's project memory on, and sets
    the project its thread is in: neither outlasts the test that ran it."""

    from flash import memory

    monkeypatch.setattr(memory, "FOLDER_MEMORY", False)
    memory._in_project.id = ""
    yield
    memory._in_project.id = ""


@pytest.fixture(autouse=True)
def model_calls_tried_once(monkeypatch):
    """A model call that fails is not asked again on its own: tests that
    script each call get exactly the calls they script. The tests of
    asking again turn it back on."""

    from flash import providers

    monkeypatch.setattr(providers, "CALL_TRIES", 1)


@pytest.fixture(autouse=True)
def no_project_shared_folders(monkeypatch):
    """Skills and commands other tools put in the work folder stay out:
    the clone running the tests may have some of its own."""

    from flash import outside

    monkeypatch.setattr(outside, "LOOK_IN_PROJECT", False)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """The terminal log, hook scripts, and shell rc files live in a temp
    home, so no test reads or edits the developer's real ones. It sits
    apart from tmp_path, which some tests list as a working directory."""

    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    # Windows finds the home folder through USERPROFILE and ignores HOME.
    monkeypatch.setenv("USERPROFILE", str(home))
    env_file = str(home / ".flash" / "settings.env")
    monkeypatch.setattr(terminal, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(terminal, "LOG_PATH", home / ".flash" / "terminal.log")
    # Every turn's tool list reads the installed extensions, so without
    # this the suite would pick up whatever the developer has installed.
    monkeypatch.setattr(extensions, "FLASH_DIR", home / ".flash")
    from flash import device_files, jingles, wake
    monkeypatch.setattr(jingles, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(wake, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(device_files, "FLASH_DIR", home / ".flash")
    # The briefing's dot looks for new cards on a thread of its own, and
    # says so with an event: not in tests, which ask has_new themselves.
    monkeypatch.setattr(briefing, "new_waiting", lambda *a, **kw: False)
    # The vault in the temp home, its key in a file, never a keychain.
    from flash import vault

    monkeypatch.setattr(vault, "FLASH_DIR", home / ".flash")
    # What to tell the user about, and quiet hours.
    from flash import checkins

    monkeypatch.setattr(checkins, "FLASH_DIR", home / ".flash")
    # the user's icon style
    from flash import icons

    monkeypatch.setattr(icons, "FLASH_DIR", home / ".flash")
    from flash import widgets

    monkeypatch.setattr(widgets, "FLASH_DIR", home / ".flash")
    from flash import health  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(health, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(vault, "_load_key", lambda: (
        vault._key_file().read_bytes() if vault._key_file().exists()
        else None))
    monkeypatch.setattr(vault, "_store_key", lambda key: (
        vault._write_private(vault._key_file(), key) or "a file"))
    vault._cache.clear()
    # No test puts a real glow around the screen.
    monkeypatch.setattr(screenglow, "_launch", lambda *a: None)
    # Nor wakes this machine's screen.
    from flash import computeruse

    monkeypatch.setattr(computeruse, "wake", lambda force=False: False)
    # Which branch Flash was installed from, and Dev builds, in the temp
    # home too: a test never reads or switches the developer's own.
    from flash import updater

    monkeypatch.setattr(updater, "INSTALLED", home / ".flash" / "install.json")
    monkeypatch.setattr(paths, "ENV_PATH", env_file)
    monkeypatch.delenv(updater.DEV_SETTING, raising=False)
    # The terminal's kept conversations, and the one it is on.
    monkeypatch.setattr(sessions, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(ai, "_session", None)
    # The system prompt lists the saved design systems.
    monkeypatch.setattr(
        design, "SYSTEMS_DIR", home / ".flash" / "design-systems"
    )
    extensions.reload()
    monkeypatch.setattr(
        repl_input, "HISTORY_PATH", home / ".flash" / "history"
    )
    # The system prompt carries saved memory and the skill list, so
    # both have to come from the temp home too.
    monkeypatch.setattr(memory, "MEMORY_PATH", home / ".flash" / "memory.md")
    monkeypatch.setattr(skills, "FLASH_DIR", home / ".flash")
    # Each skill's runs, trials and old versions.
    monkeypatch.setattr(skilltrials, "FLASH_DIR", home / ".flash")
    # A spark's call rings in no real Flash: the listeners are kept per
    # test, and no thread is left beating once the temp home is gone.
    monkeypatch.setattr(sparkcalls, "_handlers", [])
    monkeypatch.setattr(sparkcalls, "_rung", {})
    monkeypatch.setattr(sparkcalls, "_started", False)
    monkeypatch.setattr(sparkcalls, "_start_threads", lambda: None)
    monkeypatch.setattr(sparkcalls, "ring_desktop",
                        lambda *a, **k: None)
    # Sparks, and what this session has already pointed out about them.
    monkeypatch.setattr(sparks, "FLASH_DIR", home / ".flash")
    # How many notifications the agent has sent lately.
    monkeypatch.setattr(notify, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(notify, "ENV_PATH", env_file)
    # Settings saved through paths at the moment they are saved
    # (usermodel, sandbox) go to the temp home's file too.
    monkeypatch.setattr(paths, "ENV_PATH", env_file)
    monkeypatch.setenv(notify.LIMIT_SETTING, "")
    monkeypatch.setenv(notify.WINDOW_SETTING, "")
    # The tally of replies, and what tips have been shown.
    monkeypatch.setattr(showcase, "FLASH_DIR", home / ".flash")
    monkeypatch.delenv("SHOW_TIPS", raising=False)
    # The user's email settings, and the password in them.
    monkeypatch.setattr(mail, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(sparks, "_told", set())
    # The web UI's saved hosts, projects, and chats.
    monkeypatch.setattr(workspace, "FLASH_DIR", home / ".flash")
    # What dreams learned overnight, and the ratings kept for them.
    from flash import dreams

    monkeypatch.setattr(dreams, "FLASH_DIR", home / ".flash")
    # Each model call's health, log, cache and traces.
    from flash import routing

    monkeypatch.setattr(routing, "FLASH_DIR", home / ".flash")
    monkeypatch.setattr(routing, "_health", None)
    monkeypatch.setattr(routing, "_small", {})
    monkeypatch.setattr(usermodel, "FLASH_DIR", home / ".flash")
    # Search indexes of folders.
    monkeypatch.setattr(filesearch, "FLASH_DIR", home / ".flash")
    # Progress emails: off, and their log in the temp home.
    monkeypatch.setattr(progress_mail, "FLASH_DIR", home / ".flash")
    for name in [n for n in os.environ if n.startswith("PROGRESS_EMAIL")]:
        monkeypatch.delenv(name)
    # Voice settings and models too: the developer's own picks, loaded
    # from ~/.flash/settings.env when ai was imported, would otherwise decide
    # which model a test expects. And a setting a test saves lands in
    # the temp home, never in the developer's real env file.
    for name in [n for n in os.environ if n.startswith("VOICE_")]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(voice, "MODELS_DIR", home / ".flash" / "models")
    monkeypatch.setattr(ai, "ENV_PATH", env_file)
    # A shift reads autonomous mode from the env file: the temp one.
    monkeypatch.setattr(sparks, "ENV_PATH", env_file)
    # System One too, off and on its default model unless a test says.
    monkeypatch.setattr(systemone, "ENV_PATH", env_file)
    # "Hey Flash" with no page open (VOICE_WAKE_ALWAYS, cleared above).
    monkeypatch.setattr(heyflash, "ENV_PATH", env_file)
    # The call monitor, set from Settings.
    monkeypatch.setattr(calls, "ENV_PATH", env_file)
    # Custom instructions, none unless a test writes some.
    monkeypatch.setattr(instructions, "FLASH_DIR", home / ".flash")
    for name in ("SYSTEM_ONE", "SYSTEM_ONE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    # Browsers are remembered across restarts only where a test says so.
    monkeypatch.delenv("WEB_REMEMBER_BROWSERS", raising=False)
    # Deleted chats' usage is kept unless a test switches it off.
    monkeypatch.delenv("WEB_KEEP_DELETED_USAGE", raising=False)
    # Acting on the computer: off, as it is until the user turns it on.
    monkeypatch.delenv("COMPUTER_ACTIONS", raising=False)
    # Meetings' transcripts, in the temp home.
    monkeypatch.setattr(meeting, "FLASH_DIR", home / ".flash")
    # Waits, likewise, read afresh.
    monkeypatch.setattr(waits, "FLASH_DIR", home / ".flash")
    waits.forget_cache()
    # MCP servers: none but a test's own, and none left running after.
    monkeypatch.setattr(connectors, "FLASH_DIR", home / ".flash")
    connectors.stop_all()
    connectors._begun.clear()
    connectors._starting.clear()
    # A key in the developer's shell would ride on every test's requests.
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    systemone.forget_checks()
    learning.refresh()
    learning.reset()
    yield home
    connectors.stop_all()
    extensions.reload()
    learning.refresh()
    learning.reset()


@pytest.fixture(autouse=True)
def fresh_shift_rounds(monkeypatch):
    """Rounds a test sets for a shift go with it: setting them writes the
    process's environment too."""

    monkeypatch.delenv("SPARK_SHIFT_ROUNDS", raising=False)
    monkeypatch.delenv("SPARK_SHIFT_UNLIMITED", raising=False)
    # Set, not deleted, so whatever a test sets is taken back after it.
    monkeypatch.setenv("SPARK_DEFAULT_MODEL", "")


@pytest.fixture(autouse=True)
def no_spark_keeper(monkeypatch):
    """No test starts the thread that runs sparks' shifts.

    ai.main() and the web server start it, and once running it would
    outlive the test and work on sparks a later test makes. A test runs
    a shift itself, with sparks.shift.
    """

    monkeypatch.setattr(sparks, "start", lambda: None)
    from flash import maintenance

    monkeypatch.setattr(maintenance.Keeper, "start", lambda self: False)
    # Nor does a web session an earlier test made hear its sparks change.
    monkeypatch.setattr(sparks, "_listeners", [])
    yield
    # A test that ran the keeper lets its lock go with it.
    sparks._give_floor()


@pytest.fixture(autouse=True)
def no_login_service(monkeypatch):
    """No test registers a real service or starts a real keeper.

    Every system command keepalive runs goes through _ok, and the one
    process it starts itself through _spawn: both do nothing here. A
    test that wants to see what they were asked to do patches them.
    """

    from flash import keepalive

    monkeypatch.setattr(keepalive, "_ok", lambda args: False)
    monkeypatch.setattr(keepalive, "_spawn", lambda: None)


@pytest.fixture(autouse=True)
def no_leftover_bang_commands(monkeypatch):
    """Each test starts with no `!` commands waiting to be attached."""

    monkeypatch.setattr(tools, "_user_runs", [])


@pytest.fixture(autouse=True)
def no_developer_config(monkeypatch):
    """Tests never inherit confirmation settings from a real profile.

    `flash.ai` calls load_dotenv at import, which puts the developer's
    own settings into os.environ, and any later Config.refresh() copies
    NO_COMMAND_CONFIRMATION from there onto the module global in
    flash.tools. Nothing puts it back, so whether a test that reaches a
    confirmation prompt blocks on stdin came down to whose machine the
    suite was running on. Pinned to the module default here: a test
    that wants autonomous mode, or a background, asks for it.
    """

    monkeypatch.setattr(tools, "NO_COMMAND_CONFIRMATION", False)
    monkeypatch.setattr(tools, "ULTRA_AUTO", False)

    # The same leak reaches every other setting in that file, so the
    # ones that change what a test does are cleared too.
    for name in ("NO_COMMAND_CONFIRMATION", "BACKGROUND", "ULTRA_AUTO",
                 "ULTRA_AUTO_ALLOWED", "COMPUTER_USE",
                 "COMPUTER_USE_MOUSE_STOPS"):
        monkeypatch.delenv(name, raising=False)

    # No test starts a background learning review against a real model
    # by running enough turns; one that wants a review asks for it.
    monkeypatch.setenv("SKILL_REVIEW_AFTER", "0")
    monkeypatch.setenv("MEMORY_REVIEW_EVERY", "0")

    from flash.ai import Config

    monkeypatch.setattr(Config, "background", "")


@pytest.fixture(autouse=True)
def no_leftover_listeners(monkeypatch):
    """Every "Hey Flash" listener a test starts is stopped with it.

    One left running, by a test that failed before it stopped its own or
    that stopped it without waiting, would go on hearing the next test's
    wake word, and answer it in a conversation of its own.
    """

    started = []
    start = heyflash.Listener.start

    def kept(self):
        started.append(self)
        start(self)

    monkeypatch.setattr(heyflash.Listener, "start", kept)
    yield
    for found in started:
        found._stop.set()
        found._changed.set()
    for found in started:
        for thread in (found._thread, found._beats):
            if thread is not None:
                thread.join(timeout=5)


@pytest.fixture(autouse=True)
def no_automatic_local_backups(monkeypatch):
    """Ordinary application tests do not snapshot the developer's profile."""
    from flash import backups

    monkeypatch.setattr(backups, "start", lambda: None)
