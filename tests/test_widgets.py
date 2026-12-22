"""Widgets Flash makes for a phone's Home Screen (flash/widgets.py)."""

from __future__ import annotations

import json

import pytest

from flash import widgets


def _make(**more):
    return widgets.create(
        "Bitcoin", layout={"type": "stack", "items": [
            {"type": "text", "text": "BTC", "style": "caption"},
            {"type": "value", "value": "{price|0}", "unit": "$",
             "trend": "{change}"},
        ]}, data={"price": 97123.456, "change": "-1.2%"}, tint="orange",
        **more)


def test_made_and_kept():
    made = _make()
    assert widgets.find("bitcoin")["id"] == made["id"]
    assert widgets.find(made["id"])["tint"] == "orange"
    assert [w["name"] for w in widgets.listing()] == ["Bitcoin"]
    with pytest.raises(widgets.WidgetError):
        _make()


def test_filled_in_for_each_size():
    made = _make(sizes="home")
    shown = widgets.served(made)
    assert set(shown["views"]) == {"small", "medium", "large"}
    value = shown["views"]["small"]["items"][1]
    assert value["value"] == "97,123"
    assert value["trend"] == "-1.2%"


def test_a_lone_name_is_its_value_whole():
    made = widgets.create(
        "Today", layout={"type": "list", "items": "{todos}", "checks": True},
        data={"todos": [{"title": "Milk", "done": True}, "Bread"]})
    items = widgets.view(made, "large")["items"]
    assert items == [{"title": "Milk", "done": True}, "Bread"]


def test_size_borrows_the_nearest():
    made = widgets.create(
        "Ring", layouts={"circular": {"type": "progress", "style": "ring",
                                      "value": "{n}", "total": 10}},
        data={"n": 4})
    ring = widgets.view(made, "small")
    assert ring["type"] == "progress" and ring["value"] == 4.0
    assert ring["total"] == 10.0


def test_unknown_elements_and_keys_never_reach_a_phone():
    with pytest.raises(widgets.WidgetError):
        widgets.create("Bad", layout={"type": "script", "src": "x"})
    made = widgets.create("Ok", layout={"type": "text", "text": "hi",
                                        "onclick": "x", "style": "nope"})
    tree = widgets.view(made, "small")
    assert tree == {"type": "text", "text": "hi", "style": "body"}


def test_formats():
    data = {"n": 1234567, "s": 0.256, "w": "loud", "f": 3.14159}
    assert widgets.fill("{n|k}", data) == "1.2M"
    assert widgets.fill("{s|%}", data) == "26%"
    assert widgets.fill("{w|upper}!", data) == "LOUD!"
    assert widgets.fill("{f|2}", data) == "3.14"
    assert widgets.fill("{missing} x", data) == " x"
    assert widgets.fill("{a.b[1]}", {"a": {"b": [1, 2]}}) == 2


def test_web_source_read_when_old(monkeypatch):
    made = _make(url="https://example.com/p", pick={"price": "x.usd"},
                 every=15)
    calls = []

    def fetcher(source):
        calls.append(source)
        return {"price": 5}

    got = widgets.fresh(made, now=10_000, fetcher=fetcher)
    assert got["data"]["price"] == 5 and got["data"]["change"] == "-1.2%"
    widgets.fresh(widgets.find(made["id"]), now=10_100, fetcher=fetcher)
    assert len(calls) == 1
    widgets.fresh(widgets.find(made["id"]), now=11_000, fetcher=fetcher)
    assert len(calls) == 2


def test_failed_read_keeps_what_it_had():
    made = _make(url="https://example.com/p")

    def broken(source):
        raise OSError("down")

    got = widgets.fresh(made, now=50_000, fetcher=broken)
    assert got["data"]["price"] == 97123.456
    assert "down" in got["error"]


def test_feed_key_and_link():
    key = widgets.feed_key()
    assert widgets.key_matches(key)
    assert not widgets.key_matches("nope")
    assert not widgets.key_matches("")
    link = widgets.link(["http://10.0.0.2:7433"], "abcd1234")
    assert link.startswith("flash://widgets?a=http")
    assert f"k={key}" in link and "w=abcd1234" in link
    again = widgets.feed_key(new=True)
    assert again != key and not widgets.key_matches(key)


