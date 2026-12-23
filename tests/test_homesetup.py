# pylint: disable=C0114,C0115,C0116

import io
import json
import urllib.error
import urllib.parse
from types import SimpleNamespace

import pytest

from flash import cli, homesetup, smarthome


class Answer:
    def __init__(self, status, body):
        self.status = status
        self._raw = json.dumps(body).encode() if body is not None else b""

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class FakeHome:
    """Just enough of Home Assistant's HTTP API, as its source has it."""

    def __init__(self, new=True, mfa=False, password="hunter22"):
        self.new, self.mfa, self.password = new, mfa, password
        self.calls = []

    def __call__(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        path, method = url.path, request.get_method()
        raw = request.data or b""
        if request.headers.get("Content-type", "").startswith(
                "application/x-www-form-urlencoded"):
            body = dict(urllib.parse.parse_qsl(raw.decode()))
        else:
            body = json.loads(raw) if raw else None
        self.calls.append((method, path, body,
                           request.headers.get("Authorization", "")))
        status, said = self.route(method, path, body)
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "no", {},
                                         io.BytesIO(json.dumps(said).encode()))
        return Answer(status, said)

    def route(self, method, path, body):
        if (method, path) == ("GET", "/api/onboarding"):
            return 200, [{"step": s, "done": not self.new}
                         for s in homesetup.STEPS]
        if (method, path) == ("POST", "/api/onboarding/users"):
            if not self.new:
                return 403, {"message": "User step already done"}
            self.new = False
            return 200, {"auth_code": "made"}
        if (method, path) == ("POST", "/auth/token"):
            assert body["grant_type"] == "authorization_code"  # nosec B101
            return 200, {"access_token": f"access-{body['code']}"}
        if path.startswith("/api/onboarding/"):
            return 200, {}
        if (method, path) == ("POST", "/auth/login_flow"):
            return 200, {"type": "form", "flow_id": "f1", "step_id": "init",
                         "errors": {}}
        if (method, path) == ("POST", "/auth/login_flow/f1"):
            if "code" in body:
                if body["code"] != "123456":
                    return 200, {"type": "form", "step_id": "mfa",
                                 "errors": {"base": "invalid_code"}}
                return 200, {"type": "create_entry", "result": "after-code"}
            if body.get("password") != self.password:
                return 200, {"type": "form", "step_id": "init",
                             "errors": {"base": "invalid_auth"}}
            if self.mfa:
                return 200, {"type": "form", "step_id": "mfa", "errors": {}}
            return 200, {"type": "create_entry", "result": "signed"}
        return 404, {"message": "not found"}


def refuse(request, timeout):
    raise urllib.error.URLError("connection refused")


URL = "http://localhost:8123"


def test_a_new_one_is_found_as_new_and_a_done_one_as_set_up():
    assert homesetup.probe("localhost:8123", FakeHome(new=True)) == {
        "url": URL, "up": True, "new": True, "error": ""}
    assert not homesetup.probe(URL, FakeHome(new=False))["new"]
    down = homesetup.probe(URL, refuse)
    assert not down["up"] and "Could not reach" in down["error"]


def test_an_address_that_cannot_be_one_is_said_so():
    with pytest.raises(homesetup.SetupError):
        homesetup.probe("ftp://nowhere")


def test_find_tries_each_place_once_and_keeps_those_that_answer(
        monkeypatch):
    monkeypatch.setattr(smarthome, "address", lambda: URL)
    seen = []

    def opener(request, timeout):
        seen.append(request.full_url)
        if "localhost" in request.full_url:
            return FakeHome()(request, timeout)
        return refuse(request, timeout)

    found = homesetup.find(opener)
    assert [f["url"] for f in found] == [URL]
    assert sum("localhost" in u for u in seen) == 1


def test_a_new_one_gets_its_owner_and_its_first_steps_done():
    home = FakeHome(new=True)
    assert homesetup.make_owner(URL, "Nathan", "nathan", "hunter22",
                                opener=home) == "access-made"
    made = [c for c in home.calls if c[1] == "/api/onboarding/users"][0]
    assert made[2]["client_id"] == URL + "/"
    done = [c[1] for c in home.calls if c[3] == "Bearer access-made"]
    assert done == ["/api/onboarding/core_config",
                    "/api/onboarding/analytics",
                    "/api/onboarding/integration"]


def test_an_owner_is_made_once_and_a_short_password_never():
    with pytest.raises(homesetup.SetupError, match="sign in"):
        homesetup.make_owner(URL, "N", "n", "hunter22",
                             opener=FakeHome(new=False))
    with pytest.raises(homesetup.SetupError, match="8 characters"):
        homesetup.make_owner(URL, "N", "n", "short", opener=FakeHome())


