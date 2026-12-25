import sys

from . import interrupt, quiet

# Before anything is started: no console windows on Windows.
quiet.start()

# From the first moment, so a Ctrl+C while Flash is still loading asks
# for a second press rather than ending it with a traceback.
if interrupt.started_as_cli(sys.argv):
    interrupt.guard()

try:
    import colorama
except ModuleNotFoundError:
    # Not installed yet: flash.__main__ installs what Flash needs.
    colorama = None

if colorama is not None:
    colorama.just_fix_windows_console()

    # None on pythonw, where there is nowhere to print.
    if sys.stdout is not None and sys.stdout.isatty():
        print(
            colorama.ansi.set_title("FLASH CLI"),
            end=""
        )
