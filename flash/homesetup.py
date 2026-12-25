"""Setting Home Assistant up for the user, start to finish.

Connecting Home Assistant used to mean finding its address, making a
long-lived access token on its profile page and pasting both in. This
does all of it, as a guided step the user starts:

1. Find one: the address saved before, then the names a Home Assistant
   on this network answers to (homeassistant.local) and this computer.
2. If none answers and the user chooses it, install one here: Home
   Assistant's own container, run by Docker, with its files kept in
   ~/.flash/homeassistant. Without Docker, that is offered first
   (toolinstall.py). Nothing is installed unless the user asks.
3. Make its owner account, for a new one (the user's name, username and
   password, which Home Assistant keeps; Flash never does), or sign in
   to one already set up, a two-step code included.
4. Ask Home Assistant for a long-lived token made for Flash, keep it in
   Flash's vault, and check that it works. The home watcher hears the
   new connection by itself.

Every call to Home Assistant is its own documented API: /api/onboarding
for a new one, the login flow and /auth/token to sign in, and the
websocket's auth/long_lived_access_token for the token.
"""

from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import socket
import subprocess  # nosec B404
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import paths, smarthome

NAME = "Home Assistant"
INSTALL_SAID = ("Home Assistant is starting. Its first start takes a few "
                "minutes.", "Home Assistant was not started.")
IMAGE = "ghcr.io/home-assistant/home-assistant:stable"
CONTAINER = "homeassistant"
PORT = 8123
# Where a Home Assistant is looked for when no address is saved: one on
# this network (Home Assistant's own hardware and its OS answer to this
# name), then one on this computer.
CANDIDATES = (f"http://homeassistant.local:{PORT}", f"http://localhost:{PORT}")
LOCAL = f"http://localhost:{PORT}"
PROBE_SECONDS = 4
CALL_SECONDS = 20
# A first start downloads the image and sets itself up: minutes.
UP_SECONDS = 15 * 60
# How long the token Flash keeps lasts, in days.
TOKEN_DAYS = 3650
STEPS = ("user", "core_config", "analytics", "integration")


class SetupError(Exception):
    """A step that did not work, in plain words."""


def config_dir() -> Path:
    return paths.FLASH_DIR / "homeassistant"


