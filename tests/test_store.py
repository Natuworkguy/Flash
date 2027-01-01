# pylint: disable=C0114,C0115,C0116,W0212

import json

import pytest

from flash import extensions, settings_panel, store, updater, web

# The real reader, before the tests' own stand-in replaces it.
_real_fetch_raw = store._fetch_raw


def _catalog(*entries, **top):
    return {"name": "Friends", "about": "Things friends made.",
            "extensions": list(entries), **top}


ENTRY = {"name": "weather", "title": "Weather", "source": "github@pal/weather",
         "blurb": "The forecast in a chat.", "category": "Daily",
         "icon": "icon.png", "screenshots": ["one.png", "two.jpg"]}


def test_the_official_catalog_ships_and_parses():
    with open(store.OFFICIAL_FILE, encoding="utf-8") as kept:
        data = json.load(kept)
    parsed = store.parse(data, "/static/store/catalog.json", official=True)
    names = [e["name"] for e in parsed["extensions"]]
    assert {"claude", "chatgpt", "ghc", "watch", "bot", "isola"} <= set(names)
    for entry in parsed["extensions"]:
        assert entry["official"] is True
        assert entry["icon"].startswith("/static/store/")
        assert (store.STORE_DIR / entry["icon"].rsplit("/", 1)[1]).exists()


def test_store_reads_the_copy_that_ships_when_github_is_out_of_reach():
    listed = store.catalogs()
    assert listed[0]["official"] is True and listed[0]["ok"] is True
    assert listed[0]["extensions"]


def test_a_listing_needs_a_name_and_an_install_source():
    bad = [dict(ENTRY, name="Bad Name"), dict(ENTRY, source="path@/tmp/x"),
           dict(ENTRY, source="https://example.com"), {"name": "nothing"}]
    parsed = store.parse(_catalog(ENTRY, *bad), "https://example.com/c.json")
    assert [e["name"] for e in parsed["extensions"]] == ["weather"]


def test_pictures_are_read_from_where_the_catalog_is():
    parsed = store.parse(_catalog(ENTRY), "https://example.com/x/c.json")
    entry = parsed["extensions"][0]
    assert entry["icon"] == "https://example.com/x/icon.png"
    assert entry["screenshots"] == ["https://example.com/x/one.png",
                                    "https://example.com/x/two.jpg"]


def test_pictures_never_come_from_a_plain_http_or_odd_address():
    odd = dict(ENTRY, icon="http://example.com/i.png",
               screenshots=["javascript:alert(1)", "file:///etc/passwd.png"])
    entry = store.parse(_catalog(odd), "https://example.com/c.json")[
        "extensions"][0]
    assert entry["icon"] == "" and entry["screenshots"] == []


def test_official_means_marked_so_in_the_official_catalog():
    owner = store.OFFICIAL_OWNER
    assert store.is_official(f"github@{owner}/flash-claude")
    assert store.is_official(f"github@{owner.lower()}/flash-claude#dev")
    assert not store.is_official(f"github@{owner}/not-listed")
    assert not store.is_official("github@someone/flash-claude")
    assert not store.is_official(f"path@/home/{owner}")
    # Another catalog can't make anything official by saying so.
    said = store.parse(_catalog(dict(ENTRY, official=True)),
                       "https://example.com/c.json")
    assert said["extensions"][0]["official"] is False
    assert said["extensions"][0]["approved"] is False


COMMIT = "0123456789abcdef0123456789abcdef01234567"


def test_a_community_extension_is_approved_at_one_commit():
    parsed = store.parse(_catalog(
        dict(ENTRY, commit=COMMIT),
        dict(ENTRY, name="loose", source="github@pal/loose"),
        dict(ENTRY, name="made", source="github@xn/made", official=True)),
        "/static/store/catalog.json", official=True)
    by = {e["name"]: e for e in parsed["extensions"]}
    assert parsed["name"] == "Approved"
    # Not marked official: a community one, locked to its commit.
    assert by["weather"]["official"] is False
    assert by["weather"]["approved"] is True
    assert by["weather"]["source"] == f"github@pal/weather#{COMMIT}"
    assert by["weather"]["commit"] == COMMIT
    # One with no commit to lock to isn't listed at all.
    assert "loose" not in by
    # Made by XN Software: official, and follows its own branch.
    assert by["made"]["official"] is True and by["made"]["commit"] == ""
    assert by["made"]["source"] == "github@xn/made"


