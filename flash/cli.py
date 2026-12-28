"""Command-line argument parsing for Flash CLI, and Tab completion of
it in the shell (argcomplete)."""

import argparse
import os
import sys
from typing import Any, Optional

from .version import __version__

EXTENSION_COMMANDS = ("install", "update", "remove", "list")
# Commands of their own, not about extensions.
OTHER_COMMANDS = ("doctor", "completion", "uninstall", "setup", "speech",
                  "remote-agent", "backup")
BACKUP_TARGETS = ("list", "now", "on", "off", "restore", "delete")
SPEECH_TARGETS = (
    "share",
    "serve",
    "code",
    "status",
    "stop",
    "connect",
    "test",
    "disconnect",
    "prepare",
    "add-fallback",
    "fallback-local",
    "fallbacks",
    "remove-fallback",
    "move-fallback",
)
# What `flash setup` sets up: the speech models voice mode downloads on
# first use, Home Assistant, and the programs Flash works with.
SETUP_PROGRAMS = ("ollama", "llama.cpp", "docker")
SETUP_TARGETS = ("models", "home-assistant") + SETUP_PROGRAMS
# The shells `flash completion` writes the hook for.
SHELLS = ("bash", "zsh", "fish", "tcsh", "powershell")
# zsh's completion system, which the hook's compdef needs, started when
# nothing has started it (a .zshrc without oh-my-zsh or the like).
ZSH_COMPLETION_SYSTEM = """\
if ! (( $+functions[compdef] )); then
  autoload -Uz compinit && compinit -i
fi
"""
# Each command as zsh and fish list it beside the word.
COMMANDS_SAID = {
    "install": "install an extension",
    "update": "update an extension, or all of them",
    "remove": "remove an extension",
    "list": "list the installed extensions",
    "doctor": "check that everything Flash needs works",
    "completion": "print what turns on Tab completion",
    "setup": "set up speech models, Home Assistant, Ollama and more",
    "speech": "share or connect remote speech processing",
    "remote-agent": "control authenticated remote agent access",
    "backup": "make, list or restore local Flash backups",
}
# Where an extension to install can come from, offered as it is typed.
SOURCES = ("github@", "git@", "path@")


def _targets(prefix: str, parsed_args: Any, **_kwargs: Any) -> list[str]:
    """What can follow the command, as Tab offers it: the shells for
    completion, installed extensions to update or remove, and where one
    can be installed from."""

    command = getattr(parsed_args, "command", None)
    if command == "completion":
        return [s for s in SHELLS if s.startswith(prefix)]
    if command == "setup":
        return [s for s in SETUP_TARGETS if s.startswith(prefix)]
    if command == "speech":
        return [s for s in SPEECH_TARGETS if s.startswith(prefix)]
    if command == "remote-agent":
        return [s for s in ("status", "off", "inspect", "terminal")
                if s.startswith(prefix)]
    if command == "backup":
        return [s for s in BACKUP_TARGETS if s.startswith(prefix)]
    if command in ("update", "remove"):
        from . import extensions  # only read when it is asked for

        try:
            names = [e.name for e in extensions.installed()]
        except (OSError, ValueError):
            names = []
        return [n for n in names if n.startswith(prefix)]
    if command == "install":
        if prefix.startswith("path@"):
            # The folder typed so far ("", "/", "~/code/"), and the start
            # of the name in it.
            head, slash, start = prefix[5:].rpartition("/")
            folder = head + slash
            base = os.path.expanduser(folder) if folder else "."
            try:
                found = sorted(os.listdir(base))
            except OSError:
                return []
            return [
                f"path@{folder}{name}"
                + ("/" if os.path.isdir(os.path.join(base, name)) else "")
                for name in found
                if name.startswith(start)
                and (start.startswith(".") or not name.startswith("."))
            ]
        return [s for s in SOURCES if s.startswith(prefix)]
    return []


