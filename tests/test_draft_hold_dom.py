"""Offline browser fixtures for pre-dispatch draft protection."""
import os
import unittest
from unittest.mock import patch
import gemini_web as g
import test_gemini_web as fixture_mod

class DraftHoldDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f = fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.page=self.f.page
        g.prepare_image(self.page,self.f.source)
        self.editor=self.page.locator(g.EDITOR)
        self.ev=g._draft_attachment_evidence(self.page)
        self.assertIsNotNone(self.ev)
        self.assertEqual(g.attachment_count(self.page),1)
    def test_whitespace_layout_empty_single_send(self):
        self.editor.evaluate("el => el.innerHTML = '&nbsp;<br>'")
        self.assertTrue(self.editor.inner_text())
        self.assertFalse(self.editor.inner_text().strip())
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.f.root/'stop')}), patch.object(g,'wait_for_continue',side_effect=AssertionError('false manual hold')):
            g.submit(self.page,g.TRANSCRIPTION_PROMPT,'Copy',attached=True,timeout=6,stable=.05)
        self.assertEqual(self.page.evaluate('sent'),[g.TRANSCRIPTION_PROMPT])
    def test_real_draft_held_then_owner_clear_single_send(self):
        self.editor.fill('owner content')
        seen=[]
        def owner(_):
            seen.append(self.editor.inner_text())
            self.assertEqual(self.page.evaluate('sent'),[])
            self.assertEqual(g._draft_attachment_evidence(self.page),self.ev)
            self.assertFalse(self.page.is_closed())
            if len(seen)==2:
                self.editor.fill('')
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.f.root/'stop')}), patch.object(g,'wait_for_continue',side_effect=owner):
            g.submit(self.page,g.TRANSCRIPTION_PROMPT,'Copy',attached=True,timeout=6,stable=.05)
        self.assertEqual(seen,['owner content','owner content'])
        self.assertEqual(self.page.evaluate('sent'),[g.TRANSCRIPTION_PROMPT])
    def test_preview_replaced_even_same_count_stays_held(self):
        self.editor.fill('owner content'); seen=[]; stop=self.f.root/'stop'
        def owner(_):
            seen.append(self.editor.inner_text())
            self.assertEqual(self.page.evaluate('sent'),[])
            if len(seen)==1:
                self.page.locator('input-area-v2 img').evaluate("el => el.alt='different-source.png'")
                self.editor.fill('')
            else:
                stop.touch()
        from worker_control import WorkerStopRequested
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(stop)}), patch.object(g,'wait_for_continue',side_effect=owner):
            with self.assertRaises(WorkerStopRequested):
                g.submit(self.page,g.TRANSCRIPTION_PROMPT,'Copy',attached=True,timeout=6,stable=.05)
        self.assertEqual(len(seen),2)
        self.assertEqual(self.page.evaluate('sent'),[])