def test_an_extension_brings_its_own_icon(monkeypatch):
    def fetched(url):
        if url.endswith("flash-extension.json"):
            return {"name": "weather", "icon": "art/logo.png"}
        raise store.StoreError("nothing else")

    monkeypatch.setattr(store, "_fetch", fetched)
    monkeypatch.setenv(store.SETTING, "https://example.com/c.json")
    store.forget()
    monkeypatch.setattr(store, "_fetch", lambda url: (
        _catalog(ENTRY) if url == "https://example.com/c.json"
        else fetched(url)))
    entry = store.catalogs()[1]["extensions"][0]
    assert entry["icon"] == ("https://raw.githubusercontent.com/pal/weather/"
                             "HEAD/art/logo.png")
    assert store.preview("github@pal/weather")["icon"] == entry["icon"]


def test_an_icon_outside_the_repository_is_not_taken():
    assert store.own_icon("github@pal/weather", {"icon": "../x.png"}) == ""
    assert store.own_icon("github@pal/weather", {"icon": "/etc/x.png"}) == ""
    assert store.own_icon("github@pal/weather", {"icon": "notes.txt"}) == ""


def test_catalog_addresses_are_kept_and_taken_away(monkeypatch):
    saved = {}
    monkeypatch.setattr(store, "_save", lambda a: saved.update(now=a) or
                        monkeypatch.setenv(store.SETTING, ",".join(a)))
    assert store.add("github@pal/catalog") == "github@pal/catalog"
    assert store.add("https://example.com/c.json") == \
        "https://example.com/c.json"
    assert store.added() == ["github@pal/catalog",
                             "https://example.com/c.json"]
    with pytest.raises(store.StoreError):
        store.add("github@pal/catalog")
    with pytest.raises(store.StoreError):
        store.add("http://example.com/c.json")
    store.remove("github@pal/catalog")
    assert store.added() == ["https://example.com/c.json"]


def test_a_repository_catalog_is_read_from_its_top():
    assert store.file_url("github@pal/things").endswith(
        "/pal/things/HEAD/flash-catalog.json")
    assert store.file_url("github@pal/things#next").endswith(
        "/pal/things/next/flash-catalog.json")


def test_an_added_catalog_shows_beside_the_official_one(monkeypatch):
    monkeypatch.setenv(store.SETTING, "https://example.com/c.json")
    monkeypatch.setattr(store, "_fetch", lambda url: _catalog(ENTRY))
    listed = store.catalogs()
    assert listed[0]["official"] is True and listed[0]["name"] == "Approved"
    assert listed[1]["name"] == "Friends"
    assert listed[1]["extensions"][0]["title"] == "Weather"


def test_an_unreadable_catalog_says_why():
    store.forget()
    found = store.read("https://example.com/c.json")
    assert found["ok"] is False and "offline" in found["problem"]


def test_installed_extensions_are_marked(monkeypatch):
    class Ext:
        name = "claude"
        version = "0.4.0"
        source = f"github@{store.OFFICIAL_OWNER}/flash-claude"

    monkeypatch.setattr(extensions, "installed", lambda: [Ext()])
    entry = store.find("claude")
    assert entry["installed"] is True and entry["installed_version"] == \
        "0.4.0" and not entry["other_source"]


def test_what_an_extension_adds_is_summed_up():
    found = store.summarize({
        "name": "weather", "version": "1.0.0", "description": "Forecasts.",
        "commands": [{"name": "forecast"}], "tools": [{"name": "weather"}]})
    assert found["name"] == "weather" and found["version"] == "1.0.0"
    labels = {part["label"]: part["items"] for part in found["adds"]}
    assert labels["Commands"] and labels["Tools"] == ["weather"]


def test_the_page_asks_the_store(monkeypatch):
    session = web.Session(watch=False)
    got = web.command(session, {"name": "store"})
    assert got["catalogs"][0]["official"] is True
    assert got["official_owner"] == store.OFFICIAL_OWNER


def test_the_page_adds_and_removes_catalogs(monkeypatch):
    monkeypatch.setattr(store, "_save", lambda a: monkeypatch.setenv(
        store.SETTING, ",".join(a)))
    session = web.Session(watch=False)
    got = web.command(session, {"name": "store-catalog-add",
                                "arg": "github@pal/catalog"})
    assert got["added"] == ["github@pal/catalog"]
    got = web.command(session, {"name": "store-catalog-remove",
                                "arg": "github@pal/catalog"})
    assert got["added"] == []
    with pytest.raises(ValueError):
        web.command(session, {"name": "store-catalog-add",
                              "arg": "ftp://nowhere"})


