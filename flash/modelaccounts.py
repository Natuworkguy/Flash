"""Which account a model runs on, when more than one reaches it.

Two providers can reach the same service through different accounts,
say a plan and a key billed by use: each says so with an "account" in
its extension's manifest (group, label, detail). The user can make one
account of a group the default. From then on:

- A name that says no account runs on the default one, whichever
  provider it was written with: @acme/large and @acme-key/large are
  both the default account's large.
- "@acme:key/large" is that model on the account labelled Key, picked
  on purpose. Every list of models names those of the other accounts
  this way, so a picker that sends back the name it was given says
  which account was picked without knowing about any of this.

Nothing here ever moves a model to another account by itself. A model
the default account does not have is refused in words, and so is one
whose default account is gone: running it elsewhere could cost money
the user did not mean to spend. With no default set, names mean what
they always did.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Optional

from ollama import ResponseError

from . import workspace

FILE = "model-accounts.json"
PREFIX = "@"
# What a name can end with that is not the model's own (routing.py).
ONLINE = ":online"

_lock = threading.Lock()


class NotOnAccount(ResponseError):
    """The default account cannot run what was asked, and nothing else
    was asked to."""


def slug(label: str) -> str:
    """An account's label as it is written in a model's name."""

    return re.sub(r"[^a-z0-9]+", "-", str(label).lower()).strip("-")


# The accounts there are ---------------------------------------------------


def _declared() -> dict[str, dict]:
    """Every provider here that is an account of a service."""

    from . import providers  # deferred: providers reads this module

    return providers.declared_accounts()


def _saved() -> dict[str, dict]:
    found = workspace._read(FILE, {})  # pylint: disable=W0212
    if not isinstance(found, dict):
        return {}
    return {str(k): v for k, v in found.items()
            if isinstance(v, dict) and v.get("provider")}


def default_of(group: str) -> str:
    """The provider GROUP's models run on by default, "" for none set."""

    return str((_saved().get(group) or {}).get("provider") or "")


def _word(provider: str, declared: dict[str, dict]) -> str:
    """How PROVIDER's account is written in a name: its label, or its
    own name where two accounts of the group share a label."""

    mine = declared[provider]
    word = slug(mine["label"])
    same = [p for p, a in declared.items()
            if a["group"] == mine["group"] and slug(a["label"]) == word]
    return word if word and len(same) == 1 else provider


def listed_as(provider: str,
              declared: Optional[dict[str, dict]] = None) -> str:
    """What stands before the slash in the names of PROVIDER's models:
    its name, or group:account when another account is the default."""

    declared = _declared() if declared is None else declared
    mine = declared.get(provider)
    if mine is None:
        return provider
    default = default_of(mine["group"])
    if not default or default == provider:
        return provider
    return f"{mine['group']}:{_word(provider, declared)}"


def for_pickers() -> dict[str, dict]:
    """The accounts by what stands before the slash in a model's name:
    {"group", "label", "detail"}, and with a default set, whether it is
    this one and the provider it runs on ("route"). A provider's plain
    name is there too, as the default account, which is where it goes."""

    declared = _declared()
    out: dict[str, dict] = {}
    for provider, account in declared.items():
        default = default_of(account["group"])
        if not default:
            out[provider] = dict(account)
            continue
        out[listed_as(provider, declared)] = {
            **account, "route": provider, "default": provider == default}
        if provider != default and default in declared:
            out[provider] = {**declared[default], "route": default,
                             "default": True}
    return out


def groups() -> list[dict]:
    """Each service with more than one account, or with a default set,
    for Settings: its accounts and which is the default."""

    declared, saved = _declared(), _saved()
    out = []
    for group in sorted({a["group"] for a in declared.values()}
                        | set(saved)):
        mine = {p: a for p, a in declared.items() if a["group"] == group}
        default = default_of(group)
        if len(mine) < 2 and not default:
            continue
        if not mine:
            # Its extension is gone: nothing to choose, and nothing of
            # it can be run. Kept, for when it comes back.
            continue
        out.append({
            "group": group, "default": default,
            "label": str((mine.get(default) or saved.get(group) or {})
                         .get("label") or ""),
            "here": not default or default in mine,
            "accounts": [{"provider": p, "label": a["label"],
                          "detail": a["detail"], "word": _word(p, declared),
                          "default": p == default}
                         for p, a in mine.items()]})
    return out


def _find(group: str, asked: str,
          declared: dict[str, dict]) -> str:
    """The provider of GROUP that ASKED names: by its label as a name
    writes it, its label, or the provider's own name. "" for none."""

    asked = asked.strip().lower()
    mine = [p for p, a in declared.items() if a["group"] == group]
    return next((p for p in mine if p == asked), "") or next(
        (p for p in mine if _word(p, declared) == asked
         or slug(declared[p]["label"]) == slug(asked)), "")


