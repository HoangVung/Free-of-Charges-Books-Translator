"""Offline DOM fixtures, all requests intercepted. Never use a real book or account."""
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
import gemini_web as g
import test_blob_proof_dom as blob
import test_saved_result_browser as base
import run_chatgpt_batch as worker
from worker_control import WorkerStopRequested


class Source17(unittest.TestCase):
    setUpClass = classmethod(base.Browser.setUpClass.__func__)
    fixture = base.Browser.fixture
    live = base.Browser.live
    start = blob.Blob.start
    enter = blob.Blob.enter

    def test_only_decorative_model_icon(self):
        self.start()
        # The fixture sends every composer image. Only the attachment should
        # move to the submitted turn, never the persistent model picker icon.
        before = "querySelectorAll('input-area-v2 img').forEach(img => user.append(img))"
        self.assertIn(before,self.f.html)
        self.f.html=self.f.html.replace(before,before.replace("img').", "img:not([aria-hidden])')."))
        self.p.goto(g.URL)
        self.p.evaluate(blob.UPLOAD)
        self.p.route('https://gemini.google.com/icon', lambda r:r.fulfill(
            content_type='image/png',body=base.fixtures.image_bytes(size=(20,20))))
        self.p.evaluate("""async () => {
            mode.setAttribute("aria-label","Model");
            mode.innerHTML='<img alt="" aria-hidden="true" src="/icon">';
            await mode.firstChild.decode();
        }""")
        g.prepare_image(self.p,self.f.source)
        self.assertTrue(g._blob_binding(self.p),self.p._book_upload_proof_status)
        g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
        self.assertTrue(g._history(self.p))

    def test_fade_in(self):
        self.start(blob.UPLOAD.replace('photo.after(im);',
            "im.style.opacity='0';photo.after(im);setTimeout(()=>im.style.opacity='1',450);"))
        g.prepare_image(self.p,self.f.source)
        self.assertTrue(g._blob_binding(self.p))

    def test_unknown_extra_image_stays_ambiguous(self):
        self.start(blob.UPLOAD.replace('photo.after(im);','photo.after(im);photo.after(im.cloneNode());'))
        with patch.object(g,'wait_attached',return_value=True),redirect_stdout(StringIO()) as log:
            g.prepare_image(self.p,self.f.source)
        self.assertFalse(g._blob_binding(self.p))
        self.assertNotIn('blob:https',log.getvalue())

    def test_opaque_mismatch_diagnostic(self):
        self.start(blob.UPLOAD.replace("im.src=URL.createObjectURL(file);","""
            const c=document.createElement('canvas');c.width=320;c.height=240;
            im.src=URL.createObjectURL(await new Promise(done=>c.toBlob(done)));"""))
        with redirect_stdout(StringIO()) as out:
            g.prepare_image(self.p,self.f.source)
        self.assertFalse(g._blob_binding(self.p))
        self.assertIn('pixel_mismatch',out.getvalue())
        self.assertNotIn(self.f.source.name,out.getvalue())
        self.assertNotIn('blob:https',out.getvalue())

    def render(self, extra=False):
        f,p,canvas=self.live()
        p.evaluate("""extra=>{
            const q=document.querySelector('user-query'), img=q.querySelector('img');
            const text=q.textContent;
            q.replaceChildren(img);
            const outer=document.createElement('div');
            outer.className='query-text';
            outer.innerHTML='<h2 class="cdk-visually-hidden"></h2><p class="query-text-line" aria-hidden="true"><span></span></p>';
            outer.firstChild.textContent='Bạn đã nói '+text;
            outer.lastChild.firstChild.textContent=text;
            q.append(outer);
            if(extra)q.append('unknown extra text');
            const spacer=document.createElement('div');spacer.style.height='3000px';q.after(spacer);
            window.scrollTo(0,document.body.scrollHeight);
            outer.lastChild.style.display='none';
            window.addEventListener('scroll',()=>{
                if(q.getBoundingClientRect().bottom>0)outer.lastChild.style.display='block';
            });
        }""",extra)
        diag={}
        self.assertFalse(g._history(p,diag))
        self.assertEqual(diag.get('prompt_dom_reason'),'semantic_prompt_or_outside_text_mismatch')
        log=StringIO()
        with redirect_stdout(log):
            if extra:
                with self.assertRaises(WorkerStopRequested):
                    g._saved_image(p,p.url,g.IMAGE_PROMPT)
                self.assertNotIn('unknown extra text',log.getvalue())
                self.assertIn('prompt_dom_outside_text_present',log.getvalue())
                self.assertFalse(f.dest.exists())
            else:
                media=g._saved_image(p,p.url,g.IMAGE_PROMPT)
                self.wait.assert_not_called()
                worker.download_gemini_image(p,canvas.raw_path(f.dest),media)
        self.assertIn('rendering_first_query',log.getvalue())
        self.assertEqual(p.evaluate('[downloads,sent]'),[0 if extra else 1,[]])

    def test_offscreen_dynamic_turn(self):
        self.render()

    def test_offscreen_unknown_text_still_held(self):
        self.render(True)

