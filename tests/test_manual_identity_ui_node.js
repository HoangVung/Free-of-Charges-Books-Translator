"use strict";
// DOM-light test of the actual app.js input/render/payload logic. No browser,
// network, provider session or persisted user data.
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const nodes = new Map();
function makeNode() {
  return {
    value: "", textContent: "", checked: false, children: [],
    classList: {values: new Set(), toggle(key, yes) {if (yes) this.values.add(key); else this.values.delete(key);}},
    replaceChildren() {this.children = [];},
    append(option) {this.children.push(option); if(option.selected) this.value = option.value;},
    addEventListener() {},
  };
}
const document = {querySelector(selector) {
  if (!nodes.has(selector)) nodes.set(selector, makeNode());
  return nodes.get(selector);
}, createElement: makeNode, addEventListener() {}, querySelectorAll() {return [];}, body: makeNode()};
const sandbox = {document, window: {addEventListener(){}}, console, Date};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8"), sandbox);
const run = code => vm.runInContext(code, sandbox);
run(`state.settings = {
 service: "chatgpt", language: "vi", active_chatgpt_account_id: "test",
 chatgpt_accounts: [{
   id: "test", name: "Test profile", profile_dir: "test-profile",
   identity_mode: "manual", declared_email: "owner@example.invalid",
   declared_workspace: "Business", expected_workspace: "Business",
   declared_profile_dir: "test-profile"
 }]
}; state.language = "vi"; $("#service").value = "chatgpt"; renderAccounts();`);
assert.equal(run('$("#identity-mode").value'), "manual");
assert.equal(run('$("#declared-email").value'), "owner@example.invalid");
assert.equal(run('$("#declared-email-field").classList.values.has("hidden")'), false);
assert.match(run('$("#account-email").textContent'), /nhập tay/);
assert.match(run('$("#account-identity-status").textContent'), /chưa xác minh tự động/);
run('$("#declared-email").value = "new@example.invalid"; $("#expected-workspace").value = "Personal"');
const payload = JSON.parse(run('JSON.stringify(formPayload())'));
assert.equal(payload.workspace_account_id, "test");
assert.equal(payload.identity_mode, "manual");
assert.equal(payload.declared_email, "new@example.invalid");
assert.equal(payload.expected_workspace, "Personal");
assert.equal(payload.verified_email, undefined);
assert.equal(payload.verified_workspace, undefined);
run('state.settings.service = "gemini"; $("#service").value = "gemini"; renderAccounts()');
assert.equal(run('$("#identity-mode-field").classList.values.has("hidden")'), true);
assert.equal(run('$("#declared-email-field").classList.values.has("hidden")'), true);
assert.equal(run('formPayload().identity_mode'), undefined);
assert.equal(run('formPayload().declared_email'), undefined);
console.log("Manual account UI render and payload test passed.");
