"use strict";
const vm=require("node:vm"),fs=require("node:fs"),path=require("node:path"),assert=require("node:assert/strict");
const nodes=new Map();
function node(){return {listeners:{},classList:{toggle(){}},textContent:"",disabled:false,
  addEventListener(type,fn){this.listeners[type]=fn;}};}
const document={querySelector(s){if(!nodes.has(s))nodes.set(s,node());return nodes.get(s);},
  querySelectorAll(){return [];},body:node(),addEventListener(){}};
const sandbox={document,window:{addEventListener(){}},ResizeObserver:class{observe(){}},console};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname,"../ui/app.js"),"utf8"),sandbox);
const run=s=>vm.runInContext(s,sandbox);
run(`
state={language:"vi",localization:{vi:{pdf_tools_checking:"Đang kiểm tra",pdf_tools_focused:"Mở đúng PDF",pdf_tools_not_installed:"Chưa cài",pdf_tools_ambiguous:"Không mở trùng"}}};
let calls=0,complete;
window.pywebview={api:{open_pdf_tools:()=>{calls++;return new Promise(resolve=>{complete=result=>resolve({ok:true,data:{result}})});}}};
bind();
`);
(async()=>{
  const button=nodes.get("#open-pdf-tools");
  const first=button.listeners.click();
  const status=nodes.get("#pdf-tools-status");
  assert.equal(button.disabled,true);assert.equal(status.textContent,"Đang kiểm tra");
  await button.listeners.click();assert.equal(run("calls"),1);
  run('complete("focused")');await first;
  assert.equal(button.disabled,false);assert.equal(status.textContent,"Mở đúng PDF");
  const second=button.listeners.click();run('complete("not_installed")');await second;
  assert.equal(status.textContent,"Chưa cài");
  const third=button.listeners.click();run('complete("ambiguous")');await third;
  assert.equal(status.textContent,"Không mở trùng");
  assert.equal(run("calls"),3);console.log("PDF Tools UI button wiring passed.");
})().catch(e=>{console.error(e);process.exitCode=1;});