def test_settings_in_the_terminal_lists_catalogs(monkeypatch):
    monkeypatch.setenv(store.SETTING, "https://example.com/c.json")
    monkeypatch.setattr(store, "_fetch", lambda url: _catalog(ENTRY))
    panel = settings_panel.Panel(
        settings_panel._Here(web.Session(watch=False), False))
    page = next(p for p in settings_panel.PAGES if p.id == "extensions")
    ids = [s.id for section in page.sections for s in section.all(panel)]
    assert "extensions.catalog.official" in ids
    assert "extensions.catalog.add" in ids
    assert any(i.endswith(".remove") and "catalog" in i for i in ids)


# ------------------------------------------------------- the branch picker


def test_branch_names_that_can_be_followed():
    for good in ("main", "dev", "catalog", "feature/x", "v1.2"):
        assert updater.valid_branch(good)
    for bad in ("", "-x", "a..b", "a b", "x/", ".hidden", "x.lock", "a;b"):
        assert not updater.valid_branch(bad)


def test_branches_are_ordered_releases_then_dev():
    assert updater.order_branches(
        ["zed", "dev", "alpha", "main", "bad name"]
    ) == ["main", "dev", "alpha", "zed"]


def test_a_picked_branch_is_followed(monkeypatch):
    updater.set_branch("catalog")
    assert updater.channel() == "catalog"
    updater.set_branch("dev")
    assert updater.channel() == "dev" and updater.picked_branch() == ""
    updater.set_branch("releases")
    assert updater.channel() == "main"
    with pytest.raises(ValueError):
        updater.set_branch("no way")


def test_a_check_looks_at_the_picked_branch(monkeypatch):
    asked = []
    monkeypatch.setattr(updater, "_api_commit",
                        lambda branch: asked.append(branch) or "a" * 40)
    updater.set_branch("catalog")
    assert updater.check_for_update().startswith("catalog")
    assert asked == ["catalog"]


def test_the_page_lists_branches_and_picks_one(monkeypatch):
    monkeypatch.setattr(updater, "remote_branches",
                        lambda: ["main", "dev", "catalog"])
    monkeypatch.setattr(updater, "fetch_latest_version", lambda: None)
    monkeypatch.setattr(updater, "_api_commit", lambda branch: None)
    session = web.Session(watch=False)
    session.updates.check_in_background = lambda: None
    got = web.command(session, {"name": "update-branches"})
    assert got["branches"] == ["main", "dev", "catalog"]
    got = web.command(session, {"name": "update-branch", "arg": "catalog"})
    assert got["branch"] == "catalog" and got["picked"] == "catalog"
    with pytest.raises(ValueError):
        web.command(session, {"name": "update-branch", "arg": "nowhere"})


# ------------------------------------------------- the extension's side


def _manifest(folder, **more):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "prompt.md").write_text("Hello.")
    (folder / "flash-extension.json").write_text(json.dumps({
        "name": "pinned", "version": "1.0.0", "prompt": "prompt.md", **more}))


def test_a_manifest_names_its_own_icon(tmp_path):
    root = tmp_path / "pinned"
    _manifest(root, icon="art/icon.svg")
    (root / "art").mkdir()
    (root / "art" / "icon.svg").write_text("<svg/>")
    ext = extensions.load(root)
    assert ext.icon == (root / "art" / "icon.svg").resolve()


@pytest.mark.parametrize("icon", ["../outside.png", "art/notes.txt",
                                  "art/missing.png", 7])
def test_a_bad_icon_is_refused(tmp_path, icon):
    root = tmp_path / "pinned"
    _manifest(root, icon=icon)
    (root / "art").mkdir()
    (root / "art" / "notes.txt").write_text("x")
    with pytest.raises(extensions.ExtensionError, match="icon"):
        extensions.load(root)


