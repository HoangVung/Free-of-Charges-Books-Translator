"""Observe terminal upload events for a single selected file. No network calls."""
WATCH = r"""s => {
 if (window.top !== window || !['https://chatgpt.com','https://chat.openai.com'].includes(location.origin)) return;
 const original=window.fetch;
 const state={seen:0, ended:false, records:0, rejected:false, terminal:false, tags:[]};
 const ids=new Set();
 const ok=['ready','completed','success','processed','uploaded','upload_complete','file_ready','file_processed'];
 const bad=['failed','failure','cancelled','canceled','rejected','blocked','error','denied','expired'];
 const pending=['pending','processing','queued','uploading','in_progress','started','progress'];
 function record(line) {
   if(!line || line.startsWith(':') || line.startsWith('event:') || line.startsWith('id:')) return;
   const data=line.replace(/^data:\s*/,'').trim();
   if(!data || data==='[DONE]') return;
   let obj;
   try {obj=JSON.parse(data)} catch {state.rejected=true;return}
   state.records++;
   if(obj && typeof obj==='object'){
      const keys=Object.keys(obj).filter(k=>/^[a-z_]{1,36}$/i.test(k)).slice(0,12);
      (state.fields??=[]).push(keys);
      if(state.fields.length>8)state.fields.shift();
   }
   if(!obj || typeof obj!=='object' || Array.isArray(obj)){state.rejected=true;return}
   const nodes=[obj,obj.file,obj.data,obj.result,obj.data?.file,obj.result?.file].filter(x=>x && typeof x==='object');
   let positive=false, waiting=false;
   for(const item of nodes) {
     if(item.error || item.success===false || item.errors?.length) state.rejected=true;
     for(const key of ['file_id','id']) {
       const id=item[key];
       if(typeof id==='string' && /^file[-_][\w-]+$/.test(id)) ids.add(id);
     }
     for(const key of ['status','upload_status','event','type']) {
       const value=item[key];
       if(typeof value!=='string') continue;
       const tag=value.toLowerCase();
       if(bad.includes(tag)||/error|fail|reject|block|denied|cancel/.test(tag)) state.rejected=true;
       if(ok.includes(tag) || /^(?:file[._-])?(?:processing|upload|file)[._-](?:completed|succeeded|ready|success|processed)$/.test(tag)) positive=true;
       if(pending.includes(tag)) waiting=true;
       if(state.tags.length<12) state.tags.push(key+'='+
           ([...ok,...bad,...pending,'file','done','message','file_upload','complete','file_upload_complete','file_uploaded','file_upload_completed','file_created','file_processing','file_update','upload_completed'].includes(tag) || (key==='event' && /^[a-z][a-z_.-]{1,62}$/.test(tag)) ?tag:'other'));
     }
   }
   if(waiting) state.terminal=false;
   else if(positive) state.terminal=true;
 }
 async function observe(response) {
   if (response.status!==200 || response.redirected || !response.body) {state.rejected=true; return}
   let reader,buf='',total=0;
   try {
     reader=response.clone().body.getReader();
     const decoder=new TextDecoder();
     for(;;) {
       const {done,value}=await reader.read();
       if(done){buf+=decoder.decode();if(buf.trim())record(buf.trim());break}
       total+=value.length;
       if(total>262144){state.rejected=true;reader.cancel().catch(()=>{});break}
       buf+=decoder.decode(value,{stream:true});
       const lines=buf.split('\n');buf=lines.pop();
       for(const line of lines) record(line.trim());
     }
   } catch {
     state.interrupted=true;
     if(buf.trim()) state.rejected=true;
   } finally {state.ended=true;}
 }
 function restore(){if(window.fetch===watch) window.fetch=original}
 function watch(input,opts) {
   const result=Reflect.apply(original,this,arguments);
   try {
     if(s.count!==1 || (opts?.method||input?.method||'GET').toUpperCase()!=='POST') return result;
     const u=new URL(input instanceof Request?input.url:input,location.href);
     if(u.origin!==location.origin || u.pathname!=='/backend-api/files/process_upload_stream')return result;
     state.seen++;
     result.then(observe,()=>{state.rejected=true}).catch(()=>{state.rejected=true});
   }catch{}
   return result;
 }
 s.restore=restore;
 s.summary=id=>({...state,linked:ids.size===1 && ids.has(id),id_count:ids.size});
 window.fetch=watch;
}"""

