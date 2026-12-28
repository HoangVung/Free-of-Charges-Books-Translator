"""Intercepted DOM tests for descriptive-alt *human* confirmation and diagnostics."""
import io, os, unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from PIL import Image
import gemini_web as g
import run_chatgpt_batch as worker
import test_gemini_web as fixture_mod
from test_image_results import image_url
from worker_control import WorkerStopRequested

class DescriptiveHumanSourceDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.f.setUp();self.addCleanup(self.f.doCleanups);self.page=self.f.page
        self.p1,self.p2,self.p3=g._STEPS;self.stop=self.f.root/'stop';self.stream=io.StringIO()
        g.prepare_image(self.page,self.f.source);self.assertFalse(self.page._book_upload_proof)
        g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05)
    def source(self):return self.page.locator(g.QUERY).first.locator('img:visible').first
    def alt(self,label): self.source().evaluate('(el, label) => el.alt=label',label)
    def submit_next(self,cb):
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=cb),redirect_stdout(self.stream):
            return g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
    def manual_p2_and_finish(self,category):
        calls=[]
        def owner(_):
            calls.append(1);log=self.stream.getvalue()
            self.assertIn('XAC NHAN ANH NGUON',log);self.assertIn(category,log)
            self.assertIn('explicit_visual_confirmation_required',log)
            self.assertIsNone(self.page._book_manual_source_attestation)
            self.page.locator(g.EDITOR).fill(self.p2);self.page.locator('#send').click()
        self.submit_next(owner);self.assertEqual(calls,[1]);self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2]);self.assertTrue(self.page._book_manual_source_attestation)
        src=g.submit(self.page,self.p3,'Create image',image=True,timeout=6,stable=.05)
        worker.download_gemini_image(self.page,self.f.dest,src)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2,self.p3])
        with Image.open(self.f.dest) as im:self.assertEqual((im.format,im.size),('PNG',(840,480)))
    def deny(self,reason,category=None):
        def owner(_):
            log=self.stream.getvalue();self.assertNotIn('XAC NHAN ANH NGUON',log);self.assertIn(reason,log)
            if category:self.assertIn(category,log)
            self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.submit_next(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
        self.assertNotIn('data:image/',self.stream.getvalue())
    def test_localized_description_manual_p2_then_auto_p3_once(self):
        label='Ảnh được tải lên từ máy tính';self.alt(label)
        self.assertFalse(g._allowed_source_alt(label,self.f.source.name));self.manual_p2_and_finish('descriptive_non_filename')
        self.assertNotIn(label,self.stream.getvalue())
    def test_embedded_exact_filename_token_requires_explicit_then_p3(self):
        label='Tệp đính kèm (ảnh): '+self.f.source.name+' (bản xem trước)';self.alt(label)
        self.assertFalse(g._allowed_source_alt(label,self.f.source.name));self.manual_p2_and_finish('expected_filename_embedded')
        self.assertNotIn(label,self.stream.getvalue())
    def test_foreign_filename_embedded_label_denied(self):
        self.alt('Uploaded image: different-source.png.');self.deny('explicit_conflicting_filename','conflicting_filename_token')
        self.assertNotIn('different-source.png',self.stream.getvalue())
    def test_expected_and_foreign_filename_tokens_denied(self):
        self.alt('Image '+self.f.source.name+' and elsewhere.pdf.');self.deny('explicit_conflicting_filename','conflicting_filename_token')
        self.assertNotIn('elsewhere.pdf',self.stream.getvalue())
    def test_explicit_foreign_filename_annotation_without_extension_denied(self):
        self.alt('Filename: different source');self.deny('explicit_conflicting_filename','conflicting_filename_annotation')
    def test_multiple_visible_images_no_offer(self):
        self.alt('uploaded image description')
        self.page.locator(g.QUERY).first.evaluate("(q, src) => { const i=new Image();i.src=src;i.alt='';q.append(i) }",image_url(size=(121,150)))
        self.page.locator(g.QUERY).first.locator('img:visible').nth(1).wait_for(state='visible')
        self.deny('first_query_image_count_unverified')
        self.assertIn('visible_first_query_img_count',self.stream.getvalue())
    def test_non_source_prompt_mismatch_no_offer(self):
        self.alt('uploaded image description')
        self.page.locator(g.QUERY).first.evaluate("q => { const span=document.createElement('span');span.innerText=' Extra different prompt';q.append(span) }")
        self.deny('non_source_history_unverified','prompt_mismatch')
        self.assertIn('manual_history_exact_prompt_match',self.stream.getvalue());self.assertNotIn('Extra different prompt',self.stream.getvalue())
    def test_filename_substring_not_exact_token(self):
        self.alt('Image prefix-'+self.f.source.name);self.deny('explicit_conflicting_filename','conflicting_filename_token')