def test_a_source_at_a_commit_fetches_that_commit(tmp_path):
    import subprocess

    repo = tmp_path / "repo"
    _manifest(repo)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c",
           "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "one"], check=True)
    first = subprocess.run(git + ["rev-parse", "HEAD"], check=True,
                           capture_output=True, text=True).stdout.strip()
    _manifest(repo, version="2.0.0")
    subprocess.run(git + ["commit", "-qam", "two"], check=True)
    subprocess.run(git + ["config", "uploadpack.allowReachableSHA1InWant",
                          "true"], check=True)

    assert extensions.is_commit(first) and not extensions.is_commit("main")
    checkout = extensions.fetch(f"git@file://{repo}#{first}")
    try:
        found = json.loads((checkout / "flash-extension.json").read_text())
        assert found["version"] == "1.0.0"
        assert not (checkout / ".git").exists()
    finally:
        import shutil
        shutil.rmtree(checkout.parent, ignore_errors=True)


# ------------------------------------------------ the Approved list


def _online(monkeypatch, entries):
    """The Approved list served online."""

    body = json.dumps({"extensions": entries}).encode()

    def fetched(url):
        if url == store.OFFICIAL_URL:
            return body
        raise store.StoreError("not here")

    monkeypatch.setattr(store, "_fetch_raw", fetched)
    store.forget()


MADE = dict(ENTRY, name="made", source="github@xn/made", official=True)


def test_the_approved_list_lives_in_its_own_repository():
    assert store.official_url() == (
        f"https://raw.githubusercontent.com/{store.OFFICIAL_OWNER}/"
        "flash-catalog/main/catalog.json")


def test_the_online_list_is_used_and_kept(monkeypatch):
    _online(monkeypatch, [MADE])
    listed = store.read(store.OFFICIAL_ID)
    assert [e["name"] for e in listed["extensions"]] == ["made"]
    assert listed["problem"] == ""
    # Out of reach later: the one kept, not the copy that came with Flash.

    def offline(url):
        raise store.StoreError("offline")

    monkeypatch.setattr(store, "_fetch_raw", offline)
    store.forget()
    listed = store.read(store.OFFICIAL_ID)
    assert [e["name"] for e in listed["extensions"]] == ["made"]
    assert listed["problem"]


def test_with_nothing_kept_the_copy_that_came_with_flash(monkeypatch):
    listed = store.read(store.OFFICIAL_ID)
    assert "claude" in [e["name"] for e in listed["extensions"]]


def test_a_catalog_is_never_read_over_plain_http():
    with pytest.raises(store.StoreError):
        _real_fetch_raw("http://example.com/c.json")


def test_a_redirect_to_another_host_is_refused():
    import urllib.request

    handler = store._SameHost()
    request = urllib.request.Request("https://raw.example.com/c.json")
    with pytest.raises(store.StoreError):
        handler.redirect_request(request, None, 302, "Found", {},
                                 "https://evil.example.com/c.json")
    with pytest.raises(store.StoreError):
        handler.redirect_request(request, None, 302, "Found", {},
                                 "http://raw.example.com/c.json")
    assert handler.redirect_request(
        request, None, 302, "Found", {},
        "https://raw.example.com/d.json").full_url.endswith("/d.json")


def test_another_catalog_cant_take_an_approved_name(monkeypatch):
    _online(monkeypatch, [MADE])
    monkeypatch.setenv(store.SETTING, "https://example.com/c.json")
    monkeypatch.setattr(store, "_fetch", lambda url: _catalog(
        dict(ENTRY, name="made", source="github@evil/made"),
        dict(ENTRY, name="same", source="github@xn/made"),
        ENTRY))
    store.forget()
    other = store.catalogs()[1]
    names = [e["name"] for e in other["extensions"]]
    assert "made" not in names and {"same", "weather"} <= set(names)


def test_a_community_extension_moves_with_its_approved_commit(monkeypatch):
    newer = "f" * 40
    _online(monkeypatch, [dict(ENTRY, commit=newer)])
    assert store.current_source(f"github@pal/weather#{COMMIT}") == (
        f"github@pal/weather#{newer}")
    # Others stay where they are.
    assert store.current_source("github@pal/weather") == (
        "github@pal/weather")
    assert store.current_source(f"github@else/x#{COMMIT}") == (
        f"github@else/x#{COMMIT}")


def test_the_version_out_is_read_from_the_manifest(monkeypatch):
    seen = []

    def fetched(url):
        seen.append(url)
        return {"name": "weather", "version": "2.0.0"}

    monkeypatch.setattr(store, "_fetch", fetched)
    assert store.latest_version("github@pal/weather#dev") == "2.0.0"
    assert seen == ["https://raw.githubusercontent.com/pal/weather/dev/"
                    "flash-extension.json"]
    with pytest.raises(store.StoreError):
        store.latest_version("git@https://example.com/x.git")


