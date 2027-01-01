"""Flash's normal providers, speech paths and settings against Onyx HTTP."""

import base64
import io
import json
import os
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from flash import (
    access,
    imagine,
    onyx3,
    people,
    providers,
    systemone,
    tools,
    voice,
    web,
)

MODEL = "@onyx3/onyx3"
QUESTION = {"safe": {"type": "noul", "instructions": "Is this safe?"}}


def _wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x01\x00" * 220)
    return out.getvalue()


class OnyxServer:
    def __init__(self):
        self.capabilities = ["completion", "tools", "decision",
                             "audio_input", "transcription", "speech"]
        self.sent = []
        self.verdict = {"answers": {"safe": {"noul": 0.25}}}
        self.audio = _wav()
        self.key = "test-connection-key"
        self.chat_error = ""
        self.picture = ""

    def handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                return

            def _send(self, status, body, kind="application/json"):
                data = body if isinstance(body, bytes) else \
                    json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self):
                if self.headers.get("Authorization") == \
                        f"Bearer {server.key}":
                    return True
                self._send(401, {"error": "No access"})
                return False

            def do_GET(self):
                if not self._authorized():
                    return
                server.sent.append((self.path, None))
                self._send(200, {"data": [{
                    "id": "onyx3", "capabilities": server.capabilities,
                    "context": 4096, "vision": {"resolution": 32},
                }]})

            def do_POST(self):
                if not self._authorized():
                    return
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size)
                if self.path.endswith("/transcriptions"):
                    server.sent.append((self.path, body))
                    self._send(200, {"text": "hello from the ear"})
                    return
                body = json.loads(body)
                server.sent.append((self.path, body))
                if self.path.endswith("/speech"):
                    self._send(200, server.audio, "audio/wav")
                elif self.path.endswith("/systemone"):
                    self._send(200, server.verdict)
                elif self.path.endswith("/images/generations"):
                    self._send(200, {"data": [{"b64_json": server.picture}],
                                     "size": "32x32"})
                elif self.path.endswith("/chat/completions"):
                    if server.chat_error:
                        self._send(400, {"error": {
                            "message": server.chat_error}})
                        return
                    msg = {"content": "hello from onyx"}
                    if body.get("stream"):
                        reply = {"choices": [{
                            "delta": msg, "finish_reason": "stop"}]}
                        stream = ("data: " + json.dumps(reply)
                                  + "\n\ndata: [DONE]\n\n")
                        self._send(200, stream.encode(), "text/event-stream")
                    else:
                        self._send(200, {"choices": [{
                            "message": msg, "finish_reason": "stop"}]})
                else:
                    self._send(404, {"error": "unknown"})

        return Handler


@pytest.fixture
def onyx(monkeypatch):
    fake = OnyxServer()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    fake.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    monkeypatch.delenv("ONYX3_URL", raising=False)
    monkeypatch.delenv("ONYX3_API_KEY", raising=False)
    monkeypatch.delenv(onyx3.PICTURE_SETTING, raising=False)
    monkeypatch.setattr(onyx3, "_catalog", None)
    providers.forget_models()
    yield fake
    providers.forget_models()
    httpd.shutdown()
    httpd.server_close()


def _connect(fake, session=None):
    session = session or web.Session()
    status = web.command(session, {
        "name": "onyx3", "arg": "connect", "url": fake.url,
        "key": fake.key, "trusted": True,
    })
    assert status["url"] == fake.url
    return session


