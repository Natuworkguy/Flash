# ruff: noqa: E501 -- embedded browser fixture and assertions

"""Exercise the shared rich fallback chooser used by chat and Spark forms."""

import os
from pathlib import Path

import pytest

PAGE = Path(__file__).parents[1] / "flash/web/index.html"


@pytest.mark.parametrize("spark", [False, True])
@pytest.mark.skipif(not os.getenv("FLASH_CHOICES_TEST_CHROME"), reason="requires Chromium")
def test_fallback_picker_accounts_and_order(spark):
    from playwright.sync_api import sync_playwright

    html = PAGE.read_text()
    code = (
        html[html.index("const providerOf = "):html.index("let machineSaid = ")]
        + html[html.index("const shortModel = "):html.index("function renderModelButtons()")]
        + html[html.index('const GLOBAL_FALLS = '):html.index("// Each chat has its own model")]
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_CHOICES_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = browser.new_page(viewport={"width": 375, "height": 812})
        page.set_content('<div id="form"></div>')
        css = html[html.index("<style>") + 7:html.index("</style>")]
        page.add_style_tag(content=css)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_script_tag(content="""
            const models = ["@example-plan/sonnet","@example-plan/opus","@example/sonnet",
                            "@apple/on-device","local:4b","auto"];
            const modelNotes = {"@apple/on-device":{"platform":"macos"}};
            const own = "@example-plan/sonnet";
            const esc = s => String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
            const icon = n => "<i>"+n+"</i>";
            const el = (tag, cls="", body="") => {const e=document.createElement(tag);e.className=cls;e.innerHTML=body;return e;};
            const saved = [];
            let chain = [];
            const toast=()=>{}, closeForm=()=>{}, showFailure=e=>{throw e;};
            async function command(name, model, ignored, data) {
              if (name === "fallbacks-set") { saved.push({model, chain:[...data.chain]}); return {}; }
              if (name === "fallbacks") return {chain:[]};
              if (name === "model") return {models,notes:modelNotes};
              throw new Error(name);
            }
            function openForm(html, submit) {
              const form = document.querySelector("#form");
              form.innerHTML=html;
              form.querySelector('[type=submit]').onclick=()=>submit();
              return form;
            }
        """ + code + '\nlearnAccounts({"example-plan": {group: "example", label: "Personal", detail: "Subscription"}, "example": {group: "example", label: "API", detail: "Billed by use"}});\n')
        if spark:
            page.evaluate("""() => {
                document.querySelector("#form").innerHTML='<div class="spark-fallbacks"></div>';
                fallbackPicker(document.querySelector(".spark-fallbacks"), chain,
                    {own:()=>own,most:4,global:true});
            }""")
        else:
            page.evaluate("fallbackForm(own)")
        trigger = page.get_by_role("button", name="Add a fallback…")
        trigger.click()
        assert page.locator("select").count() == 0
        assert page.get_by_role("button", name="@example, Personal account").count() == 1
        assert page.locator(".tree-leaf .own").get_by_text("sonnet", exact=True).count() == 0
        assert page.get_by_text("@example-plan", exact=True).count() == 0
        assert page.locator(".fallback-add-menu .mac-tag").inner_text() == "macOS"
        page.get_by_role("button", name="@example, Personal account").click()
        page.get_by_role("button", name="API Billed by use").click()
        assert page.locator(".fallback-list .account-badge").count() == 0
        assert page.get_by_role("button", name="@example, API account").count() == 1
        page.locator(".tree-leaf .own").get_by_text("sonnet", exact=True).click()
        assert page.locator(".fallback-list .account-badge").inner_text() == "API"
        assert not page.locator(".fallback-add-menu").is_visible()
        trigger.click()
        # The already-added API route is excluded; the other account still works.
        assert page.get_by_role("button", name="@example, Personal account").count() == 1
        page.locator(".tree-leaf .own").get_by_text("opus", exact=True).click()
        assert page.locator(".fallback-list .account-badge").all_inner_texts() == ["API", "Personal"]
        page.get_by_role("button", name="Try sooner").nth(1).click()
        assert page.locator(".fallback-list .account-badge").all_inner_texts() == ["Personal", "API"]
        trigger.click()
        if spark:
            page.get_by_role("button", name="Global fallbacks Use its model's own list here").click()
            assert page.evaluate("chain") == ["@example-plan/opus", "@example/sonnet", "@global"]
            trigger.click()
            page.locator(".fallback-add-menu .own").get_by_text("local", exact=True).click()
            assert page.get_by_role("button", name="That's the most it takes").is_disabled()
            page.get_by_role("button", name="Take off").last.click()
            assert trigger.is_enabled()
        else:
            assert page.get_by_text("Global fallbacks", exact=True).count() == 0
            trigger.press("Escape")
            assert not page.locator(".fallback-add-menu").is_visible()
            page.get_by_role("button", name="Save").click()
            assert page.evaluate("saved") == [{
                "model": "@example-plan/sonnet",
                "chain": ["@example-plan/opus", "@example/sonnet"],
            }]
        assert not errors
        browser.close()
