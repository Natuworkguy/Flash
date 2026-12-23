# pylint: disable=C0114,C0115,C0116

import base64
import subprocess  # nosec B404
import time
from types import SimpleNamespace

import pytest

from flash import people, workbench

web = pytest.importorskip("flash.web")


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args],
                          capture_output=True, text=True,
                          check=True).stdout  # nosec


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(workbench, "_home", lambda: tmp_path / ".flash")
    return tmp_path / ".flash"


@pytest.fixture
def repo(tmp_path):
    main = tmp_path / "app"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, "config", "user.email", "me@example.com")
    git(main, "config", "user.name", "Me")
    git(main, "config", "commit.gpgsign", "false")
    (main / "readme.md").write_text("hello\n", encoding="utf-8")
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "First")
    return main


class FakeChat(SimpleNamespace):
    pass


class FakeSession:
    def __init__(self, folder=""):
        self.chats = {}
        self.sent = []
        self.folder = folder
        self.hub = web.Hub()

    def new_chat(self, project=""):
        chat = FakeChat(id=f"c{len(self.chats) + 1}", title="",
                        project=project, worktree=self.folder, busy=False,
                        queued=False)
        self.chats[chat.id] = chat
        return chat

    def send(self, chat, text):
        self.sent.append((chat.id, text))


def run(session, step, arg="", chat="", **body):
    return workbench.command(session, step, arg, chat, body, lambda: "dev1")


def test_changes_show_their_diff_and_commit(repo):
    session = FakeSession(str(repo))
    chat = session.new_chat()
    (repo / "readme.md").write_text("hello\nthere\n", encoding="utf-8")
    (repo / "new.txt").write_text("fresh\n", encoding="utf-8")
    status = run(session, "git-status", chat=chat.id)
    assert status["branch"] == "main"  # nosec B101
    assert {f["path"]: f["state"] for f in status["files"]} == {
        "readme.md": "changed", "new.txt": "new"}  # nosec B101
    assert "+there" in run(session, "git-diff", "readme.md",
                           chat=chat.id)["diff"]  # nosec B101
    assert "+fresh" in run(session, "git-diff", "new.txt",
                           chat=chat.id)["diff"]  # nosec B101
    made = run(session, "git-commit", chat=chat.id, message="Say there",
               paths=["readme.md"])
    assert made["subject"] == "Say there"  # nosec B101
    left = run(session, "git-status", chat=chat.id)["files"]
    assert [f["path"] for f in left] == ["new.txt"]  # nosec B101
    log = run(session, "git-log", chat=chat.id)["commits"]
    assert [c["subject"] for c in log] == ["Say there", "First"]  # nosec


def test_commit_refuses_when_empty_or_busy(repo):
    session = FakeSession(str(repo))
    chat = session.new_chat()
    with pytest.raises(workbench.WorkbenchError):
        run(session, "git-commit", chat=chat.id, message="Nothing")
    (repo / "readme.md").write_text("changed\n", encoding="utf-8")
    chat.busy = True
    with pytest.raises(workbench.WorkbenchError, match="finish"):
        run(session, "git-commit", chat=chat.id, message="Now")


