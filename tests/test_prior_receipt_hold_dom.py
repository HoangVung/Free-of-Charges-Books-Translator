"""Offline Chromium DOM fixtures for preceding-receipt manual hold."""
import io, os, unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import gemini_web as g
import test_gemini_web as fixture_mod
from worker_control import WorkerStopRequested

class PriorReceiptHoldDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.f.setUp();self.addCleanup(self.f.doCleanups);self.page=self.f.page
        g.prepare_image(self.page,self.f.source)
        g.submit(self.page,g.TRANSCRIPTION_PROMPT,'Copy',attached=True,timeout=6,stable=.05)
        self.image=self.page.locator(g.QUERY).first.locator('img[alt]')
        self.image.evaluate("el => el.alt='different-source.png'")
        self.stop=self.f.root/'stop'
        self.expected=[g.TRANSCRIPTION_PROMPT]
    def restore_metadata(self):
        self.image.evaluate("(el, name) => el.alt=name", self.f.source.name)
    def submit_next(self):
        return g.submit(self.page,g._STEPS[1],'Translate',timeout=6,stable=.05)
    def test_missing_filename_holds_then_exact_metadata_resumes(self):
        waits=[]
        def owner(_):
            waits.append(1); self.assertFalse(self.page.is_closed())
            self.assertEqual(self.page.evaluate('sent'),self.expected)
            if len(waits)==2: self.restore_metadata()
        stream=io.StringIO()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=owner),redirect_stdout(stream):
            self.submit_next()
        self.assertEqual(len(waits),2); self.assertEqual(self.page.evaluate('sent'),self.expected+[g._STEPS[1]])
        log=stream.getvalue(); self.assertIn('source_filename_mismatch',log)
        self.assertNotIn(self.f.source.name,log); self.assertNotIn(g.TRANSCRIPTION_PROMPT,log)
    def test_same_chat_changed_response_never_advances(self):
        waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.restore_metadata(); self.page.locator(g.TURN).first.evaluate("el => el.innerText='changed response'")
            else: self.stop.touch()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=owner):
            with self.assertRaises(WorkerStopRequested): self.submit_next()
        self.assertEqual(len(waits),2); self.assertEqual(self.page.evaluate('sent'),self.expected)
    def test_source_url_changed_same_filename_never_advances(self):
        waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.restore_metadata()
                self.image.evaluate("el => el.src='data:image/png;base64,invalid'")
            else: self.stop.touch()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=owner):
            with self.assertRaises(WorkerStopRequested): self.submit_next()
        self.assertEqual(len(waits),2); self.assertEqual(self.page.evaluate('sent'),self.expected)
    def test_owner_completed_translation_observed_never_repeated(self):
        waits=[]
        def owner(_):
            waits.append(1); self.restore_metadata()
            self.page.locator(g.EDITOR).fill(g._STEPS[1]); self.page.locator('#send').click()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=owner):
            self.submit_next()
        self.assertEqual(len(waits),1); self.assertEqual(self.page.evaluate('sent'),self.expected+[g._STEPS[1]])