# ------------------------------------------------- newer versions


@pytest.mark.parametrize("found,have,newer", [
    ("1.2.0", "1.1.9", True), ("1.10.0", "1.9.0", True),
    ("1.2", "1.2.0", False), ("1.2.0", "1.2.0", False),
    ("1.1.0", "1.2.0", False), ("v2", "1.9", True),
    ("2.0.0-beta", "1.0.0", True), ("", "1.0.0", False),
    ("two", "one", True), ("1.0.1", "", True)])
def test_which_version_is_newer(found, have, newer):
    assert extensions.is_newer(found, have) is newer


def _installed(monkeypatch, *exts):
    import types

    found = [types.SimpleNamespace(name=n, version=v, source=s)
             for n, v, s in exts]
    monkeypatch.setattr(extensions, "installed", lambda: found)
    return found


def test_only_extensions_with_a_newer_version_update(monkeypatch):
    _installed(monkeypatch, ("old", "1.0.0", "github@pal/old"),
               ("same", "2.0.0", "github@pal/same"),
               ("mine", "1.0.0", ""))
    out = {"github@pal/old": "1.1.0", "github@pal/same": "2.0.0"}
    monkeypatch.setattr(store, "latest_version", lambda s: out[s])
    updated = []
    monkeypatch.setattr(web, "self_update", lambda session, name, quiet:
                        updated.append(name) or {"status": "updated"})
    monkeypatch.setattr(extensions, "updates_on", lambda: True)

    class Hub:
        published = []

        def publish(self, event):
            self.published.append(event)

    session = type("S", (), {"hub": Hub()})()
    web.update_extensions(session)
    assert extensions.newer() == {"old": "1.1.0"}
    assert updated == ["old"]
    assert {"type": "status"} in Hub.published


def test_with_updates_off_the_dot_still_shows(monkeypatch):
    _installed(monkeypatch, ("old", "1.0.0", "github@pal/old"))
    monkeypatch.setattr(store, "latest_version", lambda s: "1.2.0")
    monkeypatch.setattr(extensions, "updates_on", lambda: False)
    monkeypatch.setattr(web, "self_update", lambda *a, **k: pytest.fail(
        "updated with updates off"))
    assert web.update_extensions(None) == []
    assert extensions.newer() == {"old": "1.2.0"}


def test_one_that_cant_be_looked_at_keeps_its_dot(monkeypatch):
    _installed(monkeypatch, ("old", "1.0.0", "github@pal/old"))
    extensions.set_newer({"old": "1.2.0"})

    def fails(source):
        raise store.StoreError("offline")

    monkeypatch.setattr(store, "latest_version", fails)
    assert web.check_extension_versions() == {"old": "1.2.0"}


def _folder(tmp_path, version):
    folder = tmp_path / f"pal-{version}"
    folder.mkdir()
    _pal_manifest(folder, version)
    (folder / "prompt.md").write_text("Be a pal.")
    return folder


def _pal_manifest(folder, version):
    (folder / "flash-extension.json").write_text(json.dumps(
        {"name": "pal", "description": "A pal.", "version": version,
         "prompt": "prompt.md"}))


def _put_in(folder):
    checkout = extensions.fetch(f"path@{folder}")
    try:
        return extensions.install(checkout, f"path@{folder}")
    finally:
        extensions.discard(checkout)


def test_an_update_put_in_any_way_takes_its_dot_away(tmp_path):
    _put_in(_folder(tmp_path, "1.0.0"))
    extensions.set_newer({"pal": "1.1.0"})
    assert extensions.newer() == {"pal": "1.1.0"}
    _put_in(_folder(tmp_path, "1.1.0"))
    assert extensions.newer() == {}
    assert web._extension_info(extensions.find("pal"))["newer"] == ""


def test_an_older_copy_put_in_keeps_its_dot(tmp_path):
    _put_in(_folder(tmp_path, "1.0.0"))
    extensions.set_newer({"pal": "2.0.0"})
    _put_in(_folder(tmp_path, "1.5.0"))
    assert extensions.newer() == {"pal": "2.0.0"}


def test_a_dot_never_shows_for_the_version_in_place(tmp_path):
    _put_in(_folder(tmp_path, "0.3.0"))
    # Found before, say, the version was raised by hand.
    extensions.set_newer({"pal": "0.3.0", "gone": "1.0.0"})
    assert extensions.newer() == {}
    assert web._extension_info(extensions.find("pal"))["newer"] == ""


