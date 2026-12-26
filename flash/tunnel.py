"""A tunnel: Flash's web UI on a public https address, through a service
that forwards it to this computer, to open from anywhere.

Each service is a program Flash starts and stops (cloudflared, ssh,
tailscale, ngrok, or one an extension adds), told to forward to the web
server on this machine, and the public address is read from what it
prints. Flash then answers
requests to that address too, as well as to this machine's own names.

This puts Flash on the internet. Anyone with the link, token and all,
can use it as the user, and Flash can run commands, change files and
send messages: the link is as good as the user's password. Off until
turned on, and never turned on by itself: it stops when Flash stops.
"""

import atexit
import json
import os
import re
import shutil
import subprocess  # nosec B404
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse


@dataclass(frozen=True)
class Service:
    """A tunnel service: what it is called, the program it needs, how it
    is started (with {port}), how its public address looks, and, when it
    says the address before it can be reached, what it says once it can."""

    name: str
    title: str
    about: str
    program: str
    argv: tuple
    address: str
    install: str
    ready: str = ""
    # The extension that adds it, "" for a built-in one.
    extension: str = ""


BUILT_IN = {
    service.name: service for service in (
        Service(
            "cloudflare", "Cloudflare quick tunnel",
            "Free, with no account. A new random address each time.",
            "cloudflared",
            ("cloudflared", "tunnel", "--no-autoupdate", "--url",
             "http://127.0.0.1:{port}"),
            # Not its API's own address, which a failure names.
            r"https://(?!api\.)[-a-z0-9]+\.trycloudflare\.com",
            "brew install cloudflared, or see "
            "developers.cloudflare.com/cloudflare-one/connections/"
            "connect-networks/downloads",
            # The address comes first, the connection to the edge after.
            r"Registered tunnel connection",
        ),
        Service(
            "localhost.run", "localhost.run",
            "Free, with nothing to install: it goes over ssh. A new "
            "random address each time.",
            "ssh",
            ("ssh", "-T", "-o", "StrictHostKeyChecking=accept-new",
             "-o", "ServerAliveInterval=30", "-o", "ExitOnForwardFailure=yes",
             "-R", "80:127.0.0.1:{port}", "nokey@localhost.run"),
            r"https://[-a-z0-9]+\.lhr\.life",
            "ssh comes with macOS and Linux, and with Windows 10 and later",
        ),
        Service(
            "tailscale", "Tailscale Funnel",
            "Your own tailnet's address, the same each time. Needs "
            "Tailscale signed in, with Funnel allowed for the tailnet.",
            "tailscale",
            ("tailscale", "funnel", "{port}"),
            r"https://[-a-z0-9.]+\.ts\.net(?::(?:443|8443|10000))?(?![:0-9])",
            "tailscale.com/download",
        ),
        Service(
            "ngrok", "ngrok",
            "Needs an ngrok account, with its authtoken added "
            "(ngrok config add-authtoken).",
            "ngrok",
            ("ngrok", "http", "127.0.0.1:{port}", "--log", "stdout"),
            r"https://[-a-z0-9.]+\.ngrok(?:-free)?\.(?:app|dev|io)",
            "ngrok.com/download",
        ),
    )
}
# The name the built-ins have always been read by.
SERVICES = BUILT_IN


def all_services() -> dict[str, Service]:
    """The built-in services, then each one an extension adds, the
    built-ins keeping their names."""

    from . import extensions  # deferred: extensions reads this module

    found = dict(BUILT_IN)
    for extension, added in extensions.tunnel_services():
        if added.name in found:
            continue
        found[added.name] = Service(
            added.name, added.title, added.about, added.run[0],
            tuple(added.run), added.address, added.install, added.ready,
            extension=extension.name,
        )
    return found


def find(name: str) -> Optional[Service]:
    return all_services().get(str(name or "").strip().lower())


def _program(service: Service) -> Optional[str]:
    """Where SERVICE's program is, or None when it is not there."""

    if not service.extension:
        return shutil.which(service.program)
    from . import extensions

    added = extensions.find(service.extension)
    if added is None:
        return None
    program = extensions.argv(added, [service.program])[0]
    if os.path.isabs(program):
        return program if os.path.isfile(program) else None
    return shutil.which(program)


def _environment(service: Service) -> Optional[dict]:
    """What SERVICE's program runs with: an extension's settings too."""

    if not service.extension:
        return None
    from . import extensions

    added = extensions.find(service.extension)
    return extensions.environment(added) if added else None


