"""Offline selection -> process_one -> output. No provider network access."""
import csv
import os
import unittest
from unittest.mock import patch

from PIL import Image
import gemini_web as g
import run_chatgpt_batch as w
import test_gemini_web as fixture
from test_image_results import image_bytes, image_url


class Modes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixture.GeminiWebTests.doClassCleanups)

    def setUp(self):
        self.f = f = fixture.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.source.write_bytes(image_bytes(size=(120, 150)))
        self.log = f.root / "progress.csv"
        self.use(patch.dict(os.environ, {g.STOP_FILE_ENV: "", "BATCH_TRANSLATOR_SETTINGS_FILE": ""}))
        self.use(patch.multiple(w, DOWNLOAD_FOLDER=str(f.root), PROGRESS_FILE=str(self.log),
                                CFG=dict(after_translation_seconds=0, after_transcription_seconds=0),
                                BATCH_SIZE=1))
        self.use(patch.object(g, "wait_for_continue", side_effect=AssertionError("unexpected Continue")))

    def use(self, context):
        value = context.start()
        self.addCleanup(context.stop)
        return value

    def select(self, mode, provider):
        self.use(patch.multiple(w, RUN_MODE=mode, SERVICE=provider))
        src = self.f.source
        if mode == 'retry':
            w.write_progress(1, src.name, self.f.dest.name, 'fail', 'offline')
        if mode == 'force':
            self.f.dest.write_bytes(image_bytes(size=(120, 150)))
        self.assertEqual(w.get_next_batch([src]), [src])
        return src

    def check_output(self, size):
        with Image.open(self.f.dest) as im:
            im.load()
            self.assertEqual((im.format, im.size), ('PNG', size))
        with self.log.open(encoding="utf-8-sig", newline="") as stream:
            done = [r for r in csv.DictReader(stream) if r['status'] == 'done']
        self.assertEqual([r['output'] for r in done], [self.f.dest.name])

    def inline(self, alt="A page of mathematics"):
        p = self.f.page
        p.evaluate("""label => {
            const orig = window.fetch;
            window.fetch = (uri, ...args) => {
                if (String(uri).startsWith('data:')) throw Error('inline fetch unavailable');
                return orig(uri,...args);
            };
            send.addEventListener('click', () => {
                if(sent.length === 1) {
                    document.querySelector('user-query img').alt = label;
                    persistChat();
                }
            });
        }""", alt)

    def gemini(self, mode):
        src = self.select(mode, 'gemini')
        self.inline()
        submit = g.submit
        self.use(patch.object(g, 'submit', lambda *a, **k: submit(*a, **dict(k, stable=.05, timeout=6))))
        w.process_one(self.f.page, {src: 1}, src)
        self.assertEqual(self.f.page.evaluate("sent"), list(g._STEPS))
        self.assertTrue(self.f.page._book_uri_fallback_used)
        self.check_output((840, 480))

    def chatgpt(self, mode, uncertain=False):
        # Keep worker/composer and three-step orchestration. Mock ChatGPT transport only.
        src = self.select(mode, 'chatgpt')
        result = image_url(size=(840, 480))
        sent = []

        def dispatch(page, text, **kwargs):
            sent.append(text)
            if uncertain and text == w.PROMPT_DICH:
                raise w.PromptSendUncertainError('ambiguous click')

        self.use(patch.multiple(w, reset_chat=lambda p: None,
            upload_image=lambda p, path: p.locator('#photo').set_input_files(str(path)),
            wait_upload_attached=lambda p, **k: self.assertEqual(p.locator('#photo').evaluate(
                'el=>el.files[0].name'), src.name),
            get_assistant_response_signature=lambda p: None,
            send_prompt=dispatch,
            wait_response_after_send=lambda *a, **k: True,
            get_all_image_srcs=lambda *a, **k: [], wait_if_cloudflare=lambda p: None,
            get_generation_quota_evidence=lambda *a: None, is_generating=lambda p: True,
            wait_image_generation_finished_or_image_ready=lambda *a, **k: result))
        if uncertain:
            with self.assertRaises(w.PromptSendUncertainError):
                w.process_one(self.f.page, {src: 1}, src)
            self.assertEqual(sent, [w.PROMPT_CHEP_LAI, w.PROMPT_DICH])
            self.assertFalse(self.log.exists())
            self.assertEqual(self.f.dest.read_bytes(), image_bytes(size=(120, 150)))
            return
        w.process_one(self.f.page, {src: 1}, src)
        self.assertEqual(sent, [w.PROMPT_CHEP_LAI, w.PROMPT_DICH, w.PROMPT_TAO_ANH])
        self.check_output((840, 480))

    def test_chatgpt_uncertain_no_resubmit(self): self.chatgpt('force', uncertain=True)

    def test_main(self): self.gemini('main')
    def test_retry(self): self.gemini('retry')
    def test_force(self): self.gemini('force')
    def test_chatgpt_main(self): self.chatgpt('main')
    def test_chatgpt_retry(self): self.chatgpt('retry')
    def test_chatgpt_force(self): self.chatgpt('force')

    def reject(self, alt, mutate):
        src = self.select('force', 'gemini')
        p = self.f.page
        self.inline(alt)
        g.prepare_image(p, src)
        g.submit(p, g._STEPS[0], 'copy', attached=True, timeout=6, stable=.05)
        mutate(p, src)
        with self.assertRaises(g.Paused):
            g.submit(p, g._STEPS[1], 'translate', timeout=6, stable=.05)
        self.assertEqual(p.evaluate('sent'), [g._STEPS[0]])
        self.assertFalse(self.log.exists())

    def test_changed_local(self):
        self.reject('Some description', lambda p,s: s.write_bytes(image_bytes(size=(121,150))))

    def test_foreign_filename(self):
        self.reject('Page from another.png', lambda p,s: None)

    def test_changed_uri(self):
        self.reject('Some description', lambda p,s: p.locator('user-query img').evaluate(
            '(el, src)=>el.src=src', image_url(size=(121,150))))

