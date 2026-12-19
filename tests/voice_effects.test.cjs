const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const page = readFileSync(join(__dirname, "../flash/web/index.html"), "utf8");
const ctx = vm.createContext({});
vm.runInContext(
  page.slice(page.indexOf("const CUE_RE ="), page.indexOf("async function loadDeviceCues(")) +
  page.slice(page.indexOf("const SESSION_VOICE_CUES ="), page.indexOf("async function voiceLoop(")),
  ctx,
);
const cue = (text) => vm.runInContext("uncue(" + JSON.stringify(text) + ")", ctx);

test("voice commands handle qualified styles, normal voice, and reset", () => {
  assert.equal(ctx.spokenVoiceEffect("Use a robot voice, please."), "robot");
  assert.equal(ctx.spokenVoiceEffect("switch to a deep voice"), "deep");
  assert.equal(ctx.spokenVoiceEffect("Use your normal voice."), "normal");
  assert.equal(ctx.spokenVoiceEffect("Reset your voice!"), "");
});

test("ordinary mentions don't switch the session voice", () => {
  assert.equal(ctx.spokenVoiceEffect("Can a robot voice be soft?"), null);
  assert.equal(ctx.spokenVoiceEffect("Don't use a deep voice."), null);
  assert.equal(ctx.spokenVoiceEffect("Tell me, can I use a bright voice?"), null);
});

test("session choice takes priority over model cue and isn't shown", () => {
  const line = "[brightvoice] It's working.";
  assert.equal(ctx.withSessionVoice(line, "robot"), "[robotvoice] " + line);
  assert.equal(ctx.withSessionVoice(line, ""), line);
  assert.equal(cue("[robotvoice] " + line), "It's working.");
});