# How long a service has to say its address before it is given up on. A
# free service can take over a minute to hand one out when it is busy.
START_SECONDS = 90.0
# How long Flash keeps trying to reach itself through a new address, and
# how long it lets the name settle first: a brand new name asked for too
# soon can be remembered as not existing.
CHECK_SECONDS = 40.0
SETTLE_SECONDS = 3.0
# What a tunnel that stopped is remembered as having said, for the why.
SAID_LINES = 40

OFF = "off"
STARTING = "starting"
ON = "on"
FAILED = "failed"


# What a service's own words mean, for a person: (words in its log,
# what to tell them), first match wins.
_PLAIN = (
    (("no such host", "dial tcp", "network is unreachable",
      "connection refused", "timeout", "i/o timeout", "tls handshake"),
     " The computer couldn't reach the tunnel service. Check that it's"
     " online, then try again."),
    (("429", "too many requests", "rate limit"),
     " The tunnel service is busy and turned the request away. Wait a"
     " minute, then try again."),
    (("login", "log in", "sign in", "authenticate", "authtoken",
      "unauthorized", "credentials"),
     " The tunnel program needs you to sign in to it on the computer"
     " first."),
    (("requesting new quick tunnel", "requesting", "waiting", "starting"),
     " The tunnel service was still handing out an address. It can be"
     " slow; try again in a minute."),
    (("foreground listener already exists",
      "background listener already exists", "port is already in use"),
     " Tailscale already has a listener on this port."),
    (("address already in use", "bind"),
     " Something else on the computer is using what the tunnel needs."),
)


def plain_why(said: list) -> str:
    """A sentence on why a tunnel did not come up, from what its program
    said last; "" when nothing it said is understood."""

    for line in reversed(said[-6:]):
        low = str(line).lower()
        for marks, words in _PLAIN:
            if any(mark in low for mark in marks):
                return words
    return ""


class TunnelError(Exception):
    """A tunnel that could not be started, and why."""


def services() -> list[dict]:
    """Every service, for the picker: whether its program is here, and
    the extension that adds it."""

    return [
        {"name": s.name, "title": s.title, "about": s.about,
         "installed": _program(s) is not None,
         "install": s.install, "extension": s.extension}
        for s in all_services().values()
    ]


def funnel_enabled(config: dict, url: str,
                   local_port: Optional[int] = None) -> bool:
    """A Serve listener is not a public Funnel. Tailscale's status JSON
    has AllowFunnel flags keyed by host:port, including foreground sessions.
    A false flag, absent endpoint or unrelated Funnel must not count.
    """
    try:
        parsed = urlparse(url)
        endpoint = f"{parsed.hostname}:{parsed.port or 443}".lower()
    except ValueError:
        return False
    if not isinstance(config, dict):
        return False
    flags = config.get("AllowFunnel") or {}
    if isinstance(flags, dict) and any(
            str(key).lower() == endpoint and value is True
            for key, value in flags.items()):
        if local_port is None:
            return True
        # Legacy "funnel on" can set just AllowFunnel, with no proxy.
        # Confirm the same config actually forwards the root to Flash.
        web = config.get("Web") or {}
        for key, value in web.items() if isinstance(web, dict) else ():
            if str(key).lower() != endpoint or not isinstance(value, dict):
                continue
            handlers = value.get("Handlers") or {}
            root = handlers.get("/") if isinstance(handlers, dict) else None
            proxy = root.get("Proxy") if isinstance(root, dict) else None
            if isinstance(proxy, str) and proxy.rstrip("/") in (
                    f"http://127.0.0.1:{local_port}",
                    f"http://localhost:{local_port}"):
                return True
    foreground = config.get("Foreground") or {}
    return isinstance(foreground, dict) and any(
        funnel_enabled(child, url, local_port)
        for child in foreground.values())


# Tailscale permits public HTTPS on just these ports. Keep the command in
# the foreground so Flash can stop its own tunnel when it closes.
FUNNEL_PORTS = (443, 8443, 10000)


