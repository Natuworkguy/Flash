"""Printers: the ones this computer has, the ones on the network, and which
one Flash prints to.

On a Mac or Linux it is CUPS (lpstat, lp, lpadmin); on Windows the
printers are listed (Get-Printer) but Flash does not print there yet.
Flash's own default (FLASH_PRINTER) is kept apart from the computer's, so
choosing one in Flash's settings changes nothing else.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
from typing import Any

SETTING = "FLASH_PRINTER"

_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,127}$")


class PrinterError(ValueError):
    """A printer that cannot be listed, added or used."""


def _run(command: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603
        command, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, check=False)


def cups() -> bool:
    """Whether this computer prints through CUPS."""

    return bool(shutil.which("lpstat") and shutil.which("lp"))


def _where(uri: str) -> str:
    uri = uri.lower()
    if uri.startswith(("usb:", "serial:", "parallel:")):
        return "usb"
    if uri.startswith(("ipp:", "ipps:", "dnssd:", "socket:", "lpd:", "http:",
                       "https:", "smb:", "mdns:")):
        return "network"
    return "other"


def listing() -> dict:
    """{"printers": [{name, state, where, default, system_default}],
    "found": [{name}] (on the network, not set up but printable),
    "default", "system_default", "can_print", "error"}."""

    out: dict[str, Any] = {"printers": [], "found": [], "default": "",
                           "system_default": "", "can_print": False,
                           "error": ""}
    if cups():
        try:
            states = _run(["lpstat", "-p", "-d"])
            devices = _run(["lpstat", "-v"])
            every = _run(["lpstat", "-e"])
        except (OSError, subprocess.SubprocessError) as exc:
            out["error"] = (
                f"Could not ask the computer for its printers: {exc}"
            )
            return out
        uris: dict[str, str] = {}
        for line in (devices.stdout or "").splitlines():
            m = re.match(r"device for (\S+):\s*(\S+)", line)
            if m:
                uris[m.group(1)] = m.group(2)
        names = []
        for line in (states.stdout or "").splitlines():
            words = line.split()
            if len(words) > 2 and words[0] == "printer":
                name = words[1]
                state = "off" if "disabled" in line else (
                    "printing" if "now printing" in line else "ready")
                names.append(name)
                out["printers"].append({"name": name, "state": state,
                                        "where": _where(uris.get(name, ""))})
            elif line.startswith("system default destination:"):
                out["system_default"] = line.split(":", 1)[1].strip()
        for line in (every.stdout or "").splitlines():
            name = line.strip()
            if name and name not in names:
                out["found"].append({"name": name, "where": "network"})
        out["can_print"] = bool(names or out["found"])
    elif os.name == "nt":
        try:
            run = _run(["powershell", "-NoProfile", "-Command",
                        "Get-Printer | Select-Object Name,Type,PortName,"
                        "PrinterStatus | ConvertTo-Json"], timeout=20)
            got = json.loads(run.stdout or "[]")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            out["error"] = f"Could not ask Windows for its printers: {exc}"
            return out
        for p in got if isinstance(got, list) else [got]:
            port = str(p.get("PortName") or "")
            out["printers"].append(
                {
                    "name": str(p.get("Name") or ""),
                    "state": "ready",
                    "where": "network"
                    if port.upper().startswith(("WSD", "IP_", "HTTP"))
                    or re.match(r"\d+\.\d+\.\d+\.\d+", port)
                    else "other",
                }
            )
        out["error"] = (
            "Flash lists Windows printers but can't print on them yet."
        )
    else:
        out["error"] = "This computer has no printing system Flash can use."
    chosen = os.environ.get(SETTING, "").strip()
    known = {p["name"] for p in out["printers"]} | {
        p["name"] for p in out["found"]
    }
    out["default"] = chosen if chosen in known else out["system_default"]
    for p in out["printers"]:
        p["default"] = p["name"] == out["default"]
        p["system_default"] = p["name"] == out["system_default"]
    return out


def default() -> str:
    """The printer Flash prints to when none is named ("" for none)."""

    return listing()["default"]


def set_default(name: str) -> str:
    """Make NAME Flash's printer ("" goes back to the computer's own)."""

    from . import ai

    name = str(name or "").strip()
    if name:
        known = listing()
        if name not in {p["name"] for p in known["printers"] + known["found"]}:
            raise PrinterError(f"There is no printer called {name!r}.")
    ai.set_config_var(SETTING, name)
    return name


def add(address: str, name: str = "") -> str:
    """Set up a network printer by its address (a host name, an IP or an
    ipp:// address), with driverless printing. Returns its name."""

    address = str(address or "").strip()
    if not address:
        raise PrinterError("Give the printer's address.")
    if not shutil.which("lpadmin"):
        raise PrinterError("This computer can't add printers from Flash.")
    if not re.match(r"^[a-z]+s?://", address):
        if not re.match(r"^[A-Za-z0-9.\-:\[\]]+$", address):
            raise PrinterError(f"{address!r} is not a printer's address.")
        address = f"ipp://{address}/ipp/print"
    if not re.match(r"^(ipps?|socket|lpd|dnssd)://[^\s'\"]+$", address):
        raise PrinterError("Use an ipp://, ipps://, socket:// or lpd:// "
                           "address, or the printer's host name.")
    name = re.sub(r"[^A-Za-z0-9_.\-]", "_", str(name or "").strip())[:60]
    if not name:
        host = re.sub(r"^[a-z]+s?://", "", address).split("/")[0].split(":")[0]
        name = re.sub(r"[^A-Za-z0-9_.\-]", "_", host)[:60] or "Printer"
    try:
        run = _run(["lpadmin", "-p", name, "-E", "-v", address, "-m",
                    "everywhere"], timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PrinterError(f"Could not add it: {exc}") from None
    if run.returncode != 0:
        said = (run.stderr or run.stdout).strip()
        raise PrinterError("The computer did not add it" +
                           (f": {said}" if said else "."))
    return name


def remove(name: str) -> None:
    """Take printer NAME off this computer."""

    name = str(name or "").strip()
    if not _NAME.match(name):
        raise PrinterError(f"There is no printer called {name!r}.")
    if not shutil.which("lpadmin"):
        raise PrinterError("This computer can't remove printers from Flash.")
    run = _run(["lpadmin", "-x", name], timeout=30)
    if run.returncode != 0:
        said = (run.stderr or run.stdout).strip()
        raise PrinterError("The computer did not remove it" +
                           (f": {said}" if said else "."))
    if os.environ.get(SETTING, "").strip() == name:
        set_default("")


def print_file(path: str, printer: str = "", copies: int = 1,
               pages: str = "", two_sided: bool = False) -> str:
    """Send PATH to PRINTER (Flash's default when empty) with lp. The
    caller has asked the user already."""

    if not cups():
        raise PrinterError("This computer has no printing Flash can use.")
    printer = str(printer or "").strip() or default()
    command = ["lp"]
    if printer:
        if not _NAME.match(printer):
            raise PrinterError(f"There is no printer called {printer!r}.")
        command += ["-d", printer]
    command += ["-n", str(max(1, min(99, int(copies or 1))))]
    if pages:
        command += ["-P", pages]
    if two_sided:
        command += ["-o", "sides=two-sided-long-edge"]
    command += ["--", str(path)]
    try:
        run = _run(command, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PrinterError(f"Could not run lp: {exc}") from None
    if run.returncode != 0:
        raise PrinterError(
            "Printing failed: " + (run.stderr or run.stdout).strip()
        )
    return printer or "the default printer"
