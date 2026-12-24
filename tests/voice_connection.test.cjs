const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const page = readFileSync(join(__dirname, "../flash/web/index.html"), "utf8");
const fixture = page.slice(page.indexOf("async function speechApi("),
  page.indexOf("// Paused: waits for"));
function setup(api) {
  const notices = [];
  const ctx = vm.createContext({
    api, voice: { on: true, firstTurn: true, liveId: "" },
    voiceSound() {}, toast: text => notices.push(text),
    navigator: { language: "en-US" },
    base64Of: () => "AAA=", Uint8Array, TypeError,
  });
  vm.runInContext(fixture, ctx);
  return {ctx, notices};
}
test("WebKit Load failed explains the connection and does not resend", async () => {
  let sent = 0;
  const {ctx, notices} = setup(async () => {
    sent++;
    throw new TypeError("Load failed");
  });
  assert.equal(await ctx.hear(new Int16Array(1)), null);
  assert.match(notices[0], /lost its connection while listening/);
  assert.equal(sent, 1);
  assert.equal(ctx.voice.on, true);
});
test("speech engine errors are not replaced with connection errors", async () => {
  const {ctx, notices} = setup(async () => {
    throw new Error("The listening model failed");
  });
  assert.equal(await ctx.hear(new Int16Array(1)), null);
  assert.equal(notices[0], "The listening model failed");
});
test("recognition continues after a failed request", async () => {
  let sent = 0;
  const {ctx} = setup(async () => {
    if (!sent++) throw new TypeError("Load failed");
    return {text: "hello"};
  });
  assert.equal(await ctx.hear(new Int16Array(1)), null);
  assert.equal((await ctx.hear(new Int16Array(1))).text, "hello");
  assert.equal(ctx.voice.firstTurn, false);
});
