"""Intercepted Chromium fixtures: exact local source bytes, no provider requests."""
import os, unittest, io
from contextlib import redirect_stdout
from unittest.mock import patch
import gemini_web as g
import run_chatgpt_batch as worker
import test_gemini_web as fixture_mod
from test_image_results import image_bytes, image_url
from PIL import Image

class SourceProvenanceDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.f.setUp(); self.addCleanup(self.f.doCleanups); self.page=self.f.page
        self.f.source.write_bytes(image_bytes(size=(120,150)))
        self.p1,self.p2,self.p3=g._STEPS
    def prepare(self, proof=True):
        stream=io.StringIO()
        with redirect_stdout(stream): g.prepare_image(self.page,self.f.source)
        self.assertEqual(bool(self.page._book_upload_proof),proof, self.page._book_upload_proof_status)
        self.assertNotIn('data:image',stream.getvalue())
        self.assertNotIn(self.f.source.name,stream.getvalue())
    def copy(self):
        return g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05)
    def source_image(self):
        return self.page.locator(g.QUERY).first.locator('img:visible')
    def generic(self): self.source_image().evaluate("el => el.alt='Uploaded image'")
    def no_send_next(self):
        with patch.dict(os.environ,{g.STOP_FILE_ENV:''}):
            with self.assertRaises(g.Paused): g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
        self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_exact_data_uri_generic_alt_full_save_download_no_duplicate(self):
        self.prepare(); self.copy(); self.assertTrue(self.page._book_upload_dispatched); self.generic()
        self.assertIsNotNone(g._history(self.page)); self.assertTrue(self.page._book_uri_fallback_used)
        g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
        src=g.submit(self.page,self.p3,'Create image',image=True,timeout=6,stable=.05)
        worker.download_gemini_image(self.page,self.f.dest,src)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2,self.p3])
        with Image.open(self.f.dest) as im: self.assertEqual((im.format,im.size),('PNG',(840,480)))
    def test_absent_alt_exact_uri_accepted(self):
        self.prepare();self.copy();self.source_image().evaluate("el => el.removeAttribute('alt')")
        self.assertIsNotNone(g._history(self.page));self.assertTrue(self.page._book_uri_fallback_used)
        g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2])
    def test_wrong_filename_cannot_use_exact_uri(self):
        self.prepare();self.copy();self.source_image().evaluate("el => el.alt='other.png'")
        self.assertIsNone(g._history(self.page));self.assertFalse(self.page._book_uri_fallback_used);self.no_send_next()
    def test_generic_alt_changed_source_uri_rejected(self):
        self.prepare(); self.copy(); self.generic()
        self.source_image().evaluate('(el, src) => el.src=src',image_url(size=(121,150)))
        self.assertIsNone(g._history(self.page));self.no_send_next()
    def test_local_bytes_mismatch_no_proof_no_fallback(self):
        self.f.source.write_bytes(image_bytes(size=(122,150))); self.prepare(False); self.copy();self.generic()
        self.assertIsNone(g._history(self.page));self.no_send_next()
    def test_proof_recheck_before_dispatch_detects_replaced_preview(self):
        self.prepare(); self.page.locator('input-area-v2 img').evaluate('(el, src) => el.src=src',image_url(size=(121,150)))
        self.page.wait_for_timeout(50)
        with patch.dict(os.environ,{g.STOP_FILE_ENV:''}):
            with self.assertRaises(g.Paused): self.copy()
        self.assertEqual(self.page.evaluate('sent'),[])
    def test_wrong_bound_chat_rejected(self):
        self.prepare();self.copy();self.generic();self.page.evaluate("history.replaceState({}, '', '/app/other')")
        self.assertIsNone(g._history(self.page));self.no_send_next()
    def test_same_uri_proof_sticky_source_swap_blocks_download(self):
        self.prepare();self.copy();self.generic();g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
        src=g.submit(self.page,self.p3,'Create image',image=True,timeout=6,stable=.05)
        self.source_image().evaluate('(el, args) => { el.alt=args[0]; el.src=args[1] }',[self.f.source.name,image_url(size=(121,150))])
        with self.assertRaises(g.Paused): worker.download_gemini_image(self.page,self.f.dest,src)
        self.assertFalse(self.f.dest.exists())
    def test_nonlocal_uri_not_fetched_by_proof_code(self):
        route_hits=[]
        def serve(r): route_hits.append(r.request.resource_type);r.fulfill(content_type='image/png',body=image_bytes(size=(120,150)))
        self.page.route('https://gemini.google.com/proof-fixture-image',serve)
        self.page.evaluate("() => { photo.onchange=()=>{let im=new Image();im.src='https://gemini.google.com/proof-fixture-image';im.alt=photo.files[0].name;photo.after(im)}; }")
        self.prepare(False);self.assertEqual(self.page._book_upload_proof_status,'preview_not_local_data_or_blob');self.assertEqual(route_hits,['image'])
        self.copy();self.generic();self.assertIsNone(g._history(self.page));self.no_send_next()
    def test_blob_local_file_digest_same_uri_accepted(self):
        self.page.evaluate("() => { photo.onchange=()=>{let im=new Image();im.src=URL.createObjectURL(photo.files[0]);im.alt=photo.files[0].name;photo.after(im)}; }")
        self.prepare();self.copy();self.generic();self.assertIsNotNone(g._history(self.page));self.assertTrue(self.page._book_uri_fallback_used)
