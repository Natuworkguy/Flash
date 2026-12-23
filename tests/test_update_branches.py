# pylint: disable=C0114,C0115,C0116

import pytest

from flash import updater, web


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
