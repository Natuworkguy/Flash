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
                  "remote-agent", "backup", "auto-update")
BACKUP_TARGETS = ("list", "now", "on", "off", "restore", "delete")
REMOTE_AGENT_TARGETS = ("status", "off", "inspect", "terminal")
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
    "uninstall": "uninstall Flash from this computer",
    "completion": "print what turns on Tab completion",
    "setup": "set up speech models, Home Assistant, Ollama and more",
    "speech": "share or connect remote speech processing",
    "remote-agent": "control authenticated remote agent access",
    "backup": "make, list or restore local Flash backups",
    "auto-update": "automatically install updates when the host is idle",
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
    if command == "auto-update":
        return [s for s in ("status", "on", "off") if s.startswith(prefix)]
    if command == "remote-agent":
        return [s for s in REMOTE_AGENT_TARGETS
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


_COMMAND_USAGE = {
    "install": "install SOURCE",
    "update": "update [NAME]",
    "remove": "remove NAME",
    "completion": "completion [SHELL]",
    "setup": "setup TARGET",
    "speech": "speech ACTION",
    "remote-agent": "remote-agent [ACTION]",
    "backup": "backup [ACTION]",
    "auto-update": "auto-update [ACTION]",
}


def _command_help() -> str:
    """A legible index instead of an argparse choice list in the usage."""
    commands = EXTENSION_COMMANDS + OTHER_COMMANDS
    lines = ["Commands (instead of the default interactive session):"]
    for name in commands:
        usage = _COMMAND_USAGE.get(name, name)
        said = COMMANDS_SAID.get(name, "")
        lines.append(f"  {usage:<24} {said}")
    return "\n".join(lines)


def _examples() -> str:
    lines = [
        "Examples:",
        "  flash --web                        Open the web interface",
        "  flash --run --lan                  Host Flash on a trusted network",
        "  flash --update --dev -y             Install the latest dev build",
        "  flash install github@owner/repo     Install an extension",
        "  flash remote-agent --help           Remote access help",
        "",
        "setup targets: " + ", ".join(SETUP_TARGETS),
        "Extension sources: github@owner/repo, github@owner/repo#branch,",
        "                   git@URL, path@FOLDER",
        "Backup actions: " + ", ".join(BACKUP_TARGETS),
        "Automatic update actions: status, on, off",
    ]
    return "\n".join(lines)


def build_remote_agent_parser() -> argparse.ArgumentParser:
    """Only the remote agent access command's options and help."""
    parser = argparse.ArgumentParser(
        prog="flash remote-agent",
        usage="%(prog)s [status|off|inspect|terminal]",
        description=(
            "Choose whether an authenticated Flash owner can give a remote "
            "agent temporary access to this computer."),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Actions:\n"
            "  status    Show the current setting (default).\n"
            "  off       Revoke all grants and disable remote access.\n"
            "  inspect   Permit read-only inspection in the granted folder.\n"
            "  terminal  Permit shell commands and file tools.\n\n"
            "Enable access on the destination; then run Flash with\n"
            "  flash --run --lan\n"
            "on a trusted private network and sign in from Flash servers.\n"
            "Enabling access always asks you to confirm. Existing command\n"
            "approvals and sandbox settings still apply."),
    )
    parser.add_argument(
        "target", nargs="?", choices=REMOTE_AGENT_TARGETS, default="status",
        metavar="ACTION", help="access level or status")
    # A previously accepted global switch does not bypass the explicit
    # opt-in to giving another machine shell authority.
    parser.add_argument("-y", "--yes", action="store_true",
                        help=argparse.SUPPRESS)
    parser.add_argument("-V", "--version", action="version",
                        version=f"Flash CLI v{__version__}")
    return parser


