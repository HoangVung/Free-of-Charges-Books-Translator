"""Isolated, intercepted Chromium. Never use a persistent provider profile."""
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from PIL import Image
import gemini_web as g
import run_chatgpt_batch as worker
import test_gemini_web as fixtures


class ContinueMirror(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixtures.GeminiWebTests.doClassCleanups)

    def setUp(self):
        self.f = fixtures.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.page = self.f.page
        self.page.evaluate("""() => send.addEventListener('click', () => {
            if (sent.length !== 1) return;
            const q = document.querySelector('user-query'), img = q.querySelector('img');
            img.alt = 'localized description';
            q.replaceChildren(img);
            const outer = document.createElement('div');
            outer.className = 'query-text';
            outer.innerHTML = '<h2 class="cdk-visually-hidden" style="margin:0"></h2><p class="query-text-line" aria-hidden="true" style="margin:0"><span></span></p>';
            outer.firstChild.textContent = 'Bạn đã nói ' + sent[0];
            outer.firstChild.prepend(document.createComment('fixture'));
            outer.lastChild.firstChild.textContent = sent[0];
            q.append(outer);
            persistChat();
        })""")

    def process(self, completed):
        f, page = self.f, self.page
        original = g.submit
        log = io.StringIO()
        def confirm(_):
            self.assertFalse(page.is_closed())
            self.assertIn('XAC NHAN ANH NGUON', log.getvalue())
            self.assertIn('"role_mirror_verified": true', log.getvalue())
            self.assertIn('"tag": "OTHER"', log.getvalue())
            self.assertEqual(page.evaluate('sent'), [g._STEPS[0]])
            for prompt in g._STEPS[1:completed]:
                page.locator(g.EDITOR).fill(prompt)
                page.locator('#send').click()
        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(f.root/'stop')}), \
                patch.multiple(worker, SERVICE='gemini', DOWNLOAD_FOLDER=str(f.root),
                               CFG=dict(after_translation_seconds=0, after_transcription_seconds=0)), \
                patch.object(g, 'submit', lambda *a, **kw: original(*a, **dict(kw, stable=.05, timeout=6))), \
                patch.object(g, 'wait_for_continue', side_effect=confirm) as wait, \
                patch.object(worker, 'write_progress') as progress, redirect_stdout(log):
            worker.process_one(page, {f.source: 1}, f.source)
        wait.assert_called_once()
        self.assertEqual(page.evaluate('sent'), list(g._STEPS))
        progress.assert_called_once_with(1, f.source.name, f.dest.name, 'done', 'OK')
        with Image.open(f.dest) as im:
            self.assertEqual((im.format, im.size), ('PNG', (840, 480)))
            im.verify()

    def test_continue_from_copy(self):
        self.process(1)

    def test_continue_after_owner_translation(self):
        self.process(2)

    def test_continue_after_owner_image(self):
        self.process(3)

    def test_unknowns_fail_closed(self):
        page = self.page
        g.prepare_image(page, self.f.source)
        g.submit(page, g._STEPS[0], 'Copy', attached=True, timeout=6, stable=.05)
        query = page.locator(g.QUERY).first
        query.locator('img').evaluate('(n, name) => n.alt=name', self.f.source.name)
        saved = query.inner_html()
        for change in [
            "r.setAttribute('role','button')",
            "r.tabIndex=0",
            "r.contentEditable='true'",
            "r.setAttribute('aria-hidden','true')",
            "r.innerHTML='<span>'+r.textContent+'</span>'",
            "r.setAttribute('role','textbox')",
            "r.className=''",
            "r.textContent='X'.repeat(30)",
            "r.hidden=true; r.textContent='X'.repeat(30)",
            "r.textContent+='!'",
            "r.after(r.cloneNode(true))",
            "p.after(p.cloneNode(true))",
            "p.removeAttribute('aria-hidden')",
            "p.append('unexpected')",
            "r.remove();p.removeAttribute('aria-hidden');p.insertAdjacentHTML('afterend','<span aria-hidden=true>extra</span>')",
            "r.after(document.createTextNode('extra'))",
            "q.querySelector('img').alt='other.jpg'",
        ]:
            with self.subTest(change=change):
                query.evaluate("(q,html)=>{q.innerHTML=html;const p=q.querySelector('p'),r=p.previousSibling;"+change+"}", saved)
                diag = {}
                self.assertFalse(g._history(page, diag))
                self.assertNotIn('XXXXXXXX', str(diag))
                self.assertNotIn('Bạn đã nói', str(diag))
                if change == "r.textContent='X'.repeat(30)":
                    shape = diag['prompt_dom_structure']
                    self.assertEqual(shape['raw_residual_length'], 30)
                    self.assertEqual(shape['visible_residual_length'], 49)
                    self.assertEqual(shape['nodes'][0]['visible_length'], 50)
                    self.assertFalse(shape['role_mirror_verified'])
        self.assertEqual(page.evaluate('sent'), [g._STEPS[0]])