def test_signing_in_gives_access_and_a_wrong_password_plain_words():
    home = FakeHome(new=False)
    assert homesetup.sign_in(URL, "nathan", "hunter22", opener=home) == {
        "access": "access-signed"}
    with pytest.raises(homesetup.SetupError, match="didn't take"):
        homesetup.sign_in(URL, "nathan", "wrong", opener=home)


def test_a_two_step_code_is_asked_for_then_taken():
    home = FakeHome(new=False, mfa=True)
    first = homesetup.sign_in(URL, "nathan", "hunter22", opener=home)
    assert first == {"flow": "f1", "needs": "code"}
    with pytest.raises(homesetup.SetupError, match="code didn't work"):
        homesetup.sign_in(URL, "", "", code="000000", flow="f1",
                          opener=home)
    assert homesetup.sign_in(URL, "", "", code="123456", flow="f1",
                             opener=home) == {"access": "access-after-code"}


class FakeSocket:
    def __init__(self, answer):
        self.sent, self.answer, self.closed = [], answer, False
        self.inbox = [{"type": "auth_required"}]

    def __call__(self, url):
        self.url = url
        return self

    def send(self, message):
        self.sent.append(message)
        if message["type"] == "auth":
            self.inbox.append({"type": "auth_ok"})
        else:
            self.inbox += [{"id": 99, "type": "event"},
                           {"id": 1, "type": "result", **self.answer}]

    def receive(self):
        return self.inbox.pop(0)

    def close(self):
        self.closed = True


def test_flash_makes_its_own_long_lived_token():
    ws = FakeSocket({"success": True, "result": "long-token"})
    assert homesetup.long_lived(URL, "access", ws, name="Flash") == \
        "long-token"
    asked = ws.sent[1]
    assert asked["type"] == "auth/long_lived_access_token"
    assert asked["lifespan"] == homesetup.TOKEN_DAYS and ws.closed
    refused = FakeSocket({"success": False, "error": {"message": "taken"}})
    with pytest.raises(homesetup.SetupError, match="taken"):
        homesetup.long_lived(URL, "access", refused)


def docker_runs(have=""):
    calls = []

    def run(command, **_kw):
        calls.append(command)
        if command[1] == "info":
            return SimpleNamespace(returncode=0, stdout="27.0", stderr="")
        return SimpleNamespace(returncode=0, stdout=have, stderr="")

    return run, calls


def test_nothing_is_installed_without_docker(monkeypatch):
    monkeypatch.setattr(homesetup, "docker", lambda which=None: None)
    with pytest.raises(homesetup.SetupError, match="Docker isn't"):
        homesetup.install_steps()


def test_docker_not_running_is_said_plainly(monkeypatch):
    monkeypatch.setattr(homesetup, "docker", lambda which=None: "docker")

    def run(command, **_kw):
        return SimpleNamespace(returncode=1, stdout="",
                               stderr="Cannot connect to the daemon")

    with pytest.raises(homesetup.SetupError, match="not running"):
        homesetup.install_steps(run=run)


def test_a_docker_only_root_may_use_still_runs_it(monkeypatch, tmp_path):
    monkeypatch.setattr(homesetup, "docker", lambda which=None: "docker")
    monkeypatch.setattr(homesetup, "config_dir", lambda: tmp_path / "ha")

    def run(command, **_kw):
        return SimpleNamespace(returncode=1, stdout="",
                               stderr="permission denied on docker.sock")

    [step] = homesetup.install_steps("Linux", run=run)
    assert f"docker pull {homesetup.IMAGE}" in step[4]
    assert "'{{.Names}}'" in step[4] and "docker start" in step[4]
    with pytest.raises(homesetup.SetupError, match="may not use it"):
        homesetup.install_steps("Darwin", run=run)


def test_the_guide_offers_docker_first(monkeypatch):
    from flash import toolinstall

    monkeypatch.setattr(homesetup, "docker", lambda which=None: None)
    put = []
    monkeypatch.setattr(toolinstall, "in_terminal",
                        lambda *a: put.append(a[0]) or True)
    ok, _ = guide(monkeypatch, ["", ""], [])
    assert not ok and not put
    monkeypatch.setattr(homesetup.platform, "system", lambda: "Darwin")
    ok, said = guide(monkeypatch, ["y"], [])
    assert not ok and put == ["docker"] and "accept its terms" in said[-1]


def test_its_container_is_made_once_with_its_files_kept(
        monkeypatch, tmp_path):
    monkeypatch.setattr(homesetup, "docker", lambda which=None: "docker")
    monkeypatch.setattr(homesetup, "config_dir", lambda: tmp_path / "ha")
    run, _ = docker_runs()
    pull, start = homesetup.install_steps("Linux", run=run)
    assert pull == ["docker", "pull", homesetup.IMAGE]
    assert "--network=host" in start and start[-1] == homesetup.IMAGE
    assert f"{tmp_path / 'ha'}:/config" in start
    _, mac = homesetup.install_steps("Darwin", run=run)
    assert "8123:8123" in mac and "--network=host" not in mac
    run, _ = docker_runs(have="homeassistant\n")
    assert homesetup.install_steps("Linux", run=run) == [
        ["docker", "start", "homeassistant"]]


