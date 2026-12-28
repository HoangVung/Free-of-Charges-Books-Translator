"""Explicit manual source verification, fully intercepted Chromium fixtures."""
import io, os, unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from PIL import Image
import gemini_web as g
import run_chatgpt_batch as worker
import test_gemini_web as fixture_mod
from test_image_results import image_bytes, image_url
from worker_control import WorkerStopRequested

class ExplicitSourceAttestationDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.f.setUp();self.addCleanup(self.f.doCleanups);self.page=self.f.page
        self.p1,self.p2,self.p3=g._STEPS;self.stop=self.f.root/'stop';self.stream=io.StringIO()
    def prepare(self, proof=False):
        if proof:self.f.source.write_bytes(image_bytes(size=(120,150)))
        g.prepare_image(self.page,self.f.source)
        self.assertEqual(bool(self.page._book_upload_proof),proof)
        g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05)
        self.source().evaluate("el => el.alt='uploaded image'")
    def source(self):return self.page.locator(g.QUERY).first.locator('img:visible')
    def owner_send(self,prompt):
        self.page.locator(g.EDITOR).fill(prompt);self.page.locator('#send').click()
    def next_prompt(self,callback):
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=callback),redirect_stdout(self.stream):
            return g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
    def assert_explicit_offer(self):
        notice=self.stream.getvalue()
        self.assertIn('XAC NHAN ANH NGUON',notice);self.assertIn(self.f.source.name,notice)
        self.assertNotIn('data:image/',notice)
        self.assertIsNone(self.page._book_manual_source_attestation)
        self.assertIsNone(g._history(self.page))
    def finish_image(self):
        src=g.submit(self.page,self.p3,'Create image',image=True,timeout=6,stable=.05)
        worker.download_gemini_image(self.page,self.f.dest,src)
        with Image.open(self.f.dest) as im:self.assertEqual((im.format,im.size),('PNG',(840,480)))
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2,self.p3])
    def test_no_source_attestation_before_explicit_click(self):
        self.prepare(); calls=[]
        def owner(_):
            calls.append(1);self.assert_explicit_offer();self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertEqual(calls,[1]);self.assertIsNone(self.page._book_manual_source_attestation)
        self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_manual_p2_then_one_explicit_continue_auto_p3_and_download(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1);self.assert_explicit_offer();self.owner_send(self.p2)
        self.next_prompt(owner);self.assertEqual(calls,[1]);self.assertTrue(self.page._book_manual_source_attestation)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2])
        self.finish_image()
    def test_already_completed_p2_p3_observe_and_download_no_resend(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1);self.assert_explicit_offer();self.owner_send(self.p2);self.owner_send(self.p3)
        self.next_prompt(owner);self.assertEqual(calls,[1]);self.finish_image()
    def test_manual_confirmation_missing_alt_same_unique_image(self):
        self.prepare();self.source().evaluate("el => el.removeAttribute('alt')");calls=[]
        def owner(_):calls.append(1);self.assert_explicit_offer();self.owner_send(self.p2)
        self.next_prompt(owner);self.assertEqual(calls,[1]);self.finish_image()
    def test_source_uri_changed_during_explicit_confirmation_stays_held(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.assert_explicit_offer();self.source().evaluate('(el, src) => el.src=src',image_url(size=(121,150)))
            else:self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertEqual(calls,[1,1]);self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_foreign_filename_never_offers_attestation(self):
        self.prepare();self.source().evaluate("el => el.alt='different.png'")
        def owner(_):
            self.assertNotIn('XAC NHAN ANH NGUON',self.stream.getvalue());self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_verified_machine_proof_mismatch_never_offers_manual_override(self):
        self.prepare(proof=True);self.source().evaluate('(el, src) => el.src=src',image_url(size=(121,150)))
        def owner(_):
            self.assertNotIn('XAC NHAN ANH NGUON',self.stream.getvalue());self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_changed_chat_or_prior_response_blocks_confirmation(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.assert_explicit_offer();self.page.locator(g.TURN).first.evaluate("el => el.innerText='changed answer'")
            else:self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertEqual(calls,[1,1]);self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_foreign_appended_prompt_blocks_confirmation(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:self.assert_explicit_offer();self.owner_send('different prompt')
            else:self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertEqual(calls,[1,1]);self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1,'different prompt'])
    def test_generic_continue_before_notice_does_not_confirm_source(self):
        self.prepare();self.page.locator(g.TURN).first.evaluate("el => { const b=document.createElement('span');b.setAttribute('aria-busy','true');b.style.cssText='position:absolute;display:block;width:10px;height:10px';el.append(b); }");calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.assertNotIn('XAC NHAN ANH NGUON',self.stream.getvalue());self.assertIsNone(self.page._book_manual_source_attestation)
                self.page.locator('[aria-busy=true]').evaluate('el => el.remove()')
            else:self.assert_explicit_offer();self.owner_send(self.p2)
        self.next_prompt(owner);self.assertEqual(calls,[1,1]);self.assertTrue(self.page._book_manual_source_attestation)
    def test_attestation_is_not_reused_on_next_upload(self):
        self.prepare()
        def owner(_):self.assert_explicit_offer();self.owner_send(self.p2)
        self.next_prompt(owner);self.finish_image()
        other=self.f.root/'2_002.png';other.write_bytes(image_bytes(size=(123,150)))
        g.prepare_image(self.page,other)
        self.assertIsNone(self.page._book_manual_source_attestation)
    def test_refusal_after_confirmation_never_sends(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.assert_explicit_offer();self.page.locator(g.TURN).first.evaluate("el => el.innerText='I cannot comply'")
            else:self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_security_after_explicit_offer_never_sends(self):
        self.prepare()
        def owner(_):
            self.assert_explicit_offer();self.page.evaluate("() => { const a=document.createElement('div');a.setAttribute('role','alert');a.innerText='Unusual activity detected';document.body.append(a); }")
        with self.assertRaises(g.Paused):self.next_prompt(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
    def test_wrong_chat_after_explicit_offer_stays_held(self):
        self.prepare();calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.assert_explicit_offer();self.page.evaluate("history.replaceState({}, '', '/app/other')")
            else:self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next_prompt(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
