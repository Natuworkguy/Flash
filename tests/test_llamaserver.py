# pylint: disable=C0114,C0115,C0116

import os
import sys
import textwrap

import pytest

from flash import ai, llamacpp, llamaserver, web

# A stand-in llama-server: it loads nothing, answers /health and lists the
# model file it was given, the way the real one does once it is ready.
FAKE = textwrap.dedent('''
    import json
    import socketserver
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer

    args = sys.argv[1:]
    model = args[args.index("-m") + 1]
    port = int(args[args.index("--port") + 1])
    if "broken" in model:
        print("error: failed to load model")
        sys.exit(1)


    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            return

        def do_GET(self):
            if self.path == "/health":
                body = {"status": "ok"}
            elif self.path == "/v1/models":
                body = {"object": "list", "data": [
                    {"id": model, "object": "model"}]}
            else:
                body = {}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


    class Server(HTTPServer):
        def server_bind(self):
            # HTTPServer looks up this computer's full name first, which
            # can take half a minute on a Mac.
            socketserver.TCPServer.server_bind(self)
            self.server_name = "127.0.0.1"
            self.server_port = self.server_address[1]


    Server(("127.0.0.1", port), Handler).serve_forever()
''')


def _model(folder, name, size=16):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + b"\0" * size)
    return path


@pytest.fixture
def no_server(monkeypatch, tmp_path):
    """No llama-server anywhere, no folders set, and nothing running."""

    monkeypatch.setattr(llamaserver, "FLASH_DIR", tmp_path / ".flash")
    monkeypatch.setattr(llamaserver, "PROGRAM_DIRS", ())
    monkeypatch.setattr(llamaserver, "MODEL_DIRS", ())
    monkeypatch.setattr(llamaserver.shutil, "which", lambda _name: None)
    for name in (llamaserver.PROGRAM_SETTING, llamaserver.FOLDER_SETTING,
                 llamaserver.FILE_SETTING, llamacpp.SETTING):
        monkeypatch.delenv(name, raising=False)
    yield
    llamaserver.stop()


@pytest.fixture
def fake(no_server, monkeypatch, tmp_path):
    """The stand-in server set as llama-server, run with this Python."""

    script = tmp_path / "fake_server.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv(llamaserver.PROGRAM_SETTING, str(script))
    monkeypatch.setattr(
        llamaserver, "command",
        lambda _binary, path, port: [sys.executable, str(script), "-m",
                                     str(path), "--port", str(port)])
    return script


# --- which files are models to run --------------------------------------


@pytest.mark.parametrize(("name", "want"), [
    ("Qwen3-8B-Q4_K_M.gguf", True),
    ("model.GGUF", True),
    ("mmproj-model-f16.gguf", False),
    ("gemma-3-mmproj.gguf", False),
    ("big-00001-of-00003.gguf", True),
    ("big-00002-of-00003.gguf", False),
    ("notes.txt", False),
    ("model.gguf.part", False),
])
def test_only_whole_models_are_runnable(tmp_path, name, want):
    assert llamaserver.runnable(tmp_path / name) is want  # nosec B101


def test_model_files_are_found_newest_first(no_server, tmp_path):
    models = tmp_path / "models"
    old = _model(models, "old.gguf")
    new = _model(models / "qwen", "new.gguf", size=64)
    os.utime(old, (1_000, 1_000))
    os.utime(new, (2_000, 2_000))
    _model(models, "mmproj-new.gguf")
    _model(models, "split-00002-of-00002.gguf")
    _model(models / ".hidden", "secret.gguf")
    _model(models / "a" / "b" / "c" / "d" / "e", "deep.gguf")
    (models / "readme.txt").write_text("hi", encoding="utf-8")

    found = llamaserver.model_files([models])

    assert [f["name"] for f in found] == ["new.gguf", "old.gguf"]  # nosec
    assert found[0] == {"path": str(new), "name": "new.gguf",  # nosec B101
                        "size": 68}


def test_the_folder_set_is_searched_first(no_server, monkeypatch, tmp_path):
    mine = tmp_path / "mine"
    usual = tmp_path / "usual"
    mine.mkdir()
    usual.mkdir()
    monkeypatch.setattr(llamaserver, "MODEL_DIRS",
                        (str(usual), str(tmp_path / "missing")))
    monkeypatch.setenv(llamaserver.FOLDER_SETTING, str(mine))

    assert llamaserver.folders() == [mine, usual]  # nosec B101


@pytest.mark.parametrize(("given", "said"), [
    ("", "Pick a model file first."),
    (None, "Pick a model file first."),
    ("model.bin", "llama.cpp runs .gguf model files."),
    ("gone.gguf", "There is no file at"),
    ("mmproj-x.gguf", "part of a model"),
])
def test_a_file_that_cannot_run_says_why(tmp_path, given, said):
    _model(tmp_path, "mmproj-x.gguf")
    path = str(tmp_path / given) if given else given

    with pytest.raises(llamaserver.ServerError, match=said):
        llamaserver.check_file(path)


def test_a_quoted_path_is_taken_as_the_path(tmp_path):
    path = _model(tmp_path, "my model.gguf")

    assert llamaserver.check_file(f'"{path}"') == path  # nosec B101


def test_the_server_listens_on_this_computer_alone(tmp_path):
    said = llamaserver.command("/bin/llama-server", tmp_path / "m.gguf",
                               8081)

    assert said[said.index("--host") + 1] == "127.0.0.1"  # nosec B101
    assert said[said.index("--port") + 1] == "8081"  # nosec B101
    assert "--jinja" in said  # nosec B101


# --- the program -----------------------------------------------------------