def test_open_to():
    assert _make(open_to="ask: how's my day")["open"] == "ask:how's my day"
    widgets.remove("Bitcoin")
    assert _make(chat="c0ffee12")["open"] == "chat:c0ffee12"


def test_preview_page():
    made = _make(sizes="small, circular")
    page = widgets.preview_html(made)
    assert "Bitcoin" in page and "circular" in page and "<script" not in page


def test_tool_makes_and_lists(monkeypatch):
    from flash import tools

    said = tools.widget_tool(
        action="create", name="Trip",
        layout=json.dumps({"type": "countdown", "to": "2027-03-01",
                           "label": "Lisbon", "style": "days"}),
        sizes="small, rectangular")
    assert said.startswith("Made the widget Trip")
    assert "Trip" in tools.widget_tool(action="list")
    assert tools.widget_tool(action="data", widget="Trip",
                             data='{"x": 1}').startswith("Put new data")
    assert tools.widget_tool(action="create", name="").startswith("Error")


def test_feed_over_http_takes_only_its_key():
    from tests.test_web import request

    import threading

    from flash import web

    srv = web.Server(0)
    thread = threading.Thread(target=srv.serve_forever,
                              kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        made = _make()
        key = widgets.feed_key()
        status, body = request(srv, "GET", f"/api/widgets/feed?k={key}",
                               token=False,
                               headers={"Host": "phone-tunnel.example"})
        assert status == 200
        shown = json.loads(body)["widgets"]
        assert shown[0]["id"] == made["id"]
        assert shown[0]["views"]["small"]["items"][1]["value"] == "97,123"
        status, body = request(
            srv, "GET", f"/api/widgets/feed?k={key}&w={made['id']}",
            token=False)
        assert status == 200 and len(json.loads(body)["widgets"]) == 1
        assert request(srv, "GET", "/api/widgets/feed?k=guess",
                       token=False)[0] == 403
        # The key opens nothing else.
        assert request(srv, "GET", f"/api/state?token={key}",
                       token=False)[0] == 403
        assert request(srv, "GET", f"/api/widgets/feed?k={key}",
                       token=False,
                       headers={"Origin": "https://evil.example"})[0] == 403
        status, body = request(srv, "POST", "/api/command",
                               {"name": "widgets"})
        told = json.loads(body)
        assert status == 200 and told["widgets"][0]["name"] == "Bitcoin"
        assert f"k={key}" in told["link"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_lock_and_watch_sizes_are_made_from_the_main_layout():
    made = widgets.create(
        "Steps", layout={"type": "stack", "items": [
            {"type": "stack", "axis": "h", "items": [
                {"type": "icon", "symbol": "figure.walk", "color": "green"},
                {"type": "text", "text": "Steps", "style": "caption"}]},
            {"type": "progress", "value": "{n}", "total": 10000,
             "label": "Today", "style": "bar"},
        ]}, data={"n": 6500}, icon="figure.walk")
    ring = widgets.view(made, "circular")
    assert ring["type"] == "progress" and ring["style"] == "ring"
    assert ring["value"] == 6500.0 and ring["symbol"] == "figure.walk"
    corner = widgets.view(made, "corner")
    assert corner["type"] == "corner"
    assert corner["center"]["symbol"] == "figure.walk"
    assert corner["edge"]["type"] == "progress"
    rect = widgets.view(made, "rectangular")
    head, body = rect["items"]
    assert head["items"][1]["text"] == "Today" and body["style"] == "bar"
    assert widgets.view(made, "inline")["text"] == "Today 65%"


def test_a_value_stays_big_on_the_watch():
    made = _make(sizes="watch")
    assert made["sizes"] == ["circular", "rectangular", "inline", "corner"]
    ring = widgets.view(made, "circular")
    assert ring["type"] == "value" and ring["value"] == "97,123"
    assert widgets.view(made, "inline")["text"] == "Bitcoin $97,123"
    corner = widgets.view(made, "corner")
    assert corner["center"]["type"] == "value"
    assert corner["edge"]["text"] == "Bitcoin $97,123"


def test_a_layout_given_for_a_size_is_kept():
    made = widgets.create(
        "Own", layouts={"small": {"type": "text", "text": "big one"},
                        "circular": {"type": "text", "text": "mine"}})
    assert widgets.view(made, "circular")["text"] == "mine"
    assert widgets.view(made, "rectangular")["items"][1]["text"] == "big one"
