# ruff: noqa: E501 -- the page's own JavaScript, on lines as it has them
"""Saved profile lists are user-opened, not static manifest choices."""
import json
import os
from pathlib import Path

import pytest

from flash import extensions, web
from tests.test_extensions import install, make
from tests.test_web import request, server  # noqa: F401


def fixture_folder(tmp_path, script=None, **extra):
    return make(
        tmp_path / "choice-fixture",
        {
            "name": "profile-test",
            "prompt": "prompt.md",
            "settings": [
                {
                    "id": "account",
                    "label": "Account",
                    "choices_run": ["python", "./accounts.py"],
                    "choices_custom": True,
                    **extra,
                }
            ],
        },
        {
            "prompt.md": "Account selector test fixture.",
            "accounts.py": script
            or """
import json
import os
from pathlib import Path
Path(os.environ["FLASH_EXTENSION_DIR"], "ran").touch()
print(json.dumps([{"value": "", "label": "Default account"},
                  {"value": "personal", "label": "Personal"},
                  {"value": "work", "label": "Work"}]))
""",
        },
    )


def test_choices_are_lazy_and_selected_value_is_not_reset(server, tmp_path):  # noqa: F811
    ext = install(tmp_path, fixture_folder(tmp_path))
    assert not (ext.path / "ran").exists()
    info = web._extension_info(ext)
    assert info["settings"][0]["dynamic_choices"]
    assert info["settings"][0]["choices_custom"]
    assert not (ext.path / "ran").exists()
    extensions.set_setting(ext, "account", "removed")
    status, body = request(server, "POST", "/api/command", {
        "name": "extension-choices", "arg": ext.name, "id": "account"})
    assert status == 200
    body = json.loads(body)
    assert body["value"] == "removed"
    assert [v["value"] for v in body["choices"]] == ["", "personal", "work"]
    assert extensions.settings_values(ext)["account"] == "removed"
    assert (ext.path / "ran").exists()
    assert request(server, "POST", "/api/command", {
        "name": "extension-choices", "arg": ext.name, "id": "account"},
        token=False)[0] != 200


@pytest.mark.parametrize("bad", [
    [{"value": "a", "label": "A", "token": "secret"}],
    [{"value": "a", "label": "A"}, {"value": "a", "label": "Duplicate"}],
    [{"value": "name\nnewline", "label": "A"}],
    [{"value": "long", "label": ""}],
    [{"value": 1, "label": "A"}],
])
def test_choice_program_output_is_validated_not_exposed(tmp_path, bad):
    ext = extensions.load(
        fixture_folder(tmp_path, "print(" + repr(json.dumps(bad)) + ")")
    )
    with pytest.raises(
        extensions.ExtensionError, match="Couldn't read the saved choices"
    ):
        extensions.setting_choices(ext, "account")


@pytest.mark.parametrize(
    "extra", [{"secret": True}, {"hidden": True}, {"type": "number"}]
)
def test_choices_cannot_be_added_to_secret_or_nontext_fields(tmp_path, extra):
    with pytest.raises(
        extensions.ExtensionError, match="non-secret text setting"
    ):
        extensions.load(fixture_folder(tmp_path, **extra))


@pytest.mark.skipif(
    not os.getenv("FLASH_CHOICES_TEST_CHROME"), reason="requires Chromium"
)
def test_real_settings_picker_and_login_order():
    from playwright.sync_api import sync_playwright

    html = (Path(__file__).parents[1] / "flash/web/index.html").read_text()
    fns = html[
        html.index("function extensionPanel(ext)"):html.index(
            "const SECRET_REF ="
        )
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_CHOICES_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = browser.new_page()
        page.set_content("<div id='panel'></div>")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_script_tag(
            content="""
            const events=[];
            const values={account:"",backend:"Codex"};
            const names={Codex:[{value:"",label:"Default"},{value:"personal",label:"Personal"}],
                         Direct:[{value:"",label:"Default"},{value:"another",label:"Another"}]};
            let running=false, called=false;
            function el(tag,cls,html){const x=document.createElement(tag);if(cls)x.className=cls;if(html!==undefined)x.innerHTML=html;return x;}
            function toast(){}
            function refreshLite(){}
            function renderExtStatus(){}
            const info={};
            function showFailure(e){throw e;}
            async function command(cmd,name,chat,body){
                if(cmd==="extension-choices") return {choices: structuredClone(names[values.backend]), value:values.account};
                if(cmd==="extension-setting"){
                    await new Promise(r=>setTimeout(r,150));
                    values[body.id]=body.value;
                    events.push(["saved",body.id,body.value]);
                    return {values:structuredClone(values)};
                }
                if(cmd==="extension-press"){
                    events.push(["login",values.backend,values.account]);
                    names[values.backend].push({value:values.account,label:values.account});
                    called=true;running=true;
                    return {running:true,code:null,output:"Opening login"};
                }
                if(cmd==="extension-press-status"){
                    if(running){running=false;return {running:false,code:0,output:"Done"};}
                    return {running:false,code:called?0:null,output:""};
                }
                throw Error(cmd);
            }
            const ext={name:"chatgpt",values:structuredClone(values),settings:[
                {id:"backend",label:"Backend",type:"select",options:["Codex","Direct"]},
                {id:"account",label:"Account",type:"text",dynamic_choices:true,choices_custom:true},
                {id:"login",label:"Sign in",type:"button",button:"Log in"}]};
        """
            + fns
        )
        page.evaluate(
            """() => {const panel=extensionPanel(ext);document.querySelector("#panel").appendChild(panel);panel.refreshChoices();}"""
        )
        account = page.get_by_label("Account", exact=True)
        page.wait_for_function("document.querySelector('[aria-label=Account]').options.length===3")
        account.select_option(label="Personal")
        page.wait_for_function("values.account==='personal'")
        page.get_by_label("Backend").select_option("Direct")
        page.wait_for_function("Array.from(document.querySelector('[aria-label=Account]').options).some(o=>o.textContent==='Another')")
        # Previous account remains visible as unavailable: no silent switch.
        assert "personal" in account.locator("option:checked").inner_text()
        assert page.evaluate("values.account") == "personal"
        account.select_option(label="Add another account…")
        page.get_by_role("button", name="Log in").click()
        assert page.evaluate("events.filter(e=>e[0]==='login').length") == 0
        page.get_by_label("New account name").fill("work")
        page.get_by_role("button", name="Log in").click()
        page.wait_for_function("events.some(e=>e[0]==='login')")
        assert page.evaluate("events.filter(e=>e[0]==='login')") == [
            ["login", "Direct", "work"]
        ]
        page.wait_for_function("document.querySelector('[aria-label=Account]').selectedOptions[0].textContent==='work'")
        assert not errors, errors
        browser.close()