def test_without_llama_server_there_is_no_program(no_server):
    assert llamaserver.program() == ""  # nosec B101


def test_the_program_is_found_where_it_is_usually_put(no_server, monkeypatch,
                                                      tmp_path):
    name = "llama-server" + (".exe" if os.name == "nt" else "")
    binary = tmp_path / "bin" / name
    binary.parent.mkdir()
    binary.write_text("", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setattr(llamaserver, "PROGRAM_DIRS", (str(binary.parent),))

    assert llamaserver.program() == str(binary)  # nosec B101


def test_a_program_set_that_is_gone_is_no_program(no_server, monkeypatch,
                                                  tmp_path):
    monkeypatch.setenv(llamaserver.PROGRAM_SETTING, str(tmp_path / "gone"))

    assert llamaserver.program() == ""  # nosec B101


def test_starting_without_the_program_says_to_install_it(no_server,
                                                         tmp_path):
    path = _model(tmp_path, "m.gguf")

    with pytest.raises(llamaserver.ServerError, match="Install llama.cpp"):
        llamaserver.start(path)


# --- running it ------------------------------------------------------------


def test_a_model_file_is_served_until_stopped(fake, tmp_path):
    path = _model(tmp_path, "qwen.gguf")

    started = llamaserver.start(path, wait=30)

    assert started["file"] == str(path)  # nosec B101
    assert started["url"].startswith("http://127.0.0.1:")  # nosec B101
    assert llamaserver.running()["url"] == started["url"]  # nosec B101
    assert [m["name"] for m in llamacpp.models(  # nosec B101
        started["url"], timeout=5)] == ["qwen.gguf"]

    assert llamaserver.stop() is True  # nosec B101
    assert llamaserver.running() == {}  # nosec B101
    assert llamaserver.stop() is False  # nosec B101


def test_a_second_file_takes_the_first_ones_place(fake, tmp_path):
    first = llamaserver.start(_model(tmp_path, "one.gguf"), wait=30)
    second = llamaserver.start(_model(tmp_path, "two.gguf"), wait=30)

    assert llamaserver.running()["file"] == second["file"]  # nosec B101
    assert first["file"] != second["file"]  # nosec B101


def test_a_server_that_stops_loading_says_what_it_said(fake, tmp_path):
    path = _model(tmp_path, "broken.gguf")

    with pytest.raises(llamaserver.ServerError,
                       match="failed to load model"):
        llamaserver.start(path, wait=30)
    assert llamaserver.running() == {}  # nosec B101


def test_a_model_that_takes_too_long_is_stopped(fake, monkeypatch,
                                                tmp_path):
    monkeypatch.setattr(llamaserver, "_healthy", lambda _where: False)

    with pytest.raises(llamaserver.ServerError, match="did not finish"):
        llamaserver.start(_model(tmp_path, "slow.gguf"), wait=1)
    assert llamaserver.running() == {}  # nosec B101


def test_the_file_kept_is_served_again_at_start(fake, monkeypatch,
                                                tmp_path):
    path = _model(tmp_path, "kept.gguf")
    monkeypatch.setenv(llamaserver.FILE_SETTING, str(path))
    monkeypatch.setattr(llamaserver, "LOAD_SECONDS", 30)

    started = llamaserver.start_kept()

    assert started and started["file"] == str(path)  # nosec B101
    assert llamaserver.start_kept() is None  # nosec B101


def test_nothing_is_started_when_no_file_is_kept(fake):
    assert llamaserver.start_kept() is None  # nosec B101
    assert llamaserver.running() == {}  # nosec B101


def test_a_kept_file_that_is_gone_starts_nothing(fake, monkeypatch,
                                                 tmp_path):
    monkeypatch.setenv(llamaserver.FILE_SETTING, str(tmp_path / "x.gguf"))

    assert llamaserver.start_kept() is None  # nosec B101


# --- from the page ---------------------------------------------------------


def test_the_page_lists_files_and_the_program(fake, monkeypatch, tmp_path):
    models = tmp_path / "models"
    _model(models, "qwen.gguf")
    monkeypatch.setenv(llamaserver.FOLDER_SETTING, str(models))

    said = web.command(web.Session(), {"name": "llamacpp-files"})

    assert said["program"] == str(fake)  # nosec B101
    assert [f["name"] for f in said["files"]] == ["qwen.gguf"]  # nosec
    assert said["folders"] == [str(models)]  # nosec B101
    assert said["running"] == {}  # nosec B101


def test_the_page_runs_a_file_and_chats_run_on_it(fake, tmp_path):
    path = _model(tmp_path, "qwen.gguf")

    said = web.command(web.Session(), {"name": "llamacpp-run",
                                       "path": str(path)})

    model = llamacpp.model_name("qwen.gguf")
    assert said["file"] == str(path)  # nosec B101
    assert said["model"] == model  # nosec B101
    assert ai.Config.model == model  # nosec B101
    assert os.environ[llamacpp.SETTING] == said["url"]  # nosec B101
    assert os.environ[llamaserver.FILE_SETTING] == str(path)  # nosec B101

    web.command(web.Session(), {"name": "llamacpp-forget"})

    assert llamaserver.running() == {}  # nosec B101
    assert os.environ[llamaserver.FILE_SETTING] == ""  # nosec B101
    assert ai.Config.model == ""  # nosec B101


def test_the_page_is_told_why_a_file_did_not_run(fake, tmp_path):
    with pytest.raises(ValueError, match="no file at"):
        web.command(web.Session(), {"name": "llamacpp-run",
                                    "path": str(tmp_path / "gone.gguf")})
