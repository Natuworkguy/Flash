# ruff: noqa: E501 -- embedded browser fixture

"""The user-facing remote speech settings, in a real browser."""

import os
from pathlib import Path

import pytest

PAGE = Path(__file__).parents[1] / "flash/web/index.html"


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.skipif(not os.getenv("FLASH_CHOICES_TEST_CHROME"),
                    reason="requires Chromium")
def test_remote_speech_settings_buttons(direct):
    from playwright.sync_api import sync_playwright

    html = PAGE.read_text()
    code = html[html.index("async function drawRemoteSpeech("):
                html.index("async function drawVoiceModels(")]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ["FLASH_CHOICES_TEST_CHROME"],
            args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_content('<div id="settings"></div>')
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_style_tag(content=html[html.index("<style>") + 7:
                                        html.index("</style>")])
        page.add_script_tag(content="""
            const info = {};
            const el = (tag) => document.createElement(tag);
            const state = {sharing:false, local_stt:true, local_tts:true,
              preparing:false, missing:[], addresses:["https://worker.ts.net"],
              url:"",remote_stt:false,remote_tts:false, fallbacks:[{url:"local",stt:true,tts:true}]};
            if (""" + str(direct).lower() + """) state.private_addresses = [
                {address:"100.77.1.1",label:"Tailscale"},
                {address:"192.168.1.3",label:"Local network"}
            ];
            const calls = [];
            const toast = ()=>{},drawVoiceModels=()=>{};
            async function command(name, action, chat, extra={}) {
              calls.push({action,extra});
              if(action==="share") state.sharing=true;
              if(action==="direct") Object.assign(state,{sharing:true,direct_url:"https://100.77.1.1:50001"});
              if(action==="stop-sharing") state.sharing=false;
              if(action==="code") return {code:"flash-speech:test"};
              if(action==="test" || action==="connect") {
                if(!extra.trusted) throw Error("Confirm that you trust this speech server.");
                if(action==="test") return {ok:true};
                Object.assign(state,{url:"https://worker.ts.net",remote_stt:extra.stt,remote_tts:extra.tts});
              }
              if(action==="add-fallback") {
                if(!extra.trusted) throw Error("Confirm that you trust this speech server.");
                state.fallbacks.unshift({url:"https://backup.ts.net",stt:extra.stt,tts:extra.tts});
              }
              if(action==="move-fallback") {
                const i=extra.index,j=i+extra.direction;
                [state.fallbacks[i],state.fallbacks[j]]=[state.fallbacks[j],state.fallbacks[i]];
              }
              if(action==="remove-fallback") state.fallbacks.splice(extra.index,1);
              if(action==="add-local") state.fallbacks.push({url:"local",stt:extra.stt,tts:extra.tts});
              if(action==="disconnect") Object.assign(state,{url:"",remote_stt:false,remote_tts:false});
              return {...state};
            }
        """ + code)
        page.evaluate('drawRemoteSpeech(document.querySelector("#settings"))')
        page.get_by_role("button", name="Start sharing").click()
        assert page.get_by_role("button", name="Stop sharing").is_visible()
        address = "https://100.77.1.1:50001" if direct else "https://worker.ts.net"
        assert page.locator("[data-address]").input_value() == address
        if direct:
            assert page.evaluate("calls.at(-1)") == {
                "action": "direct", "extra": {"address": "100.77.1.1"}}
        page.get_by_role("button", name="Copy connection code").click()
        assert page.evaluate("calls.at(-1).extra.url") == address
        page.locator("[data-pair]").fill("flash-speech:test")
        page.get_by_label("Speaking (text to speech)").uncheck()
        page.get_by_role("button", name="Test connection").click()
        assert page.get_by_text("Confirm that you trust this speech server.").is_visible()
        page.get_by_label("I trust this computer to process my speech.").check()
        page.get_by_role("button", name="Test connection").click()
        assert page.get_by_text("Connection works.", exact=False).is_visible()
        assert page.evaluate("state.remote_stt") is False
        page.get_by_role("button", name="Connect", exact=True).click()
        assert page.get_by_text("Connected. Speech will use the other Flash now.").is_visible()
        assert page.evaluate("state.remote_stt") is True
        assert page.evaluate("state.remote_tts") is False
        assert page.locator("[data-pair]").input_value() == ""
        assert page.get_by_text("1. This computer").is_visible()
        page.locator("[data-pair]").fill("flash-speech:backup")
        page.get_by_role("button", name="Add code as fallback").click()
        assert page.get_by_text("Confirm that you trust this speech server.").is_visible()
        page.get_by_label("I trust this computer to process my speech.").check()
        page.get_by_role("button", name="Add code as fallback").click()
        assert page.get_by_text("1. https://backup.ts.net").is_visible()
        assert page.locator("[data-pair]").input_value() == ""
        page.get_by_role("button", name="Up This computer").click()
        assert page.get_by_text("1. This computer").is_visible()
        page.get_by_role("button", name="Remove This computer").click()
        assert not page.get_by_text("1. This computer").is_visible()
        page.get_by_role("button", name="Use local speech as fallback").click()
        assert page.get_by_text("2. This computer").is_visible()
        assert page.locator("[data-fallback-list]").evaluate("(e) => e.scrollWidth <= e.clientWidth")
        page.get_by_role("button", name="Disconnect").click()
        assert page.get_by_text("Disconnected. Speech runs locally again.").is_visible()
        assert page.evaluate("state.remote_stt") is False
        page.get_by_role("button", name="Stop sharing").click()
        assert not page.locator("[data-share-fields]").is_visible()
        assert not errors
        browser.close()