def _clean(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    parts = urllib.parse.urlsplit(url)
    if url and (not parts.hostname or parts.scheme not in ("http", "https")):
        raise SetupError(f"{url!r} isn't an address Home Assistant could "
                         "have. It looks like http://homeassistant.local:8123")
    return url


Opener = Callable[..., Any]


def _open(request: urllib.request.Request, timeout: float) -> Any:
    # The user's own Home Assistant, http(s) only (checked by _clean).
    return urllib.request.urlopen(request, timeout=timeout)  # nosec B310


def _call(url: str, method: str, path: str, body: Any = None,
          bearer: str = "", form: bool = False, opener: Opener = _open,
          timeout: float = CALL_SECONDS) -> tuple[int, Any]:
    """Home Assistant's status and answer for METHOD PATH, JSON or a form.
    Raises SetupError only when it cannot be reached at all."""

    headers = {}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    request = urllib.request.Request(url + path, data=data, method=method,
                                     headers=headers)
    try:
        with opener(request, timeout=timeout) as answer:
            status, raw = getattr(answer, "status", 200), answer.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise SetupError(f"Could not reach Home Assistant at {url}: "
                         f"{reason}") from None
    try:
        said = json.loads(raw) if raw else None
    except ValueError:
        said = raw.decode("utf-8", "replace")[:300]
    return status, said


# --- Finding one ----------------------------------------------------------


def probe(url: str, opener: Opener = _open) -> dict:
    """Whether a Home Assistant answers at URL, and whether it is new (its
    owner account not made yet)."""

    url = _clean(url)
    found = {"url": url, "up": False, "new": False, "error": ""}
    try:
        status, said = _call(url, "GET", "/api/onboarding", opener=opener,
                             timeout=PROBE_SECONDS)
    except SetupError as exc:
        found["error"] = str(exc)
        return found
    if status == 200 and isinstance(said, list):
        done = {str(s.get("step")): bool(s.get("done"))
                for s in said if isinstance(s, dict)}
        found["up"] = True
        found["new"] = not done.get("user", True)
        return found
    # Onboarding left out of a Home Assistant set up long ago: it still
    # answers /api/ with 401 to anyone without a token.
    try:
        status, said = _call(url, "GET", "/api/", opener=opener,
                             timeout=PROBE_SECONDS)
    except SetupError as exc:
        found["error"] = str(exc)
        return found
    if status in (200, 401):
        found["up"] = True
    else:
        found["error"] = f"Something answers at {url}, but not Home Assistant."
    return found


def find(opener: Opener = _open, extra: str = "") -> list[dict]:
    """The Home Assistants that answer: at EXTRA, the saved address, then
    the usual places. Each as probe() says it."""

    seen, out = set(), []
    for url in (extra, smarthome.address(), *CANDIDATES):
        try:
            url = _clean(url)
        except SetupError:
            continue
        if not url or url in seen:
            continue
        seen.add(url)
        found = probe(url, opener)
        if found["up"]:
            out.append(found)
    return out


# --- Installing one here --------------------------------------------------


def docker(which: Callable[[str], Optional[str]] = shutil.which
           ) -> Optional[str]:
    from . import toolinstall

    return toolinstall._command("docker", which)


def _zone() -> str:
    zone = os.environ.get("TZ", "")
    if zone:
        return zone
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


def install_steps(system: Optional[str] = None,
                  which: Callable[[str], Optional[str]] = shutil.which,
                  run: Callable = subprocess.run) -> list[list[str]]:
    """The commands that start Home Assistant on this computer, in Docker:
    the container made the first time, started again after that."""

    found = docker(which)
    if not found:
        raise SetupError(
            "Home Assistant runs here in Docker, and Docker isn't "
            "installed. Install Docker first (Settings, General, Tools on "
            "this computer), then try again.")
    try:
        said = run([found, "info", "--format", "{{.ServerVersion}}"],
                   capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=30,
                   stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SetupError(f"Docker would not answer: {exc}") from None
    system = system or platform.system()
    if said.returncode != 0:
        why = (said.stderr or said.stdout or "").strip()
        if "permission denied" in why.lower():
            if system == "Linux":
                # A Docker just installed answers only to root and its
                # group: started as root, the container is the same one.
                return [_started_as_root(found)]
            raise SetupError(
                "Docker is installed, but this account may not use it. "
                "Add yourself to the docker group (sudo usermod -aG docker "
                "$USER), sign out and back in, then try again.")
        raise SetupError(
            "Docker is installed but not running. Open Docker (on a Mac "
            "or Windows, Docker Desktop, and accept its terms the first "
            "time), then try again.")
    try:
        have = run([found, "ps", "-a", "--filter", f"name=^{CONTAINER}$",
                    "--format", "{{.Names}}"], capture_output=True,
                   text=True,
                   encoding="utf-8", errors="replace", timeout=30,
                   stdin=subprocess.DEVNULL)
        exists = CONTAINER in (have.stdout or "").split()
    except (OSError, subprocess.SubprocessError):
        exists = False
    if exists:
        return [[found, "start", CONTAINER]]
    return [[found, "pull", IMAGE], _container(found, system)]


def _container(found: str, system: str) -> list[str]:
    """The command that makes Home Assistant's container."""

    folder = config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    command = [found, "run", "-d", "--name", CONTAINER,
               "--restart=unless-stopped", "-e", f"TZ={_zone()}",
               "-v", f"{folder}:/config"]
    if system == "Linux":
        # Its own network is the computer's, so it finds devices on it.
        command += ["--network=host"]
    else:
        command += ["-p", f"{PORT}:{PORT}"]
    return command + [IMAGE]


def _started_as_root(found: str) -> list[str]:
    """The same steps in one command run as root, so the password is
    asked for once."""

    from . import toolinstall

    docker_ = shlex.quote(found)
    return toolinstall.as_root(
        f"if {docker_} ps -a --format '{{{{.Names}}}}' | "
        f"grep -qx {CONTAINER}; then {docker_} start {CONTAINER}; else "
        f"{docker_} pull {IMAGE} && "
        f"{shlex.join(_container(found, 'Linux'))}; fi",
        "flash setup home-assistant")


def install(say: Callable[[str], None] = print,
            run: Callable = subprocess.run) -> None:
    """Start Home Assistant here, saying each command's lines."""

    for step in install_steps(run=run):
        say({"pull": "Downloading Home Assistant (about 1.5 GB the first "
                     "time)",
             "start": "Starting Home Assistant again"}.get(
                 step[1], "Starting Home Assistant"))
        try:
            # In a terminal, so what needs a password asks for it there.
            done = run(step, capture_output=True, text=True,
                       encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, timeout=UP_SECONDS,
                       env={**os.environ, "FLASH_TERMINAL": "1"})
        except (OSError, subprocess.SubprocessError) as exc:
            raise SetupError(f"Docker could not do it: {exc}") from None
        for line in (done.stdout or "").splitlines()[-3:]:
            say(line)
        if done.returncode != 0:
            raise SetupError("Docker could not start Home Assistant: "
                             + (done.stderr or "").strip()[-300:])


def wait_until_up(url: str = LOCAL, seconds: float = UP_SECONDS,
                  opener: Opener = _open,
                  sleep: Callable[[float], None] = time.sleep,
                  said: Optional[Callable[[float], None]] = None) -> dict:
    """Home Assistant at URL once it answers. SetupError after SECONDS."""

    started = time.monotonic()
    while True:
        found = probe(url, opener)
        if found["up"]:
            return found
        waited = time.monotonic() - started
        if waited > seconds:
            raise SetupError(
                f"Home Assistant hasn't answered at {url} after "
                f"{int(waited // 60)} minutes. A first start can take a "
                "while: try again in a few minutes.")
        if said is not None:
            said(waited)
        sleep(5)


# --- Its account, and a token for Flash -----------------------------------


def _client(url: str) -> tuple[str, str]:
    """The client id Flash signs in as, and where it says to come back
    to: both on Home Assistant's own address, as it asks."""

    return url + "/", url + "/?auth_callback=1"


def _tokens(url: str, code: str, opener: Opener) -> str:
    client_id, _ = _client(url)
    status, said = _call(url, "POST", "/auth/token",
                         {"grant_type": "authorization_code", "code": code,
                          "client_id": client_id}, form=True, opener=opener)
    if status != 200 or not isinstance(said, dict) \
            or not said.get("access_token"):
        raise SetupError("Home Assistant would not let Flash sign in "
                         f"({status}). Try again.")
    return str(said["access_token"])


def make_owner(url: str, name: str, username: str, password: str,
               language: str = "en", opener: Opener = _open) -> str:
    """Make a new Home Assistant's owner account, finish its first steps,
    and sign in: the access token that gives."""

    url = _clean(url)
    name, username = str(name or "").strip(), str(username or "").strip()
    if not name or not username or not password:
        raise SetupError("Give your name, a username and a password.")
    if len(password) < 8:
        raise SetupError("Use a password of at least 8 characters.")
    client_id, redirect = _client(url)
    status, said = _call(url, "POST", "/api/onboarding/users",
                         {"name": name, "username": username,
                          "password": password, "client_id": client_id,
                          "language": language}, opener=opener)
    if status == 403:
        raise SetupError("This Home Assistant has its account already: "
                         "sign in with it instead.")
    if status != 200 or not isinstance(said, dict) or not said.get(
            "auth_code"):
        raise SetupError(f"Home Assistant would not make the account "
                         f"({status}): {said}")
    access = _tokens(url, str(said["auth_code"]), opener)
    # The steps it asks of a new owner: where the home is (left as it
    # guessed), whether to share numbers (left off), and the first page.
    for step, body in (("core_config", {}), ("analytics", {}),
                       ("integration", {"client_id": client_id,
                                        "redirect_uri": redirect})):
        try:
            _call(url, "POST", f"/api/onboarding/{step}", body,
                  bearer=access, opener=opener)
        except SetupError:
            pass  # Its own page asks again; the account is made.
    return access


def sign_in(url: str, username: str, password: str, code: str = "",
            flow: str = "", opener: Opener = _open) -> dict:
    """Sign in to a Home Assistant set up already. {"access": token}, or
    {"flow": id, "needs": "code"} when it asks for a two-step code: call
    again with CODE and that FLOW."""

    url = _clean(url)
    client_id, redirect = _client(url)
    if flow:
        status, said = _call(url, "POST", f"/auth/login_flow/{flow}",
                             {"client_id": client_id,
                              "code": str(code or "").strip()},
                             opener=opener)
    else:
        if not username or not password:
            raise SetupError("Give your Home Assistant username and "
                             "password.")
        status, said = _call(url, "POST", "/auth/login_flow",
                             {"client_id": client_id,
                              "handler": ["homeassistant", None],
                              "redirect_uri": redirect}, opener=opener)
        if status != 200 or not isinstance(said, dict) \
                or not said.get("flow_id"):
            raise SetupError(f"Home Assistant would not start a sign-in "
                             f"({status}).")
        flow = str(said["flow_id"])
        status, said = _call(url, "POST", f"/auth/login_flow/{flow}",
                             {"client_id": client_id, "username": username,
                              "password": password}, opener=opener)
    for _ in range(3):
        if not isinstance(said, dict):
            raise SetupError(f"Home Assistant's sign-in made no sense "
                             f"({status}).")
        kind = said.get("type")
        if kind == "create_entry" and said.get("result"):
            return {"access": _tokens(url, str(said["result"]), opener)}
        if kind == "abort":
            raise SetupError("Home Assistant stopped the sign-in: "
                             f"{said.get('reason') or 'start again'}.")
        errors = said.get("errors") or {}
        base = str(errors.get("base") or "")
        if base == "invalid_auth":
            raise SetupError("Home Assistant didn't take that username and "
                             "password.")
        if base == "invalid_code":
            raise SetupError("That code didn't work. Try the newest one.")
        step = said.get("step_id")
        if step == "select_mfa_module":
            options = []
            for field in said.get("data_schema") or []:
                if field.get("name") == "multi_factor_auth_module":
                    raw = field.get("options") or {}
                    options = list(raw) if isinstance(raw, dict) else [
                        o[0] if isinstance(o, (list, tuple)) else o
                        for o in raw]
            if not options:
                raise SetupError("Home Assistant asked for a two-step code "
                                 "Flash can't give.")
            status, said = _call(url, "POST", f"/auth/login_flow/{flow}",
                                 {"client_id": client_id,
                                  "multi_factor_auth_module": options[0]},
                                 opener=opener)
            continue
        if step == "mfa":
            return {"flow": flow, "needs": "code"}
        raise SetupError(f"Home Assistant's sign-in stopped at {step!r}.")
    raise SetupError("Home Assistant's sign-in went round in circles.")


def long_lived(url: str, access: str, opener: Optional[Callable] = None,
               name: str = "") -> str:
    """A long-lived token, made for Flash, through Home Assistant's
    websocket."""

    from . import homewatch

    opener = opener or homewatch.Socket
    url = _clean(url)
    name = name or "Flash on {} ({})".format(
        socket.gethostname().split(".")[0] or "this computer",
        time.strftime("%Y-%m-%d %H:%M"))
    try:
        ws = opener(url)
    except (OSError, ConnectionError) as exc:
        raise SetupError(f"Could not open Home Assistant's live feed: "
                         f"{exc}") from None
    try:
        if ws.receive().get("type") != "auth_required":
            raise SetupError("Home Assistant's live feed did not ask who "
                             "it is.")
        ws.send({"type": "auth", "access_token": access})
        if ws.receive().get("type") != "auth_ok":
            raise SetupError("Home Assistant did not take Flash's sign-in "
                             "on its live feed.")
        ws.send({"id": 1, "type": "auth/long_lived_access_token",
                 "client_name": name, "lifespan": TOKEN_DAYS})
        for _ in range(20):
            said = ws.receive()
            if said.get("id") != 1:
                continue
            if said.get("success") and said.get("result"):
                return str(said["result"])
            error = (said.get("error") or {}).get("message") or "no reason"
            raise SetupError(f"Home Assistant would not make a token: "
                             f"{error}")
        raise SetupError("Home Assistant did not answer for the token.")
    except (OSError, ConnectionError, ValueError) as exc:
        raise SetupError(f"Home Assistant's live feed dropped: {exc}") \
            from None
    finally:
        ws.close()


def finish(url: str, access: str, opener: Optional[Callable] = None) -> dict:
    """Make Flash's own token with ACCESS, keep it, and say what was
    found: {"connected", "url", "said", "devices"}."""

    token = long_lived(url, access, opener)
    try:
        return smarthome.connect(_clean(url), token)
    except smarthome.HomeError as exc:
        raise SetupError(str(exc)) from None


# --- The whole of it, in a terminal ---------------------------------------


def _docker_first(ask: Callable[[str], str],
                  say: Callable[[str], None]) -> Optional[bool]:
    """Docker installed for Home Assistant, when the user says so: True
    to go on and install Home Assistant, False when they would rather
    not, None when Docker isn't ready yet (said)."""

    from . import toolinstall

    if ask("Install Docker, then Home Assistant? [y/N] "
           ).strip().lower() not in ("y", "yes"):
        return False
    if not toolinstall.in_terminal("docker", False, False,
                                   lambda _question: True, say):
        return None
    if platform.system() != "Linux":
        say("Open Docker and accept its terms, if it asks. Once it's "
            "running, run flash setup home-assistant again.")
        return None
    return True


def guided(ask: Callable[[str], str], secret: Callable[[str], str],
           say: Callable[[str], None], here: Optional[bool] = None,
           account: bool = True, url: str = "") -> bool:
    """Set Home Assistant up as a conversation: ASK and SECRET read an
    answer (SECRET without showing it), SAY tells. HERE True installs one
    on this computer when none answers, False never does, None asks.
    ACCOUNT False stops once it runs. Whether it worked."""

    try:
        say("Looking for Home Assistant on this network and this computer.")
        found = find(extra=url)
        if not found:
            if here is None:
                if not docker():
                    say("No Home Assistant answers here. Flash can run one "
                        "on this computer, in Docker, which isn't here "
                        "yet. Or give the address of yours.")
                    here = _docker_first(ask, say)
                    if here is None:
                        return False
                else:
                    here = ask("No Home Assistant answers here. Install one "
                               "on this computer, in Docker? [y/N] "
                               ).strip().lower() in ("y", "yes")
            if here:
                install(say)
                say("Home Assistant is starting. Its first start takes a "
                    "few minutes.")
                shown = [0.0]

                def waited(seconds: float) -> None:
                    if seconds - shown[0] >= 60:
                        shown[0] = seconds
                        say(f"Still starting ({int(seconds // 60)} min).")

                found = [wait_until_up(LOCAL, said=waited)]
            else:
                where = ask("Its address (Enter to stop): ").strip()
                if not where:
                    return False
                spot = probe(where)
                if not spot["up"]:
                    say(spot["error"] or f"Nothing answers at {where}.")
                    return False
                found = [spot]
        spot = found[0]
        if not account:
            say(f"Home Assistant is running at {spot['url']}. Connect it in "
                "Flash: Settings, Connectors, Smart home, Set up for me, or "
                "run flash setup home-assistant.")
            return True
        if spot["new"]:
            say(f"Home Assistant at {spot['url']} is new: this makes its "
                "owner account. Home Assistant keeps the password; Flash "
                "keeps only a token it makes.")
            name = ask("Your name: ").strip()
            username = ask("Username: ").strip()
            password = secret("Password (8 or more characters): ")
            if secret("Password again: ") != password:
                say("The passwords don't match. Nothing was made.")
                return False
            access = make_owner(spot["url"], name, username, password)
        else:
            say(f"Home Assistant answers at {spot['url']}. Sign in with "
                "your account there; the password isn't kept.")
            got = sign_in(spot["url"], ask("Username: ").strip(),
                          secret("Password: "))
            if "access" not in got:
                got = sign_in(spot["url"], "", "",
                              code=ask("Two-step code: ").strip(),
                              flow=got["flow"])
            access = got["access"]
        said = finish(spot["url"], access)
    except SetupError as exc:
        say(str(exc))
        return False
    count = said.get("devices", 0)
    say(f"Home Assistant connected: {count} device"
        f"{'' if count == 1 else 's'} to control. Try \"turn off the "
        "kitchen lights\".")
    return True
