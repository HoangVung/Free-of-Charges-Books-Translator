"use strict";
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const nodes=new Map();
function makeNode(){
  return {listeners:{},children:[],classList:{toggle(){}},textContent:"",
    addEventListener(type,fn){this.listeners[type]=fn;},replaceChildren(){this.children=[];},
    append(...children){this.children.push(...children);}};
}
const document={querySelector(s){if(!nodes.has(s))nodes.set(s,makeNode());return nodes.get(s);},
  querySelectorAll(){return [];},createElement:makeNode,body:makeNode(),addEventListener(){}};
const sandbox={window:{addEventListener(){}},document,ResizeObserver:class{observe(){}},console};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname,"../ui/app.js"),"utf8"),sandbox);
const run=code=>vm.runInContext(code,sandbox);
run(`
state={language:"vi",localization:{vi:{
  book_tab:"Sách {number}",windows_app:"Ứng dụng chính",windows_needs_attention:"Cần kiểm tra",
  windows_minimized:"Thu nhỏ",windows_focused:"Đã mở",windows_stale:"Đã thay đổi",
  windows_restored_unverified:"Đã khôi phục, chưa xác nhận nhận bàn phím",
  windows_visible_unverified:"Đang mở, chưa xác nhận nhận bàn phím",
  windows_none:"Không có Chromium",windows_unsupported:"Không hỗ trợ"
}}};
const calls=[];
const rows=[{kind:"app",ticket:"app",title:"Translator",minimized:true},
  {kind:"chromium",slot:"book-4",service:"gemini",account:"Ngân",ticket:"browser",
   title:"<img onerror='not-markup'>",status:"needs_attention",minimized:true}];
let nextResult="focused";
window.pywebview={api:{
 list_workflow_windows:async()=>{calls.push(["list"]);return {ok:true,data:{supported:true,windows:rows}};},
 focus_workflow_window:async ticket=>{calls.push(["focus",ticket]);return {ok:true,data:{result:nextResult}};}
}};
bind();
`);
(async()=>{
 const list=()=>nodes.get("#windows-list");
 await nodes.get("#windows-refresh").listeners.click();
 assert.equal(list().children.length,2);
 assert.equal(list().children[0].children[0].textContent,"Ứng dụng chính");
 assert.match(list().children[1].children[0].textContent,/Sách 4 · Gemini · Ngân/);
 assert.match(list().children[1].children[1].textContent,/Cần kiểm tra · Thu nhỏ/);
 assert.match(list().children[1].children[1].textContent,/<img/); // literal textContent, not HTML.
 await list().children[1].listeners.click();
 assert.equal(nodes.get("#windows-status").textContent,"Đã mở");
 assert.deepEqual(JSON.parse(run("JSON.stringify(calls)")),[["list"],["focus","browser"]]);
 run('nextResult="visible_unverified"');
 await list().children[1].listeners.click();
 assert.equal(nodes.get("#windows-status").textContent,"Đang mở, chưa xác nhận nhận bàn phím");
 run('nextResult="restored_unverified"');
 await list().children[1].listeners.click();
 assert.equal(nodes.get("#windows-status").textContent,"Đã khôi phục, chưa xác nhận nhận bàn phím");
 run('nextResult="stale"');
 await list().children[0].listeners.click();
 assert.equal(nodes.get("#windows-status").textContent,"Đã thay đổi");
 assert.equal(list().children.length,0);
 assert.deepEqual(JSON.parse(run("JSON.stringify(calls.at(-1))")),["focus","app"]);
 console.log("Window dashboard UI wiring passed (in-memory DOM and bridge).");
})().catch(e=>{console.error(e);process.exitCode=1;});
