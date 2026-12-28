"""Bridge to the installed ChatGPT extension’s explicit voice route."""

import os
from pathlib import Path

from . import extensions, people


def voice_guarded() -> bool:
    """No speech dependencies needed unless an owner identity was taught."""
    # The index is absent on first install, where the normal voice path
    # cannot identify a speaker either. Fail closed if a trained identity
    # exists but optional voice libraries are not installed.
    if (os.environ.get("VOICE_PRINT") or "on").strip().lower() == "off":
        return False
    if (os.environ.get("VOICE_PRINT_FOR") or "").strip().lower() == "wake":
        return False
    try:
        from . import voiceprint
    except ImportError:
        return (Path.home() / ".flash" / "voiceprint" / "people.json").exists()
    return voiceprint.guards() and voiceprint.owner_taught()


def handle(body: dict, *, local_browser: bool) -> dict:
    action = body.get("action")
    if (
        not local_browser
        or people.current() != people.OWNER
        or people.device()
    ):
        if action == "status":
            return {
                "ready": False,
                "reason": "Only the local owner can use GPT-Live.",
            }
        raise ValueError("Only the local owner can start GPT-Live.")
    if voice_guarded():
        if action == "status":
            return {
                "ready": False,
                "reason": "Voice identity protection uses the Flash route.",
            }
        raise ValueError("GPT-Live cannot replace voice identity protection.")
    if action == "alive":
        return {"alive": True}
    extension = extensions.find("chatgpt")
    if extension is None or not (extension.path / "live.py").is_file():
        if action == "status":
            return {
                "ready": False,
                "reason": "Update the ChatGPT extension for GPT-Live.",
            }
        raise ValueError("Update the ChatGPT extension first.")
    if action not in ("status", "start"):
        raise ValueError("Unknown GPT-Live request.")
    request = {"action": action}
    if action == "start":
        if body.get("consent") is not True:
            raise ValueError("A GPT-Live session must be started explicitly.")
        sdp = body.get("sdp")
        if not isinstance(sdp, str) or len(sdp.encode()) > 65536:
            raise ValueError("Invalid GPT-Live audio offer.")
        request.update(sdp=sdp, consent=True)
    result = extensions._ask_program(
        extension, ["python", "./live.py"], "GPT-Live", 35, request
    )
    if not result.get("ok"):
        if action == "status":
            return {"ready": False, "reason": "GPT-Live is not ready."}
        raise ValueError(result.get("error") or "GPT-Live could not start.")
    if action == "status":
        return {
            "ready": result.get("ready") is True,
            "reason": "Not enabled by the owner."
            if not result.get("ready")
            else "",
        }
    return {"id": result["id"], "sdp": result["sdp"]}
