"use strict";
// Actual UI event handlers with a tiny local DOM/bridge double. No native UI,
// browser, provider, or production checkpoint.
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const nodes = new Map();
function makeNode() {
  return {listeners: {}, classList: {toggle(){}}, addEventListener(type, fn) {this.listeners[type] = fn;}};
}
const document = {
  querySelector(s) {if (!nodes.has(s)) nodes.set(s,makeNode()); return nodes.get(s);},
  querySelectorAll() {return [];}, body: makeNode(), addEventListener(){},
};
const sandbox={document,window:{addEventListener(){}},ResizeObserver:class {observe(){}},console};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname,"../ui/app.js"),"utf8"),sandbox);
const run=code=>vm.runInContext(code,sandbox);
run(`
  renderController=()=>{}; showError=(e)=>{throw e;};
  multiSession=true;
  const calls=[];
  state={id:'book-3',controller:{manual_action_required:true,previous_missing_offer:true},sequence:0};
  const original=state;
  window.pywebview={api:{
    continue_manual_intervention:async id=>{calls.push(['preview',id]);return {ok:true,data:{previous_missing_review:{ticket:id+'-ticket',message:'66→67'}}};},
    decide_previous_missing:async(ticket,decision,id)=>{calls.push(['decision',ticket,decision,id]);return {ok:true,data:{continued:decision}};}
  }};
  bind();
`);
(async()=>{
  const click=(id,trusted=true)=>nodes.get('#'+id).listeners.click({isTrusted:trusted});
  await click('continue');
  assert.equal(run("state.missingReview.message"),"66→67");
  assert.equal(run("calls.filter(c=>c[0]==='decision').length"),0);
  await click('missing-confirm',false);
  assert.equal(run("calls.filter(c=>c[0]==='decision').length"),0);
  run("state={id:'book-1',controller:{manual_action_required:false,previous_missing_offer:false}}");
  await click('missing-confirm');
  assert.equal(run("calls.filter(c=>c[0]==='decision').length"),0);
  run("state=original");
  await click('missing-cancel');
  assert.equal(run("state.missingReview"),null);
  await click('continue');
  await click('missing-confirm');
  await click('missing-confirm');
  assert.deepEqual(JSON.parse(run("JSON.stringify(calls)")),[
    ["preview","book-3"],["decision","book-3-ticket",false,"book-3"],
    ["preview","book-3"],["decision","book-3-ticket",true,"book-3"]
  ]);
  console.log("Missing-review explicit event handlers passed.");
})().catch(e=>{console.error(e);process.exitCode=1;});
