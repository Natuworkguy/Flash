"""Flash's work on iPhone apps, on a real Mac with Apple's own tools: a
new app made, built, broken, mended, tested, used and checked, and what
Flash says of each. Needs nothing but Python and Xcode.

    python3 tests/ios/prove.py OUT_DIR [make|use|check]

make: a new app, its tests, a mistake mended, its icon. use: everything a
person does in it. check: every way of using it, and one that hangs. All
three when none is named.

Every picture and every word Apple's tools gave is kept in OUT_DIR, to
fix from when something is off. It ends with how many things held.
"""

import base64
import json
import shutil
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from flash import iosapp, ioscheck, simhands, xcode  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "ios-out").resolve()
OUT.mkdir(parents=True, exist_ok=True)
PART = sys.argv[2] if len(sys.argv) > 2 else ""
held: list[tuple[str, bool, float]] = []
ran: list[str] = []
made: dict = {}


def run(argv, seconds):
    started = time.time()
    out, err, code = xcode._plain_run(argv, seconds)
    n = len(ran) + 1
    ran.append(" ".join(argv)[:200])
    (OUT / "raw").mkdir(exist_ok=True)
    (OUT / "raw" / f"{n:03}.txt").write_text(
        f"$ {' '.join(argv)}\n({code}, {time.time() - started:.1f} s)\n"
        f"--- out\n{out[-60000:]}\n--- err\n{err[-20000:]}", encoding="utf-8")
    return out, err, code


def step(name, *parts):
    """Do the function below, say what it gave, and carry on whatever.
    PARTS: the parts of the proof it belongs to, every one when none."""

    def wrap(func):
        if PART and parts and PART not in parts:
            return func
        if "stuck" in made and "make" not in parts:
            held.append((f"(not tried) {name}", False, 0))
            return func
        print(f"\n===== {name}", flush=True)
        started = time.time()
        try:
            said = func()
            good = said is not False
        except Exception as exc:  # noqa: BLE001 -- the rest is still tried
            traceback.print_exc()
            good = False
            if "didn't start" in str(exc) or "didn't build" in str(exc):
                # Nothing after it can work: don't wait for each in turn.
                made["stuck"] = True
        took = time.time() - started
        held.append((name, good, took))
        print(f"----- {'OK' if good else 'BAD'} {name} ({took:.0f} s)",
              flush=True)
        return func

    return wrap


def need(ok, why):
    if not ok:
        raise AssertionError(why)


x = xcode.Xcode(run)
shots = OUT / "shots"
shots.mkdir(exist_ok=True)


def use(steps, bundle="", quiet=False):
    told = x.use(made["where"], bundle or made["bundle"], steps, shots,
                 lambda path, note: None, lambda words: None)
    print("  did:", "; ".join(told["done"]) or "-", flush=True)
    if told["error"]:
        print("  error:", told.get("at"), told["error"])
    for heard in told["answer"].get("heard") or []:
        print("  heard:", heard[:300])
    print(f"  ({told['answer'].get('seconds', 0):.1f} s for the last)")
    if not quiet:
        print(simhands.in_words(told["answer"], 40), flush=True)
    return told


@step("samples of what the tools say",
      "make")
def samples():
    for name, argv in {
        "sims": ["xcrun", "simctl", "list", "-j"],
        "ui": ["xcrun", "simctl", "help", "ui"],
        "first": ["xcodebuild", "-checkFirstLaunchStatus"],
        "prefs": ["defaults", "export", "com.apple.dt.Xcode", "-"],
    }.items():
        out, err, code = run(argv, 300)
        (OUT / f"{name}.txt").write_text(f"{code}\n{out}{err}",
                                         encoding="utf-8")
    print(x.version())
    print(x.status()[:3000])


@step("nothing is said to be missing",
      "make")
def nothing_missing():
    lacks = iosapp.missing("mac", run)
    print(json.dumps(lacks, indent=1))
    need(not [m for m in lacks if m["what"] in
              ("Xcode", "an iPhone simulator")], "said to lack what is here")


