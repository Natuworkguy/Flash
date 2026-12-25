import os
import sys
import time
import traceback

_log = os.environ.get("PROBE_LOG")
if _log:
    def _hook(name, args):
        if name in ("subprocess.Popen", "os.system"):
            try:
                who = [f"{os.path.basename(f.filename)}:{f.lineno}"
                       for f in traceback.extract_stack()
                       if "flash" in f.filename.lower()
                       and "probe" not in f.filename][-3:]
                command = str(args[1] if len(args) > 1 else args)[:260]
                with open(_log, "a", encoding="utf-8") as out:
                    out.write(f"{time.time():.1f} {os.getpid()} "
                              f"{command}"
                              f"  <- {' '.join(who)}\n")
            except OSError as error:
                print(f"Probe log unavailable: {error}", file=sys.stderr)
    sys.addaudithook(_hook)
