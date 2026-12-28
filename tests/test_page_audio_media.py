"""Exercise the actual audio card's Now Playing handlers, without a Mac.

The OS action callback is simulated; the production card, audio events and
position updates are executed in Node, not replaced with a second player.
"""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node is needed for page tests")
class AudioMediaTests(unittest.TestCase):
    def test_card_and_system_controls_share_the_same_player(self):
        page = (Path(__file__).resolve().parents[1] /
                "flash/web/index.html").read_text(encoding="utf-8")
        source = page[page.index("const AUDIO_SPEEDS"):page.index(
            "function attachment(entry)")]
        script = r"""
const assert = require("node:assert/strict");
const handlers = new Map([["togglemicrophone", () => {}]]);
const originalMic = handlers.get("togglemicrophone");
const media = {
  playbackState: "none", metadata: null, position: null,
  setActionHandler(name, action) {
    // Some WebKit versions do not implement all of the actions.
    if (name === "seekbackward") throw new Error("unsupported");
    if (action) handlers.set(name, action); else handlers.delete(name);
  },
  setPositionState(position) { this.position = position; }
};
Object.defineProperty(global, "navigator", {
  value: {mediaSession: media}, configurable: true
});
global.MediaMetadata = class {
  constructor(info) { Object.assign(this, info); }
};
const pageEvents = {};
global.window = {addEventListener(name, cb) { pageEvents[name] = cb; }};
global.document = {body: {appendChild(audio) { audio.isConnected = true; }}};
const audios = [];
global.Audio = class {
  constructor() {
    Object.assign(this, {paused: true, ended: false, currentTime: 0,
      duration: 60, playbackRate: 1, isConnected: false});
    audios.push(this);
  }
  async play() {
    if (this.fail) throw new Error("cannot play");
    this.paused = false;
    this.ended = false;
    this.onplay?.();
    this.onplaying?.();
  }
  pause() { this.paused = true; this.onpause?.(); }
  remove() { this.isConnected = false; }
};
function element() {
  return {dataset: {}, classList: {toggle() {}, add() {}},
    setAttribute(k, v) { this[k] = v; },
    getContext() {
      return {setTransform() {}, clearRect() {}, fillRect() {}};
    },
    addEventListener() {}};
}
global.el = () => {
  const children = {};
  return Object.assign(element(), {
    querySelector(name) { return children[name] ||= element(); }
  });
};
global.icon = name => name;
global.fileUrl = entry => "/file/" + entry.id;
global.devicePixelRatio = 1;
global.getComputedStyle = () => ({getPropertyValue() {return "#fff";}});
global.fetch = async () => ({
  ok: true, blob: async () => new Blob(["fixture"])
});
global.IntersectionObserver = class { observe() {} disconnect() {} };
global.ResizeObserver = class { observe() {} };
global.requestAnimationFrame = () => {};
"""
        checks = r"""
(async () => {
  const card = audioPlayer({id: "a", name: "Test audio"});
  const first = audios[0], button = card.querySelector(".audio-play");
  await button.onclick();
  assert.equal(first.paused, false);
  assert.equal(first.isConnected, true);
  assert.equal(button["aria-label"], "Pause");
  assert.equal(media.playbackState, "playing");
  assert.equal(media.metadata.title, "Test audio");

  first.currentTime = 14;
  first.ontimeupdate();
  handlers.get("pause")();
  assert.equal(first.paused, true);
  assert.equal(button["aria-label"], "Play");
  assert.equal(media.playbackState, "paused");
  assert.equal(media.position.position, 14);

  handlers.get("play")();
  assert.equal(first.paused, false);
  assert.equal(button["aria-label"], "Pause");
  assert.equal(media.playbackState, "playing");
  button.onclick();
  assert.equal(first.paused, true);
  assert.equal(media.playbackState, "paused");
  await button.onclick();
  assert.equal(media.playbackState, "playing");
  assert.equal(first.currentTime, 14);
  card.querySelector(".audio-speed").onclick();
  first.onratechange();
  assert.equal(media.position.playbackRate, 1.25);
  handlers.get("seekto")({seekTime: 28});
  assert.equal(first.currentTime, 28);
  handlers.get("seekforward")({seekOffset: 100});
  assert.equal(first.currentTime, 60);

  const stalePause = handlers.get("pause");
  const other = audioPlayer({id: "b", name: "Second audio"});
  await other.play();
  const second = audios[1];
  assert.equal(first.paused, true);
  assert.equal(first.isConnected, false);
  first.onpause(); // a late event from the old card
  stalePause(); // a queued old action
  assert.equal(second.paused, false);
  assert.equal(media.playbackState, "playing");
  assert.equal(media.metadata.title, "Second audio");
  assert.equal(handlers.get("togglemicrophone"), originalMic);

  handlers.get("stop")();
  assert.equal(second.paused, true);
  assert.equal(second.currentTime, 0);
  assert.equal(other.querySelector(".audio-play")["aria-label"], "Play");
  assert.equal(media.playbackState, "none");
  assert.equal(handlers.has("pause"), false);
  assert.equal(handlers.get("togglemicrophone"), originalMic);

  await other.play();
  second.paused = second.ended = true;
  second.onended();
  assert.equal(media.playbackState, "none");
  assert.equal(handlers.has("play"), false);

  second.fail = true;
  await assert.rejects(other.play());
  assert.equal(media.playbackState, "none");
  second.fail = false;
  await other.play();
  pageEvents.pagehide();
  assert.equal(second.paused, true);
  assert.equal(media.playbackState, "none");

  // No Media Session support must not break the card's ordinary controls.
  delete navigator.mediaSession;
  await card.play();
  assert.equal(first.paused, false);
  button.onclick();
  assert.equal(first.paused, true);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        # URL.createObjectURL is Node's real implementation for the fixture.
        result = subprocess.run(  # nosec B603
            [shutil.which("node") or "node", "-e",
             script + "\n" + source + "\n" + checks],
            capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_browser_audio_pauses_and_resumes(self):
        # Actual HTMLAudioElement playback; invoke the registered callbacks
        # as Now Playing would. The physical macOS controls need a Mac.
        import base64
        import io
        import wave

        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        page = (Path(__file__).resolve().parents[1] /
                "flash/web/index.html").read_text(encoding="utf-8")
        source = page[page.index("const AUDIO_SPEEDS"):page.index(
            "function attachment(entry)")]
        wav = io.BytesIO()
        with wave.open(wav, "wb") as data:
            data.setnchannels(1)
            data.setsampwidth(2)
            data.setframerate(8000)
            data.writeframes(bytes(8000 * 2 * 10))
        encoded = base64.b64encode(wav.getvalue()).decode("ascii")
        with sync_playwright() as playwright:
            browser = None
            for channel in ("msedge", "chrome", None):
                try:
                    browser = playwright.chromium.launch(channel=channel)
                    break
                except Error:
                    continue
            if browser is None:
                self.skipTest("no local Chromium browser")
            try:
                tab = browser.new_page()
                tab.route("https://flash-audio.test/**", lambda route:
                          route.fulfill(content_type="text/html",
                                        body="<main></main>"))
                tab.goto("https://flash-audio.test/")
                tab.evaluate("""(wav) => {
                  const session = navigator.mediaSession;
                  if (!session) throw new Error("No Media Session");
                  window.actions = {};
                  const register = session.setActionHandler.bind(session);
                  session.setActionHandler = (name, action) => {
                    register(name, action);
                    window.actions[name] = action;
                  };
                  window.el = (tag, cls) => {
                    const e = document.createElement(tag);
                    e.className = cls; return e;
                  };
                  window.icon = name => name;
                  window.fileUrl = () => "data:audio/wav;base64," + wav;
                }""", encoded)
                tab.add_script_tag(content=source + """
                  document.querySelector("main").appendChild(
                    audioPlayer({id: "test", name: "Test audio", size: 160044})
                  );
                  window.snapshot = () => ({paused: audioNow?.paused,
                    time: audioNow?.currentTime,
                    state: navigator.mediaSession.playbackState});
                """)
                tab.click(".audio-play")
                tab.wait_for_function(
                    "snapshot().state === 'playing' && snapshot().time > .1")
                tab.evaluate("actions.pause()")
                tab.wait_for_function(
                    "snapshot().paused && snapshot().state === 'paused'")
                position = tab.evaluate("snapshot().time")
                tab.wait_for_timeout(250)
                self.assertAlmostEqual(tab.evaluate("snapshot().time"),
                                       position, delta=0.06)
                self.assertEqual(
                    tab.get_attribute(".audio-play", "aria-label"),
                    "Play")
                tab.evaluate("actions.play()")
                tab.wait_for_function(
                    "at => snapshot().time > at + .1 && !snapshot().paused",
                    arg=position)
                self.assertEqual(tab.evaluate("snapshot().state"), "playing")
                tab.click(".audio-play")
                tab.wait_for_function(
                    "snapshot().paused && snapshot().state === 'paused'")
            finally:
                browser.close()
