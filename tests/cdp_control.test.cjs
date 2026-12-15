const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const {runInNewContext} = require("node:vm");

const code = readFileSync(join(__dirname, "../src/dianjiang/wakers/cdp_control.js"), "utf8");

function desktop(...fields) {
  const document = {activeElement: null, querySelectorAll: () => fields};
  const select = runInNewContext(code, {
    document,
    getComputedStyle: el => ({visibility: "visible", opacity: "1", ...el.style}),
  });
  for (const el of fields) {
    el.focus = () => { document.activeElement = el; };
    el.getClientRects = () => el.hidden ? [] : [{}];
    el.getAttribute = key => key === "aria-label" ? el.name : null;
    el.matches = selector => selector.includes("textarea") ? el.textarea : !!el.disabled;
    el.closest = selector => el.ancestor && selector.includes(el.ancestor) ? el : null;
  }
  return {
    document,
    focus: (name = "", generic = true) => select(["textarea", "focus", "", "", name, generic]),
    verify: cue => select(["textarea", "verify", "", cue, "", true]),
    click: label => select(["button", "click", label, "", "", false]),
  };
}

const chat = () => ({name: "和 Codex 一起工作", isContentEditable: true, textContent: ""});

test("CDP keeps an existing draft and refuses ambiguous targets", () => {
  const draft = desktop({...chat(), textContent: "未发送"});
  assert.equal(draft.focus(), false);
  assert.equal(draft.document.activeElement, null);
  assert.equal(desktop(chat(), chat()).focus(), false);
  assert.equal(desktop().focus(), false);
});

test("CDP skips hidden, disabled, read-only, generic and non-chat editors", () => {
  for (const props of [
    {hidden: true}, {disabled: true}, {readOnly: true}, {style: {opacity: "0"}},
    {style: {visibility: "hidden"}}, {name: "搜索聊天记录"}, {className: "monaco-editor"},
    {name: "Terminal prompt"}, {name: "Editor"}, {name: ""},
    {ancestor: "[inert]"}, {ancestor: '[aria-hidden="true"]'},
    {ancestor: '[aria-disabled="true"]'}, {ancestor: '[aria-readonly="true"]'},
  ]) {
    assert.equal(desktop({...chat(), ...props}).focus(), false, JSON.stringify(props));
  }
  const custom = desktop({...chat(), name: "自定义对话区"});
  assert.equal(custom.focus("别的聊天框"), false);
  assert.equal(custom.focus("自定义对话"), true);
});

test("CDP verifies the exact cue and focus immediately before Enter", () => {
  const el = {name: "Chat", textarea: true, value: ""};
  const box = desktop({...chat(), name: "Search chats"}, el);
  assert.equal(box.focus(), true);
  assert.equal(box.document.activeElement, el);
  el.value = "同步";
  assert.equal(box.verify("同步"), true);
  el.value += "x";
  assert.equal(box.verify("同步"), false);
  el.value = "同步";
  box.document.activeElement = null;
  assert.equal(box.verify("同步"), false);
});


test("CDP only activates a unique exact session title", () => {
  let clicks = 0;
  const button = {textContent: " work ", click: () => clicks++};
  assert.equal(desktop(button).click("wor"), false);
  assert.equal(desktop(button, {...button}).click("work"), false);
  assert.equal(desktop(button).click("work"), true);
  assert.equal(clicks, 1);
});