def _commands(prefix: str, **_kwargs: Any) -> dict[str, str]:
    """The commands, each with a few words on what it does."""

    return {name: said for name, said in COMMANDS_SAID.items()
            if name.startswith(prefix)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flash",
        description="FLASH (Fast Local Agent SHell) CLI",
    )
    parser.add_argument(
        "-V", "--version",
        action="version",
        version=f"Flash CLI v{__version__}",
    )
    command = parser.add_argument(
        "command",
        nargs="?",
        choices=EXTENSION_COMMANDS + OTHER_COMMANDS,
        help=(
            "extensions: install SOURCE (github@owner/repo, "
            "github@owner/repo#branch, git@<repository URL>, or "
            "path@/some/folder for one on disk), update [NAME] (pull it "
            "again from where it came from; all of them with no NAME), "
            "remove NAME, or list; "
            "doctor checks that everything Flash needs works; "
            "completion [SHELL] prints what turns on Tab completion for "
            "flash in your shell (bash by default); "
            "uninstall takes Flash off this machine; "
            "setup models downloads the speech models voice mode uses, "
            "setup home-assistant finds, installs (with --here) and "
            "connects Home Assistant, and setup ollama, llama.cpp or "
            "docker installs it (with --remove, takes it away); "
            "speech share starts a private speech "
            "worker, and speech connect pairs another Flash; "
            "remote-agent [status|off|inspect|terminal] controls access "
            "by agents on authenticated Flash computers; "
            "backup now makes a private local snapshot, backup list shows "
            "saved snapshots, backup on/off controls daily backups, and "
            "backup restore/delete --snapshot NAME manages one"
        ),
    )
    command.completer = _commands  # type: ignore[attr-defined]
    target = parser.add_argument(
        "target",
        nargs="?",
        help="what to install, update or remove; with completion, the "
             "shell",
    )
    target.completer = _targets  # type: ignore[attr-defined]
    parser.add_argument("--snapshot", help="with backup restore or delete, "
                        "the name shown by backup list")
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="answer yes to confirmation prompts, including --update "
             "and extension installation",
    )
    parser.add_argument(
        "--purge",
        action="store_true",
        help="with uninstall, also delete your chats, memories and "
             "settings in ~/.flash without asking; with setup --remove, "
             "also delete downloaded models or Docker's containers, "
             "images and volumes",
    )
    parser.add_argument(
        "--keep-data",
        action="store_true",
        help="with uninstall, keep ~/.flash without asking",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="with doctor, run the commands that fix what it found",
    )
    parser.add_argument(
        "--here",
        action="store_true",
        help="with setup home-assistant, install Home Assistant on this "
             "computer (in Docker) when none answers, without asking",
    )
    parser.add_argument(
        "--remove",
        action="store_true",
        help="with setup ollama, llama.cpp or docker, remove it from this "
             "computer instead",
    )
    parser.add_argument(
        "--no-account",
        action="store_true",
        help="with setup home-assistant, stop once it runs, leaving its "
             "account for Flash's Settings",
    )
    parser.add_argument(
        "--uri",
        metavar="URL",
        help="a flash://?prompt=... URL to open in a new session",
    )
    parser.add_argument(
        "--register-url-scheme",
        action="store_true",
        help="register this machine's handler for flash:// URLs",
    )
    parser.add_argument(
        "--unregister-url-scheme",
        action="store_true",
        help="remove this machine's handler for flash:// URLs",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="check for a newer Flash version and update if one exists",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help=(
            "with --update, update to the dev branch (changes before a "
            "release), and keep updating from it"
        ),
    )
    parser.add_argument(
        "--branch",
        metavar="BRANCH",
        help=(
            "with --update, update to any branch Flash's repository has, "
            "and keep updating from it"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "with --update, reinstall even if already on the latest "
            "version, without asking for confirmation"
        ),
    )

    parser.add_argument(
        "--web",
        action="store_true",
        help="open Flash in your browser instead of the terminal",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="start Flash's server in the background without opening "
             "a window (new)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="with --web or --run, the port to serve on (default 7433)",
    )
    parser.add_argument(
        "--lan",
        action="store_true",
        help=(
            "with --web or --run, let other devices on your network open it; "
            "use --url to see the phone QR code"
        ),
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="with --web, serve in the foreground without opening a browser "
             "(deprecated; use --run for background hosting)",
    )

    parser.add_argument(
        "--stop",
        action="store_true",
        help="stop the Flash web UI running on this computer",
    )
    parser.add_argument(
        "--url",
        action="store_true",
        # Not args.url: that is the flash:// link --uri gives (below), and
        # sharing it made every link print these instead of opening Flash.
        dest="links",
        help="print the running web UI's links, with a QR code for a phone",
    )

    parser.add_argument(
        "--shortcut",
        nargs="?",
        const="add",
        choices=("add", "remove"),
        help=(
            "add a Flash shortcut that opens the web UI in your browser "
            "(the Start menu, ~/Applications, or the applications menu), "
            "or remove it"
        ),
    )

    parser.add_argument(
        "--import-memories",
        metavar="FILE",
        help=(
            "save the facts in FILE to your memory, and exit: another "
            "assistant's export, one fact a line, or JSON (a list, or "
            '{"memories": [...]}). - reads standard input. Facts already '
            "saved are skipped"
        ),
    )

    parser.add_argument(
        "--import",
        dest="bring_over",
        metavar="PATH",
        nargs="?",
        const="",
        help=(
            "bring over what another agent kept, and exit: chats, projects "
            "and their files, memories, custom instructions, skills, "
            "characters, saved prompts, scheduled tasks and tool servers, "
            "from an app's data export (a .zip or its folder), an agent's "
            "own folder, a saved session or Flash's import bundle. With no "
            "PATH, lists the agents' folders found on this computer"
        ),
    )

    parser.add_argument(
        "--only",
        metavar="KINDS",
        help=(
            "with --import, bring over only these, comma separated: "
            "memories, instructions, chats, projects, skills, tasks, "
            "connectors, rules (commands it could run without asking, "
            "left out unless named), or all"
        ),
    )

    parser.add_argument(
        "--memory-prompt",
        action="store_true",
        help=(
            "print the prompt that has another assistant export what it "
            "knows about you, for --import-memories, and exit"
        ),
    )

    parser.add_argument(
        "--sparks",
        action="store_true",
        help=(
            "keep sparks working with no terminal or browser open; what "
            "/sparks always on starts at login"
        ),
    )

    parser.add_argument(
        "--listen",
        action="store_true",
        help=(
            'listen for "Hey Flash" with Flash closed; what its '
            "background service, in the web UI's voice settings, starts "
            "at login"
        ),
    )

    parser.add_argument(
        "--network", choices=("auto", "tailscale", "lan"),
        help="with speech share or serve, choose the private network "
             "(auto prefers Tailscale)",
    )
    parser.add_argument(
        "--speech-mode",
        choices=("both", "stt", "tts"),
        help="with speech connect, test or add-fallback, choose listening, "
             "speaking, "
        "or both (default both)",
    )

    parser.add_argument("--fallback-index", type=int,
                        help="1-based position from flash speech fallbacks")
    parser.add_argument("--direction", choices=("up", "down"),
                        help="with speech move-fallback, move up or down")

    return parser


