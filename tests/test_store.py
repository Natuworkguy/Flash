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


def test_only_the_official_owner_is_official():
    owner = store.OFFICIAL_OWNER
    assert store.is_official(f"github@{owner}/flash-claude")
    assert store.is_official(f"github@{owner.lower()}/x#dev")
    assert not store.is_official("github@someone/flash-claude")
    assert not store.is_official(f"path@/home/{owner}")
    # A catalog can't make itself official by saying so.
    said = store.parse(_catalog(dict(ENTRY, official=True)),
                       "https://example.com/c.json")
    assert said["extensions"][0]["official"] is False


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
    assert listed[0]["official"] is True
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