@step("a new app builds the first time")
def new_app():
    folder = Path(OUT.parent / "ios-work")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    made.update(iosapp.new_project("Water Log", folder, "com.example.flash"))
    made["where"] = x.target("")
    print(made)
    result = x.build(str(made["project"]), made["scheme"], made["where"])
    print(xcode.describe(result))
    need(result["ok"], "it did not build")
    need(not result["warnings"], result["warnings"])
    need(x.bundle_id(result["app"]) == "com.example.flash.waterlog",
         x.bundle_id(result["app"]))


@step("its own tests pass as made",
      "make")
def own_tests():
    result = x.build(str(made["project"]), made["scheme"], made["where"],
                     test=True)
    print(xcode.describe(result))
    need(result["ok"] and "2 run, 0 failed" in result.get("tests", ""),
         result.get("tests"))


@step("a mistake comes back with its file and line",
      "make")
def broken():
    page = made["folder"] / made["scheme"] / "ContentView.swift"
    good = (HERE / "ContentView.swift").read_text(encoding="utf-8")
    page.write_text(good.replace("Text(news)", "Text(nws)"),
                    encoding="utf-8")
    result = x.build(str(made["project"]), made["scheme"], made["where"])
    print(xcode.describe(result))
    page.write_text(good, encoding="utf-8")
    need(any("ContentView.swift:" in e and "nws" in e
             for e in result["errors"]), "no line for it")


@step("mended, it builds and goes on the simulator")
def mended():
    # A file nobody told the project about is in it all the same.
    shutil.copy(HERE / "ContentView.swift",
                made["folder"] / made["scheme"] / "ContentView.swift")
    (made["folder"] / made["scheme"] / "Extra.swift").write_text(
        "struct Extra { static let one = 1 }\n", encoding="utf-8")
    result = x.build(str(made["project"]), made["scheme"], made["where"])
    print(xcode.describe(result))
    need(result["ok"], "it did not build")
    made["app"] = result["app"]
    x.boot(made["where"], show=False)
    x.install(made["where"], result["app"])


@step("a picture becomes the icon",
      "make")
def icon():
    rough = OUT / "rough.png"
    rough.write_bytes(iosapp.plain_icon("Rough", 700))
    kept = iosapp.use_icon(made["folder"], rough, run)
    out, _, _ = run(["sips", "-g", "pixelWidth", "-g", "hasAlpha",
                     str(kept)], 60)
    print(out)
    need("1024" in out and "hasAlpha: no" in out, out)


@step("the hands start, and see the app by name",
      "use")
def look():
    told = use([])
    names = [t.get("label") for t in told["answer"].get("things") or []]
    need("Add" in names and "No drinks yet" in names, names)
    need(Path(told["shot"]).exists(), "no picture")


@step("a drink is added as a person would",
      "use")
def add():
    told = use([{"tap": "Add"}, {"type": "Cold tea", "into": "Drink"},
                {"set": "With ice", "to": "on"},
                {"set": "Amount", "to": "80%"},
                {"expect": "iced"}, {"tap": "Save"},
                {"gone": "New drink"}, {"expect": "Cold tea"}])
    need(not told["error"], told["error"])


@step("into its page and back",
      "use")
def there_and_back():
    told = use([{"tap": "Cold tea"}, {"wait_for": "All about Cold tea"},
                {"back": True}, {"expect": "Today"}])
    need(not told["error"], told["error"])


@step("scrolling to what is far down, and up again",
      "use")
def scroll():
    told = use([{"scroll_to": "Close by itself"}, {"swipe": "down"},
                {"scroll_to": "Get a tip"}], quiet=True)
    need(not told["error"], told["error"])


@step("the network answers",
      "use")
def network():
    told = use([{"tap": "Get a tip"},
                {"wait_for": "Tip arrived", "seconds": 60}])
    need(not told["error"], told["error"])


@step("clearing a field, sideways, the Home Screen and back",
      "use")
