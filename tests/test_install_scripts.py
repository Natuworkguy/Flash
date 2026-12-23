# pylint: disable=C0114,C0116
"""The installers leave Home Assistant out unless it is asked for."""

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
bash = shutil.which("bash")


@pytest.mark.skipif(bash is None, reason="needs bash")
@pytest.mark.parametrize("given, wanted", [
    ([], "no"), (["--no-home-assistant"], "no"), (["--yes"], "no"),
    (["--home-assistant"], "yes")])
def test_the_shell_installer_leaves_home_assistant_out(given, wanted):
    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    start = script.index('BRANCH="main"\n')
    end = script.index("done\n", start) + len("done\n")
    done = subprocess.run(  # nosec B603
        [bash, "-c", script[start:end] + 'echo "$HOME_ASSISTANT"', "x",
         *given], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == wanted
    # Nothing in it asks, either.
    assert "Set up Home Assistant too, for your lights" not in script


def test_the_windows_installer_leaves_home_assistant_out():
    script = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert ("$WantHA = [bool]$HomeAssistant -and -not $NoHomeAssistant"
            in script)
    assert "Read-Host" not in script
