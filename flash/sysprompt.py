import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Optional

import ollama

from . import providers

SHOW_TIMEOUT_SECONDS = 5

_NUM_CTX_RE = re.compile(r"^num_ctx\s+(\d+)", re.MULTILINE)
_CONTEXT_LENGTH_SUFFIX = ".context_length"


def get_system_prompt():
    """Get system prompt for the AI model."""

    with open(
        os.path.join(
            os.path.dirname(__file__),
            "system_prompt.txt"
        ),
        encoding="utf-8"
    ) as f:
        return f.read().strip()


def _auth(host: str) -> dict:
    """The header with HOST's API key, if it has one."""

    from . import workspace  # deferred: workspace is only needed here

    return workspace.auth_headers(host)


def _show_url(host: str) -> str:
    """Build the /api/show URL, tolerating a scheme-less OLLAMA_HOST.

    Ollama's own client accepts a bare `localhost:11434`, so Flash has to
    accept it too; urllib needs the scheme spelled out.
    """

    host = host.strip().rstrip("/")

    if "://" not in host:
        host = f"http://{host}"

    return f"{host}/api/show"


def think_level(host: str, model: str) -> Any:
    """What to ask MODEL for, to reason longer: the most it offers, or
    None for one that cannot reason apart from its answer."""

    try:
        shown = _show(host, model)
    except Exception:  # noqa: BLE001
        return None
    return level_from(shown if isinstance(shown, dict) else {}, model)


def level_from(shown: dict, model: str) -> Any:
    """think_level, from what Ollama said of MODEL."""

    capabilities = shown.get("capabilities")
    if not isinstance(capabilities, list) or "thinking" not in capabilities:
        return None
    # Some take a level rather than a yes.
    return "high" if "gpt-oss" in model.lower() else True


def _show(host: str, model: str) -> dict:
    """Ask Ollama for everything it knows about MODEL.

    Returns an empty dict when Ollama cannot be reached, so every caller
    degrades to "nothing known about this model" rather than an error.
    """

    if not model:
        return {}

    # An extension's provider says what its own models are.
    if providers.routed(model):
        try:
            return providers.show_payload(model)
        except ollama.ResponseError:
            return {}

    request = urllib.request.Request(
        _show_url(host),
        data=json.dumps({"model": model}).encode("utf-8"),
        headers={"Content-Type": "application/json", **_auth(host)},
        method="POST",
    )

    try:
        with urllib.request.urlopen(  # nosec B310 -- scheme forced to http
            request, timeout=SHOW_TIMEOUT_SECONDS
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return {}

    return payload if isinstance(payload, dict) else {}


def get_model_system_prompt(host: str, model: str) -> str:
    """Get the system prompt baked into MODEL by its Modelfile.

    Returns an empty string when the model defines none, or when Ollama
    cannot be reached; the caller falls back to Flash's prompt alone.
    Ollama's typed client drops the `system` field, so read it from
    /api/show directly. A preset ("@name") is asked about the model it
    runs on, so a preset with no system prompt of its own still gets
    the default one: its model's, with Flash's.
    """

    from . import routing  # deferred: routing reads the workspace

    model = routing.preset_model(model)
    return str(_show(host, model).get("system") or "").strip()


def model_sees_images(host: str, model: str) -> bool:
    """Whether MODEL reports Ollama's `vision` capability.

    Fails open: an unreachable Ollama, or one too old to report
    capabilities at all, answers True so the image is still attempted
    rather than blocked on missing metadata.
    """

    capabilities = _show(host, model).get("capabilities")

    if not isinstance(capabilities, list) or not capabilities:
        return True

    return "vision" in capabilities


def get_context_limit(
    host: str, model: str
) -> Optional[int]:
    """The token window MODEL pins in its Modelfile, or None.

    Deliberately not the architecture's maximum. A model that pins
    nothing runs in whatever Ollama defaults to, which is far smaller,
    so reporting the ceiling would tell the user they have room at the
    moment they are running out of it. None means nobody has said, and
    the caller says nothing rather than guessing.
    """

    match = _NUM_CTX_RE.search(
        str(_show(host, model).get("parameters") or "")
    )

    return int(match.group(1)) if match else None


def get_context_ceiling(
    host: str, model: str
) -> Optional[int]:
    """The longest window MODEL's architecture can do, or None.

    Never a window to run in by default. Ollama allocates the cache for
    whatever it is given, at load, whether or not a session ever fills
    it, so this number is for telling a user what they could ask for,
    not for asking on their behalf.
    """

    info = _show(host, model).get("model_info")

    if not isinstance(info, dict):
        return None

    for key, value in info.items():
        if key.endswith(_CONTEXT_LENGTH_SUFFIX) and isinstance(value, int):
            return value

    return None


def is_remote(host: str, model: str) -> bool:
    """Whether MODEL runs elsewhere, with no weights on this machine.

    Ollama answers /api/show for these from the manifest alone, so the
    architecture block comes back empty and anything derived from it is
    unknowable locally.
    """

    return bool(_show(host, model).get("remote_host"))
