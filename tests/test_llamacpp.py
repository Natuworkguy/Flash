# pylint: disable=C0114,C0115,C0116

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flash import llamacpp

QWEN = "/models/Qwen3-8B-Q4_K_M.gguf"


class Server:
    """A stand-in llama-server: what it serves, what it answers, and the
    requests it was sent."""

    def __init__(self):
        self.models = {"object": "list", "data": [
            {"id": QWEN, "object": "model",
             "meta": {"n_ctx_train": 40960}}]}
        self.props = {"default_generation_settings": {"n_ctx": 8192},
                      "modalities": {"vision": False}}
        self.answer: object = {}
        self.stream: list[str] = []
        self.status = 200
        self.sent: list[dict] = []
        self.headers: list[dict] = []

    def handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):  # quiet
                return

            def _send(self, status, body, kind="application/json"):
                data = body if isinstance(body, bytes) else \
                    json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                server.headers.append(dict(self.headers))
                if self.path == "/v1/models":
                    self._send(200, server.models)
                elif self.path == "/props":
                    self._send(200, server.props)
                else:
                    self._send(404, {"error": {"message": "not found"}})

            def do_POST(self):
                server.headers.append(dict(self.headers))
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size) or b"{}")
                server.sent.append(body)
                if server.status != 200:
                    self._send(server.status, server.answer)
                elif body.get("stream"):
                    lines = "".join(f"data: {s}\n\n" for s in server.stream)
                    self._send(200, (lines + "data: [DONE]\n\n")
                               .encode("utf-8"), "text/event-stream")
                else:
                    self._send(200, server.answer)

        return Handler


@pytest.fixture
def server(monkeypatch):
    fake = Server()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    fake.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    monkeypatch.setenv(llamacpp.SETTING, fake.url)
    monkeypatch.delenv(llamacpp.KEY_SETTING, raising=False)
    yield fake
    httpd.shutdown()
    httpd.server_close()


# --- the address ----------------------------------------------------------


@pytest.mark.parametrize(("given", "want"), [
    ("127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
    ("http://box.local:8080/v1", "http://box.local:8080"),
    ("https://llm.example.org/api/v1/", "https://llm.example.org/api"),
    ("  HTTP://localhost:9000  ", "http://localhost:9000"),
    ("", ""),
    (None, ""),
    ("ftp://127.0.0.1:8080", ""),
    ("http://", ""),
])
def test_an_address_is_cleaned_to_the_servers_base(given, want):
    assert llamacpp.clean_url(given) == want  # nosec B101


def test_with_no_address_set_there_is_no_server(monkeypatch):
    monkeypatch.delenv(llamacpp.SETTING, raising=False)
    assert llamacpp.url() == ""  # nosec B101
    assert llamacpp.models() is None  # nosec B101
    said = list(llamacpp.lines({"action": "models"}))
    assert said[0]["status"] == 400  # nosec B101


# --- what it serves -------------------------------------------------------


def test_its_models_are_named_by_file_with_the_servers_window(server):
    assert llamacpp.models(server.url) == [{  # nosec B101
        "name": "Qwen3-8B-Q4_K_M.gguf",
        "capabilities": ["completion", "tools"], "context": 8192}]


def test_a_server_with_several_models_keeps_their_ids(server):
    server.models = {"data": [{"id": "ggml-org/gemma-3-4b-it-GGUF:Q4_K_M"},
                              {"id": "qwen3"}, {"id": "qwen3"}]}
    server.props = {"modalities": {"vision": True}}
    names = [m["name"] for m in llamacpp.models(server.url)]
    assert names == [  # nosec B101
        "ggml-org/gemma-3-4b-it-GGUF:Q4_K_M", "qwen3"]
    assert "vision" in llamacpp.models(  # nosec B101
        server.url)[0]["capabilities"]


def test_nothing_listening_is_no_models():
    found = llamacpp.models("http://127.0.0.1:9", timeout=1)
    assert found is None  # nosec B101


def test_an_api_key_is_sent_when_set(server, monkeypatch):
    monkeypatch.setenv(llamacpp.KEY_SETTING, "sekrit")
    llamacpp.models(server.url)
    sent = server.headers[0].get("Authorization")
    assert sent == "Bearer sekrit"  # nosec B101


def test_the_provider_lists_them(server):
    said = list(llamacpp.lines({"action": "models"}))
    assert said == [{"models": [{  # nosec B101
        "name": "Qwen3-8B-Q4_K_M.gguf",
        "capabilities": ["completion", "tools"], "context": 8192}]}]


# --- requests -------------------------------------------------------------


def test_tool_calls_get_ids_and_results_answer_them():
    sent = llamacpp.messages_for([
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Weather in Paris and Rome?"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "weather", "arguments": {"city": "Paris"}}},
            {"function": {"name": "time", "arguments": {"city": "Rome"}}},
        ]},
        {"role": "tool", "tool_name": "time", "content": "14:00"},
        {"role": "tool", "tool_name": "weather", "content": "sunny"},
    ])

    calls = sent[2]["tool_calls"]
    assert [c["function"]["name"] for c in calls] == [  # nosec B101
        "weather", "time"]
    first = calls[0]["function"]["arguments"]
    assert first == '{"city": "Paris"}'  # nosec B101
    assert sent[3] == {"role": "tool", "content": "14:00",  # nosec B101
                       "tool_call_id": calls[1]["id"], "name": "time"}
    assert sent[4]["tool_call_id"] == calls[0]["id"]  # nosec B101


