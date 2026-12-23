"""How a phone, a watch or any paired device reaches the controls of
headphones that speak a known protocol over Bluetooth LE. Each profile is
data, not code: the device's app knows no headphones of its own, only how
to follow a profile. Flash's own are in headphone_profiles/; an extension
adds more with "headphone_profiles" in its manifest (docs/EXTENSIONS.md,
Headphones).

A profile:
  id, label, about
  match     {"services": [...]}: Bluetooth LE services the headphones have
  link      {"service", "characteristics": [...], "segment" (bytes a piece,
            0 for none), "probe" (a read that must answer), "spacing_ms"}
  frame     {"key" (leading bytes a reply shares with its ask), "op_at",
            "op_mask", "length_at", "header"}: where a packet says its
            kind and how long it is; {} for replies matched by key alone
  errors    the operators that mean "refused"
  controls  each {"id", "label", "kind" (choice, toggle, level, info),
            "read": {"send", "ok", "at", "mask", "signed", "max"},
            "write": {"send" with {v} for the value, "ok", "read_after"},
            "choices", "more_choices", "min", "max", "battery"}
Every "send" is hex, spaces allowed, with {v} (the value as one byte) or
{n} (a slot number, for more_choices).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

FOLDER = Path(__file__).with_name("headphone_profiles")
MAX_PROFILES = 24
MAX_CONTROLS = 24
MAX_BYTES = 6000

_HEX = re.compile(r"^(?:[0-9A-Fa-f]{2}|\{[vn]\}| )+$")
_UUID = re.compile(r"^(?:[0-9A-Fa-f]{4}|[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}"
                   r"-[0-9A-Fa-f]{12})$")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
KINDS = ("choice", "toggle", "level", "info")


class ProfileError(ValueError):
    pass


def _ints(value: Any, where: str, top: int = 255) -> list[int]:
    if not isinstance(value, list) or not value or not all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= top
            for v in value):
        raise ProfileError(f"{where} has to be a list of numbers 0 to {top}")
    return value


def _int(value: Any, where: str, low: int = 0, top: int = 255) -> int:
    if not isinstance(value, int) or isinstance(value, bool) \
            or not low <= value <= top:
        raise ProfileError(f"{where} has to be a number {low} to {top}")
    return value


def _send(value: Any, where: str, fills: str = "") -> str:
    if not isinstance(value, str) or not _HEX.match(value):
        raise ProfileError(f"{where} has to be hex bytes")
    for fill in re.findall(r"\{([vn])\}", value):
        if fill not in fills:
            raise ProfileError(f"{where} can't hold {{{fill}}}")
    return value.replace(" ", "").upper().replace("{V}", "{v}") \
        .replace("{N}", "{n}")


def _uuids(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(
            isinstance(u, str) and _UUID.match(u) for u in value):
        raise ProfileError(f"{where} has to be a list of Bluetooth UUIDs")
    return [u.upper() for u in value]


def _read(raw: Any, where: str) -> dict:
    if not isinstance(raw, dict):
        raise ProfileError(f"{where} has to be an object")
    out = {"send": _send(raw.get("send"), f"{where}.send"),
           "ok": _ints(raw.get("ok"), f"{where}.ok", 15),
           "at": _int(raw.get("at", 0), f"{where}.at", 0, 250)}
    if "mask" in raw:
        out["mask"] = _int(raw["mask"], f"{where}.mask", 1)
    if raw.get("signed") is True:
        out["signed"] = True
    if "max" in raw:
        out["max"] = _int(raw["max"], f"{where}.max")
    return out


def _choices(raw: Any, where: str) -> list[dict]:
    if not isinstance(raw, list) or not raw or len(raw) > 16:
        raise ProfileError(f"{where} has to be a list of up to 16 choices")
    out = []
    for i, c in enumerate(raw):
        if not isinstance(c, dict) or not isinstance(c.get("label"), str) \
                or not c["label"].strip():
            raise ProfileError(f"{where}[{i}] needs a label")
        out.append({"value": _int(c.get("value"), f"{where}[{i}].value"),
                    "label": " ".join(c["label"].split())[:40]})
    return out


def _control(raw: Any, where: str) -> dict:
    if not isinstance(raw, dict):
        raise ProfileError(f"{where} has to be an object")
    ident = raw.get("id")
    if not isinstance(ident, str) or not _ID.match(ident):
        raise ProfileError(f"{where}.id has to be lowercase letters, digits, "
                           "- and _")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ProfileError(f"{where}.kind has to be one of {', '.join(KINDS)}")
    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ProfileError(f"{where}.label is missing")
    out: dict[str, Any] = {"id": ident, "kind": kind,
                           "label": " ".join(label.split())[:40],
                           "read": _read(raw.get("read"), f"{where}.read")}
    if raw.get("write") is not None:
        if kind == "info":
            raise ProfileError(f"{where}: an info control can't be written")
        write = raw["write"]
        if not isinstance(write, dict):
            raise ProfileError(f"{where}.write has to be an object")
        out["write"] = {"send": _send(write.get("send"), f"{where}.write.send",
                                      "v"),
                        "ok": _ints(write.get("ok"), f"{where}.write.ok", 15),
                        "read_after": write.get("read_after") is True}
    if kind == "choice":
        out["choices"] = _choices(raw.get("choices"), f"{where}.choices")
        more = raw.get("more_choices")
        if more is not None:
            if not isinstance(more, dict):
                raise ProfileError(f"{where}.more_choices has to be an object")
            name = more.get("name")
            if not isinstance(name, list) or len(name) != 2:
                raise ProfileError(f"{where}.more_choices.name is [from, to]")
            out["more_choices"] = {
                "from": _int(more.get("from"), f"{where}.more_choices.from"),
                "to": _int(more.get("to"), f"{where}.more_choices.to"),
                "send": _send(more.get("send"), f"{where}.more_choices.send",
                              "n"),
                "ok": _ints(more.get("ok"), f"{where}.more_choices.ok", 15),
                "name": [_int(name[0], f"{where}.more_choices.name"),
                         _int(name[1], f"{where}.more_choices.name")],
                "valid_at": _int(more.get("valid_at", 0),
                                 f"{where}.more_choices.valid_at"),
                "named": _ints(more.get("named") or [0],
                               f"{where}.more_choices.named")}
    if kind == "level":
        low = _int(raw.get("min"), f"{where}.min", -128, 255)
        high = _int(raw.get("max"), f"{where}.max", -128, 255)
        if low >= high:
            raise ProfileError(f"{where}: min has to be under max")
        out.update(min=low, max=high)
    if raw.get("battery") is True:
        out["battery"] = True
    return out


def validate(raw: Any, where: str = "profile") -> dict:
    """RAW as a profile Flash hands on, or ProfileError with what's wrong."""

    if not isinstance(raw, dict):
        raise ProfileError(f"{where} has to be an object")
    ident = raw.get("id")
    if not isinstance(ident, str) or not _ID.match(ident):
        raise ProfileError(f"{where}.id has to be lowercase letters, digits, "
                           "- and _")
    where = f"profile {ident}"
    match = raw.get("match")
    if not isinstance(match, dict):
        raise ProfileError(f"{where}.match has to be an object")
    link = raw.get("link")
    if not isinstance(link, dict):
        raise ProfileError(f"{where}.link has to be an object")
    service = link.get("service")
    if not isinstance(service, str) or not _UUID.match(service):
        raise ProfileError(f"{where}.link.service has to be a Bluetooth UUID")
    out_link: dict[str, Any] = {
        "service": service.upper(),
        "characteristics": _uuids(link.get("characteristics"),
                                  f"{where}.link.characteristics"),
        "segment": _int(link.get("segment", 0), f"{where}.link.segment", 0,
                        240),
        "spacing_ms": _int(link.get("spacing_ms", 0),
                           f"{where}.link.spacing_ms", 0, 2000)}
    if link.get("probe") is not None:
        probe = link["probe"]
        if not isinstance(probe, dict):
            raise ProfileError(f"{where}.link.probe has to be an object")
        out_link["probe"] = {"send": _send(probe.get("send"),
                                           f"{where}.link.probe.send"),
                             "ok": _ints(probe.get("ok"),
                                         f"{where}.link.probe.ok", 15)}
    frame = raw.get("frame") or {}
    if not isinstance(frame, dict):
        raise ProfileError(f"{where}.frame has to be an object")
    out_frame = {"key": _int(frame.get("key", 0), f"{where}.frame.key", 0, 8)}
    if frame.get("header") is not None:
        out_frame.update(
            op_at=_int(frame.get("op_at"), f"{where}.frame.op_at", 0, 8),
            op_mask=_int(frame.get("op_mask", 255), f"{where}.frame.op_mask",
                         1),
            length_at=_int(frame.get("length_at"),
                           f"{where}.frame.length_at", 0, 8),
            header=_int(frame.get("header"), f"{where}.frame.header", 1, 8))
    controls = raw.get("controls")
    if not isinstance(controls, list) or not controls \
            or len(controls) > MAX_CONTROLS:
        raise ProfileError(f"{where}.controls has to be a list of up to "
                           f"{MAX_CONTROLS}")
    out_controls = [_control(c, f"{where}.controls[{i}]")
                    for i, c in enumerate(controls)]
    seen: set[str] = set()
    for c in out_controls:
        if c["id"] in seen:
            raise ProfileError(f"{where}: control {c['id']} is there twice")
        seen.add(c["id"])
    out = {"id": ident,
           "label": " ".join(str(raw.get("label") or ident).split())[:80],
           "about": " ".join(str(raw.get("about") or "").split())[:400],
           "match": {"services": _uuids(match.get("services"),
                                        f"{where}.match.services")},
           "link": out_link, "frame": out_frame,
           "errors": _ints(raw.get("errors") or [255], f"{where}.errors", 255),
           "controls": out_controls}
    if len(json.dumps(out)) > MAX_BYTES:
        raise ProfileError(f"{where} is too long")
    return out


def built_in() -> list[dict]:
    found = []
    for path in sorted(FOLDER.glob("*.json")):
        found.append(validate(json.loads(path.read_text(encoding="utf-8"))))
    return found


def every() -> list[dict]:
    """Flash's own profiles, then each extension's, the first of an id
    kept."""

    from . import extensions

    found: dict[str, dict] = {}
    for profile in built_in():
        found.setdefault(profile["id"], profile)
    try:
        installed = extensions.installed()
    except Exception:  # noqa: BLE001 -- the built-in ones still go
        installed = []
    for ext in installed:
        for profile in getattr(ext, "headphone_profiles", []) or []:
            found.setdefault(profile["id"], profile)
    return list(found.values())[:MAX_PROFILES]


def version(profiles: list[dict]) -> str:
    """A short tag that changes when any profile does, so a device asks
    again only then."""

    text = json.dumps(profiles, sort_keys=True)
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:10]