def _funnel_config(program: str) -> Optional[dict]:
    """Read the daemon's config, including foreground sessions."""
    try:
        result = subprocess.run(  # nosec B603 -- fixed status command
            [program, "funnel", "status", "--json"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5, check=False)
        if result.returncode:
            return None
        raw = result.stdout.strip()
        if raw == "No serve config":
            return {}
        config = json.loads(raw)
        if config is None:
            return {}
        return config if isinstance(config, dict) else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _occupied_funnel_ports(config: dict) -> set[int]:
    """Do not turn another Serve/Funnel listener into our own public route."""
    ports = set()
    for key in ("TCP", "Web", "AllowFunnel"):
        entries = config.get(key)
        if not isinstance(entries, dict):
            continue
        for endpoint in entries:
            try:
                ports.add(int(str(endpoint).rsplit(":", 1)[-1]))
            except ValueError:
                pass
    foreground = config.get("Foreground")
    if isinstance(foreground, dict):
        for child in foreground.values():
            if isinstance(child, dict):
                ports.update(_occupied_funnel_ports(child))
    return ports


def _funnel_check(program: str, url: str,
                  local_port: Optional[int] = None) -> str:
    """Read the daemon's actual Funnel flag; a local nonce probe alone
    might go through a private Serve route on this host's tailnet.
    """
    config = _funnel_config(program)
    if config is None:
        return "Tailscale Funnel status could not be checked."
    if not funnel_enabled(config, url, local_port):
        return ("Tailscale only has a private Serve route, "
                "not an active public Funnel.")
    return ""


class Tunnel:
    """The one tunnel a web UI has: started, watched, stopped."""

    def __init__(self) -> None:
        self.state = OFF
        self.verified = False
        self.service = ""
        self.url = ""
        self.why = ""
        self.since = 0.0
        self._process: Optional[subprocess.Popen] = None
        self._said: list[str] = []
        self._lock = threading.Lock()
        self._generation = 0
        self._found = threading.Event()
        # Never left running after Flash: its program would go on putting
        # this computer on the internet with nothing to stop it.
        atexit.register(self.stop)

    @property
    def host(self) -> str:
        """The public name requests come in under, while it is on."""

        if self.state != ON:
            return ""
        return urlparse(self.url).netloc.lower()

    def status(self) -> dict:
        return {
            "state": (STARTING if self.state == ON and not self.verified
                      else self.state),
            "service": self.service, "url": self.url if self.verified else "",
            "why": self.why, "since": self.since,
        }

    def start(self, name: str, port: int, wait: float = START_SECONDS,
              check: Optional[Callable[[str], str]] = None) -> dict:
        """Start the tunnel through service NAME to PORT, and wait for its
        public address. CHECK, given the address, says why Flash cannot
        be reached through it, or "" once it can: it is on only then.
        Raises TunnelError when it cannot be had."""

        service = find(name)
        if service is None:
            raise TunnelError(
                f"No tunnel service called {name!r}. One of: "
                + ", ".join(all_services()) + "."
            )
        program = _program(service)
        if program is None:
            raise TunnelError(
                f"{service.title} needs {service.program}, which is not "
                "installed" + (f": {service.install}." if service.install
                               else ".")
            )
        generation = self._stop()
        if service.name != "tailscale":
            return self._start_once(service, program, port, wait, check,
                                    generation)

        config = _funnel_config(program)
        if config is None:
            self._fail(generation,
                       "Could not read Tailscale's tunnel status. "
                       "Make sure Tailscale is running and signed in.")
        busy = _occupied_funnel_ports(config)
        for public_port in FUNNEL_PORTS:
            if public_port in busy:
                continue
            try:
                return self._start_once(service, program, port, wait, check,
                                        generation, public_port)
            except TunnelError:
                # The daemon can have a foreground listener even if the
                # initial status showed nothing (or one started meanwhile).
                # Retry ONLY an explicit listener conflict, not auth errors.
                if (generation != self._generation or self.state != FAILED
                        or not any(
                        "listener already exists for port" in line.lower()
                        for line in self._said)):
                    raise
        self._fail(generation,
                   "Tailscale's public HTTPS ports (443, 8443 and 10000) "
                   "are already in use. Stop an existing listener and "
                   "try again; Flash has left it unchanged.")

    def _start_once(self, service: Service, program: str, port: int,
                    wait: float, check: Optional[Callable[[str], str]],
                    generation: int, public_port: int = 443) -> dict:
        # Only {port} is filled in: an extension's arguments may have
        # braces of their own.
        rest = list(service.argv[1:])
        if service.extension:
            from . import extensions

            added = extensions.find(service.extension)
            # Its own files, ./ in the manifest, are inside it.
            rest = extensions.argv(added, ["", *rest])[1:] if added \
                else rest
        argv = [program, *(str(a).replace("{port}", str(int(port)))
                           for a in rest)]
        if service.name == "tailscale":
            argv = [program, "funnel", f"--https={public_port}",
                    f"http://127.0.0.1:{int(port)}"]
        with self._lock:
            if generation != self._generation:
                raise TunnelError("The tunnel was stopped.")
            self.state, self.service, self.url, self.why = (
                STARTING, service.name, "", "")
            self._said = []
            self._found = threading.Event()
            found = self._found
            try:
                # A fixed program, never through a shell; the port is a
                # number.
                self._process = subprocess.Popen(  # nosec B603
                    argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                    errors="replace", bufsize=1,
                    env=_environment(service),
                )
                process = self._process
            except OSError as exc:
                self.state, self.why = FAILED, str(exc)
                raise TunnelError(
                    f"{service.program} could not start: {exc}"
                ) from None
        threading.Thread(
            target=self._read, args=(process, service, public_port),
            daemon=True,
        ).start()
        if (not found.wait(wait) or self.state != ON
                or generation != self._generation):
            why = self.why or (
                f"{service.title} gave no address in {int(wait)} seconds"
                + self._last()
            )
            self._fail(generation, why)
        if check is not None or service.name == "tailscale":
            def verify(url: str) -> str:
                if service.name == "tailscale":
                    why = _funnel_check(program, url, port)
                    if why:
                        return why
                return check(url) if check is not None else ""

            why = self._reach(verify, generation)
            if why:
                self._fail(generation, why)
        with self._lock:
            if generation != self._generation or self.state != ON:
                raise TunnelError(self.why or "The tunnel stopped.")
            self.verified = True
        return self.status()

    def _reach(self, check: Callable[[str], str], generation: int) -> str:
        """Why Flash cannot be reached through the tunnel, after trying
        for a while; "" once it can."""

        time.sleep(SETTLE_SECONDS)
        deadline = time.monotonic() + CHECK_SECONDS
        why = ""
        while (time.monotonic() < deadline and self.state == ON
               and generation == self._generation):
            why = check(self.url)
            if not why:
                return ""
            time.sleep(2.0)
        if self.state != ON or generation != self._generation:
            return self.why or "The tunnel stopped."
        return (f"{self.url} did not reach Flash: {why}"
                + self._last())

    def _last(self) -> str:
        """What the service's last words mean, in plain words, for a why;
        its own lines stay in the log, never in what a person reads."""

        said = [line for line in self._said if not line.startswith("+")]
        return plain_why(said)

    def _read(self, process: subprocess.Popen, service: Service,
              public_port: int = 443) -> None:
        pattern = re.compile(service.address, re.IGNORECASE)
        ready = re.compile(service.ready, re.IGNORECASE) \
            if service.ready else None
        address = ""
        for line in process.stdout or ():
            line = line.strip()
            if not line:
                continue
            with self._lock:
                if process is not self._process:
                    break
                self._said = (self._said + [line])[-SAID_LINES:]
                found = pattern.search(line)
                # Only accept the HTTPS address for the port we opened.
                if found and not address and \
                        found.group(0).lower().startswith("https://"):
                    candidate = found.group(0).rstrip("/").lower()
                    if service.name != "tailscale" or (
                            urlparse(candidate).port or 443) == public_port:
                        address = candidate
                if address and self.state == STARTING and (
                        ready is None or ready.search(line)):
                    self.url = address
                    self.state, self.since = ON, time.time()
                    self._found.set()
        process.wait()
        with self._lock:
            if process is self._process and self.state in (STARTING, ON):
                self.state = FAILED
                self.verified = False
                self.why = f"{service.title} stopped." + plain_why(
                    [line for line in self._said if not line.startswith("+")])
                self.url = ""
                self._found.set()

    def _fail(self, generation: int, why: str) -> None:
        """Clean up only this attempt, never a later start or stop."""
        with self._lock:
            if generation != self._generation:
                raise TunnelError("The tunnel was stopped.")
            process, self._process = self._process, None
            self.state, self.url, self.since = FAILED, "", 0.0
            self.verified, self.why = False, why
            self._found.set()
        self._terminate(process)
        raise TunnelError(why)

    def stop(self) -> None:
        self._stop()

    def _stop(self) -> int:
        with self._lock:
            self._generation += 1
            generation = self._generation
            process, self._process = self._process, None
            self.state, self.url, self.since = OFF, "", 0.0
            self.verified = False
            self._found.set()
        self._terminate(process)
        return generation

    @staticmethod
    def _terminate(process: Optional[subprocess.Popen]) -> None:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
