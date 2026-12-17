# pylint: disable=C0114,C0115,C0116,W0212

import json

import pytest

from flash import extensions, settings_panel, store, updater, web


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
    assert updater.order_branches(["zed", "dev", "alpha", "main", "bad name"]) \
        == ["main", "dev", "alpha", "zed"]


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