def set_default(group: str, account: str) -> str:
    """GROUP's models run on ACCOUNT (a provider's name or its label)
    unless a name says otherwise; "" or "none" leaves it to each name.
    The provider that is the default now."""

    group = str(group or "").strip().lstrip(PREFIX).lower()
    declared = _declared()
    known = sorted({a["group"] for a in declared.values()})
    if group not in known and group not in _saved():
        raise ValueError(
            f"No service called {group!r} has accounts here."
            + (f" There is {', '.join(known)}." if known else ""))
    account = str(account or "").strip()
    provider = ""
    if account.lower() not in ("", "none", "off", "clear"):
        provider = _find(group, account, declared)
        if not provider:
            labels = ", ".join(a["label"] for a in declared.values()
                               if a["group"] == group)
            raise ValueError(f"@{group} has no account called {account!r}."
                             f" It has {labels}.")
    with _lock:
        saved = _saved()
        if provider:
            saved[group] = {"provider": provider,
                            "label": declared[provider]["label"]}
        else:
            saved.pop(group, None)
        workspace._write(FILE, saved)  # pylint: disable=W0212
    return provider


# One model on another account ----------------------------------------------


def _key(name: str, leads: tuple[str, ...]) -> str:
    """NAME as it compares: no case, a version's dots as dashes, and
    without the service's name in front."""

    n = re.sub(r"(?<=\d)\.(?=\d)", "-", str(name).strip().lower())
    for lead in sorted(leads, key=len, reverse=True):
        for end in ("-", "/"):
            if n.startswith(lead + end) and len(n) > len(lead) + 1:
                return n[len(lead) + 1:]
    return n


def _family(key: str) -> str:
    """KEY without its version: large-5-5 is a large."""

    return re.sub(r"(-(\d[\w]*|latest))+$", "", key)


def same_model(name: str, offered: list[str],
               leads: tuple[str, ...]) -> str:
    """The one of OFFERED that is NAME on another account: by the same
    name however its version is written, or where one account names a
    model without a version ("large", whichever is current) and the
    other with one. Never another version. "" for none."""

    if name in offered:
        return name
    want = _key(name, leads)
    keys = [(_key(o, leads), o) for o in offered]
    for key, found in keys:
        if key == want:
            return found
    family = _family(want)
    for key, found in keys:
        if (want == family and _family(key) == want) or (
                want != family and key == family):
            return found
    return ""


def _offered(provider: str, wait: bool) -> list[str]:
    from . import providers

    return [str(e.get("name")) for e in
            providers.provider_models(provider, wait=wait)]


# What a name means --------------------------------------------------------


def _parts(model: str) -> Optional[tuple[str, str, str]]:
    """"@acme:key/large" as ("acme", "key", "large"), None if it is not
    shaped like a provider's model."""

    if not model.startswith(PREFIX):
        return None
    head, slash, name = model[len(PREFIX):].partition("/")
    head, _, account = head.lower().partition(":")
    return (head, account, name) if head and slash and name else None


def settle(model: Any, wait: bool = True) -> str:
    """MODEL by the name that says where it runs: "@provider/model" on
    the default account (or where no default is set), and
    "@group:account/model" on another one the name asks for. Raises
    NotOnAccount when the default account cannot run it. WAIT: a
    provider never asked for its models yet is waited for."""

    model = str(model or "").strip()
    parts = _parts(model)
    if parts is None:
        return model
    head, account, name = parts
    declared = _declared()
    if account:
        provider = _find(head, account, declared)
        if not provider:
            have = ", ".join(
                f"@{head}:{_word(p, declared)}" for p, a in declared.items()
                if a["group"] == head)
            raise NotOnAccount(
                f"@{head} has no account called {account!r} here."
                + (f" It has {have}." if have else ""), 404)
        return f"{PREFIX}{listed_as(provider, declared)}/{name}"
    group = declared[head]["group"] if head in declared else head
    default = default_of(group)
    if not default or default == head:
        return model
    if head not in declared and not any(
            a["group"] == head for a in declared.values()):
        return model  # no account of anything: its own provider
    if default not in declared:
        label = (_saved().get(group) or {}).get("label") or default
        raise NotOnAccount(
            f"{label}, the default account for @{group}, is not connected "
            "here now: its extension is off or gone. Nothing was sent to "
            "another account. Turn it back on, or pick another default in "
            "Settings, General, Model picker.", 404)
    online = name.lower().endswith(ONLINE)
    plain = name[:-len(ONLINE)] if online else name
    offered = _offered(default, wait)
    found = same_model(plain, offered, (group, head, default)) \
        if offered else plain
    if not found:
        label = declared[default]["label"]
        others = [f"{PREFIX}{listed_as(p, declared)}/{plain}"
                  for p, a in declared.items()
                  if a["group"] == group and p != default
                  and (p == head or head not in declared)]
        raise NotOnAccount(
            f"{plain} is not on {label}, the default account for @{group}, "
            "and Flash does not move to another account by itself."
            + (f" To run it there anyway, pick {others[0]}."
               if others else ""), 404)
    return f"{PREFIX}{default}/{found}{name[len(plain):]}"