def complete() -> None:
    """Answer the shell's Tab, when it is asking (argcomplete sets
    _ARGCOMPLETE), and exit; else return. Kept apart from the rest of
    Flash, so a Tab never waits on it loading."""

    if "_ARGCOMPLETE" not in os.environ:
        return
    try:
        import argcomplete
    except ImportError:
        # Never installed: nothing to offer, and a Tab never installs.
        sys.exit(0)
    try:
        argcomplete.autocomplete(build_parser(),
                                 always_complete_options=False)
    except Exception:  # an argcomplete too old for this Python
        # No offers, and no traceback in the middle of what is typed,
        # unless argcomplete's own debugging is on.
        if os.environ.get("_ARC_DEBUG"):
            raise
        sys.exit(0)
    sys.exit(0)


def completion_script(shell: str = "") -> str:
    """What turns Tab completion on for flash in SHELL, to eval or
    source."""

    shell = (shell or "bash").strip().lower()
    if shell not in SHELLS:
        raise SystemExit(
            f"flash completion: no completion for {shell!r}. One of: "
            + ", ".join(SHELLS) + ".")
    try:
        import argcomplete
    except ImportError:
        raise SystemExit(
            "flash completion needs the argcomplete package: "
            f"{sys.executable} -m pip install argcomplete") from None
    # Text for the user's shell to read; nothing is run here.
    script = argcomplete.shellcode(["flash"], shell=shell)  # nosec B604
    if shell == "zsh":
        # Its hook needs zsh's completion system, which a .zshrc with no
        # framework never starts: started here when it is not running.
        script = ZSH_COMPLETION_SYSTEM + script
    return script


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # A link from a handler registered before --uri: still a link.
    if argv and argv[0].lower().startswith("flash:"):
        argv = ["--uri", *argv]
    args = parser.parse_args(argv)
    if args.command in ("install", "remove") and not args.target:
        parser.error(f"flash {args.command} needs "
                     + ("a source, like github@owner/repo"
                        if args.command == "install" else "a name"))
    if args.command == "setup" and args.target not in SETUP_TARGETS:
        parser.error("flash setup needs one of: " + ", ".join(SETUP_TARGETS))
    if args.command == "speech" and args.target not in SPEECH_TARGETS:
        parser.error("flash speech needs one of: " + ", ".join(SPEECH_TARGETS))
    if args.network and (args.command != "speech" or
                         args.target not in ("share", "serve")):
        parser.error("--network goes with speech share or speech serve")
    if args.speech_mode and (
        args.command != "speech"
        or args.target
        not in ("connect", "test", "add-fallback", "fallback-local")
    ):
        parser.error(
            "--speech-mode goes with speech connect, test or fallback setup"
        )
    edit = args.command == "speech" and args.target in (
        "remove-fallback",
        "move-fallback",
    )
    if edit != (args.fallback_index is not None) or (
        edit and args.fallback_index < 1
    ):
        parser.error(
            "Specify --fallback-index (1 or higher) with speech "
            "remove-fallback or move-fallback"
        )
    if bool(args.direction) != (
        args.command == "speech" and args.target == "move-fallback"
    ):
        parser.error(
            "Specify --direction up or down with speech move-fallback"
        )
    if args.command == "remote-agent" and args.target not in (
            None, "status", "off", "inspect", "terminal"):
        parser.error("flash remote-agent needs status, off, inspect "
                     "or terminal")
    if args.command == "backup" and args.target and \
            args.target not in BACKUP_TARGETS:
        parser.error("flash backup needs one of: " + ", ".join(BACKUP_TARGETS))
    if bool(args.snapshot) != (args.command == "backup" and args.target in
                               ("restore", "delete")):
        parser.error("--snapshot goes with backup restore or backup delete")
    if args.target and args.command not in ("install", "update", "remove",
                                            "completion", "setup", "speech",
                                            "backup", "remote-agent"):
        parser.error(f"unexpected {args.target!r}")
    if (args.here or args.no_account) and args.command != "setup":
        parser.error("--here and --no-account go with setup home-assistant")
    if args.remove and (args.command != "setup"
                        or args.target not in SETUP_PROGRAMS):
        parser.error("--remove goes with setup "
                     + ", ".join(SETUP_PROGRAMS))
    # What the rest of Flash reads.
    args.extension_install = args.target if args.command == "install" \
        else None
    args.extension_remove = args.target if args.command == "remove" \
        else None
    args.extension_list = args.command == "list"
    # "" for every extension.
    args.extension_update = (args.target or "") \
        if args.command == "update" else None
    args.url = args.uri
    if (args.purge or args.keep_data) and args.command != "uninstall" \
            and not (args.purge and args.remove):
        parser.error("--purge and --keep-data go with uninstall")
    if args.purge and args.keep_data:
        parser.error("--purge or --keep-data, not both")
    if args.force and not args.update:
        parser.error("--force can only be used with --update")
    if args.no_open and not args.web:
        parser.error("--no-open goes with --web; use --run for "
                     "background hosting")
    if (args.port is not None or args.lan) and not (args.web or args.run):
        parser.error("--port and --lan go with --web or --run")
    if args.run:
        if (args.web or args.command or args.uri or args.stop or args.links
                or args.update or args.sparks or args.listen or args.shortcut
                or args.register_url_scheme or args.unregister_url_scheme
                or args.memory_prompt or args.import_memories
                or args.bring_over is not None):
            parser.error("--run starts the background host on its own; "
                         "combine it only with --port or --lan")
        if args.port is not None and not 1 <= args.port <= 65535:
            parser.error("--run requires a port from 1 to 65535")

    return args