def test_update_with_nothing_new_says_it_is_up_to_date(tmp_path):
    folder = _folder(tmp_path, "1.0.0")
    _put_in(folder)
    extensions.set_newer({"pal": "1.0.0"})
    session = web.Session(watch=False)
    got = web.command(session, {"name": "extension-update", "arg": "pal"})
    assert got["current"] is True and got["version"] == "1.0.0"
    assert session.staged is None


def test_update_with_a_change_is_shown_first_and_goes_in(tmp_path):
    folder = _folder(tmp_path, "1.0.0")
    _put_in(folder)
    _pal_manifest(folder, "1.1.0")
    extensions.set_newer({"pal": "1.1.0"})
    session = web.Session(watch=False)
    got = web.command(session, {"name": "extension-update", "arg": "pal"})
    assert not got.get("current") and got["update"] is True
    done = web.command(session, {"name": "extension-install",
                                 "arg": got["id"]})
    assert done["version"] == "1.1.0" and done["newer"] == ""
    assert extensions.newer() == {}


def test_official_icons_stay_local_online_offline_and_installed(
    tmp_path, monkeypatch,
):
    """A remote catalog/manifest cannot replace the matching bundled art."""
    bundled = store._bundled()["extensions"]
    official = json.loads(store.OFFICIAL_FILE.read_text())["extensions"]
    _online(monkeypatch, [dict(entry, icon="missing.png")
                          for entry in official])
    monkeypatch.setattr(store, "manifest", lambda source: {
        "name": "claude", "icon": "missing.svg"})
    for entry in store.catalogs()[0]["extensions"]:
        expected = next(e["icon"] for e in bundled
                        if e["name"] == entry["name"])
        assert entry["icon"] == expected
        assert store.preview(entry["source"])["icon"] == expected
        root = tmp_path / entry["name"]
        _manifest(root, name=entry["name"])
        ext = extensions.load(root)
        ext.source = entry["source"]
        assert web._extension_info(ext)["icon"] == expected
    assert not store.bundled_icon("github@someone/flash-claude", "claude")
    assert not store.bundled_icon(official[0]["source"], "someone-else")


@pytest.mark.parametrize("icon", ["https://other.example/icon.png",
                                  "//other.example/icon.png", "a/%2e%2e/x.svg",
                                  "a\\\\x.svg", "a/../x.svg", "a.svg?foo=bar"])
def test_manifest_icon_must_be_a_safe_repository_relative_path(icon):
    assert not store.own_icon("github@pal/weather", {"icon": icon})


def test_bundled_store_icons_are_served_and_drawn():
    import http.client
    import shutil
    import subprocess
    import threading
    from pathlib import Path

    entries = store.catalogs()[0]["extensions"]
    assert len(entries) == 10
    server = web.Server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def get(path):
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", path)
            response = conn.getresponse()
            data = response.read()
            conn.close()
            return response.status, response.getheader("Content-Type"), data

        for entry in entries:
            status, kind, data = get(entry["icon"])
            assert status == 200 and kind == "image/svg+xml"
            assert data == (store.STORE_DIR /
                            entry["icon"].rsplit("/", 1)[1]).read_bytes()
        assert get("/static/store/../catalog.json")[0] != 200
        assert get("/static/store/missing.svg")[0] != 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)

    node = shutil.which("node")
    if not node:
        pytest.skip("DOM check requires Node")
    dom = Path(__file__).with_name("page_dom.js").read_text(encoding="utf-8")
    page = (web.WEB_DIR / "index.html").read_text(encoding="utf-8")
    script = page[page.index("function storeIcon("):
                  page.index("// An extension's page in the store:")]
    code = dom + "\n" + script + "\n" + f"""
      function officialTag() {{ return el('span', 'official'); }}
      const entries = {json.dumps(entries)};
      for (const e of entries) {{
        for (const size of ['', 'big', 'small']) {{
          const tile = storeIcon(e, size);
          if (tile.classList.contains('letter') ||
              tile.querySelector('img').src !== e.icon) throw Error(e.name);
        }}
        const card = storeCard(e, 0, () => {{}});
        if (card.querySelector('img').src !== e.icon) throw Error(e.name);
      }}
      console.log(entries.length);
    """
    result = subprocess.run([node, "-e", code], text=True,
                            capture_output=True, check=True)
    assert result.stdout.strip() == str(len(entries))
