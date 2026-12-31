# ruff: noqa: E501 -- the page's own functions, run in Node

"""What the page makes of a default account: where a picker opens, and
when a chat is on another one."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"
node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="needs node")

ACCOUNTS = {
    "acme-plan": {"group": "acme", "label": "Personal", "detail": "", "route": "acme-plan", "default": True},
    "acme:key": {"group": "acme", "label": "Key", "detail": "", "route": "acme", "default": False},
    "acme": {"group": "acme", "label": "Personal", "detail": "", "route": "acme-plan", "default": True},
}


def says(accounts: dict, *asked: str) -> list:
    page = PAGE.read_text(encoding="utf-8")
    code = "\n".join([
        "const renderModelButtons = () => {}, command = async () => ({}), current = null;",
        page[page.index("const shortModel = "):page.index("// The whole name for the menu, its own part")],
        page[page.index("const providerOf = "):page.index("// Settings, Default account: a row")],
        page[page.index("// A model by the provider it runs on, whatever"):page.index("// The account a service's models run on unless")],
        page[page.index("function accountModelLabel("):page.index("function providerLabel(")],
        f"learnAccounts({json.dumps(accounts)});",
        f"console.log(JSON.stringify([{', '.join(asked)}]));",
    ])
    done = subprocess.run(  # nosec B603
        [node, "-"], input=code, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True)
    return json.loads(done.stdout)


def test_a_chat_on_another_account_is_told_apart():
    assert says(
        ACCOUNTS, 'accountAside("@acme:key/large-5")?.label',
        'accountAside("@acme-plan/large")', 'accountAside("@acme/large-5")',
        'accountAside("llama:8b")', 'accountModelLabel("@acme:key/large-5")',
    ) == ["Personal", None, None, None, "large-5 · Key"]


def test_a_picker_opens_on_the_chats_account_then_the_default():
    listed = '["@acme:key/large-5", "@acme-plan/large"]'
    pick = f'accountForPicker(accountVariants("acme", {listed}), %s, %s)?.label'
    assert says(
        ACCOUNTS, pick % ('""', 'undefined'),
        pick % ('"@acme:key/large-5"', 'undefined'),
        pick % ('"@acme:key/large-5"', '"acme-plan"'),
    ) == ["Personal", "Key", "Personal"]


def test_a_model_by_the_provider_it_runs_on():
    # What an extension's status line, meant for some models, goes by.
    assert says(ACCOUNTS, 'plainModel("@acme:key/large-5")', 'plainModel("llama:8b")') == [
        "@acme/large-5", "llama:8b"]
    plain = {k: {x: v[x] for x in ("group", "label", "detail")} for k, v in ACCOUNTS.items() if ":" not in k}
    assert says(plain, 'plainModel("@acme/large-5")', 'accountAside("@acme/large-5")') == ["@acme/large-5", None]
