"""Browser-only fixtures. No service, real profile or user file."""
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import gemini_web as g
import run_chatgpt_batch as w
import saved_result
import test_saved_result_browser as base
from test_image_results import image_bytes, image_url
from worker_control import WorkerStopRequested

UPLOAD = """async () => {
    photo.onchange=async ()=>{
        const im=new Image(), file=photo.files[0];
        im.src=URL.createObjectURL(file);
        im.alt="Photograph of a textbook";
        await im.decode();
        URL.revokeObjectURL(im.src);
        photo.after(im);
    };
}"""


class Blob(unittest.TestCase):
    setUpClass = classmethod(base.Browser.setUpClass.__func__)
    fixture = base.Browser.fixture

    def start(self, script=UPLOAD):
        f,p,h,cfg,canvas=self.fixture()
        cfg.update(after_translation_seconds=0,after_transcription_seconds=0)
        f.html=f.html.replace("'/app/fixture-' + photo.files[0].name.replace(/[^a-zA-Z0-9_-]/g, '_')",
                              "'/app/abcdef1234567890'")
        f.html+='<a aria-label="Google Account: Test (test@example.org)">Account</a>'
        p.goto(g.URL)
        p.evaluate(script)
        self.f,self.p,self.home,self.cfg,self.canvas=f,p,h,cfg,canvas
        self.enter(patch.dict(os.environ, {g.STOP_FILE_ENV:''}))

    def enter(self, cm):
        result=cm.start()
        self.addCleanup(cm.stop)
        return result

    def worker(self, mode, denied=False):
        self.start()
        p,f,h=self.p,self.f,self.home
        if denied:
            p.locator('a').evaluate('e=>e.remove()')
        self.enter(patch.dict(os.environ,{g.STOP_FILE_ENV:str(h/'stop'),
            'BATCH_TRANSLATOR_SETTINGS_FILE':str(h/'run_configs'/'offline.json')}))
        self.enter(patch.multiple(w,CFG=self.cfg,SERVICE='gemini',DOWNLOAD_FOLDER=str(h),
            PROGRESS_FILE=str(h/'progress.csv'),RUN_MODE=mode, BATCH_SIZE=1))
        self.enter(patch.object(w.fixed_canvas,'active_plan',return_value=self.canvas))
        submit=g.submit
        self.enter(patch.object(g,'submit',lambda *a,**k:submit(*a,**dict(k,stable=.05,timeout=8))))
        self.enter(patch.object(g,'sleep',lambda s:p.wait_for_timeout(min(100,s*1000))))
        wait=self.enter(patch.object(g,'wait_for_continue',side_effect=WorkerStopRequested()))
        self.enter(patch.object(p,'goto',side_effect=AssertionError('no reload')))
        self.enter(patch.object(w,'_capture_result',side_effect=AssertionError('no durable receipt')))
        self.assertEqual(w.get_next_batch([f.source]),[f.source])
        events=[]
        p.on("download",lambda d:events.append(True))
        if denied:
            with self.assertRaises(WorkerStopRequested):
                w.process_one(p,{f.source:1},f.source)
            self.assertEqual(events,[])
            self.assertFalse(f.dest.exists())
            self.assertEqual(wait.call_count,1)
        else:
            w.process_one(p,{f.source:1},f.source)
            wait.assert_not_called()
            self.canvas.require_final(f.dest,decode=True)
            self.assertEqual(self.canvas.raw_path(f.dest).read_bytes(),f.data)
            self.assertEqual(events,[True])
            self.assertEqual((h/'progress.csv').read_text('utf-8-sig').count(f.dest.name),1)
        self.assertEqual(p.evaluate('sent'),list(g._STEPS))
        self.assertIsNone(p._book_manual_source_attestation)
        self.assertFalse(saved_result.offer(self.cfg,h))

    def test_csp_blocks_fetch_only(self):
        # Leave the URL valid, but limit connections in this fixture document.
        self.prepare(UPLOAD.replace("URL.revokeObjectURL(im.src);", """
            const m=document.createElement('meta');
            m.httpEquiv='Content-Security-Policy';m.content="connect-src 'none'";
            document.head.append(m);
        """),expected=True)

    def test_hidden_preview(self):
        self.start(UPLOAD)
        g.upload(self.p,self.f.source)
        g.wait_attached(self.p,timeout=4)
        self.p.locator('input-area-v2 img').evaluate("im=>im.hidden=true")
        self.assertIsNone(g._verified_local_preview(self.p,g._local_source_fingerprint(self.f.source),
                                                   self.f.source.name)[0])

    def test_post_dispatch_wrong_alt(self):
        self.swapped("im=>im.alt='other.jpg'")

    def test_post_dispatch_source_change(self):
        self.prepare(expected=True)
        g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
        self.f.source.write_bytes(image_bytes(size=(319,240)))
        self.assertIsNone(g._history(self.p))
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[1],'translate',stable=.05,timeout=5)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_refusal_after_blob(self):
        self.prepare(expected=True)
        self.p.evaluate("""send.addEventListener('click',()=>{
            document.querySelector('model-response').textContent='Tôi không thể chép nguyên văn.';
        })""")
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_security_and_quota(self):
        self.prepare(expected=True)
        for message in ('Verify you are human','Đã hết lượt tạo ảnh'):
            with self.subTest(message=message):
                self.p.evaluate("""text=>{
                    document.querySelector('[role=alert]')?.remove();
                    let n=document.createElement('div');n.role='alert';n.textContent=text;
                    document.body.append(n);
                }""",message)
                with self.assertRaises(g.Paused):
                    g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
                self.assertEqual(self.p.evaluate('sent'),[])

    def test_force(self): self.worker('force')
    def test_main(self): self.worker('main')
    def test_unknown_identity(self): self.worker('force',True)

    def prepare(self, script=UPLOAD, expected=False):
        self.start(script)
        with redirect_stdout(io.StringIO()) as out:
            g.prepare_image(self.p,self.f.source)
        self.assertNotIn('blob:https:',out.getvalue())
        self.assertEqual(bool(g._blob_binding(self.p)),expected,out.getvalue())

    def test_foreign_alt(self):
        self.prepare(UPLOAD.replace('Photograph of a textbook','Photo of bad.jpg'))

    def test_hidden_second(self):
        self.prepare(UPLOAD.replace('photo.after(im);','photo.after(im); const x=im.cloneNode(); x.hidden=true; im.after(x);'))

    def test_readable_wrong_encoded_digest_does_not_use_pixels(self):
        self.prepare(UPLOAD.replace('URL.revokeObjectURL(im.src);','').replace(
            'URL.createObjectURL(file)',"URL.createObjectURL(new Blob([file,'x']))"))
        self.assertEqual(self.p._book_upload_proof_status,'preview_size_mismatch')

    def test_wrong_pixels(self):
        self.prepare(UPLOAD.replace('im.src=URL.createObjectURL(file);',"""
        const c=document.createElement('canvas'); c.width=320; c.height=240;
        im.src=URL.createObjectURL(await new Promise(done=>c.toBlob(done)));"""))

    def test_dimensions(self):
        self.prepare(UPLOAD.replace('im.src=URL.createObjectURL(file);',"""
        const c=document.createElement('canvas'); c.width=321; c.height=240;
        im.src=URL.createObjectURL(await new Promise(done=>c.toBlob(done)));"""))

    def test_unreadable_canvas(self):
        self.prepare(UPLOAD.replace('photo.onchange=',"""CanvasRenderingContext2D.prototype.getImageData=()=>{
            throw new DOMException('tainted','SecurityError')};photo.onchange="""))

    def test_local_mutation(self):
        self.prepare(expected=True)
        self.f.source.write_bytes(image_bytes(size=(321,240)))
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
        self.assertEqual(self.p.evaluate('sent'),[])

    def swapped(self,script):
        self.prepare(expected=True)
        g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=5)
        self.p.locator('user-query img').evaluate(script)
        self.assertIsNone(g._history(self.p))
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[1],'translate',stable=.05,timeout=5)
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])

    def test_replaced_same_pixels(self):
        self.swapped('async im=>{im.src=URL.createObjectURL(photo.files[0]);await im.decode()}')

    def test_other_chat(self):
        self.swapped("im=>history.replaceState({}, '', '/app/12345678aaaa')")

