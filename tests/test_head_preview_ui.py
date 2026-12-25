# ruff: noqa: E501 -- extracted JavaScript
"""Exercise the actual Connectors orientation display with simulated native motion."""

import os
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not os.getenv("FLASH_HEADPHONE_TEST_CHROME"),
    reason="requires an available Chromium executable",
)
def test_head_preview_display_only(tmp_path):
    from playwright.sync_api import sync_playwright

    html = (Path(__file__).parents[1] / "flash/web/index.html").read_text()
    preview = html[html.index("let nextHeadPreview ="):html.index(
        "// Which headphones and earbuds Flash works with")]
    link = html[html.index("const HEAD_NEWS ="):html.index(
        "// Resolves to whether headphones")]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_HEADPHONE_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--use-gl=angle", "--use-angle=swiftshader",
                  "--enable-unsafe-swiftshader"],
        )
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content('<div id="panel"></div>')
        page.add_style_tag(content="""
:root { --surface: #303030; --code-bg: #252525; --border: #505050; --text-3: #aaa; --text-2: #ccc; --text: #fff; --accent: #e78b63; --mono: monospace; }
body { background: #222; color: #eee; font: 14px sans-serif; }
.email-card { display: flex; align-items: flex-start; gap: 14px; padding: 16px; }
.what { display: flex; flex-direction: column; }
""" + html[html.index(".head-preview {"):html.index(".headphone-details .side")])
        page.add_script_tag(path=Path(__file__).parents[1] / "flash/web/three/three.min.js")
        page.add_script_tag(content="""
const sent = [], audio = [];
window.webkit = {messageHandlers:{flashHead:{postMessage(m){sent.push(m)}}}};
function el(tag, cls, html){const n=document.createElement(tag); n.className=cls; n.innerHTML=html; return n;}
function headRoom(){audio.push("room")}
function headWorn(){audio.push("worn")}
function pressedMute(){audio.push("mute")}
function loadThree(){return Promise.resolve()}
""" + link + preview)
        page.evaluate("drawHeadPreview(document.querySelector('#panel'))")
        page.wait_for_function("sent.some(m => m.do === 'preview' && m.on)")
        page.wait_for_selector('[data-pointer-state="ready"] canvas')
        assert page.get_by_role("img", name="3D direction pointer").is_visible()
        assert "makeHeadAvatar" not in preview and "SphereGeometry" not in preview
        id_ = page.evaluate("heads.preview.id")
        page.evaluate("(id)=>flashHead({what:'preview-state',id,status:'permission'})", id_)
        page.get_by_role("button", name="Allow motion").click()
        assert page.evaluate("sent.some(m => m.ask === true)")
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:34,pitch:-10,roll:6})", id_)
        assert page.locator("[data-pose=left]").inner_text() == "34° left"
        assert page.locator("[data-pose=pitch]").inner_text() == "-10°"
        assert page.locator("[data-pose=roll]").inner_text() == "6°"
        assert page.locator(".direction").evaluate("(n)=>n.style.transform") == "rotate(-34deg)"
        pointer = page.locator(".head-preview-pointer canvas")
        yaw = pointer.screenshot()
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:34,pitch:35,roll:6})", id_)
        pitch = pointer.screenshot()
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:34,pitch:35,roll:-35})", id_)
        roll = pointer.screenshot()
        assert yaw != pitch and pitch != roll and yaw != roll
        for name, image in (("yaw", yaw), ("pitch", pitch), ("roll", roll)):
            (tmp_path / f"{name}.png").write_bytes(image)
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:34,pitch:-10,roll:6})", id_)
        page.evaluate("flashHead({what:'preview-pose',id:'old',left:-99,pitch:0,roll:0})")
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:999,pitch:0,roll:0})", id_)
        assert page.locator("[data-pose=left]").inner_text() == "34° left"
        page.get_by_role("button", name="Recenter").click()
        assert page.evaluate("sent.some(m => m.reset === true)")
        assert page.locator("[data-pose=left]").inner_text() == "—"
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:-20,pitch:0,roll:0})", id_)
        assert page.locator("[data-pose=left]").inner_text() == "20° right"
        page.evaluate("(id)=>flashHead({what:'preview-state',id,status:'waiting'})", id_)
        assert page.locator("[data-pose=left]").inner_text() == "—"
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:10,pitch:0,roll:0})", id_)
        page.wait_for_function("document.querySelector('[data-pose=left]').textContent === '—'", timeout=5000)
        page.evaluate("document.querySelector('.head-preview-pointer canvas').dispatchEvent(new Event('webglcontextlost',{cancelable:true}))")
        assert page.get_by_text("3D view unavailable.", exact=False).is_visible()
        page.evaluate("(id)=>flashHead({what:'preview-pose',id,left:17,pitch:0,roll:0})", id_)
        assert page.locator("[data-pose=left]").inner_text() == "17° left"
        page.evaluate("document.querySelector('#panel').remove()")
        page.wait_for_function("sent.some(m=>m.on===false) && heads.preview===null")
        assert page.evaluate("sent.every(m=>m.do==='preview') && audio.length===0 && heads.facing===0")
        assert not errors
        browser.close()