def shown(model: Any) -> str:
    """MODEL as settle() has it, or as it is when it cannot be run:
    for a menu, a badge or a comparison. Never waits, never fails."""

    try:
        return settle(model, wait=False)
    except Exception:  # noqa: BLE001 -- shown as written
        return str(model or "").strip()


def settled(model: Any) -> str:
    """shown(), but a provider never asked for its models yet is waited
    for: for a call that is about to be made."""

    try:
        return settle(model)
    except Exception:  # noqa: BLE001 -- the call itself says why
        return str(model or "").strip()


def same(one: Any, other: Any) -> bool:
    """Whether two names are one model on one account."""

    return bool(one) and shown(one) == shown(other)


def route(model: str) -> tuple[str, str]:
    """MODEL as (provider, its name there), once settled."""

    head, account, name = _parts(settle(model)) or ("", "", "")
    if account:
        head = _find(head, account, _declared())
    return head, name


def plain(model: Any) -> str:
    """MODEL as "@provider/model", the account it ran on said by its
    provider: what health, speed and the log are kept under."""

    model = str(model or "")
    if not model.startswith(PREFIX):
        return model
    parts = _parts(shown(model))
    if parts is None or not parts[1]:
        return shown(model)
    provider = _find(parts[0], parts[1], _declared())
    return f"{PREFIX}{provider}/{parts[2]}" if provider else model


def account_of(model: Any) -> Optional[dict]:
    """The account MODEL runs on: {"provider", "group", "label",
    "detail", "default"}, or None when it is no account's."""

    parts = _parts(plain(model))
    declared = _declared()
    if parts is None or parts[0] not in declared:
        return None
    mine = declared[parts[0]]
    return {"provider": parts[0], **mine,
            "default": default_of(mine["group"]) == parts[0]}


def elsewhere(model: Any) -> bool:
    """Whether MODEL is on an account that is not its service's default:
    one Flash only uses when a name asks for it."""

    found = account_of(model)
    return bool(found and default_of(found["group"])
                and not found["default"])


def picked(model: str, asked: str) -> str:
    """MODEL, found in a list by the words ASKED: kept as it is when
    ASKED says which account, else the same model on the default one.
    Raises NotOnAccount when it is not there."""

    parts = _parts(model)
    if parts is None or not parts[1]:
        return model
    if asked.strip().startswith(PREFIX) and ":" in asked.partition("/")[0]:
        return model
    provider = _find(parts[0], parts[1], _declared())
    return settle(f"{PREFIX}{provider or parts[0]}/{parts[2]}")


def one_each(names: list[str]) -> list[str]:
    """NAMES settled, each once, in their order."""

    return list(dict.fromkeys(shown(n) for n in names))


# In words -----------------------------------------------------------------


def moved(asked: str, answered: str) -> str:
    """What to say when ANSWERED, which took over from ASKED, is on
    another account than the default: "" when it is not."""

    now, was = account_of(answered), account_of(asked)
    if now is None or not elsewhere(answered) or (
            was is not None and was["provider"] == now["provider"]):
        return ""
    detail = f" ({now['detail']})" if now.get("detail") else ""
    return f"on your {now['label']} account{detail}"


def stayed(model: str) -> str:
    """What to add when MODEL failed on its default account and nothing
    else was asked to answer: that it went to no other one."""

    mine = account_of(model)
    if mine is None or not mine["default"]:
        return ""
    others = [a["label"] for p, a in _declared().items()
              if a["group"] == mine["group"] and p != mine["provider"]]
    if not others:
        return ""
    return (f" It ran on {mine['label']}, your default account, and was "
            f"not sent to {' or '.join(others)}: pick a model there to go on.")


def in_use(host: str = "") -> list[tuple[str, str]]:
    """The models set up by name, each with what uses it."""

    import os

    from . import modelchain, routing, sparks

    found = [(os.getenv("MODEL") or "", "new chats"),
             (sparks.default_model(), "new sparks")]
    found += [(s.model, s.name) for s in sparks.all_sparks()]
    for name, preset in routing.presets().items():
        found.append((str(preset.get("model") or ""), f"the preset @{name}"))
    for model, chain in modelchain.all_fallbacks().items():
        found += [(m, f"the fallbacks of {model}") for m in chain]
    return [(m, by) for m, by in found if m]


def missing(group: str) -> list[dict]:
    """What is set up on a model of GROUP that its default account does
    not have, so it stops until another is picked."""

    declared = _declared()
    out = []
    for model, by in in_use():
        parts = _parts(model)
        if parts is None or parts[1]:
            continue
        mine = declared.get(parts[0], {}).get("group", parts[0])
        if mine != group:
            continue
        try:
            settle(model)
        except NotOnAccount:
            out.append({"model": parts[2], "used_by": by})
        except Exception:  # noqa: BLE001  # nosec B112
            continue
    return out
