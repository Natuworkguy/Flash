"""Render the real Settings headphone functions against a fake device API.

Run with FLASH_HEADPHONE_TEST_CHROME pointing at a Chromium executable.
"""

import os
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not os.getenv("FLASH_HEADPHONE_TEST_CHROME"),
    reason="requires an available Chromium executable",
)
def test_headphones_settings_controls():
    from playwright.sync_api import sync_playwright

    html = (Path(__file__).parents[1] / "flash/web/index.html").read_text()
    functions = html[
        html.index("async function drawHeadphones(") : html.index(
            "// Smart home: Home Assistant's address"
        )
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_HEADPHONE_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content('<div id="panel"></div><div id="dialog"></div>')
        page.add_script_tag(
            content="""
          const requests = [];
          let basic = {connected:true,name:'Bose QC Ultra',current:0,
            modes:[{id:0,name:'Quiet'},{id:1,name:'Aware'},{id:3,name:'Work'}]};
          let detail = {product_id:'4066',firmware:'1.6.7',battery:{Headphones:80},
            eq:[{id:0,name:'Bass',min:-10,max:10,value:0},
                {id:1,name:'Midrange',min:-10,max:10,value:-2},
                {id:2,name:'Treble',min:-10,max:10,value:3}],self_voice:2,immersive:0,
            noise:{active_sense:true,wind_block:false,wind_editable:true},
            multipoint:{enabled:true,editable:true},pairing:false,
            devices:[{id:'000000000001',name:'Mac',connected:true,this_device:true},
                     {id:'000000000002',name:'<img src=x onerror=alert(1)>',connected:false,this_device:false}],
            source:'000000000001',can_route:false};
          function el(tag, cls, html) { const n=document.createElement(tag); if(cls)n.className=cls; if(html!==undefined)n.innerHTML=html;return n; }
          function openForm(html, submit) { const box=document.querySelector('#dialog'); box.innerHTML='<form>'+html+'</form>'; const f=box.querySelector('form');f.onsubmit=async e=>{e.preventDefault();await submit();box.replaceChildren()};return f; }
          function toast() {}
          function showFailure(e) { throw e; }
          async function command(name,arg,chat,body) {
            requests.push({name,arg,body});
            if(name==='headphones')return structuredClone(basic);
            if(name==='headphones-mode'){basic.current=body.mode;return structuredClone(basic);}
            const {action,value} = body;
            if(action==='details')return structuredClone(detail);
            if(action==='eq'){detail.eq.forEach((b,i)=>b.value=value[i]);return {eq:structuredClone(detail.eq)}}
            if(action==='immersive'){detail.immersive=value;basic.current=255;return {immersive:value,current:255};}
            if(action==='forget'){detail.devices=detail.devices.filter(d=>d.id!==value);return {devices:structuredClone(detail.devices)}}
            if(action==='self_voice'){detail.self_voice=value;return {self_voice:value};}
            throw new Error('Unexpected action '+action);
          }
        """
            + functions
        )
        page.evaluate("drawHeadphones(document.querySelector('#panel'))")
        page.get_by_role("button", name="Apply EQ").wait_for()
        assert page.get_by_text("Headphones: 80%").is_visible()
        assert page.get_by_text(
            "Changing this setting isn't verified", exact=False
        ).is_visible()
        assert (
            page.locator("#panel img").count() == 0
        )  # no HTML injection from device name
        assert (
            page.get_by_role("button", name="Forget", exact=True).count() == 1
        )
        page.get_by_label("EQ preset").select_option(label="Bass boost")
        page.get_by_role("button", name="Apply EQ").click()
        page.wait_for_function("requests.some(r=>r.body?.action==='eq')")
        assert page.evaluate(
            "requests.find(r=>r.body?.action==='eq').body.value"
        ) == [5, 0, 0]
        page.get_by_label("Immersive Audio").select_option(label="Motion")
        page.wait_for_function(
            "document.querySelector('[aria-label=\"Headphone listening mode\"]').value==='255'"
        )
        assert (
            page.get_by_label("Headphone listening mode")
            .locator("option:checked")
            .inner_text()
            == "Live custom settings"
        )
        page.get_by_label("Self Voice").select_option(label="Low")
        page.wait_for_function(
            "requests.some(r=>r.body?.action==='self_voice'&&r.body.value===3)"
        )
        page.get_by_role("button", name="Forget", exact=True).click()
        assert not page.evaluate("requests.some(r=>r.body?.action==='forget')")
        page.get_by_role("button", name="Forget device").click()
        page.wait_for_function("requests.some(r=>r.body?.action==='forget')")
        assert (
            page.evaluate(
                "requests.find(r=>r.body?.action==='forget').body.value"
            )
            == "000000000002"
        )
        assert not errors, errors
        browser.close()
