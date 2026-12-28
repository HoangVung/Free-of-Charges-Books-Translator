"""Synthetic, fully routed Chromium, including the full-size download."""
import unittest
from unittest.mock import patch

import gemini_web as g
import run_chatgpt_batch as w
import test_blob_proof_dom as blob
from test_source_picker18 import SMALL

# Provider row bound to original file, preview resized with a different codec.
NAMED = SMALL.replace('"image/jpeg",.65', '"image/webp",.46').replace('photo.after(im);', """
    const list=document.createElement('ul'), item=document.createElement('li');
    list.setAttribute('aria-label','Tệp đính kèm');
    item.dataset.fileId="fixture-id"; item.title=file.name;
    list.append(item); item.append(im); photo.after(list);
    send.addEventListener('click',()=>{
      if (sent.length===1) {
         im.dataset.fileId=item.dataset.fileId;
         list.remove();
      }
    });
""")

class Chain(unittest.TestCase):
    setUpClass=classmethod(blob.Blob.setUpClass.__func__)
    enter=blob.Blob.enter
    fixture=blob.Blob.fixture

    def start(self, script=NAMED):
        blob.Blob.start(self,script)

    def test_force(self):
        with patch.object(g.blob_proof,'_match',side_effect=AssertionError('preview decoded')):
            blob.Blob.worker(self,'force')

    def test_compressed_file_row_without_id_or_query_filename(self):
        script = NAMED.replace('item.dataset.fileId="fixture-id";','').replace(
            'im.dataset.fileId=item.dataset.fileId;', 'im.removeAttribute("alt");')
        start = self.start
        with patch.object(self, 'start', lambda: start(script)), \
                patch.object(g.blob_proof, '_match', side_effect=AssertionError('preview decoded')), \
                patch.object(g, '_verified_local_preview', side_effect=AssertionError('preview read')):
            blob.Blob.worker(self,'force')

    def test_compressed_with_model_icon(self):
        self.start(SMALL)
        self.p.route('https://gemini.google.com/icon',lambda r:r.fulfill(
            content_type='image/png',body=blob.image_bytes(size=(20,20))))
        self.p.evaluate("""async () => {
            mode.setAttribute('aria-label','Model');
            mode.innerHTML='<img alt="" aria-hidden="true" src="/icon">';
            await mode.firstChild.decode();
            send.addEventListener('click',()=>mode.firstChild?.remove(),true);
        }""")
        g.prepare_image(self.p,self.f.source)
        self.assertTrue(self.p._book_upload_proof['picker'])
        for i in range(2):
            g.submit(self.p,g._STEPS[i],('Chép','Dịch')[i],attached=not i,stable=.05,timeout=6)
        self.assertEqual(self.p.evaluate('sent'),list(g._STEPS[:2]))

    def test_first_prompt_out_of_view(self):
        self.start(SMALL)
        g.prepare_image(self.p,self.f.source)
        g.submit(self.p,g._STEPS[0],'Chép',attached=True,stable=.05,timeout=6)
        self.p.evaluate("""() => {
            const q = document.querySelector('user-query'), img=q.querySelector('img');
            const t=q.innerText, box=document.createElement('div');
            q.replaceChildren(img,box);
            box.className='query-text';
            box.innerHTML='<h2 class="cdk-visually-hidden"></h2><p class="query-text-line" aria-hidden="true"></p>';
            box.firstChild.textContent='Bạn đã nói '+t;
            box.lastChild.textContent=t;
            document.querySelector('model-response').style.height='2500px';
            const refresh=()=>box.lastChild.style.display=q.getBoundingClientRect().bottom<0?'none':'block';
            window.scrollTo(0,document.body.scrollHeight);
            refresh();window.addEventListener('scroll',refresh);
        }""")
        g.submit(self.p,g._STEPS[1],'Dịch',stable=.05,timeout=6)
        self.assertTrue(self.p._book_render_turns)
        self.assertEqual(self.p.evaluate('sent'),list(g._STEPS[:2]))

    def test_countdown(self):
        delays=[]
        pause=w.pause_between_steps
        def recorded(cfg,key,sleep):
            ticks=[]
            pause({**cfg,'after_transcription_seconds':15,'after_translation_seconds':30},
                  key,lambda n:ticks.append((n,self.p.evaluate("sent.length"))))
            delays.append(ticks)
        with patch.object(w,'pause_between_steps',recorded):
            blob.Blob.worker(self,'main')
        self.assertEqual(delays,[[(1,1)]*15,[(1,2)]*30])

    def reject(self, change):
        self.start()
        g.prepare_image(self.p,self.f.source)
        self.assertTrue(self.p._book_upload_proof.get('file_row'))
        g.submit(self.p,g._STEPS[0],'Chép',attached=True,stable=.05,timeout=6)
        self.p.locator('user-query img').evaluate(change)
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[1],'Dịch',stable=.05,timeout=6)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_wrong_id(self):
        self.reject("im=>im.dataset.fileId='unexpected'")

    def test_missing_id(self):
        self.reject("im=>delete im.dataset.fileId")

    def test_other_chat(self):
        self.reject("im=>history.replaceState({},'','/app/aaaaaaaabbbbbbbb')")

    def test_wrong_name(self):
        self.reject("im=>im.alt='different.png'")

    def test_other_blob(self):
        self.reject("im=>im.src=URL.createObjectURL(photo.files[0])")

    def test_duplicate(self):
        self.reject("im=>im.after(im.cloneNode())")

    def test_tampered_file(self):
        self.start()
        g.prepare_image(self.p,self.f.source)
        g.submit(self.p,g._STEPS[0],'Chép',attached=True,stable=.05,timeout=6)
        self.f.source.write_bytes(b'changed')
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[1],'Dịch',stable=.05,timeout=6)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])