def test_push_and_pull_reach_the_remote(repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    session = FakeSession(str(repo))
    chat = session.new_chat()
    run(session, "git-push", chat=chat.id)
    status = run(session, "git-status", chat=chat.id)
    assert status["upstream"] == "origin/main"  # nosec B101
    assert status["ahead"] == 0  # nosec B101
    assert run(session, "git-pull", chat=chat.id)["said"]  # nosec B101


def test_a_folder_that_isnt_a_repository_says_so(tmp_path):
    session = FakeSession(str(tmp_path))
    chat = session.new_chat()
    with pytest.raises(workbench.WorkbenchError, match="git"):
        run(session, "git-status", chat=chat.id)


def test_files_stay_inside_the_folder(repo):
    session = FakeSession(str(repo))
    chat = session.new_chat()
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("print(1)\n", encoding="utf-8")
    (repo / ".hidden").write_text("x", encoding="utf-8")
    (repo / "pic.png").write_bytes(b"\x89PNG\r\n")
    listed = run(session, "files", chat=chat.id)
    assert [e["name"] for e in listed["entries"]] == [
        "src", "pic.png", "readme.md"]  # nosec B101
    assert run(session, "files", "src", chat=chat.id)["path"] == "src"  # nosec
    assert run(session, "file-read", "src/a.py",
               chat=chat.id)["text"] == "print(1)\n"  # nosec B101
    picture = run(session, "file-read", "pic.png", chat=chat.id)
    assert picture["mime"] == "image/png"  # nosec B101
    assert base64.b64decode(picture["data"]) == b"\x89PNG\r\n"  # nosec B101
    for outside in ("..", "../..", "/etc"):
        with pytest.raises(workbench.WorkbenchError, match="outside"):
            run(session, "files", outside, chat=chat.id)
    with pytest.raises(workbench.WorkbenchError, match="outside"):
        run(session, "file-read", "../secret", chat=chat.id)


def test_board_cards_move_and_start_a_chat():
    session = FakeSession()
    value = run(session, "board-add", title="Fix login", notes="It hangs")
    card = value["cards"][0]
    assert card["column"] == "To do"  # nosec B101
    run(session, "board-add", title="Second")
    moved = run(session, "board-update", card["id"], column="Done")
    assert [c["title"] for c in moved["cards"]
            if c["column"] == "Done"] == ["Fix login"]  # nosec B101
    started = run(session, "board-start", card["id"])
    assert started["chat"] == "c1"  # nosec B101
    assert session.sent == [("c1", "Fix login\n\nIt hangs")]  # nosec B101
    assert next(c for c in started["cards"] if c["id"] == card["id"]
                )["column"] == "Doing"  # nosec B101
    left = run(session, "board-delete", card["id"])["cards"]
    assert [c["title"] for c in left] == ["Second"]  # nosec B101


def test_tasks_are_saved_and_run_when_due():
    session = FakeSession()
    saved = run(session, "task-save", name="Inbox",
                prompt="Sum up my inbox", schedule="every day at 9am")
    task = saved["task"]
    assert task["cron"] == "0 9 * * *"  # nosec B101
    assert task["next"] > time.time()  # nosec B101
    with pytest.raises(workbench.WorkbenchError):
        run(session, "task-save", prompt="x", schedule="whenever")
    # Due once its time has passed since it was made.
    made = workbench.tasks()[0]["made"]
    nine = workbench.cron.next_after("0 9 * * *", made)
    assert [t["id"] for t in workbench.due(nine + 1)] == [task["id"]]  # nosec
    assert workbench.due(nine - 60) == []  # nosec B101
    chat = workbench.run_task(session, workbench.tasks()[0], nine + 1)
    assert session.sent == [(chat, "Sum up my inbox")]  # nosec B101
    assert workbench.due(nine + 2) == []  # nosec B101
    off = run(session, "task-save", task["id"], prompt="Sum up my inbox",
              schedule="every day at 9am", on=False)
    assert off["task"]["next"] == 0  # nosec B101
    assert run(session, "task-delete", task["id"])["tasks"] == []  # nosec


def test_a_task_in_the_same_chat_keeps_it():
    session = FakeSession()
    run(session, "task-save", prompt="Check", schedule="0 * * * *",
        same_chat=True)
    first = run(session, "task-run", workbench.tasks()[0]["id"])["chat"]
    again = run(session, "task-run", workbench.tasks()[0]["id"])["chat"]
    assert first == again  # nosec B101


def test_the_hub_tells_listeners_of_each_note():
    hub = web.Hub()
    heard = []
    hub.listeners.append(heard.append)
    hub.listeners.append(lambda note: 1 / 0)  # a broken one changes nothing
    hub.note("reply", "Done", "All set", "c1")
    assert heard[0]["title"] == "Done" and heard[0]["chat"] == "c1"  # nosec
    assert hub.notes_after(0)["notes"][0]["text"] == "All set"  # nosec


def test_mermaid_is_handed_to_a_phone():
    found = run(FakeSession(), "asset", "mermaid")
    assert "mermaid" in found["text"][:5000]  # nosec B101
    with pytest.raises(workbench.WorkbenchError):
        run(FakeSession(), "asset", "../web.py")


def test_members_of_a_team_cant_use_them():
    people.turn_on("Nathan")
    sam = people.join(people.invite(people.OWNER), "Sam", "correct horse",
                      "10.0.1.2")
    with people.acting(sam), pytest.raises(ValueError):
        web._person_may("git-commit", "", {})
