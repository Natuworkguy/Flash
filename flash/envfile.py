"""Persists NAME=VALUE pairs to Flash's dotenv file."""

import os
from pathlib import Path


def _format_value(value: str) -> str:
    if value == "" or any(c in value for c in " \t#\"'"):
        return '"' + value.replace('"', '\\"') + '"'
    return value


def set_env_var(path: str, name: str, value: str) -> None:
    """Create or update a NAME=VALUE line in the env file at path."""

    file = Path(path)
    lines = (
        file.read_text(encoding="utf-8").splitlines()
        if file.exists()
        else []
    )

    new_line = f"{name}={_format_value(value)}"
    prefix = f"{name}="

    for i, line in enumerate(lines):
        if line.strip().startswith(prefix):
            lines[i] = new_line
            break
    else:
        lines.append(new_line)

    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The settings file may contain private keys. Create it privately
    # from the first byte, rather than tightening permissions later.
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")


def unset_env_var(path: str, name: str) -> bool:
    """Remove NAME's line from the env file at path.

    Returns True if a line was removed.
    """

    file = Path(path)
    if not file.exists():
        return False

    prefix = f"{name}="
    lines = file.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if not line.strip().startswith(prefix)]

    if len(kept) == len(lines):
        return False

    text = "\n".join(kept) + ("\n" if kept else "")
    file.write_text(text, encoding="utf-8")
    return True
