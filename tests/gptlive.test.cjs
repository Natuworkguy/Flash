const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const html = fs.readFileSync(path.join(__dirname, "../flash/web/index.html"), "utf8");
const script = html.slice(html.indexOf("function liveEvent(state"), html.indexOf("// Everything a turn uses is loaded"));
function context({ board = false } = {}) {
  const requests = [], events = [], c = { id: "chat1", log: [], busy: false, queued: false };
  const state = { chat: c.id, channel: { readyState: "open", send: (s) => events.push(JSON.parse(s)) }, delegations: new Set(), asked: new Set(), outputAt: 0, output: "" };
  const ctx = vm.createContext({
    voice: { gptLive: state, muted: false }, current: c.id, board: { chat: c.id }, boardUp: () => board,
    DRAW_WORDS: /\bdraw\b/, chats: new Map([[c.id,c]]), pendingAsk: () => false,
    setVoice: () => {}, showHeard: () => {}, $: () => ({}), clockNote: () => ({}), spokenOf: (s) => s,
    api: async (p, b) => {
      requests.push([p, b]);
      if (p === "/api/voice/words") {
        if (b.final) c.log.push({ type: "assistant", text: "Done drawing" });
        return { live: { chat: c.id } };
      }
      if (p === "/api/send") { c.log.push({ type: "assistant", text: "Done" }); return {}; }
      if(p === "/api/voice/also") return { did: "stopped" };
      throw Error(p);
    }, setTimeout, clearTimeout, Math, Date
  });
  vm.runInContext(script, ctx); ctx.liveNewLine(state);
  return { ctx, state, c, requests, events };
}
function fragment(delta, start_ms = 0, end_ms = 1000) { return { type: "session.input_transcript.delta", delta, start_ms, end_ms }; }
function delegation(id) { return { type: "session.delegation.created", delegation: { id, target: "client" } }; }

test("computer instruction goes through normal Flash only after delegation, duplicates ignored", async () => {
  const {ctx,state,requests,events} = context();
  await ctx.liveTranscript(state, fragment("Click Safari"));
  await ctx.liveTranscript(state, fragment(" and type hello"));
  assert.equal(requests.length, 0);
  await ctx.liveTranscript(state, delegation("d1"));
  await ctx.liveTranscript(state, delegation("d1"));
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0], "/api/send");
  assert.equal(requests[0][1].text, "Click Safari and type hello");
  assert.equal(events[0].content, "Done");
});

test("whiteboard partial and final use the same stream id, no duplicate send", async () => {
  const {ctx,state,requests,events} = context({board:true});
  await ctx.liveTranscript(state, fragment("draw a box"));
  await ctx.liveTranscript(state, fragment(" and a circle"));
  assert.equal(requests.length, 2);
  await ctx.liveTranscript(state, delegation("d2"));
  assert.equal(requests.length,3);
  assert.ok(requests.every(([p]) => p === "/api/voice/words"));
  assert.equal(requests[0][1].id,requests[2][1].id);
  assert.equal(requests[2][1].final, true);
  assert.equal(events[0].content,"Done drawing");
});

test("speech while work runs reaches existing steering / stop endpoint", async () => {
  const {ctx,state,c,requests,events} = context();
  c.busy = true;
  await ctx.liveTranscript(state, fragment("stop"));
  await ctx.liveTranscript(state, delegation("d3"));
  assert.equal(requests[0][0],"/api/voice/also");
  assert.match(events[0].content,/stop request/);
});
