# ruff: noqa: E501 -- the page's own JavaScript
"""A pairing card shows the server's local and remote routes separately."""
import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PAGE = HERE.parent / "flash" / "web" / "index.html"
node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")


def render(data):
    page = PAGE.read_text(encoding="utf-8")

    def cut(start):
        i = page.index(start)
        return page[i:page.index("\n}\n", i) + 3]

    dom = (HERE / "page_dom.js").read_text(encoding="utf-8")
    script = dom.split("module.exports")[0] + """
const ICON = {};
Object.defineProperty(FakeNode.prototype, "childNodes", { get() { return this.children; } });
const copies = [];
const copy = (value) => copies.push(value);
const g = { extension: "watch", icon: "phone", label: "Watch",
            connect: [], devices: [], code: {code: "123456", expires: 9999999999} };
"""
    script += cut("function pairingAddresses(") + cut("function deviceGroup(")
    script += "const card = deviceGroup(g, " + json.dumps(data) + ");"
    script += """
const where = card.querySelector(".where");
for (const button of where.querySelectorAll("button")) button.click();
console.log(JSON.stringify({ text: where.textContent, ips: texts(where, "code"), copies,
                             digits: card.querySelector(".digits").textContent }));
"""
    result = subprocess.run(  # nosec B603
        [node, "-"], input=script, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_lan_ip_not_hidden_by_remote_url():
    local = ["http://192.168.1.25:8433", "http://10.0.0.8:8433"]
    remote = "https://flash.example.com"
    ui = render({"lan": True, "local_addresses": local,
                 "addresses": [remote, *local, "http://100.64.1.3:8433"]})
    assert ui["digits"] == "123 456"
    assert ui["ips"] == [*local, remote]
    assert ui["copies"] == ui["ips"]
    assert "Local IP" in ui["text"] and "Other address" in ui["text"]


def test_no_fake_local_address_when_offline():
    ui = render({"lan": True, "local_addresses": [],
                 "addresses": ["http://127.0.0.1:7433"]})
    assert ui["ips"] == []
    assert "No local IP detected" in ui["text"]


def test_old_host_still_shows_its_address():
    remote = "https://flash.example.com"
    ui = render({"lan": True, "addresses": [remote]})
    assert ui["ips"] == [remote]
    assert "Local IP" not in ui["text"]