def remote_agent_invocation(argv: list[str]) -> Optional[list[str]]:
    """Recognize this command even when the legacy -y precedes it."""
    prefix = []
    while argv and argv[0] in ("-y", "--yes"):
        prefix.append(argv[0])
        argv = argv[1:]
    if argv[:1] == ["remote-agent"]:
        return prefix + argv[1:]
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flash",
        usage="%(prog)s [COMMAND [TARGET]] [OPTIONS]",
        description=("Flash - a local-first AI assistant for your terminal, "
                     "computer and connected devices.\n\n" + _command_help()),
        epilog=_examples(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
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
        metavar="COMMAND",
        help="command to run; see the command index above",
    )
    command.completer = _commands  # type: ignore[attr-defined]
    target = parser.add_argument(
        "target",
        nargs="?",
        metavar="TARGET",
        help="action, name, source or path for the selected command",
    )
    target.completer = _targets  # type: ignore[attr-defined]
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="answer yes to confirmation prompts, including --update "
             "and extension installation",
    )
    hosting = parser.add_argument_group("Start Flash and connect devices")
    maintenance = parser.add_argument_group("Updates, setup and maintenance")
    imports = parser.add_argument_group("Import and memory")
    background = parser.add_argument_group("Background services")
    speech = parser.add_argument_group("Remote speech")
    backups = parser.add_argument_group("Backups")
    backups.add_argument("--snapshot",
                         help="name shown by backup list (restore or delete)")
    maintenance.add_argument(
        "--purge",
        action="store_true",
        help="uninstall including saved data, or remove setup downloads "
             "and containers (destructive)",
    )
    maintenance.add_argument(
        "--keep-data",
        action="store_true",
        help="with uninstall, keep your chats, memories and settings",
    )
    maintenance.add_argument(
        "--fix",
        action="store_true",
        help="with doctor, run the commands that fix what it found",
    )
    maintenance.add_argument(
        "--here",
        action="store_true",
        help="with setup home-assistant, install it here if not running",
    )
    maintenance.add_argument(
        "--remove",
        action="store_true",
        help="with setup ollama, llama.cpp or docker, remove it from this "
             "computer instead",
    )
    maintenance.add_argument(
        "--no-account",
        action="store_true",
        help="with setup home-assistant, stop once it runs, leaving its "
             "account for Flash's Settings",
    )
    hosting.add_argument(
        "--uri",
        metavar="URL",
        help="a flash://?prompt=... URL to open in a new session",
    )
    hosting.add_argument(
        "--register-url-scheme",
        action="store_true",
        help="register this machine's handler for flash:// URLs",
    )
    hosting.add_argument(
        "--unregister-url-scheme",
        action="store_true",
        help="remove this machine's handler for flash:// URLs",
    )
    maintenance.add_argument(
        "--update",
        action="store_true",
        help="check for a newer Flash version and update if one exists",
    )
    maintenance.add_argument(
        "--dev",
        action="store_true",
        help="with --update, shorthand for --branch dev",
    )
    maintenance.add_argument(
        "--branch",
        metavar="BRANCH",
        help=(
            "with --update, update to any branch Flash's repository has, "
            "and keep updating from it"
        ),
    )
    maintenance.add_argument(
        "--force",
        action="store_true",
        help=(
            "with --update, reinstall even if already on the latest "
            "version, without asking for confirmation"
        ),
    )

    hosting.add_argument(
        "--web",
        action="store_true",
        help="open Flash in your browser instead of the terminal",
    )
    hosting.add_argument(
        "--run",
        action="store_true",
        help="start Flash in the background without opening a window",
    )
    hosting.add_argument(
        "--port",
        type=int,
        default=None,
        help="with --web or --run, the port to serve on (default 7433)",
    )
    hosting.add_argument(
        "--lan",
        action="store_true",
        help=(
            "with --web or --run, let other devices on your network open it; "
            "use --url to see the phone QR code"
        ),
    )
    hosting.add_argument(
        "--no-open",
        action="store_true",
        help="with --web, serve in the foreground without opening a browser "
             "(deprecated; use --run for background hosting)",
    )

    hosting.add_argument(
        "--stop",
        action="store_true",
        help="stop the Flash web UI running on this computer",
    )
    hosting.add_argument(
        "--url",
        action="store_true",
        # Not args.url: that is the flash:// link --uri gives (below), and
        # sharing it made every link print these instead of opening Flash.
        dest="links",
        help="print the running web UI's links, with a QR code for a phone",
    )

    hosting.add_argument(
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

    imports.add_argument(
        "--import-memories",
        metavar="FILE",
        help=(
            "save the facts in FILE to your memory, and exit: another "
            "assistant's export, one fact a line, or JSON (a list, or "
            '{"memories": [...]}). - reads standard input. Facts already '
            "saved are skipped"
        ),
    )

    imports.add_argument(
        "--import",
        dest="bring_over",
        metavar="PATH",
        nargs="?",
        const="",
        help="import chats, projects, memory and settings from another "
             "assistant's export or folder; omit PATH to list local sources",
    )

    imports.add_argument(
        "--only",
        metavar="KINDS",
        help=(
            "with --import, bring over only these, comma separated: "
            "memories, instructions, chats, projects, skills, tasks, "
            "connectors, rules (commands it could run without asking, "
            "left out unless named), or all"
        ),
    )

    imports.add_argument(
        "--memory-prompt",
        action="store_true",
        help=(
            "print the prompt that has another assistant export what it "
            "knows about you, for --import-memories, and exit"
        ),
    )

    background.add_argument(
        "--sparks",
        action="store_true",
        help=(
            "keep sparks working with no terminal or browser open; what "
            "/sparks always on starts at login"
        ),
    )

    background.add_argument(
        "--listen",
        action="store_true",
        help=(
            'listen for "Hey Flash" with Flash closed; what its '
            "background service, in the web UI's voice settings, starts "
            "at login"
        ),
    )

    speech.add_argument(
        "--network", choices=("auto", "tailscale", "lan"),
        help="with speech share or serve, choose the private network "
             "(auto prefers Tailscale)",
    )
    speech.add_argument(
        "--speech-mode",
        choices=("both", "stt", "tts"),
        help="with speech connect, test or add-fallback, choose listening, "
             "speaking, "
        "or both (default both)",
    )

    speech.add_argument("--fallback-index", type=int,
                        help="1-based position from flash speech fallbacks")
    speech.add_argument("--direction", choices=("up", "down"),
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
    # An explicit branch still wins, independent of flag order.
    if args.dev and args.branch is None:
        args.branch = "dev"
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
    if (args.command == "remote-agent" and args.target is not None
            and args.target not in REMOTE_AGENT_TARGETS):
        parser.error("flash remote-agent needs status, off, inspect "
                     "or terminal")
    if args.command == "backup" and args.target and \
            args.target not in BACKUP_TARGETS:
        parser.error("flash backup needs one of: " + ", ".join(BACKUP_TARGETS))
    if bool(args.snapshot) != (args.command == "backup" and args.target in
                               ("restore", "delete")):
        parser.error("--snapshot goes with backup restore or backup delete")
    if args.command == "auto-update" and args.target not in (
        None, "on", "off", "status"
    ):
        parser.error("flash auto-update needs on, off or status")
    if args.target and args.command not in ("install", "update", "remove",
                                            "completion", "setup", "speech",
                                            "backup", "remote-agent",
                                            "auto-update"):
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