def test_normal_chat_and_voice_selectors(onyx, monkeypatch):
    # Native speech support stays tested for when it is reintroduced.
    monkeypatch.setattr(onyx3, "VOICE_ROLES_EXPOSED", True)
    session = _connect(onyx)
    # Readiness sends no chat, audio or text.
    assert all(path == "/v1/models" for path, _ in onyx.sent)
    status = web.command(session, {"name": "onyx3"})
    assert status["has_key"] and onyx.key not in json.dumps(status)
    assert MODEL in providers.every_model()

    web.command(session, {"name": "model", "arg": MODEL})
    answer = providers.client("http://localhost:1").chat(
        model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert answer.message.content == "hello from onyx"
    assert providers.show_payload(MODEL)["model_info"] == {
        "provider.context_length": 4096}
    stream = list(providers.client("http://localhost:1").chat(
        model=MODEL, messages=[{"role": "user", "content": "hi"}],
        stream=True,
    ))
    assert "".join(p.message.content for p in stream) == "hello from onyx"
    assert stream[-1].done

    for kind, name in (("listening", onyx3.LISTEN),
                       ("speaking", onyx3.SPEAK)):
        found = web.command(session, {
            "name": "voice-model", "kind": kind, "arg": name,
        })
        assert any(m["name"] == name and m["current"] and m["installed"]
                   for m in found[kind])

    # Actual voice entry points, not directly calling the HTTP wrapper.
    text, why = voice.transcribe(b"\x00\x00" * 160)
    assert (text, why) == ("hello from the ear", "")
    sent = next(body for path, body in onyx.sent
                if path.endswith("/transcriptions"))
    assert b'filename="voice.wav"' in sent
    assert b"RIFF" in sent and b"WAVE" in sent
    wav, why = voice.synthesize("Hello there.")
    assert not why and wav.startswith(b"RIFF")
    with wave.open(io.BytesIO(wav), "rb") as decoded:
        assert decoded.getnframes() > 0
    speech = next(body for path, body in onyx.sent
                  if path.endswith("/speech"))
    assert speech["model"] == "onyx3" and speech["response_format"] == "wav"


@pytest.mark.parametrize("role", [people.MEMBER, people.ADMIN])
def test_restricted_person_cannot_change_or_read_the_server(
        onyx, role, tmp_path):
    session = _connect(onyx)
    people.turn_on("Nathan")
    invite = people.invite(people.OWNER, role, own_only=True,
                           hide_paths=True)
    member = people.join(invite, "Restricted", "correct horse", "10.0.1.2")
    private = tmp_path / "owner-secret.png"
    private.write_bytes(b"PRIVATE OWNER SECRET")
    with people.acting(member):
        for arg in ("", "check", "disconnect", "connect"):
            with pytest.raises(ValueError, match="own folder"):
                web.command(session, {
                    "name": "onyx3", "arg": arg,
                    "url": "https://example.invalid",
                    "key": "not-authorized",
                    "trusted": True,
                })
        assert not access.offers("shell") and not access.offers("fetch")
        # The owner-configured built-in HTTP model is allowed, but a
        # member's hidden local path must not be opened and attached.
        answer = providers.chat(MODEL, [{
            "role": "user", "content": "What is this?",
            "images": [str(private)],
        }])
        assert answer.message.content == "hello from onyx"
    assert onyx.sent[-1][0] == "/v1/chat/completions"
    sent = json.dumps(onyx.sent[-1][1])
    assert "PRIVATE OWNER SECRET" not in sent
    assert str(private) not in sent
    assert onyx3.url() == onyx.url


def test_native_audio_chat_passes_audio_parts(onyx):
    _connect(onyx)
    parts = [{"type": "text", "text": "What was said?"},
             {"type": "input_audio",
              "input_audio": {"data": "YWJj", "format": "wav"}}]
    providers.chat(MODEL, [{"role": "user", "content": parts}])
    assert onyx.sent[-1][1]["messages"][0]["content"] == parts


def test_system_one_uses_typed_contract_without_ollama(onyx, monkeypatch):
    _connect(onyx)
    monkeypatch.setattr(systemone, "_get",
                        lambda *_: pytest.fail("Ollama must not be used"))
    assert systemone.choose("unused", MODEL) == MODEL
    assert systemone.ask("unused", {"tool": "test"}, QUESTION) == {
        "safe": {"noul": 0.25}}
    assert onyx.sent[-1] == ("/v1/systemone", {
        "model": "onyx3", "state": {"tool": "test"},
        "questions": QUESTION,
    })
    # Bad replies never become a permissive result.
    onyx.verdict = {"answers": {"safe": {"noul": 1.5}}}
    with pytest.raises(systemone.SystemOneError, match="answer"):
        systemone.ask("unused", {}, QUESTION)


def test_context_overflow_is_actionable_and_not_retried_as_a_fault(onyx):
    from ollama import ResponseError

    _connect(onyx)
    onyx.chat_error = "Prompt exceeds the model's 1024 token context"
    for stream in (False, True):
        with pytest.raises(ResponseError, match="1,024-token") as error:
            reply = providers.chat(MODEL, [{"role": "user",
                                            "content": "hi"}], stream=stream)
            if stream:
                list(reply)
        assert error.value.status_code == 400


def test_onyx_is_local_only_for_loopback(onyx, monkeypatch):
    _connect(onyx)
    assert web._model_here(MODEL)
    monkeypatch.setattr(onyx3, "url", lambda: "https://other-server:8090")
    assert not web._model_here(MODEL)


def test_missing_checkpoints_not_offered(onyx, monkeypatch):
    monkeypatch.setattr(onyx3, "VOICE_ROLES_EXPOSED", True)
    onyx.capabilities = ["completion", "tools"]
    session = _connect(onyx)
    assert not onyx3.supports_voice("listening")
    assert not onyx3.supports_voice("speaking")
    assert MODEL not in systemone.extension_models()
    models = web.command(session, {"name": "voice-models"})
    assert all(not m["name"].startswith(onyx3.PREFIX)
               for m in models["listening"] + models["speaking"])
    with pytest.raises(systemone.SystemOneError, match="not ready"):
        systemone.choose("unused", MODEL)


def test_voice_roles_hidden_even_when_ready_and_stale_config_is_safe(
        onyx, monkeypatch):
    session = _connect(onyx)
    monkeypatch.setenv("VOICE_VOSK_MODEL", onyx3.LISTEN)
    monkeypatch.setenv("VOICE_PIPER_VOICE", onyx3.SPEAK)
    monkeypatch.setattr(voice, "default_listening",
                        lambda: voice.DEFAULT_VOSK_MODEL)
    assert voice.vosk_model() == voice.DEFAULT_VOSK_MODEL
    assert voice.piper_voice() == voice.DEFAULT_PIPER_VOICE
    assert not voice.listening_picked()
    assert MODEL in providers.every_model()
    assert MODEL in systemone.extension_models()
    assert not onyx3.status()["voice_roles"]
    found = web.command(session, {"name": "voice-models"})
    for kind, name in (("listening", onyx3.LISTEN),
                       ("speaking", onyx3.SPEAK)):
        assert all(not m["name"].startswith(onyx3.PREFIX)
                   for m in found[kind])
        with pytest.raises(ValueError, match="not a model Flash offers"):
            web.command(session, {"name": "voice-model", "kind": kind,
                                  "arg": name})
    with pytest.raises(onyx3.OnyxError, match="not a Flash speech model"):
        onyx3.transcribe(b"\0\0" * 160)
    with pytest.raises(onyx3.OnyxError, match="not a Flash speech model"):
        onyx3.speak_pcm("No speech sent")
    assert all(path == "/v1/models" for path, _ in onyx.sent)


def test_failed_speech_and_abandoned_audio(onyx, monkeypatch):
    monkeypatch.setattr(onyx3, "VOICE_ROLES_EXPOSED", True)
    _connect(onyx)
    monkeypatch.setenv("VOICE_VOSK_MODEL", onyx3.LISTEN)
    monkeypatch.setenv("VOICE_PIPER_VOICE", onyx3.SPEAK)
    hearing, why = voice._hearing()
    assert not why
    before = len(onyx.sent)
    hearing.feed(b"\x00\x00" * 160)
    hearing.close()
    assert len(onyx.sent) == before
    onyx.audio = b"this is not a WAV"
    wav, why = voice.synthesize("Hello there.")
    assert not wav and "invalid WAV" in why


def test_connection_is_explicit_and_key_never_follows_a_changed_server(onyx):
    with pytest.raises(onyx3.OnyxError, match="trust"):
        onyx3.connect(onyx.url, onyx.key)
    assert not onyx.sent
    with pytest.raises(onyx3.OnyxError, match="access key"):
        onyx3.connect("https://example.org", trusted=True)
    _connect(onyx)
    with pytest.raises(onyx3.OnyxError, match="access key"):
        onyx3.connect("https://example.org", trusted=True)
    assert onyx3.url() == onyx.url
    onyx3.disconnect()
    assert not onyx3.url() and not onyx3.models()


@pytest.mark.parametrize("url", [
    "file:///tmp/model", "http://user:password@localhost",
    "https://example.org/?token=abc", "http://localhost:invalid",
])
def test_server_urls_cannot_embed_credentials_or_invalid_paths(url):
    with pytest.raises(onyx3.OnyxError):
        onyx3.clean_url(url)


def test_connect_and_select_in_the_actual_settings_page(onyx):
    import shutil

    sync_api = pytest.importorskip("playwright.sync_api")
    flash = web.Server(0)
    thread = threading.Thread(target=flash.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_api.sync_playwright() as p:
            browser = None
            for args in ({"channel": "chrome"}, {"channel": "msedge"},
                         {"executable_path": shutil.which("chromium")}):
                if None in args.values():
                    continue
                try:
                    browser = p.chromium.launch(**args)
                    break
                except sync_api.Error:
                    pass
            if browser is None:
                pytest.skip("needs Chrome, Edge or Chromium")
            try:
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(flash.url)
                page.wait_for_function(
                    "typeof info === 'object' && !!info.model_titles"
                    " || !loading")
                page.evaluate("""
                    document.getElementById('setup').hidden = true;
                    settingsTab = 'general'; view = 'settings'; drawPage();
                """)
                onyx.capabilities += ["image_generation", "image_input"]
                box = page.locator(".onyx3-box")
                box.get_by_label("Onyx 3 server address").fill(onyx.url)
                box.get_by_label("Onyx 3 access key").fill(onyx.key)
                connect = box.get_by_role("button", name="Connect", exact=True)
                sent = len(onyx.sent)
                connect.click()
                consent = page.get_by_role("alertdialog")
                consent.wait_for()
                assert onyx.url in consent.inner_text()
                assert consent.get_by_role("button", name="Cancel").evaluate(
                    "el => el === document.activeElement")
                page.keyboard.press("Escape")
                consent.wait_for(state="hidden")
                assert len(onyx.sent) == sent
                connect.click()
                consent.wait_for()
                # Layout/scroll events used to dismiss the anchored popover.
                page.evaluate("window.dispatchEvent(new Event('resize'));")
                page.evaluate("window.dispatchEvent(new Event('scroll'));")
                assert consent.is_visible()
                consent.get_by_role(
                    "button", name="Connect", exact=True).click()
                box.get_by_role("button", name="Connect again").wait_for()
                field = box.get_by_label("Onyx 3 access key")
                assert field.input_value() == ""
                for title in ("Main model", "System One",
                              "Picture generation"):
                    box.locator(".setting-row", has_text=title).get_by_role(
                        "button", name="Use", exact=True).click()
                assert box.locator(".setting-row",
                                   has_text="Listening").count() == 0
                assert box.locator(".setting-row",
                                   has_text="Speaking").count() == 0
                assert page.locator(
                    ".voice-models .vm-row[data-key*='@onyx3/']").count() == 0
                page.wait_for_function("""
                    [...document.querySelectorAll(".onyx3-box button")]
                      .filter(b => b.textContent === "Selected").length === 3
                """)
                assert systemone.enabled() and systemone.model() == MODEL
                assert voice.vosk_model() != onyx3.LISTEN
                assert voice.piper_voice() != onyx3.SPEAK
                assert onyx3.picture_model() == MODEL
                assert not errors
                box.locator(".setting-row", has_text="Riptide creative tools"
                            ).get_by_role("button", name="Set up").click()
                page.get_by_role("button", name="Add Riptide").click()
                page.wait_for_function("""
                    document.querySelector('.conn-form-host input[name=name]')
                        ?.value === 'riptide'
                """)
                assert page.locator(".conn-form-host input[name=target]"
                                    ).input_value() == (
                    "http://127.0.0.1:5173/mcp")
                assert not errors
                page.close()
            finally:
                browser.close()
    finally:
        flash.shutdown()
        flash.server_close()


def _png(width=32, height=32):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (80, 40, 16)).save(out, "PNG")
    return out.getvalue()


def test_native_image_capabilities_and_assigned_engine(onyx, monkeypatch,
                                                       tmp_path):
    from flash.sysprompt import model_sees_images

    onyx.capabilities += ["image_understanding", "image_generation",
                          "image_input"]
    pixels = _png()
    onyx.picture = base64.b64encode(pixels).decode("ascii")
    session = _connect(onyx)
    info = web.command(session, {"name": "onyx3"})
    assert info["models"][0]["image_size"] == "32x32"
    assert "vision" in info["models"][0]["capabilities"]
    assert model_sees_images("http://localhost:1", MODEL)
    assert not info["picture_model"] and not info["voice_roles"]

    # The model cannot opportunistically send a picture prompt to Onyx
    # without the separate settings role the owner chose.
    with pytest.raises(imagine.ImageError, match="Settings first"):
        imagine.make("cinematic studio", model=MODEL)
    assert all(path != "/v1/images/generations" for path, _ in onyx.sent)

    monkeypatch.setattr(imagine, "folder", lambda: tmp_path)
    monkeypatch.setenv(imagine.SETTING, "existing-ollama-image-model")
    picked = web.command(session, {"name": "onyx3", "arg": "picture-model",
                                   "model": MODEL})
    assert picked["picture_model"] == MODEL

    # Normal chat attachment mapping uses the model's advertised input.
    reply = providers.client("http://localhost:1").chat(
        model=MODEL, messages=[{"role": "user", "content": "Describe this",
                               "images": [pixels]}])
    assert reply.message.content == "hello from onyx"
    sent = next(body for path, body in onyx.sent
                if path == "/v1/chat/completions")
    assert sent["messages"][0]["content"][1]["image_url"]["url"] == (
        "data:image/png;base64," + onyx.picture)

    # The real Flash tool path saves the binary and registers it as an
    # ordinary generated image; the existing Send to Riptide button uses
    # exactly this file type and the authorized extension route.
    attached = []
    monkeypatch.setattr(tools, "tool_file", lambda path: attached.append(path))
    answer = tools.run_tool(("image", {"action": "create",
                                       "prompt": "Amber studio", "count": 2}))
    assert "Native Onyx 3 pictures" in answer
    assert "send_to_riptide" in answer and len(attached) == 2
    assert attached[0] != attached[1]
    assert all(Path(path).read_bytes() == pixels
               for path in attached)
    requests = [body for path, body in onyx.sent
                if path == "/v1/images/generations"]
    assert len(requests) == 2
    assert requests[0] == {"model": "onyx3", "prompt": "Amber studio",
                           "n": 1, "response_format": "b64_json"}
    assert not onyx3.supports_voice("listening")
    assert not onyx3.supports_voice("speaking")
    with pytest.raises(imagine.ImageError, match="Change the picture role"):
        imagine.make("different provider", model="flux2")
    with pytest.raises(imagine.ImageError, match="native square"):
        imagine.make("panorama", size="wide")
    with pytest.raises(imagine.ImageError, match="editing"):
        imagine.make("change it", edit=attached[0])

    # Disconnected or retired checkpoint is a visible failure rather
    # than fallback to the existing configured Ollama image model.
    onyx.capabilities.remove("image_generation")
    with pytest.raises(imagine.ImageError, match="not ready"):
        imagine.make("do not send this elsewhere")
    reset = web.command(session, {"name": "onyx3", "arg": "picture-model",
                                  "model": ""})
    assert not reset["picture_model"]
    assert os.environ[imagine.SETTING] == (
        "existing-ollama-image-model")


def test_generation_not_vision_and_bad_image_fails_closed(onyx, tmp_path,
                                                          monkeypatch):
    from ollama import ResponseError

    onyx.capabilities += ["image_generation"]
    session = _connect(onyx)
    assert "vision" not in web.command(
        session, {"name": "onyx3"})["models"][0]["capabilities"]
    with pytest.raises(ResponseError, match="no ready image-input"):
        providers.client("http://localhost:1").chat(
            model=MODEL, messages=[{"role": "user", "content": "Describe",
                                   "images": [_png()]}])
    assert not any(path == "/v1/chat/completions" for path, _ in onyx.sent)
    web.command(session, {"name": "onyx3", "arg": "picture-model",
                          "model": MODEL})
    monkeypatch.setattr(imagine, "folder", lambda: tmp_path)
    for malformed in ("not base64", base64.b64encode(b"not an image").decode(),
                      base64.b64encode(_png(64, 32)).decode()):
        onyx.picture = malformed
        with pytest.raises(imagine.ImageError, match="invalid native PNG"):
            imagine.make("invalid result")
    assert not list(tmp_path.iterdir())