def test_pictures_go_as_image_parts():
    jpeg = "/9j/4AAQSkZJRgABAQ"
    sent = llamacpp.messages_for([
        {"role": "user", "content": "What is this?", "images": [jpeg]}])
    assert sent[0]["content"] == [  # nosec B101
        {"type": "text", "text": "What is this?"},
        {"type": "image_url",
         "image_url": {"url": f"data:image/jpeg;base64,{jpeg}"}}]


def test_options_and_thinking_are_the_servers_own():
    body = llamacpp.body_for({
        "model": "qwen3", "messages": [], "stream": True, "think": False,
        "options": {"temperature": 0.2, "num_predict": 64, "num_ctx": 4096,
                    "stop": ["</s>"]},
        "tools": [{"type": "function", "function": {"name": "f"}}],
    })
    assert body["temperature"] == 0.2  # nosec B101
    assert body["max_tokens"] == 64  # nosec B101
    assert "num_ctx" not in body  # nosec B101
    assert body["stop"] == ["</s>"]  # nosec B101
    assert body["chat_template_kwargs"] == {  # nosec B101
        "enable_thinking": False}
    assert body["stream_options"] == {"include_usage": True}  # nosec B101
    assert body["tools"][0]["function"]["name"] == "f"  # nosec B101


# --- answers --------------------------------------------------------------


def test_a_whole_answer_with_thinking_and_a_tool_call(server):
    server.answer = {
        "choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": "",
            "reasoning_content": "Need the weather.",
            "tool_calls": [{"id": "x", "type": "function", "function": {
                "name": "weather", "arguments": '{"city": "Paris"}'}}]}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 9},
        "timings": {"predicted_ms": 150.0},
    }
    said = list(llamacpp.lines({
        "action": "chat", "model": "Qwen3-8B-Q4_K_M.gguf",
        "messages": [{"role": "user", "content": "Weather?"}]}))

    assert server.sent[0]["model"] == "Qwen3-8B-Q4_K_M.gguf"  # nosec B101
    assert server.sent[0]["stream"] is False  # nosec B101
    assert said == [{  # nosec B101
        "message": {
            "role": "assistant", "content": "",
            "thinking": "Need the weather.",
            "tool_calls": [{"function": {
                "name": "weather", "arguments": {"city": "Paris"}}}]},
        "done": True, "done_reason": "stop",
        "prompt_eval_count": 20, "eval_count": 9,
        "eval_duration": 150_000_000,
    }]


def test_a_streamed_answer_comes_in_pieces_with_its_tool_call_last(server):
    def chunk(delta, finish=None):
        return json.dumps(
            {"choices": [{"delta": delta, "finish_reason": finish}]})

    server.stream = [
        chunk({"reasoning_content": "Hmm."}),
        chunk({"content": "Hel"}),
        chunk({"content": "lo"}),
        chunk({"tool_calls": [{"index": 0, "function": {
            "name": "weather", "arguments": '{"ci'}}]}),
        chunk({"tool_calls": [{"index": 0, "function": {
            "arguments": 'ty": "Rome"}'}}]}, "tool_calls"),
        json.dumps({"choices": [], "usage": {
            "prompt_tokens": 5, "completion_tokens": 4}}),
    ]
    said = list(llamacpp.lines({
        "action": "chat", "model": "qwen3", "stream": True,
        "messages": [{"role": "user", "content": "Hi"}]}))

    words = "".join(p["message"]["content"] for p in said)
    assert words == "Hello"  # nosec B101
    assert said[0]["message"]["thinking"] == "Hmm."  # nosec B101
    assert said[-1]["done"] is True  # nosec B101
    assert said[-1]["message"]["tool_calls"] == [{"function": {  # nosec B101
        "name": "weather", "arguments": {"city": "Rome"}}}]
    assert said[-1]["eval_count"] == 4  # nosec B101
    assert all(p["done"] is False for p in said[:-1])  # nosec B101


def test_a_server_without_jinja_says_how_to_start_it(server):
    server.status = 500
    server.answer = {"error": {
        "code": 500, "type": "server_error",
        "message": "tools param requires --jinja flag"}}
    said = list(llamacpp.lines({
        "action": "chat", "model": "qwen3", "messages": [],
        "tools": [{"type": "function", "function": {"name": "f"}}]}))

    assert said[0]["status"] == 500  # nosec B101
    assert "--jinja so Flash can use tools" in said[0]["error"]  # nosec B101


def test_nothing_answering_says_where_it_looked(monkeypatch):
    monkeypatch.setenv(llamacpp.SETTING, "http://127.0.0.1:9")
    said = list(llamacpp.lines({"action": "chat", "model": "qwen3",
                                "messages": []}, timeout=1))
    assert said[0]["status"] == 502  # nosec B101
    where = "Nothing answered at http://127.0.0.1:9"
    assert where in said[0]["error"]  # nosec B101


# --- the doctor -----------------------------------------------------------


def test_the_doctor_checks_the_server_for_a_model_on_it(server):
    from flash import doctor

    found = doctor._ollama(  # pylint: disable=W0212
        "http://127.0.0.1:9", "@llamacpp/Qwen3-8B-Q4_K_M.gguf")
    assert [(c.name, c.state) for c in found] == [  # nosec B101
        ("llama.cpp", doctor.OK), ("Model", doctor.OK)]

    found = doctor._ollama(  # pylint: disable=W0212
        "http://127.0.0.1:9", "@llamacpp/gone")
    assert found[1].state == doctor.WARN  # nosec B101


def test_the_doctor_says_when_no_server_is_set(monkeypatch):
    from flash import doctor

    monkeypatch.delenv(llamacpp.SETTING, raising=False)
    found = doctor._ollama(  # pylint: disable=W0212
        "http://127.0.0.1:9", "@llamacpp/qwen3")
    assert [(c.name, c.state) for c in found] == [  # nosec B101
        ("Model", doctor.FAIL)]
