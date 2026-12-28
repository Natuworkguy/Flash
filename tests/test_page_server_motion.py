"""Execute the server page's actual drawer and navigation code in Node."""
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "servers.html"
DOM = Path(__file__).with_name("page_dom.js")


def test_machine_disclosure_keeps_form_and_accessible_state():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    page = PAGE.read_text(encoding="utf-8")
    functions = page[page.index("  function syncDrawer("):
                     page.index("  function updateMachineStatus(")]
    script = DOM.read_text(encoding="utf-8") + """
      const assert = require("node:assert/strict");
      const drawers = new Map();
      let open = "";
      const a = {button: el("button"), panel: el("div")};
      const b = {button: el("button"), panel: el("div")};
      const input = a.panel.appendChild(el("input"));
      input.value = "keep this draft";
      drawers.set("a", a); drawers.set("b", b);
    """ + functions + """
      syncDrawer("a", a); syncDrawer("b", b);
      assert.equal(a.button.getAttribute("aria-expanded"), "false");
      assert.ok(a.panel.inert);
      toggleDrawer("a");
      assert.equal(a.button.getAttribute("aria-expanded"), "true");
      assert.equal(a.panel.getAttribute("aria-hidden"), "false");
      assert.ok(a.panel.classList.contains("expanded"));
      assert.equal(a.panel.inert, false);
      toggleDrawer("b");
      assert.equal(a.button.getAttribute("aria-expanded"), "false");
      assert.equal(a.panel.getAttribute("aria-hidden"), "true");
      assert.ok(a.panel.inert);
      assert.ok(b.panel.classList.contains("expanded"));
      toggleDrawer("b");
      assert.ok(b.panel.inert);
      toggleDrawer("a");
      assert.equal(a.panel.querySelector("input"), input);
      assert.equal(input.value, "keep this draft");
    """
    subprocess.run([node, "-e", script], check=True,  # nosec B603
                   capture_output=True, text=True)
    assert "more.onclick = () => toggleDrawer(s.id)" in page
    assert 'more.setAttribute("aria-controls", panel.id)' in page
    assert "grid-template-rows: 0fr" in page
    assert "grid-template-rows: 1fr" in page
    assert "@media (prefers-reduced-motion: reduce)" in page


def test_open_machine_sweeps_once_and_respects_reduced_motion():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    page = PAGE.read_text(encoding="utf-8")
    functions = page[page.index("  function resetOpening()"):
                     page.index("  // Back/forward restores")]
    script = DOM.read_text(encoding="utf-8") + """
      const assert = require("node:assert/strict");
      const reducedMotion = {matches: false};
      let opening = false, navigationTimer = null, navigationWipe = null;
      let openingButton = null;
      const destinations = [];
      const location = {set href(url) { destinations.push(url); }};
      let calls = 0, shouldFail = false, animateDone;
      const api = async body => {
        calls++;
        if (shouldFail) throw new Error("not answering");
        return {url: "/" + body.id};
      };
      FakeNode.prototype.addEventListener = (name, callback) => {
        if (name === "animationend") animateDone = callback;
      };
      const item = el("li");
      item.appendChild(el("p", "said"));
      const openButton = el("button");
      const other = el("button");
    """ + functions + """
      (async () => {
        const first = openMachine(openButton, item, "a");
        const second = openMachine(other, item, "b");
        await Promise.all([first, second]);
        assert.equal(calls, 1);
        assert.ok(openButton.disabled);
        assert.deepEqual(destinations, []);
        assert.equal(navigationWipe.className, "navigation-wipe");
        animateDone(); animateDone();
        assert.deepEqual(destinations, ["/a"]);
        resetOpening();
        assert.equal(openButton.disabled, false);
        assert.equal(navigationWipe, null);
        reducedMotion.matches = true;
        await openMachine(other, item, "b");
        assert.deepEqual(destinations, ["/a", "/b"]);
        assert.equal(navigationWipe, null);
        resetOpening();
        shouldFail = true;
        await openMachine(openButton, item, "c");
        assert.equal(opening, false);
        assert.equal(openButton.disabled, false);
        assert.equal(item.querySelector(".said").textContent, "not answering");
        assert.deepEqual(destinations, ["/a", "/b"]);
        shouldFail = false;
        reducedMotion.matches = false;
        await openMachine(other, item, "fallback");
        await new Promise(resolve => setTimeout(resolve, 950));
        assert.equal(destinations.at(-1), "/fallback");
        animateDone();
        assert.equal(
          destinations.filter(url => url === "/fallback").length, 1);
        resetOpening();
      })().catch(e => { console.error(e); process.exitCode = 1; });
    """
    subprocess.run([node, "-e", script], check=True,  # nosec B603
                   capture_output=True, text=True)
    assert "circle(0% at 0% 0%)" in page
    assert "circle(142% at 0% 0%)" in page
    assert "server-sweep 0.8s cubic-bezier(0.45, 0, 0.3, 1)" in page
    assert 'window.addEventListener("pageshow"' in page