def more():
    told = use([{"tap": "Add"}, {"type": "Juce", "into": "Drink"},
                {"type": "Juice", "into": "Drink", "clear": True},
                {"turn": "landscape"}, {"expect": "Save"},
                {"turn": "portrait"}, {"tap": "Cancel"}, {"home": True},
                {"relaunch": True}, {"expect": "Cold tea"}])
    need(not told["error"], told["error"])
    need(any("reads 'Juice'" in d for d in told["done"]), told["done"])


@step("what is not there is said, not made up",
      "use")
def not_there():
    told = use([{"tap": "Pay now"}], quiet=True)
    need("Nothing on screen" in told["error"], told["error"])


@step("a crash is caught, with its report",
      "use")
def crash():
    began = time.time()
    told = use([{"scroll_to": "Close by itself"},
                {"tap": "Close by itself"}], quiet=True)
    need("closed by itself" in told["error"], told["error"] or "no error")
    report = ""
    for _ in range(20):
        fresh = [p for p in x.crash_files("WaterLog")
                 if p.stat().st_mtime >= began - 1]
        if fresh:
            report = xcode.crash_summary(fresh[0].read_text())
            break
        time.sleep(1)
    print(report[:1500])
    need("ContentView" in report or "WaterLog" in report, "no report")


@step("an app of Apple's can be used too",
      "use")
def settings():
    told = use([{"tap": "General"}, {"wait_for": "About"}],
               bundle="com.apple.Preferences")
    need(not told["error"], told["error"])


@step("tried every way people meet it",
      "check")
def every_way():
    folder = OUT / "check"
    folder.mkdir(exist_ok=True)
    checker = ioscheck.Checker(
        x, made["app"], made["bundle"], "WaterLog", x.version(), folder,
        lambda path, note, device: print("  picture:", note, device),
        lambda words: print("  now:", words, flush=True))
    results = checker.run(
        x.sims(), made["where"], list(ioscheck.WAYS),
        [{"tap": "Add"}, {"type": "Milk", "into": "Drink"}, {"tap": "Save"},
         {"expect": "Milk"}, {"tap": "Get a tip"},
         {"wait_for": "Tip arrived", "seconds": 60}],
        [{"expect": "Milk"}])
    print(ioscheck.report(results))
    by = {r["way"]: r for r in results}
    for way in ("first open", "opened again", "dark mode", "larger text",
                "large phone"):
        need(not by[way]["bad"] and not by[way].get("skipped"), by[way])
    offline = by["no network"]
    need(not offline.get("skipped") and "Tip arrived" in str(
        offline["notes"]), offline)
    need("You are offline" in json.dumps(offline["answer"]),
         "the app did not think it was offline")
    need(len(checker.shots) >= 6, checker.shots)


@step("an app that stops answering is said to hang",
      "check")
def hang():
    shot = str(shots / "hang.png")
    hands = simhands.hands(made["where"]["udid"], run, x.version())
    hands.ask("open", 120, bundle=made["bundle"], fresh=True)
    began = time.time()
    try:
        hands.ask("scroll_to", what="Stop answering")
        answer = hands.ask("tap", what="Stop answering", shot=shot)
        print(answer.get("error"), answer.get("heard"),
              answer.get("seconds"))
        need(float(answer.get("seconds") or 0) > ioscheck.SLOW_SECONDS,
             "it did not notice")
    except simhands.NotAnswering as exc:
        print("said:", str(exc)[:600])
        print(x.backtrace("WaterLog")[:1200])
    print(f"{time.time() - began:.0f} s")


def small(path):
    """A picture small enough to read out of the log."""

    little = OUT / f"small-{path.stem}.jpg"
    run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "45",
         "--resampleWidth", "230", str(path), "--out", str(little)], 60)
    print(f"PICTURE {path.stem} "
          + base64.b64encode(little.read_bytes()).decode())


for picture in [*sorted((OUT / "check").glob("*.png")),
                *sorted(shots.glob("*.png"))[-8:]]:
    small(picture)
simhands.let_go()
run(["xcrun", "simctl", "shutdown", "all"], 120)
print("\n===== in all")
for said, good, took in held:
    print(f"{'OK ' if good else 'BAD'} {took:5.0f} s  {said}")
sys.exit(0 if all(good for _, good, _ in held) else 1)