def test_it_waits_for_a_first_start_then_gives_up_in_words():
    tries = [refuse, refuse, FakeHome()]

    def opener(request, timeout):
        return tries[0](request, timeout)

    def sleep(_):
        tries.pop(0)

    assert homesetup.wait_until_up(URL, opener=opener, sleep=sleep)["up"]
    with pytest.raises(homesetup.SetupError, match="hasn't answered"):
        homesetup.wait_until_up(URL, seconds=-1, opener=refuse,
                                sleep=lambda _: None)


def guide(monkeypatch, answers, found, **kw):
    said = []
    monkeypatch.setattr(homesetup, "find", lambda extra="": found)
    monkeypatch.setattr(homesetup, "finish",
                        lambda url, access: {"devices": 4, "url": url})
    answers = list(answers)
    ok = homesetup.guided(lambda q: answers.pop(0),
                          lambda q: answers.pop(0), said.append, **kw)
    return ok, said


def test_the_guide_signs_in_to_one_it_finds(monkeypatch):
    monkeypatch.setattr(homesetup, "sign_in",
                        lambda url, u, p, **kw: {"access": f"{u}:{p}"})
    ok, said = guide(monkeypatch, ["nathan", "hunter22"],
                     [{"url": URL, "new": False, "up": True}])
    assert ok and "4 devices" in said[-1]


def test_the_guide_never_installs_unless_told(monkeypatch):
    monkeypatch.setattr(homesetup, "docker", lambda which=None: "docker")
    put = []
    monkeypatch.setattr(homesetup, "install", lambda say: put.append(1))
    ok, _ = guide(monkeypatch, ["", ""], [])
    assert not ok and not put
    ok, _ = guide(monkeypatch, [""], [], here=False)
    assert not ok and not put


def test_the_guide_can_stop_once_it_runs(monkeypatch):
    monkeypatch.setattr(homesetup, "install", lambda say: None)
    monkeypatch.setattr(homesetup, "wait_until_up",
                        lambda url, said=None: {"url": URL, "new": True,
                                                "up": True})
    ok, said = guide(monkeypatch, [], [], here=True, account=False)
    assert ok and "Settings, Connectors, Smart home" in said[-1]


def test_mismatched_passwords_make_nothing(monkeypatch):
    made = []
    monkeypatch.setattr(homesetup, "make_owner",
                        lambda *a, **k: made.append(a) or "x")
    ok, said = guide(monkeypatch, ["Nathan", "nathan", "hunter22", "other"],
                     [{"url": URL, "new": True, "up": True}])
    assert not ok and not made and "don't match" in said[-1]


def test_flash_setup_takes_what_it_sets_up():
    args = cli.parse_args(["setup", "home-assistant", "--here"])
    assert args.command == "setup" and args.here
    assert cli.parse_args(["setup", "models"]).target == "models"
    for wrong in (["setup"], ["setup", "toaster"], ["doctor", "--here"]):
        with pytest.raises(SystemExit):
            cli.parse_args(wrong)


def test_the_page_finds_and_installs_through_the_one_installer(monkeypatch):
    from flash import web

    monkeypatch.setattr(homesetup, "find", lambda extra="": [])
    monkeypatch.setattr(homesetup, "docker", lambda which=None: "docker")
    monkeypatch.setattr(homesetup, "install_steps",
                        lambda: [["docker", "pull", homesetup.IMAGE]])
    ran = []

    class Installer:
        def snapshot(self):
            return {"packages": [], "running": False}

        def run_steps(self, names, steps, said=None):
            ran.append((names, steps))
            return {"packages": names, "running": True}

    session = SimpleNamespace(installer=Installer())
    said = web.command(session, {"name": "home-setup", "arg": "find"})
    assert said["found"] == [] and said["docker"]
    web.command(session, {"name": "home-setup", "arg": "install"})
    assert ran == [(["Home Assistant"],
                    [["docker", "pull", homesetup.IMAGE]])]


def test_a_failed_step_reaches_the_page_as_its_words(monkeypatch):
    from flash import web

    def no(*_a, **_k):
        raise homesetup.SetupError("Home Assistant didn't take that.")

    monkeypatch.setattr(homesetup, "sign_in", no)
    with pytest.raises(ValueError, match="didn't take"):
        web.command(SimpleNamespace(), {"name": "home-setup",
                                        "arg": "signin", "url": URL})
