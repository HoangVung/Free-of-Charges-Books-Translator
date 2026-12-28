"""Synthetic Gemini DOM only. All browser requests intercepted."""
import unittest
from unittest.mock import patch

import gemini_web as g
import test_blob_proof_dom as blob
import test_source_and_render17 as old

SMALL=blob.UPLOAD.replace("im.src=URL.createObjectURL(file);","""
    const c=document.createElement('canvas'), bitmap=await createImageBitmap(file);
    c.width=160;c.height=120;
    c.getContext('2d').drawImage(bitmap,0,0,160,120);
    bitmap.close();
    im.src=URL.createObjectURL(await new Promise(done=>c.toBlob(done,"image/jpeg",.65)));
""")

class Picker(unittest.TestCase):
    setUpClass = classmethod(blob.Blob.setUpClass.__func__)
    fixture = blob.Blob.fixture
    enter = blob.Blob.enter
    live = old.Source17.live

    def start(self, script=SMALL):
        blob.Blob.start(self,script)

    def test_unrelated_small_blob(self):
        wrong=SMALL.replace("c.getContext('2d').drawImage(bitmap,0,0,160,120);",
            "const ctx=c.getContext('2d');ctx.fillStyle='magenta';ctx.fillRect(0,0,160,120);")
        self.start(wrong)
        g.prepare_image(self.p,self.f.source)
        self.assertIsNone(self.p._book_upload_proof)
        g.submit(self.p,g._STEPS[0],"copy",attached=True,stable=.05,timeout=6)
        self.assertFalse(g._history(self.p))
        with self.assertRaises((g.Paused,old.WorkerStopRequested)), patch.object(
                g,'wait_for_continue',side_effect=old.WorkerStopRequested):
            g.submit(self.p,g._STEPS[1],"translate",stable=.05,timeout=6)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_changed_one_pixel(self):
        wrong=SMALL.replace("bitmap.close();","bitmap.close();c.getContext('2d').fillRect(1,1,1,1);").replace("image/jpeg","image/png")
        self.start(wrong)
        g.prepare_image(self.p,self.f.source)
        self.assertIsNone(self.p._book_upload_proof)

    def test_scaled_png(self):
        self.start(SMALL.replace("image/jpeg","image/png"))
        g.prepare_image(self.p,self.f.source)
        self.assertTrue(self.p._book_upload_proof['picker'])

    def test_aspect_mismatch(self):
        self.start(SMALL.replace("height=120","height=80").replace("160,120","160,80"))
        g.prepare_image(self.p,self.f.source)
        self.assertIsNone(self.p._book_upload_proof)

    def test_no_source_confirmation_for_unrelated_preview(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import os
        self.start(SMALL.replace("c.getContext('2d').drawImage(bitmap,0,0,160,120);",
                                "c.getContext('2d').fillRect(0,0,160,120);"))
        g.prepare_image(self.p,self.f.source)
        g.submit(self.p,g._STEPS[0],"copy",attached=True,stable=.05,timeout=6)
        output=StringIO()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.home/'stop')}), redirect_stdout(output), \
                patch.object(g,'wait_for_continue',side_effect=[None,old.WorkerStopRequested]), \
                self.assertRaises(old.WorkerStopRequested):
            g.submit(self.p,g._STEPS[1],"translate",stable=.05,timeout=6)
        self.assertNotIn('XAC NHAN ANH NGUON',output.getvalue())
        self.assertNotIn('Chi bam Tiep tuc',output.getvalue())
        self.assertIsNone(self.p._book_manual_source_attestation)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_force(self):
        with patch.object(g.blob_proof,'matches',wraps=g.blob_proof.matches) as verified:
            blob.Blob.worker(self,'force')
            # Once in the composer and once for the submitted node. No
            # repeated pixel checks between prompts or during download.
            self.assertEqual(verified.call_count,2)
        self.assertTrue(self.p._book_upload_proof['picker'])

    def test_swapped_node_same_url(self):
        self.prepare(expected=True)
        g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
        self.assertTrue(g._history(self.p))
        self.p.locator('user-query img').evaluate("im=>im.replaceWith(im.cloneNode(true))")
        self.assertFalse(g._history(self.p))
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_resized_and_virtual_force(self):
        original = self.start
        def with_virtualization():
            original()
            self.p.evaluate('''() => {
                const send = document.getElementById('send');
                send.addEventListener('click',()=>{
                    if(document.querySelectorAll('user-query').length!==3)return;
                    const queries=[...document.querySelectorAll('user-query')];
                    for(const q of queries){
                      const text=q.textContent, img=q.querySelector('img');
                      q.replaceChildren();
                      if(img)q.append(img);
                      const outer=document.createElement('div');
                      outer.className='query-text';
                      outer.innerHTML='<h2 class="cdk-visually-hidden"></h2><p class="query-text-line" aria-hidden="true"><span></span></p>';
                      outer.firstChild.textContent='Bạn đã nói '+text;
                      outer.lastChild.firstChild.textContent=text;
                      q.append(outer);
                      const space=document.createElement('div');space.style.height='1800px';q.before(space);
                    }
                    function update(){
                      for(const q of queries){
                        const r=q.getBoundingClientRect();
                        q.querySelector('p').style.display=(r.top<innerHeight&&r.bottom>0)?'block':'none';
                      }
                    }
                    window.scrollTo(0,document.body.scrollHeight);
                    update();window.addEventListener('scroll',update);
                });
            }''')
        with patch.object(self,'start',with_virtualization):
            blob.Blob.worker(self,'force')
        self.assertTrue(self.p._book_render_turns)

    def test_main(self):
        blob.Blob.worker(self,'main')

    def test_bad_account(self):
        blob.Blob.worker(self,'force',True)

    def test_cleared_input(self):
        self.start(SMALL.replace("const c=", "photo.value='';const c="))
        g.prepare_image(self.p,self.f.source)
        self.assertTrue(self.p._book_upload_proof['picker'])

    def test_same_name_and_size_different_bytes(self):
        self.start()
        original=g._choose_once
        def substitute(control,action,source):
            b=bytearray(source.read_bytes())
            b[-1]^=1
            return original(control,lambda:control.set_input_files(dict(name=source.name,
                mimeType="image/png",buffer=bytes(b))),source)
        with patch.object(g,'_choose_once',substitute):
            with self.assertRaises(g.Paused):
                g.prepare_image(self.p,self.f.source)
        self.assertEqual(self.p.evaluate('sent'),[])

    def test_hidden_second(self):
        self.start(SMALL.replace("photo.after(im);","photo.after(im);const x=im.cloneNode();x.hidden=true;im.after(x);"))
        g.prepare_image(self.p,self.f.source)
        self.assertFalse(g._blob_binding(self.p))

    def test_foreign(self):
        self.start(SMALL.replace("Photograph of a textbook","wrong.png"))
        g.prepare_image(self.p,self.f.source)
        self.assertFalse(g._blob_binding(self.p))

    def test_source_mutation(self):
        blob.Blob.test_local_mutation(self)

    def prepare(self, script=SMALL,expected=False):
        blob.Blob.prepare(self,script,expected)

    def swapped(self,script):
        blob.Blob.swapped(self,script)

    def test_chat_change(self):
        blob.Blob.test_other_chat(self)

    def test_duplicate_uri(self):
        blob.Blob.test_replaced_same_pixels(self)

    def test_security_and_quota(self):
        blob.Blob.test_security_and_quota(self)

    def test_refusal(self):
        blob.Blob.test_refusal_after_blob(self)

    def virtual(self,mutation=''):
        f,p,canvas=self.live()
        p.evaluate("""() => {
            const queries=[...document.querySelectorAll('user-query')];
            for(const q of queries){
              const text=q.textContent, img=q.querySelector('img');
              q.replaceChildren();
              if(img)q.append(img);
              const outer=document.createElement('div');
              outer.className='query-text';
              outer.innerHTML='<h2 class="cdk-visually-hidden"></h2><p class="query-text-line" aria-hidden="true"><span></span></p>';
              outer.firstChild.textContent='Bạn đã nói '+text;
              outer.lastChild.firstChild.textContent=text;
              q.append(outer);
              const spacer=document.createElement('div');spacer.style.height='1800px';q.before(spacer);
            }
            function update(){
              for(const q of queries){
                const r=q.getBoundingClientRect();
                q.querySelector('p').style.display=(r.top<innerHeight&&r.bottom>0)?'block':'none';
              }
            }
            window.scrollTo(0,document.body.scrollHeight);
            update();window.addEventListener('scroll',update);
            """+mutation+"}")
        if mutation:
            with self.assertRaises(old.WorkerStopRequested):
                g._saved_image(p,p.url,g.IMAGE_PROMPT)
            self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])
        else:
            media=g._saved_image(p,p.url,g.IMAGE_PROMPT)
            old.worker.download_gemini_image(p,canvas.raw_path(f.dest),media)
            self.wait.assert_not_called()
            self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])

    def test_three_virtual_turns(self):
        self.virtual()

    def test_hidden_extra_on_second(self):
        self.virtual("queries[1].insertAdjacentHTML('beforeend','<span hidden>extra</span>')")

    def test_turn_replaced(self):
        self.virtual("""window.addEventListener('scroll',()=>{
           if(queries[1].getBoundingClientRect().top>=0 && queries[1].getBoundingClientRect().top<innerHeight)
              queries[0].replaceWith(queries[0].cloneNode(true));
        });""")