def test_machine_status_refresh_does_not_replace_focused_drawer():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    page = PAGE.read_text(encoding="utf-8")
    functions = page[page.index("  function updateMachineStatus("):
                     page.index("  function resetOpening()")]
    script = DOM.read_text(encoding="utf-8") + """
      const assert = require("node:assert/strict");
      const states = {};
      const STATES = {in: "Signed in", out: "Needs a sign-in"};
      FakeNode.prototype.replaceChildren = function(...nodes) {
        this.textContent = ""; this.append(...nodes);
      };
      const box = el("div");
      const entry = {dot: el("i"), status: box.appendChild(el("div"))};
      const input = box.appendChild(el("input"));
      input.value = "my new server link";
    """ + functions + """
      updateMachineStatus("a", entry);
      assert.equal(entry.dot.getAttribute("aria-label"), "Looking");
      states.a = {state: "out", why: "expired"};
      updateMachineStatus("a", entry);
      assert.equal(entry.dot.getAttribute("aria-label"), "Needs a sign-in");
      assert.ok(entry.status.textContent.includes("expired"));
      assert.equal(box.querySelector("input"), input);
      assert.equal(input.value, "my new server link");
      states.a = {state: "in"};
      updateMachineStatus("a", entry);
      assert.equal(entry.status.textContent, "Signed in.");
      assert.equal(input.value, "my new server link");
    """
    subprocess.run([node, "-e", script], check=True,  # nosec B603
                   capture_output=True, text=True)


def test_pairing_wizard_real_dom_handlers():
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    page = PAGE.read_text(encoding="utf-8")
    functions = page[page.index("  let pairBusy ="):
                     page.index("  api().then((r)")]
    markup = page[page.index('<section class="card" id="adding"'):
                  page.index("</section>") + len("</section>")]
    import json

    script = DOM.read_text(encoding="utf-8") + """
      { const assert = require("node:assert/strict");
      const form = el("div");
      form.innerHTML = """ + json.dumps(markup) + """;
      const $ = id => form.querySelector("#" + id);
      FakeNode.prototype.replaceChildren = function(...nodes) {
        this.textContent = ""; this.append(...nodes);
      };
      let opening = false, openingButton, destination = "", fail = false;
      let pending = false, confirm = false;
      const states = {}, calls = [];
      const values = new Map();
      const sessionStorage = {
        getItem: k => values.get(k), setItem: (k, v) => values.set(k,v),
        removeItem: k => values.delete(k)
      };
      const navigateTo = url => { destination = url; };
      const take = r => { assert.ok(r.servers); };
      const openMachine = async (_, __, id) => { destination = id; };
      const api = async body => {
        calls.push(body);
        if (fail) throw new Error("not answering");
        if (body.do === "discover") return {nearby: [
          {name: "Studio", address: "http://192.168.0.2:7433"}]};
        if (body.do === "preview") return {name: "Studio",
          address: "http://192.168.0.2:7433",
          authorization: pending ? "account" : "link"};
        if (body.do === "add") return {id: "abc", name: body.name,
          paired: !pending, url: "/sign-in", servers: []};
        if (body.do === "confirm") return {id: body.id, name: "Studio",
          paired: confirm};
        throw new Error("unexpected request");
      };
    """ + functions + """
      (async () => {
        stage("find");
        await $("discover").click();
        assert.equal($("nearby").querySelector("button").textContent,
          "Studio · http://192.168.0.2:7433");
        $("link").value = "http://studio.local";
        fail = true;
        await find();
        assert.ok($("connecting").hidden);
        assert.equal($("said").textContent, "not answering");
        assert.equal($("go").disabled, false);
        fail = false;
        await find();
        assert.equal($("connecting").hidden, false);
        assert.equal($("step-connect").getAttribute("aria-current"), "step");
        assert.equal($("name").value, "Studio");
        $("name").value = "Mac mini";
        await add(false);
        assert.equal($("ready").hidden, false);
        assert.ok($("ready").classList.contains("arrive"));
        assert.equal($("success-title").textContent, "Connected to Mac mini");
        assert.equal($("link").value, "");
        assert.equal(destination, "");
        await $("open-paired").click();
        assert.equal(destination, "abc");
        $("another").click();
        assert.ok($("ready").hidden);
        assert.equal($("name").value, "");
        pending = true;
        $("link").value = "https://studio.example";
        await find();
        await add(false);
        assert.ok($("ready").hidden);
        assert.equal(destination, "/sign-in");
        assert.equal(values.get("flash-pair-pending"), "abc");
        opening = false;
        pairingBusy(false);
        await resumePair();
        assert.ok($("ready").hidden);
        confirm = true;
        await resumePair();
        assert.equal($("ready").hidden, false);
        assert.equal(values.has("flash-pair-pending"), false);
        assert.equal($("success-title").textContent, "Connected to Studio");
      })().catch(e => { console.error(e); process.exitCode = 1; }); }
    """
    result = subprocess.run([node, "-e", script], check=False,  # nosec B603
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "pair-check" in page
    assert ".ready-wrap.arrive .ready-badge path { animation: none; }" in page
