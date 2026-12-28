"""One spark's shift, as a Flash of its own in the background.

    python -m flash.spark_worker SPARK_ID

Started by the keeper (sparks.py, through shiftproc.py) for each shift that
comes due, so several sparks work at once and none has to share a working
folder, a running command or a System One request with another. It does what
the keeper did on its thread: reads the model settings afresh, connects the
apps the user has connected, and runs the one shift, which files its report
in the spark's file. The keeper hears it ended and says so.

Stop works as it did: the spark's file says stop, which the shift reads at its
next step, and SIGUSR1 ends the command it is running now."""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import threading
from pathlib import Path

GRACE_SECONDS = 20.0   # how long a shift told to go has to end on its own


def main(spark_id: str) -> int:
    # A spark's relative paths mean home, as they do for the keeper
    # started at login.
    os.chdir(Path.home())

    from .paths import migrate_profile

    for conflict in migrate_profile():
        print(f"Older Flash data kept separately in {conflict}.",
              file=sys.stderr)

    from . import ai, connectors, shiftproc, sparks
    from . import tools as flash_tools

    if sparks.find(spark_id) is None:
        return 1
    # Its file kept fresh, so a keeper that did not start it knows the
    # shift is still going.
    threading.Thread(target=shiftproc.beat, args=(spark_id,),
                     daemon=True).start()
    ai.refresh_config()
    connectors.start()

    def stop_command(*_args) -> None:
        flash_tools.stop_commands(sparks.commands_of(spark_id))

    sig = getattr(signal, "SIGUSR1", None)
    if sig is not None:
        signal.signal(sig, stop_command)

    def end(*_args) -> None:
        # Told to go (the keeper is stopping, or the machine is): the shift
        # is called off at its next step.
        with contextlib.suppress(Exception):
            sparks.stop(spark_id)
        stop_command()
        # A shift waiting on its model does not read the stop until the
        # model answers: it gets a little while to file what it has, then
        # the process ends anyway. The keeper puts its work back for the
        # next shift.
        timer = threading.Timer(GRACE_SECONDS, lambda: os._exit(1))
        timer.daemon = True
        timer.start()

    signal.signal(signal.SIGTERM, end)
    try:
        sparks.shift(spark_id)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"{exc.__class__.__name__}: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    code = main(sys.argv[1])
    # The connected apps' threads must not keep the process alive once the
    # shift has ended.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
