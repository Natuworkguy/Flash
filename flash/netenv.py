"""How a terminal reaches the internet, for what Flash.app starts.

A program started from Terminal gets everything the user's shell set up:
often a proxy (HTTPS_PROXY, ALL_PROXY) that a VPN or a network asks for,
and which programs like git need to find any host. Flash.app is opened by
the Finder, so Flash and everything it starts have none of it: git then
says "Could not resolve host" while a browser (which uses the Mac's own
proxy settings) and the same command in Terminal work. This finds those
settings, from the Mac's network settings and from the user's login
shell, so a download that failed can be tried again the way Terminal
would run it.
"""

from __future__ import annotations

import os
import shlex
import socket
import subprocess
import sys
import urllib.request
from typing import Optional

# What reaching a host over the network can depend on, as a terminal sets
# it: proxies, the certificates to trust, and which addresses skip them.
NAMES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy",
         "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
         "SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE",
         "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO", "GIT_PROXY_COMMAND")
MARK = "__flash_env_follows__"
SHELL_SECONDS = 15

_shell_cache: Optional[dict] = None


def shell() -> str:
    """The user's login shell."""

    found = os.environ.get("SHELL", "")
    if found and os.path.isabs(found) and os.access(found, os.X_OK):
        return found
    try:
        import pwd  # pylint: disable=import-outside-toplevel

        return pwd.getpwuid(os.getuid()).pw_shell or "/bin/zsh"
    except (ImportError, KeyError, OSError):
        return "/bin/zsh"


def _read_shell() -> dict:
    """The network settings the user's login shell exports, as Terminal
    would start it (login and interactive, so its rc files run). {} when
    it sets none, takes too long or fails."""

    command = f"printf '\\n%s\\n' {shlex.quote(MARK)}; env"
    try:
        done = subprocess.run(  # nosec B603 -- the user's own login shell
            [shell(), "-i", "-l", "-c", command],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=SHELL_SECONDS, check=False,
            stdin=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if k not in NAMES},
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    _, found, listed = (done.stdout or "").rpartition(f"\n{MARK}\n")
    if not found:
        return {}
    settings = {}
    for line in listed.splitlines():
        name, eq, value = line.partition("=")
        if eq and name in NAMES and value.strip():
            settings[name] = value.strip()
    return settings


def from_shell() -> dict:
    """What the login shell sets up for the network (read once)."""

    global _shell_cache  # pylint: disable=global-statement
    if _shell_cache is None:
        _shell_cache = _read_shell()
    return dict(_shell_cache)


def from_system() -> dict:
    """The Mac's own proxy settings (what Safari uses), as the variables
    git and curl read. {} elsewhere or when there are none."""

    if sys.platform != "darwin":
        return {}
    reader = getattr(urllib.request, "getproxies_macosx_sysconf", None)
    try:
        found = reader() if reader else {}
    except (OSError, ValueError):
        found = {}
    settings = {}
    for scheme in ("http", "https"):
        if found.get(scheme):
            settings[f"{scheme}_proxy"] = found[scheme]
            settings[f"{scheme.upper()}_PROXY"] = found[scheme]
    if found.get("socks") and not settings:
        socks = found["socks"]
        if "://" not in socks:
            socks = f"socks5h://{socks}"
        settings["all_proxy"] = settings["ALL_PROXY"] = socks
    return settings


def _has_proxy(env: dict) -> bool:
    return any(env.get(n) for n in NAMES if n.lower().endswith("_proxy")
               and not n.lower().startswith("no_"))


def like_terminal(env: Optional[dict] = None) -> Optional[dict]:
    """ENV (this process's when None) with the network settings Terminal
    would have and it lacks: the login shell's first, then the Mac's own
    proxies. None when that adds nothing, so trying again would be the
    same try."""

    base = dict(os.environ if env is None else env)
    added = {k: v for k, v in from_shell().items() if not base.get(k)}
    if not _has_proxy(base) and not _has_proxy(added):
        added.update({k: v for k, v in from_system().items()
                      if not base.get(k)})
    if not added:
        return None
    return {**base, **added}


def proxies(env: Optional[dict] = None) -> dict:
    """The proxies a download over Flash's own connection should use,
    by scheme, as urllib takes them: what ENV sets, else the login
    shell's, else the Mac's own."""

    env = dict(os.environ if env is None else env)
    for source in (env, from_shell(), from_system()):
        found = {}
        for scheme in ("http", "https", "all"):
            value = source.get(f"{scheme}_proxy") or source.get(
                f"{scheme.upper()}_PROXY")
            if value:
                found["https" if scheme == "all" and "https" not in found
                      else scheme] = value
        if found:
            return found
    return {}


def report(host: str = "github.com") -> str:
    """What this process can see of the network, in one line, for a
    message that has to say why a download failed."""

    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        lookup = f"Flash itself can look {host} up"
    except (OSError, UnicodeError):
        lookup = f"Flash itself cannot look {host} up either"
    seen = []
    if _has_proxy(dict(os.environ)):
        seen.append("Flash has a proxy set")
    if _has_proxy(from_shell()):
        seen.append("your shell sets a proxy")
    if from_system():
        seen.append("the Mac has a proxy set")
    if not seen:
        seen.append("no proxy is set anywhere")
    return f"{lookup}; " + ", ".join(seen) + "."
