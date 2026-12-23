# ruff: noqa: E501 -- browser fixture uses embedded JavaScript

"""Account aliases are presentation only, never a change to model routing."""

import os
from pathlib import Path

import pytest

PAGE = Path(__file__).parents[1] / "flash/web/index.html"


@pytest.mark.parametrize("tree", [False, True])
@pytest.mark.skipif(not os.getenv("FLASH_CHOICES_TEST_CHROME"),
                    reason="requires Chromium")
def test_model_account_picker_is_one_provider_and_keeps_exact_route(tree):
    from playwright.sync_api import sync_playwright

    html = PAGE.read_text()
    fns = (
        html[html.index("const providerOf = "):html.index("let machineSaid = ")]
        + html[html.index("const shortModel = "):html.index("function renderInfo()")]
        + html[html.index("function openMenu("):html.index("let modelsLoading = ")]
        + html[html.index("const sectionRow = "):html.index("async function pickSystemOne(")]
        + html[html.index("async function pickModelRow("):html.index("async function switchHost(")]
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_CHOICES_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = browser.new_page(viewport={"width": 375, "height": 812})
        page.set_content('<button id="model-btn" class="model-pick">Model</button><input>')
        page.add_style_tag(content=".menu {max-height: 400px;max-width: 340px;overflow:auto} .item {display:flex;width:100%;gap:6px;} .picked {margin-left:auto}")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_script_tag(content="""
            const info={model:"@example-plan/sonnet",host_url:"http://local"};
            let using=info.model;
            const models=["@example-plan/sonnet","@example-plan/opus",
                          "@example/example-big-5","@apple/on-device"];
            const favorites=[], modelNotes={"@apple/on-device":{platform:"macos"}}, modelFits={},
                  modelsPending=[], modelProblems={}, modelsReachable=true,
                  modelsLoading=false, hosts=[], systemOne={}, machineSaid="";
            const folded={host:true,model:false,s1:true};
            const modelTree=()=>""" + str(tree).lower() + """;
            const treeBare=()=>true, hiddenModels=()=>[], showHiddenModels=false;
            const prefs={}; const pref=(k,d)=>prefs[k]??d;
            const savePref=(k,v)=>{prefs[k]=v;};
            let menuEl=null, menuRows=[], menuSel=0, menuPick=null;
            const input=document.querySelector("input");
            const $=(s)=>document.querySelector(s);
            const modelAnchor=()=>$("#model-btn"), chatModel=()=>using;
            const icon=(n)=>"<i>"+n+"</i>";
            const esc=(s)=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;");
            const el=(tag,cls,body)=>{const e=document.createElement(tag); e.className=cls;if(body)e.innerHTML=body;return e;};
            const reveal=()=>{}, closeMenu=()=>{menuEl?.remove();menuEl=null;};
            const acts=[]; async function setModel(m){acts.push(m);using=m;renderModelButtons();}
        """ + fns + '\nlearnAccounts({"example-plan": {group: "example", label: "Personal", detail: "Subscription"}, "example": {group: "example", label: "API", detail: "Billed by use"}});\n')
        page.evaluate("drawModelMenu(false,false)")
        badge = page.get_by_role("button", name="@example, Personal account")
        assert badge.count() == 1
        assert page.get_by_text("@example-plan", exact=True).count() == 0
        assert page.locator(".tree-leaf").get_by_text("sonnet", exact=True).is_visible()
        assert page.locator(".tree-leaf").get_by_text("example-big-5", exact=True).count() == 0
        badge.click()
        page.get_by_text("API", exact=True).click()
        assert page.evaluate("acts") == []
        assert page.get_by_role("button", name="@example, API account").count() == 1
        assert page.get_by_text("Pick a model below to switch accounts.").is_visible()
        page.locator(".tree-leaf").get_by_text("example-big-5", exact=True).click()
        assert page.evaluate("acts") == ["@example/example-big-5"]
        assert page.locator("#model-btn .account-badge").inner_text() == "API"
        # Active route drives the initial badge when opening again.
        page.evaluate("accountBrowsed=new Map(); drawModelMenu(false,false)")
        assert page.get_by_role("button", name="@example, API account").count() == 1
        page.get_by_role("button", name="@example, API account").click()
        page.get_by_text("Personal", exact=True).click()
        page.locator(".tree-leaf").get_by_text("opus", exact=True).click()
        assert page.evaluate("acts") == ["@example/example-big-5", "@example-plan/opus"]
        assert page.locator("#model-btn .account-badge").inner_text() == "Personal"
        page.evaluate('favorites.push("@example/example-big-5");accountBrowsed=new Map();drawModelMenu(false,false)')
        assert page.get_by_role("button", name="@example, Personal account").count() == 1
        assert page.locator(".item").filter(has=page.locator(".own", has_text="example-big-5")).locator(".mac-tag").inner_text() == "API"
        assert not errors
        browser.close()
