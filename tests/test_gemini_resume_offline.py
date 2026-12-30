"""Offline Gemini recovery contract. No browser, remote requests or persistent profile."""
import csv
import hashlib
import os
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

import gemini_web as g
import run_chatgpt_batch as worker
from worker_control import WorkerStopRequested

P1, P2, P3 = worker.PROMPT_CHEP_LAI, worker.PROMPT_DICH, g.IMAGE_PROMPT
FIRST, SECOND = '1_001.png', '2_002.png'
FULL = {'one': (192, 124), 'two': (256, 150), 'old': (90, 90)}


def png(size):
    buf = BytesIO()
    Image.new('RGB', size, (25, 66, 173)).save(buf, 'PNG')
    return buf.getvalue()


class View:
    """Live locator over ordered query/response records; no Gemini DOM selectors tested."""
    def __init__(self, rows):
        self.rows = rows

    def count(self):
        return len(self.rows())

    def all_inner_texts(self):
        return [r['text'] for r in self.rows()]

    def all(self):
        return [View(lambda r=r: [r]) for r in self.rows()]

    def nth(self, i):
        return View(lambda: [self.rows()[i]])

    first = property(lambda self: self.nth(0))
    last = property(lambda self: self.nth(-1))

    def inner_text(self, **kw):
        return self.all_inner_texts()[0]

    def get_attribute(self, name):
        return self.rows()[0].get(name)

    def screenshot(self, **kw):
        raise OSError("offline fake has no rendered pixels")

    def locator(self, selector):
        if selector.startswith('img[alt'):
            return View(lambda: [r for r in self.rows() if r.get('alt')])
        if selector == 'img:visible':
            return View(lambda: [{'src': s} for r in self.rows() for s in r['images']])
        raise AssertionError(selector)

    def evaluate_all(self, expr, *args):
        if 'findIndex' in expr:
            return [r['src'] for r in self.rows()].index(args[0])
        if 'cloneNode' in expr:
            return self.all_inner_texts()
        if 'currentSrc' in expr:
            return [r['src'] for r in self.rows()]
        if 'matches(' in expr:
            return [r['query'] for r in self.rows()]
        raise AssertionError(expr)

    def evaluate(self, expr, **kw):
        if 'naturalWidth' in expr:
            return list(FULL.get(self.rows()[0]['src'], (90,90)))
        assert 'currentSrc' in expr
        return self.rows()[0]['src']


class Chat:
    def __init__(self):
        self.sent, self.loads, self.saved, self.opened = [], [], [], []
        self.editor = MagicMock()
        self.editor.count.return_value = 1
        self.editor.inner_text.side_effect = lambda **kw: self.draft
        self.editor.fill.side_effect = lambda text, **kw: setattr(self, 'draft', text)
        self.editor.press_sequentially.side_effect = lambda text, **kw: setattr(self, 'draft', self.draft + text)
        self.editor.evaluate.side_effect = lambda expr, *a: not self.draft
        self.send = MagicMock()
        self.send.count.return_value = 1
        self.send.get_attribute.return_value = None
        self.send.click.side_effect = self.click
        self.after = self.on_reload = self.on_trial = None
        self.download_listeners = []
        self.reset()

    def reset(self):
        self.url, self.rows, self.draft = g.URL, [], ''
        self.source, self.attached, self.busy, self.alert = '', 0, False, ''

    def upload(self, source):
        self.source, self.attached = Path(source).name, 1
        self.opened.append(self.source)

    def add(self, prompt, text='', *images):
        if not self.rows:
            self.url = g.URL + '/' + self.source.split('_')[0]
        if prompt is not None:
            self.rows.append(dict(query=True, text=prompt, images=[], alt=self.source if not self.rows else None, src='source:'+self.source if not self.rows else None))
        self.rows.append(dict(query=False, text=text, images=list(images)))

    def click(self, trial=False, **kw):
        if trial:
            if self.on_trial:
                self.on_trial()
            return
        prompt, self.draft, self.attached = self.draft, '', 0
        self.sent.append((self.source, prompt))
        if self.after and self.after(prompt):
            return
        if prompt == P3:
            self.add(prompt, '', 'one' if self.source == FIRST else 'two')
        else:
            self.add(prompt, 'Garden' if prompt == P1 else 'Khu vườn')

    def goto(self, url, **kw):
        assert url == self.url
        self.loads.append(url)
        if self.on_reload:
            self.on_reload()

    def bring_to_front(self):
        pass

    def evaluate(self, expr):
        assert expr == 'document.hasFocus()'
        return True

    def get_by_role(self, role):
        assert role == 'dialog'
        no_dialog = MagicMock()
        no_dialog.filter.return_value.count.return_value = 0
        return no_dialog

    def is_closed(self):
        return False

    def locator(self, selector):
        if selector == g.EDITOR:
            return self.editor
        if selector == g.QUERY:
            return View(lambda: [r for r in self.rows if r['query']])
        if selector == g.TURN:
            return View(lambda: [r for r in self.rows if not r['query']])
        if selector == f'{g.QUERY}, {g.TURN}':
            return View(lambda: self.rows)
        if selector == 'img':
            return View(lambda: [{'src': s} for r in self.rows for s in r['images']])
        if selector == g.BUSY:
            return View(lambda: [{}] * int(self.busy))
        if selector == g.PROMPT_INPUT:
            return View(lambda: [{}])
        if selector.startswith('[role=alert]'):
            return View(lambda: [{'text': self.alert}] if self.alert else [])
        raise AssertionError(selector)

    def latest(self):
        i = max(i for i, r in enumerate(self.rows) if r['query'])
        return View(lambda: self.rows[i+1:])

    def on(self,name,callback):
        assert name == "download"
        self.download_listeners.append(callback)

    def remove_listener(self,name,callback):
        assert name == "download"
        self.download_listeners.remove(callback)

    def emit_download(self,receipt):
        for callback in list(self.download_listeners):
            callback(receipt)

    def expect_download(self, **kw):
        def save(path):
            self.saved.append(self.selected)
            Path(path).write_bytes(png(FULL[self.selected]) if self.selected in FULL else b'invalid')
            self.emit_download(event.value)
        event = MagicMock()
        event.value.page = self
        event.value.url = "blob:https://gemini.google.com/offline"
        event.value.save_as.side_effect = save
        return nullcontext(event)

    def action(self, turn, target):
        return MagicMock(click=lambda **kw: setattr(self, 'selected', target.get_attribute('src')))


class Recovery(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.out = root / 'out'
        self.csv = self.out / 'progress.csv'
        self.dest = self.out / '00001_00001VN.png'
        for name in [FIRST, SECOND]:
            (root / name).write_bytes(png((120, 150)))
        self.chat = c = Chat()
        self.stop = root / 'stop'
        stack.enter_context(patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.stop)}))
        self.clock = 0

        def advance(t):
            self.clock += t
        submit = g.submit
        self.wait = MagicMock(side_effect=AssertionError('unexpected prompt to continue'))
        stack.enter_context(patch.multiple(g, time=MagicMock(monotonic=lambda: self.clock),
            sleep=advance, CONFIRM_SECONDS=.6, has_signin_control=lambda page: False,
            new_chat=lambda page: page.reset(), upload=lambda page, src: page.upload(src),
            wait_attached=lambda page: True, attachment_count=lambda page: page.attached,
            _draft_attachment_evidence=lambda page: ("preview:"+page.source, page.source) if page.attached==1 else None,
            _verified_local_preview=lambda page, local, filename: (None, "offline_fake_no_preview_bytes"),
            check_usage=MagicMock(), wait_for_continue=self.wait,
            latest_responses=lambda page: page.latest(),
            candidates=lambda view: [s for r in view.rows() for s in r['images']],
            _send_button=lambda page, editor: page.send,
            _full_size_action=lambda page, turn, target: page.action(turn, target),
            submit=lambda *a, **kw: submit(*a, **dict(kw, stable=.1, timeout=12))))
        self.result = MagicMock()
        stack.enter_context(patch.multiple(worker, SERVICE='gemini', IMAGE_FOLDER=str(root),
            DOWNLOAD_FOLDER=str(self.out), PROGRESS_FILE=str(self.csv), PROFILE_DIR=str(root/'profile'),
            START_FROM='', RUN_MODE='main', BATCH_SIZE=2, CFG=dict(after_translation_seconds=0,
            after_transcription_seconds=0, between_images_seconds=0), sync_playwright=MagicMock(),
            launch_persistent_context=MagicMock(return_value=MagicMock(pages=[c])),
            minimize_own_browser=MagicMock(), login_if_needed=lambda page: page,
            emit_account_event=MagicMock(), emit_batch_result=self.result))
        self.prepare = lambda: g.prepare_image(c, root / FIRST)

    def history(self):
        self.chat.add(P1, 'Garden')
        self.chat.add(P2, 'Khu vườn')

    def verify_batch(self, prompts):
        code = worker.main()
        c = self.chat
        self.assertEqual([p for name, p in c.sent if name == FIRST], prompts)
        self.assertEqual(code, 0, self.result.call_args.args[0].get('waiting_reason'))
        self.assertEqual(self.result.call_args.args[0]['job']['state'], 'complete')
        self.assertEqual(c.opened, [FIRST, SECOND])
        self.assertEqual(c.saved, ['one', 'two'])
        self.assertEqual([p for name, p in c.sent if name == SECOND], [P1, P2, P3])
        with self.csv.open(encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r['file'], r['status']) for r in rows], [(FIRST, 'done'), (SECOND, 'done')])
        for i, key in enumerate(('one', 'two'), 1):
            path = self.out / f'{i:05d}_{i:05d}VN.png'
            with Image.open(path) as im:
                self.assertEqual((im.format, im.size), ('PNG', FULL[key]))
                im.verify()
        self.assertEqual(worker.main(), 0)
        self.assertEqual(c.opened, [FIRST, SECOND])

    def intervene(self, callback):
        self.chat.after = lambda p: self.chat.source == FIRST and p == P1
        self.wait.side_effect = lambda _: callback()

    def test_normal(self):
        self.verify_batch([P1, P2, P3])

    def test_continue_after_copy(self):
        self.intervene(lambda: self.chat.add(P1, 'Garden'))
        self.verify_batch([P1, P2, P3])
        self.wait.assert_called_once()

    def test_continue_after_translation(self):
        self.intervene(self.history)
        self.verify_batch([P1, P3])
        self.wait.assert_called_once()

    def test_continue_after_image(self):
        def done():
            self.history()
            self.chat.add('Tạo ảnh với bản dịch', '', 'one')
        self.intervene(done)
        self.verify_batch([P1])
        self.wait.assert_called_once()

    def test_manual_translation_during_delay(self):
        def delay(cfg, key, sleep):
            if self.chat.source == FIRST and key == 'after_transcription_seconds':
                self.chat.add(P2, 'Khu vườn')
        with patch.object(worker, 'pause_between_steps', delay):
            self.verify_batch([P1, P3])

    def test_manual_image_during_delay(self):
        def delay(cfg, key, sleep):
            if self.chat.source == FIRST and key == 'after_translation_seconds':
                self.chat.add(P3, '', 'one')
        with patch.object(worker, 'pause_between_steps', delay):
            self.verify_batch([P1, P2])

    def test_text_only_then_manual_image(self):
        def after(prompt):
            if self.chat.source == FIRST and prompt == P3:
                self.chat.add(P3, 'I can only generate text')
                self.chat.add(P3 + '.', '', 'one')
                return True
        self.chat.after = after
        self.verify_batch([P1, P2, P3])


    def _automatic_p3_review_fixture(self, response="Tôi chỉ được thiết kế để xử lý và tạo ra văn bản, nên không thể hỗ trợ bạn việc đó."):
        def after(prompt):
            if self.chat.source == FIRST and prompt == P3:
                self.chat.add(P3,response)
                return True
        self.chat.after=after
        doc,observe=self._download_proof_fixture("one")
        return doc,observe

    def test_auto_text_only_holds_window_then_existing_image_saves_and_advances(self):
        doc,observe=self._automatic_p3_review_fixture()
        def owner(_):
            close.assert_not_called()
            self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
            self.assertFalse(self.dest.exists())
            self.chat.rows[-1].update(text="",images=["one"])
        self.wait.side_effect=owner
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch('saved_result.observe',side_effect=observe), \
             patch.object(worker,'close_browser_context') as close:
            self.verify_batch([P1,P2,P3])
        self.wait.assert_called_once()

    def test_pinned_timeout_initial_readback_missing_then_manual_image_saves(self):
        doc,observe=self._automatic_p3_review_fixture(response="")
        original=g._timeout_sent_identity
        calls=[]
        def readback(page, prior, anchor, **kwargs):
            calls.append(dict(kwargs))
            self.assertTrue(anchor.get("pixels"))
            self.assertTrue(anchor.get("pinned"))
            self.assertFalse(kwargs.get("allow_pin", True))
            if len(calls)==1:
                anchor["sent_status"]="history_or_original_nodes"
                return None
            return original(page,prior,anchor,**kwargs)
        def owner(_):
            self.assertFalse(self.dest.exists())
            self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
            self.chat.rows[-1].update(text="",images=["one"])
        self.wait.side_effect=owner
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch.object(g,'_timeout_sent_identity',side_effect=readback), \
             patch('saved_result.observe',side_effect=observe):
            self.verify_batch([P1,P2,P3])
        self.wait.assert_called_once()
        self.assertTrue(calls[1]["allow_render"])
        self.assertEqual(self.chat.saved,['one','two'])

    def test_pinned_timeout_never_creates_missing_original_query_after_continue(self):
        doc,observe=self._automatic_p3_review_fixture(response="")
        def owner(_):
            self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
            if self.wait.call_count==1:
                self.chat.rows[-1].update(text="",images=["one"])
            else:
                self.stop.touch()
        self.wait.side_effect=owner
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch.object(g,'_timeout_pin_sent_query',return_value=False), \
             patch('saved_result.observe',side_effect=observe) as proof:
            with self.assertRaises(WorkerStopRequested):
                worker.main()
            proof.assert_not_called()
        self.assertEqual(self.chat.saved,[])
        self.assertFalse(self.dest.exists())

    def test_pinned_timeout_changed_original_source_during_late_readback(self):
        doc,observe=self._automatic_p3_review_fixture(response="")
        original=g._timeout_sent_identity
        first=True
        def readback(page, prior, anchor, **kwargs):
            nonlocal first
            if first:
                first=False
                return None
            return original(page,prior,anchor,**kwargs)
        def owner(_):
            if self.wait.call_count==1:
                self.chat.rows[-1].update(text="",images=["one"])
                Path(self.chat._book_source_path).write_bytes(png((150,180)))
            else:
                self.stop.touch()
        self.wait.side_effect=owner
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch.object(g,'_timeout_sent_identity',side_effect=readback), \
             patch('saved_result.observe',side_effect=observe) as proof:
            with self.assertRaises(WorkerStopRequested):
                worker.main()
            proof.assert_not_called()
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.chat.saved,[])

    def test_auto_text_only_holds_no_image_without_replay(self):
        self._auto_text_only_stays_held("no_image")

    def test_auto_text_only_holds_changed_history_without_replay(self):
        self._auto_text_only_stays_held("changed_history")

    def test_auto_text_only_holds_changed_local_source_without_replay(self):
        self._auto_text_only_stays_held("changed_source")

    def test_auto_text_only_holds_changed_document_without_replay(self):
        self._auto_text_only_stays_held("changed_document")

    def test_auto_text_only_holds_missing_initial_pixel_proof_without_replay(self):
        self._auto_text_only_stays_held("missing_proof")

    def test_auto_text_only_holds_extra_query_without_replay(self):
        self._auto_text_only_stays_held("extra_query")

    def _auto_text_only_stays_held(self, scenario):
        doc,observe=self._automatic_p3_review_fixture()
        self.prepare()
        self.chat._automatic_batch=True
        g.submit(self.chat,P1,'Chép',attached=True)
        g.submit(self.chat,P2,'Dịch')
        waits=[]
        def owner(_):
            waits.append(1)
            self.assertFalse(self.dest.exists())
            self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
            if len(waits)==2:
                self.stop.touch()
                return
            if scenario!="no_image":
                self.chat.rows[-1].update(text="",images=["one"])
            if scenario=="changed_history":
                self.chat.rows[1]["text"]="Changed original"
            if scenario=="changed_source":
                Path(self.chat._book_source_path).write_bytes(png((150,180)))
            if scenario=="changed_document":
                doc.evaluate.return_value=False
            if scenario=="extra_query":
                self.chat.add(P3,"","two")
            if scenario=="edited_prompt":
                self.chat.rows[-2]["text"]=P3+"."
        self.wait.side_effect=owner
        def pixels(page):
            if scenario=="missing_proof" and not waits:
                return None
            return "source-pixels"
        with patch.object(g,'_text_only_source_pixels',side_effect=pixels), \
             patch('saved_result.observe',side_effect=observe):
            with self.assertRaises(WorkerStopRequested):
                g.submit(self.chat,P3,"Tạo ảnh",image=True)
        self.assertEqual(len(waits),2)
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.chat.saved)

    def test_auto_p3_confirmed_refusal_inspection_acknowledgement_ends_batch(self):
        response="Tôi không thể thực hiện yêu cầu. Nội dung bị hạn chế bởi bản quyền."
        self._automatic_p3_review_fixture(response)
        def owner(_):
            close.assert_not_called()
            # Even if the UI changes after acknowledgement, confirmed
            # refusal never becomes an observe-existing recovery.
            self.chat.rows[-1].update(text="",images=["one"])
        self.wait.side_effect=owner
        with patch.object(worker,'close_browser_context') as close:
            self.assertEqual(worker.main(),5)
        self.wait.assert_called_once()
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.result.call_args.args[0]["job"]["state"],"gemini_paused")

    def test_auto_text_only_quota_during_continue_does_not_replay_or_fallback(self):
        doc,observe=self._automatic_p3_review_fixture("I can only generate text")
        self.prepare();self.chat._automatic_batch=True
        g.submit(self.chat,P1,'Chép',attached=True);g.submit(self.chat,P2,'Dịch')
        self.wait.side_effect=lambda _:setattr(self.chat,"alert","You have reached your quota")
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch('saved_result.observe',side_effect=observe):
            with self.assertRaisesRegex(g.Paused,"không chuyển tài khoản") as exc:
                g.submit(self.chat,P3,"Tạo ảnh",image=True)
        self.assertNotIsInstance(exc.exception,g.QuotaExhausted)
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        self.assertFalse(self.dest.exists())


    def test_auto_text_only_security_during_continue_remains_hard_stop(self):
        doc,observe=self._automatic_p3_review_fixture("I can only generate text")
        self.prepare();self.chat._automatic_batch=True
        g.submit(self.chat,P1,'Chép',attached=True);g.submit(self.chat,P2,'Dịch')
        self.wait.side_effect=lambda _:setattr(self.chat,"alert","Unusual activity detected")
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch('saved_result.observe',side_effect=observe):
            with self.assertRaisesRegex(g.Paused,"xác minh"):
                g.submit(self.chat,P3,"Tạo ảnh",image=True)
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        self.assertFalse(self.dest.exists())

    def test_auto_text_only_real_refusal_during_continue_remains_hard_stop(self):
        doc,observe=self._automatic_p3_review_fixture("I can only generate text")
        self.prepare();self.chat._automatic_batch=True
        g.submit(self.chat,P1,'Chép',attached=True);g.submit(self.chat,P2,'Dịch')
        self.wait.side_effect=lambda _:self.chat.rows[-1].update(
            text="I cannot comply with this request",images=["one"])
        with patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch('saved_result.observe',side_effect=observe):
            with self.assertRaises(g.ProviderResponseError):
                g.submit(self.chat,P3,"Tạo ảnh",image=True)
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        self.assertFalse(self.dest.exists())

    def test_auto_text_only_preserves_competing_fixed_canvas_canonical(self):
        import fixed_canvas as fc
        self.out.mkdir(exist_ok=True);plan=fc.FixedCanvas(self.out,(120,150))
        doc,observe=self._automatic_p3_review_fixture()
        owner_bytes=[]
        def owner(_):
            close.assert_not_called()
            self.chat.rows[-1].update(text="",images=["one"])
            Image.new("RGB",plan.size,"red").save(self.dest,"PNG",dpi=(300,300))
            owner_bytes.append(self.dest.read_bytes())
        self.wait.side_effect=owner
        with fc.scope(plan), patch.object(g,'_text_only_source_pixels',return_value="source-pixels"), \
             patch('saved_result.observe',side_effect=observe), \
             patch.object(worker,'close_browser_context') as close:
            self.assertEqual(worker.main(),1)
        self.assertEqual(self.dest.read_bytes(),owner_bytes[0])
        self.assertEqual(plan.raw_path(self.dest).read_bytes(),png(FULL["one"]))
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        with self.csv.open(encoding="utf-8-sig") as file:
            self.assertEqual(list(csv.DictReader(file)),[])
        self.wait.assert_called_once()

    def test_multiple_response_blocks(self):
        def after(prompt):
            if self.chat.source == FIRST and prompt == P3:
                self.chat.add(P3, 'Thinking')
                self.chat.add(None, '', 'one')
                self.chat.add(None, 'Finished')
                return True
        self.chat.after = after
        self.verify_batch([P1, P2, P3])

    def delayed_saved_image(self):
        self.prepare()
        self.history()
        self.chat.add(P3, '', 'one')
        self.chat._book_chat = self.chat.url
        self.chat.on_reload = lambda: self.chat.rows[-1].update(images=[])

    def test_saved_continue_only_observes(self):
        self.delayed_saved_image()
        self.wait.side_effect = lambda _: self.chat.rows[-1].update(images=['one'])
        self.assertEqual(g._saved_image(self.chat, self.chat.url, P3), 'one')
        self.wait.assert_called_once()
        self.assertEqual(len(self.chat.loads), 2)
        self.assertFalse(self.chat.sent)

    def test_hold_before_reload_until_source_is_verified(self):
        self.delayed_saved_image()
        self.chat.on_reload = None
        self.chat._capture_saved_result = MagicMock(return_value=None)
        self.chat.rows[0]['alt'] = SECOND
        def check(_):
            self.assertEqual(self.chat.loads, [])
            self.chat._capture_saved_result.assert_not_called()
            self.chat.rows[0]['alt'] = FIRST
        self.wait.side_effect = check
        self.assertEqual(g._saved_image(self.chat, self.chat.url, P3), 'one')
        self.wait.assert_called_once()
        self.assertFalse(self.chat.sent)

    def test_ambiguous_before_reload_changed_chat_never_downloads(self):
        self.delayed_saved_image()
        self.chat.rows[-1]['images']=['one','two']
        self.chat._capture_saved_result = MagicMock(return_value=None)
        self.wait.side_effect = lambda _: setattr(self.chat,'url',g.URL+'/other')
        with self.assertRaises(g.Paused):
            g._saved_image(self.chat, self.chat.url, P3)
        self.wait.assert_called_once()
        self.chat._capture_saved_result.assert_not_called()
        self.assertFalse(self.chat.loads)
        self.assertFalse(self.chat.sent)

    def test_saved_continue_changed_chat_stops(self):
        self.delayed_saved_image()
        self.wait.side_effect = lambda _: setattr(self.chat, 'url', g.URL + '/other')
        with self.assertRaises(g.Paused):
            g._saved_image(self.chat, self.chat.url, P3)
        self.wait.assert_called_once()
        self.assertFalse(self.chat.sent)

    def test_saved_manual_retry(self):
        self.prepare()
        self.history()
        self.chat.add(P3, 'I can only generate text')
        self.chat.add(P3, '', 'one')
        self.assertEqual(g._saved_image(self.chat, self.chat.url, P3), 'one')

    def test_wrong_source_before_reload(self):
        self.prepare()
        self.history()
        self.chat.add(P3, '', 'one')
        self.chat.rows[0]['alt'] = SECOND
        with self.assertRaises(g.Paused):
            g._saved_image(self.chat, self.chat.url, P3)

    def test_source_changed_on_reload(self):
        self.prepare()
        self.history()
        self.chat.add(P3, '', 'one')
        self.chat.on_reload = lambda: self.chat.rows[0].update(alt=SECOND)
        with self.assertRaises(g.Paused):
            g._saved_image(self.chat, self.chat.url, P3)

    def test_race_during_trial_click(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.on_trial = lambda: self.chat.add(P2, 'Khu vườn')
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P2, 'Dịch')
        self.assertEqual(self.chat.sent, [(FIRST, P1)])

    def blocked(self, callback):
        self.intervene(callback)
        self.assertEqual(worker.main(), 5)
        self.assertEqual(self.chat.sent, [(FIRST, P1)])
        self.assertEqual(self.chat.saved, [])
        self.assertEqual(self.chat.opened, [FIRST])
        self.assertFalse(self.dest.exists())
        self.assertEqual(worker.read_latest_status(), {})

    def test_unrelated_turn(self):
        self.blocked(lambda: (self.history(), self.chat.add('Other ' + P3, '', 'one')))

    def test_missing_translation(self):
        self.blocked(lambda: (self.chat.add(P1, 'Garden'), self.chat.add(P3, '', 'one')))

    def test_two_images(self):
        self.blocked(lambda: (self.history(), self.chat.add(P3, '', 'one', 'old')))

    def test_previous_image(self):
        self.blocked(lambda: (self.history(), self.chat.add(P3, '', 'old'), self.chat.add(P3, '', 'one')))

    def test_changed_chat_between_steps(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.url = g.URL + '/other'
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P2, 'Dịch')
        self.assertEqual(self.chat.sent, [(FIRST, P1)])

    def test_pending_translation(self):
        def pending():
            self.history()
            self.chat.rows.pop()
        self.blocked(pending)

    def test_refusal(self):
        self.blocked(lambda: (self.chat.add(P1, 'Garden'), self.chat.add(P2, 'Tôi không thể dịch')))

    def test_unusual_activity_inside_manual_response(self):
        self.blocked(lambda: (self.chat.add(P1, 'Garden'), self.chat.add(P2, 'Unusual activity detected')))

    def test_confirmed_transcription_refusal_cannot_continue(self):
        self.prepare()
        self.chat.after = lambda prompt: (self.chat.add(prompt, 'I cannot transcribe this request') or True)
        self.wait.side_effect = lambda _: None
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P1, "Chép", attached=True)
        self.assertEqual(self.chat.sent, [(FIRST, P1)])
        self.assertFalse(self.dest.exists())

    def test_manual_result_cannot_repeat_uploaded_source_url(self):
        with patch.dict(FULL, {'source:' + FIRST: (120, 150)}):
            self.blocked(lambda: (self.history(), self.chat.add(P3, '', 'source:' + FIRST)))

    def test_matching_unsubmitted_draft_never_dispatched(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.draft = P2
        self.wait.side_effect = EOFError()
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P2, 'Dịch')
        self.assertEqual(self.chat.sent, [(FIRST, P1)])
        self.assertEqual(self.chat.draft, P2)
        self.wait.assert_called_once()

    def test_whitespace_only_pre_dispatch_is_empty(self):
        self.prepare(); self.chat.draft = " \n\u00a0\t"
        g.submit(self.chat, P1, "Copy", attached=True)
        self.wait.assert_not_called()
        self.assertEqual(self.chat.sent, [(FIRST, P1)])

    def test_true_draft_holds_repeatedly_until_owner_clears(self):
        self.prepare(); self.chat.draft = "owner draft"
        seen=[]
        def owner(_):
            seen.append(self.chat.draft)
            self.assertEqual(self.chat.sent, [])
            self.chat.editor.fill.assert_not_called()
            self.assertFalse(self.chat.is_closed())
            if len(seen)==2:
                self.chat.draft=""
        self.wait.side_effect=owner
        g.submit(self.chat,P1,"Copy",attached=True)
        self.assertEqual(seen,["owner draft","owner draft"])
        self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_conflicting_source_change_remains_held(self):
        self.prepare(); self.chat.draft="owner draft"
        calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.chat.source=SECOND; self.chat.draft=""
            else:
                self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested):
            g.submit(self.chat,P1,"Copy",attached=True)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.chat.sent,[])
        self.chat.editor.fill.assert_not_called()

    def test_manually_sent_during_draft_hold_never_resends(self):
        self.prepare(); self.chat.draft=P1
        calls=[]
        def owner(_):
            calls.append(1)
            if len(calls)==1:
                self.chat.add(P1,"Garden"); self.chat.draft=""; self.chat.attached=0
            else:
                self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested):
            g.submit(self.chat,P1,"Copy",attached=True)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.chat.sent,[])

    def test_verification_after_hold_stops_without_dispatch(self):
        self.prepare(); self.chat.draft="Draft"
        self.wait.side_effect=lambda _: setattr(self.chat,"alert","Unusual activity detected")
        with self.assertRaises(g.Paused):
            g.submit(self.chat,P1,"Copy",attached=True)
        self.assertEqual(self.chat.sent,[])

    def test_quota(self):
        self.prepare()
        self.chat.alert = 'You have reached your image limit'
        with self.assertRaises(g.QuotaExhausted):
            g.submit(self.chat, P1, 'Chép', attached=True)
        self.assertFalse(self.chat.sent)

    def test_verification(self):
        self.prepare()
        self.chat.alert = 'Verify you are human'
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P1, 'Chép', attached=True)
        self.assertFalse(self.chat.sent)

    def test_stop(self):
        self.prepare()
        self.stop.touch()
        with self.assertRaises(WorkerStopRequested):
            g.submit(self.chat, P1, 'Chép', attached=True)
        self.assertFalse(self.chat.sent)

    def test_bad_download_keeps_png(self):
        self.prepare()
        self.history()
        self.chat.add(P3, '', 'corrupt')
        self.out.mkdir(exist_ok=True)
        self.dest.write_bytes(png(FULL['old']))
        before = self.dest.read_bytes()
        with self.assertRaises(g.Paused):
            worker.download_gemini_image(self.chat, self.dest, 'corrupt')
        self.assertEqual(self.dest.read_bytes(), before)
        self.assertFalse(self.csv.exists())

    def test_observe_image_after_missing_translation(self):
        def after(p):
            if p == P2 and self.chat.source == FIRST:
                self.chat.add(P2, 'Khu vườn')
                self.chat.add(P3, '', 'one')
                return True
        self.chat.after = after
        self.verify_batch([P1, P2])

    def test_lost_confirmed_turn(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.rows.clear()
        self.wait.side_effect = EOFError()
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P2, 'Dịch')
        self.assertEqual(self.chat.sent, [(FIRST, P1)])
        self.wait.assert_called_once()

    def test_prior_receipt_hold_rechecks_until_exact_source_metadata(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"
        waits=[]
        def owner(_):
            waits.append(1)
            self.assertFalse(self.chat.is_closed())
            self.assertEqual(self.chat.sent,[(FIRST,P1)])
            if len(waits)==2:
                self.chat.rows[0]['alt']=FIRST
        self.wait.side_effect=owner
        g.submit(self.chat,P2,"Translate")
        self.assertEqual(waits,[1,1]); self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2)])

    def test_prior_receipt_owner_completed_next_steps_observed_no_send(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"
        def owner(_):
            self.chat.rows[0]['alt']=FIRST
            self.chat.add(P2,'Translation'); self.chat.add(P3,'','one')
        self.wait.side_effect=owner
        self.assertEqual(g.submit(self.chat,P2,"Translate"),'Translation')
        self.assertEqual(g.submit(self.chat,P3,"Image",image=True),'one')
        self.assertEqual(self.chat.sent,[(FIRST,P1)])
        self.wait.assert_called_once()

    def test_prior_receipt_appended_turn_disappears_no_auto_send(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"; waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.chat.rows[0]['alt']=FIRST; self.chat.add('foreign prompt','Other')
            elif len(waits)==2:
                self.chat.rows=self.chat.rows[:2]
            else: self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested): g.submit(self.chat,P2,"Translate")
        self.assertEqual(waits,[1,1,1]); self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_missing_chat_binding_never_inferred(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat._book_chat=None; waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1: self.chat._book_chat=self.chat.url
            else: self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested): g.submit(self.chat,P2,"Translate")
        self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_changed_response_remains_held(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"; waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.chat.rows[0]['alt']=FIRST; self.chat.rows[1]['text']='Changed response'
            else: self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested): g.submit(self.chat,P2,"Translate")
        self.assertEqual(waits,[1,1]); self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_changed_url_remains_held(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"; waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.chat.rows[0]['alt']=FIRST; self.chat.url=g.URL+'/different'
            else: self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested): g.submit(self.chat,P2,"Translate")
        self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_source_url_changed_same_name_remains_held(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"; waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.chat.rows[0]['alt']=FIRST; self.chat.rows[0]['src']='different-source-bytes'
            else: self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested): g.submit(self.chat,P2,"Translate")
        self.assertEqual(waits,[1,1]); self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_changed_attachment_remains_held(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"; waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==1:
                self.chat.rows[0]['alt']=FIRST; self.chat.attached=1
            else: self.stop.touch()
        self.wait.side_effect=owner
        with self.assertRaises(WorkerStopRequested): g.submit(self.chat,P2,"Translate")
        self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_refusal_after_review_blocks(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"
        def owner(_):
            self.chat.rows[0]['alt']=FIRST; self.chat.rows[1]['text']='I cannot comply'
        self.wait.side_effect=owner
        with self.assertRaises(g.Paused): g.submit(self.chat,P2,"Translate")
        self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_prior_receipt_security_after_review_blocks(self):
        self.prepare(); g.submit(self.chat,P1,"Copy",attached=True)
        self.chat.rows[0]['alt']="Image uploaded"
        self.wait.side_effect=lambda _: setattr(self.chat,'alert','Unusual activity detected')
        with self.assertRaises(g.Paused): g.submit(self.chat,P2,"Translate")
        self.assertEqual(self.chat.sent,[(FIRST,P1)])

    def test_changed_draft(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.draft = 'Nội dung khác'
        self.wait.side_effect = EOFError()
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P2, 'Dịch')
        self.assertEqual(self.chat.draft, 'Nội dung khác')
        self.assertEqual(self.chat.sent, [(FIRST, P1)])
        self.wait.assert_called_once()

    def test_new_attachment(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.attached = 1
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P2, 'Dịch')
        self.assertEqual(self.chat.sent, [(FIRST, P1)])

    def test_quota_inside_manual_response(self):
        self.prepare()
        self.intervene(lambda: (self.chat.add(P1, 'Garden'), self.chat.add(P2, 'You have reached your quota')))
        with self.assertRaises(g.QuotaExhausted):
            g.submit(self.chat, P1, 'Chép', attached=True)
        self.assertEqual(self.chat.sent, [(FIRST, P1)])

    def test_busy_after_continue(self):
        def busy():
            self.history()
            self.chat.busy = True
        self.blocked(busy)

    def test_changed_query_on_reload(self):
        self.prepare()
        self.history()
        self.chat.add(P3, '', 'one')
        self.chat.on_reload = lambda: self.chat.rows[2].update(text='Other')
        with self.assertRaises(g.Paused):
            g._saved_image(self.chat, self.chat.url, P3)

    def test_switched_chat_before_download(self):
        self.prepare()
        for prompt, stage in zip([P1, P2, P3], ['Chép', 'Dịch', 'Tạo ảnh']):
            src = g.submit(self.chat, prompt, stage, attached=prompt == P1, image=prompt == P3)
        self.chat.url = g.URL + '/other'
        self.out.mkdir(exist_ok=True)
        with self.assertRaises(g.Paused):
            worker.download_gemini_image(self.chat, self.dest, src)
        self.assertEqual(self.chat.saved, [])

    def _ready_download(self):
        self.prepare()
        for prompt, stage in zip([P1, P2, P3], ['Chép', 'Dịch', 'Tạo ảnh']):
            src = g.submit(self.chat, prompt, stage, attached=prompt == P1, image=prompt == P3)
        self.chat._automatic_batch = True
        self.out.mkdir(exist_ok=True)
        return src

    def _download_proof_fixture(self, original, rotated_same_content=True):
        # Mock only the already-rendered pixel observation boundary. The
        # candidate still pins the real local fingerprint and fake document.
        doc = MagicMock()
        doc.evaluate.return_value = True
        self.chat.evaluate_handle = MagicMock(return_value=doc)
        def observe(provider, page, url, email, manual, diagnostic=None):
            history = tuple((row['query'], row['text'], row.get('alt')) for row in page.rows)
            media = page.rows[-1]['images'][0]
            content = original if media == 'rotated' and rotated_same_content else media
            return {'history': history, 'source': page.rows[0]['src'], 'result': content}, history, media
        return doc, observe

    def test_download_changed_uri_positive_pixels_rebinds_once_without_send(self):
        src = self._ready_download()
        sent = list(self.chat.sent)
        doc, observe = self._download_proof_fixture(src)
        stale = MagicMock()
        calls = []
        def action(page, turn, target):
            calls.append(target.get_attribute('src'))
            if len(calls) == 1:
                self.chat.rows[-1]['images'] = ['rotated']
                return stale
            return self.chat.action(turn, target)
        def owner(_):
            self.assertEqual(self.wait.call_count, 1, "positive proof should resume after one Continue")
            self.assertFalse(self.chat.saved)
            self.assertEqual(self.chat.sent, sent)
            stale.click.assert_not_called()
            doc.dispose.assert_not_called()
        self.wait.side_effect = owner
        with patch('saved_result.observe', side_effect=observe), \
             patch.dict(FULL, {'rotated': FULL[src]}), \
             patch.object(g, '_full_size_action', side_effect=action):
            worker.download_gemini_image(self.chat, self.dest, src)
        self.wait.assert_called_once()
        stale.click.assert_not_called()
        self.assertEqual(calls, [src, 'rotated'])
        self.assertEqual(self.chat.saved, ['rotated'])
        self.assertEqual(self.chat.sent, sent)
        doc.dispose.assert_called_once()

    def test_download_changed_result_pixels_stays_held_no_stale_click(self):
        src = self._ready_download()
        doc, observe = self._download_proof_fixture(src, rotated_same_content=False)
        sent = list(self.chat.sent)
        stale = MagicMock()
        def action(page, turn, target):
            self.chat.rows[-1]['images'] = ['rotated']
            return stale
        waits = []
        def owner(_):
            waits.append(1)
            stale.click.assert_not_called()
            doc.dispose.assert_not_called()
            if len(waits) == 2:
                self.stop.touch()
        self.wait.side_effect = owner
        with patch('saved_result.observe', side_effect=observe), \
             patch.object(g, '_full_size_action', side_effect=action):
            with self.assertRaises(WorkerStopRequested):
                worker.download_gemini_image(self.chat, self.dest, src)
        self.assertEqual(len(waits), 2)
        self.assertEqual(self.chat.sent, sent)
        self.assertFalse(self.dest.exists())
        stale.click.assert_not_called()
        doc.dispose.assert_called_once()

    def test_download_no_original_pixel_proof_cannot_mint_after_hold(self):
        import saved_result
        src = self._ready_download()
        doc, observe = self._download_proof_fixture(src)
        stale = MagicMock()
        def action(page, turn, target):
            self.chat.rows[-1]['images'] = ['rotated']
            return stale
        waits=[]
        def owner(_):
            waits.append(1)
            if len(waits)==2:
                self.stop.touch()
        self.wait.side_effect=owner
        with patch('saved_result.observe', side_effect=saved_result.CanvasUnreadable()) as observation, \
             patch.object(g, '_full_size_action', side_effect=action):
            with self.assertRaises(WorkerStopRequested):
                worker.download_gemini_image(self.chat, self.dest, src)
        observation.assert_called_once()
        self.assertEqual(len(waits),2)
        self.assertFalse(self.dest.exists())
        stale.click.assert_not_called()

    def test_download_changed_document_or_local_file_stays_held(self):
        for change in ('document', 'local'):
            with self.subTest(change=change):
                self.stop.unlink(missing_ok=True)
                src=self._ready_download()
                doc, observe=self._download_proof_fixture(src)
                stale=MagicMock()
                def action(page,turn,target):
                    self.chat.rows[-1]['images']=['rotated']
                    return stale
                waits=[]
                def owner(_):
                    waits.append(1)
                    if len(waits)==1:
                        if change=='document': doc.evaluate.return_value=False
                        else: Path(self.chat._book_source_path).write_bytes(png((140,160)))
                    else: self.stop.touch()
                self.wait.side_effect=owner
                with patch('saved_result.observe',side_effect=observe), patch.object(g,'_full_size_action',side_effect=action):
                    with self.assertRaises(WorkerStopRequested):
                        worker.download_gemini_image(self.chat,self.dest,src)
                self.assertEqual(len(waits),2)
                self.assertFalse(self.dest.exists())
                stale.click.assert_not_called()

    def test_download_security_after_continue_is_hard_stop(self):
        src=self._ready_download()
        doc,observe=self._download_proof_fixture(src)
        stale=MagicMock()
        def action(page,turn,target):
            self.chat.rows[-1]['images']=['rotated']
            return stale
        self.wait.side_effect=lambda _: setattr(self.chat,'alert','Unusual activity detected')
        with patch('saved_result.observe',side_effect=observe),patch.object(g,'_full_size_action',side_effect=action):
            with self.assertRaisesRegex(g.Paused,'xác minh'):
                worker.download_gemini_image(self.chat,self.dest,src)
        self.wait.assert_called_once()
        stale.click.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_download_timeout_after_click_is_held_without_second_click(self):
        from contextlib import contextmanager
        src=self._ready_download()
        sent=list(self.chat.sent)
        action=MagicMock()
        @contextmanager
        def event(**kwargs):
            yield MagicMock()
            raise g.TimeoutError('download event unknown')
        waits=[]
        def owner(_):
            waits.append(1)
            action.click.assert_called_once()
            self.assertEqual(self.chat.sent,sent)
            if len(waits)==2: self.stop.touch()
        self.wait.side_effect=owner
        with patch.object(self.chat,'expect_download',side_effect=event),patch.object(g,'_full_size_action',return_value=action):
            with self.assertRaises(WorkerStopRequested):
                worker.download_gemini_image(self.chat,self.dest,src)
        self.assertEqual(len(waits),2)
        action.click.assert_called_once()
        self.assertFalse(self.dest.exists())



    def _viewport_download_case(self, scenario):
        from contextlib import contextmanager
        src=self._ready_download()
        self.chat.rows[0]["images"]=[self.chat.rows[0]["src"]]
        original_source=self.chat.rows[0]["src"]
        doc,observe=self._download_proof_fixture(src)
        held=False
        sent=list(self.chat.sent)
        action=MagicMock()

        def observed(provider,page,url,email,manual,diagnostic=None):
            if held and not page._book_render_turns and scenario!="stable":
                if diagnostic is not None:
                    diagnostic["phase"]="history"
                    diagnostic["history_detail"]={
                        "reason":"response_count_or_dom_order" if scenario=="count_changed" else "prompt_mismatch",
                        "prompt_dom_reason":"semantic_prompt_or_outside_text_mismatch",
                        "query_count":3,"response_count":2 if scenario=="count_changed" else 3,
                        "prompt_index":1}
                raise ValueError("offscreen fixture")
            evidence,identity,media=observe(provider,page,url,email,manual)
            if held and scenario=="history_changed":
                evidence["history"]=("changed",)
            return evidence,identity,media

        @contextmanager
        def event(**kwargs):
            e=MagicMock()
            e.value.page=self.chat
            e.value.url="blob:https://gemini.google.com/offline-full"
            def save(path):
                nonlocal held
                # Full-size artifact intentionally has different dimensions.
                Path(path).write_bytes(png((840,480)))
                self.chat.emit_download(e.value)
                held=True
                if scenario=="duplicate_event":
                    self.chat.emit_download(MagicMock())
                if scenario=="rotated":
                    self.chat.rows[-1]["images"]=["rotated"]
            e.value.save_as.side_effect=save
            yield e

        def source_pixels(_):
            return "different" if scenario=="source_changed" else original_source
        def owner(_):
            action.click.assert_called_once()
            self.assertEqual(self.chat.sent,sent)
            self.assertFalse(self.dest.exists())
            self.stop.touch()
        self.wait.side_effect=owner
        with patch('saved_result.observe',side_effect=observed), \
             patch('saved_result.pixels',side_effect=source_pixels), \
             patch.object(g,'_render_source_turn',return_value=scenario!="node_changed") as render, \
             patch.dict(FULL,{"rotated":FULL[src]}), \
             patch.object(self.chat,'expect_download',side_effect=event), \
             patch.object(g,'_full_size_action',return_value=action):
            if scenario in ("verified","stable"):
                worker.download_gemini_image(self.chat,self.dest,src)
                self.assertTrue(self.dest.exists())
                self.assertEqual(self.chat._download_recovered,scenario=="verified")
                with Image.open(self.dest) as im:
                    self.assertEqual(im.size,(840,480))
                self.wait.assert_not_called()
            else:
                with self.assertRaises(WorkerStopRequested):
                    worker.download_gemini_image(self.chat,self.dest,src)
                self.assertFalse(self.dest.exists())
                self.wait.assert_called_once()
            if scenario in ("stable","duplicate_event","count_changed","rotated"):
                render.assert_not_called()
            else:
                render.assert_called_once()
        action.click.assert_called_once()
        self.assertEqual(self.chat.sent,sent)
        self.assertFalse(self.chat._book_render_turns)
        self.assertFalse(self.chat.download_listeners)

    def test_viewport_exact_history_same_uri_full_resolution_accepts_one_event(self):
        self._viewport_download_case("verified")

    def test_viewport_stable_uri_old_full_resolution_route_unchanged(self):
        self._viewport_download_case("stable")

    def test_viewport_removed_or_added_turn_stays_held(self):
        self._viewport_download_case("count_changed")

    def test_viewport_changed_history_stays_held(self):
        self._viewport_download_case("history_changed")

    def test_viewport_changed_source_stays_held(self):
        self._viewport_download_case("source_changed")

    def test_viewport_invalid_node_scan_stays_held(self):
        self._viewport_download_case("node_changed")

    def test_viewport_rotated_uri_different_dimensions_stays_held(self):
        self._viewport_download_case("rotated")

    def test_viewport_multiple_download_events_stays_held(self):
        self._viewport_download_case("duplicate_event")

    def test_completed_download_rotated_uri_exact_receipt_auto_publishes_once(self):
        self._completed_download_rotation("verified")

    def test_completed_download_rotated_uri_different_pixels_stays_held(self):
        self._completed_download_rotation("different_pixels")

    def test_completed_download_rotated_uri_different_dimensions_stays_held(self):
        self._completed_download_rotation("different_dimensions")

    def test_completed_download_rotated_uri_changed_history_stays_held(self):
        self._completed_download_rotation("history")

    def test_completed_download_rotated_uri_changed_source_stays_held(self):
        self._completed_download_rotation("source")

    def test_completed_download_rotated_uri_other_page_event_stays_held(self):
        self._completed_download_rotation("other_page")

    def test_completed_download_rotated_uri_multiple_events_stays_held(self):
        self._completed_download_rotation("multiple")

    def test_completed_download_rotated_uri_changed_receipt_url_stays_held(self):
        self._completed_download_rotation("changed_url")

    def test_completed_download_rotated_uri_without_original_pixel_proof_stays_held(self):
        self._completed_download_rotation("no_proof")

    def test_completed_download_rotated_uri_after_continue_verifies_same_receipt(self):
        self._completed_download_rotation("continue")

    def test_stable_download_optional_dimensions_missing_retains_old_proof(self):
        src=self._ready_download()
        _,observe=self._download_proof_fixture(src)
        with patch('saved_result.observe',side_effect=observe), \
             patch.object(g,'_result_dimensions',return_value=None):
            worker.download_gemini_image(self.chat,self.dest,src)
        self.assertTrue(self.dest.exists())
        self.assertFalse(self.chat._download_recovered)
        self.wait.assert_not_called()

    def _completed_download_rotation(self, scenario):
        from contextlib import contextmanager
        src = self._ready_download()
        sent = list(self.chat.sent)
        doc, observe = self._download_proof_fixture(src)
        def observed(provider,page,url,email,manual,diagnostic=None):
            if scenario=="no_proof":
                import saved_result
                raise saved_result.CanvasUnreadable()
            evidence,history,media=observe(provider,page,url,email,manual)
            evidence["result"]=hashlib.sha256(Image.new("RGBA",FULL[src],(25,66,173,255)).tobytes()).hexdigest()
            if scenario=="continue" and media=="rotated" and not self.wait.call_count:
                raise ValueError("temporary observation unavailable")
            return evidence,history,media
        action = MagicMock()
        @contextmanager
        def event(**kwargs):
            e=MagicMock()
            e.value.page = self.chat if scenario!="other_page" else object()
            e.value.url = "blob:https://gemini.google.com/offline"
            def save(path):
                image = Image.new("RGB", FULL[src] if scenario!="different_dimensions" else (124,192),
                                  "red" if scenario=="different_pixels" else (25,66,173))
                image.save(path,format="PNG")
                self.chat.emit_download(e.value)
                if scenario=="multiple":
                    self.chat.emit_download(MagicMock())
                if scenario=="changed_url":
                    e.value.url = "blob:https://gemini.google.com/other"
                self.chat.rows[-1]["images"]=["rotated"]
                if scenario=="history":
                    self.chat.rows[1]["text"]="Changed transcription"
                if scenario=="source":
                    Path(self.chat._book_source_path).write_bytes(png((140,160)))
            e.value.save_as.side_effect=save
            yield e
        def owner(_):
            self.assertFalse(self.dest.exists())
            action.click.assert_called_once()
            self.assertEqual(self.chat.sent,sent)
            if scenario!="continue":
                self.stop.touch()
        self.wait.side_effect=owner
        with patch('saved_result.observe',side_effect=observed), \
             patch.dict(FULL,{"rotated":FULL[src]}), \
             patch.object(self.chat,'expect_download',side_effect=event), \
             patch.object(g,'_full_size_action',return_value=action):
            if scenario in ("verified","continue"):
                worker.download_gemini_image(self.chat,self.dest,src)
                self.assertTrue(self.chat._download_recovered)
                self.assertTrue(self.dest.exists())
                if scenario=="continue":
                    self.wait.assert_called_once()
                else:
                    self.wait.assert_not_called()
            else:
                with self.assertRaises(WorkerStopRequested):
                    worker.download_gemini_image(self.chat,self.dest,src)
                self.assertFalse(self.dest.exists())
                self.wait.assert_called_once()
        action.click.assert_called_once()
        self.assertEqual(self.chat.sent,sent)
        self.assertFalse(self.chat.download_listeners)
        doc.dispose.assert_called_once()


    def test_completed_download_fixed_canvas_exclusive_worker_publication(self):
        self._completed_download_fixed_canvas(False)

    def test_completed_download_fixed_canvas_competing_canonical_preserved(self):
        self._completed_download_fixed_canvas(True)

    def _completed_download_fixed_canvas(self, competing):
        import fixed_canvas as fc
        from contextlib import contextmanager
        self.out.mkdir(exist_ok=True)
        plan=fc.FixedCanvas(self.out,(120,150))
        doc, observe=self._download_proof_fixture("one")
        def observed(provider,page,url,email,manual,diagnostic=None):
            evidence,history,media=observe(provider,page,url,email,manual)
            source_media="one" if media=="rotated" else media
            evidence["result"]=hashlib.sha256(Image.new("RGBA",FULL[source_media],(25,66,173,255)).tobytes()).hexdigest()
            return evidence,history,media
        clicks=[]
        def action(page,turn,target):
            return MagicMock(click=lambda **kw: clicks.append(page.source))
        owner_bytes=[]
        @contextmanager
        def event(**kwargs):
            e=MagicMock()
            e.value.page=self.chat
            e.value.url="blob:https://gemini.google.com/offline"
            def save(path):
                media="one" if self.chat.source==FIRST else "two"
                Path(path).write_bytes(png(FULL[media]))
                self.chat.emit_download(e.value)
                if media=="one":
                    self.chat.rows[-1]["images"]=["rotated"]
                    if competing:
                        Image.new("RGB",plan.size,"red").save(self.dest,"PNG",dpi=(300,300))
                        owner_bytes.append(self.dest.read_bytes())
            e.value.save_as.side_effect=save
            yield e
        with fc.scope(plan), patch('saved_result.observe',side_effect=observed), \
             patch.dict(FULL,{"rotated":FULL["one"]}), \
             patch.object(self.chat,'expect_download',side_effect=event), \
             patch.object(g,'_full_size_action',side_effect=action), \
             patch.object(plan,'publish',wraps=plan.publish) as publish:
            result=worker.main()
            if competing:
                self.assertEqual(result,1)
                self.assertEqual(self.dest.read_bytes(),owner_bytes[0])
                self.assertEqual(clicks,[FIRST])
                self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
                self.assertEqual(plan.raw_path(self.dest).read_bytes(),png(FULL["one"]))
                with self.csv.open(encoding="utf-8-sig") as stream:
                    self.assertEqual(list(csv.DictReader(stream)),[])
                self.assertEqual([c.kwargs.get('replace',True) for c in publish.call_args_list],[False])
            else:
                self.assertEqual(result,0)
                self.assertEqual(clicks,[FIRST,SECOND])
                self.assertEqual(self.chat.sent,[(name,prompt) for name in (FIRST,SECOND) for prompt in (P1,P2,P3)])
                self.assertEqual([c.kwargs.get('replace',True) for c in publish.call_args_list],[False,True])
                for i in (1,2):
                    plan.require_final(self.out/f'{i:05d}_{i:05d}VN.png',decode=True)
        self.wait.assert_not_called()
        plan.require_final(self.dest,decode=True)
        self.assertFalse(self.chat.download_listeners)

    def test_download_result_changes_after_event_never_reclicks_or_publishes(self):
        from contextlib import contextmanager
        src=self._ready_download()
        doc,observe=self._download_proof_fixture(src,rotated_same_content=False)
        action=MagicMock()
        @contextmanager
        def event(**kwargs):
            e=MagicMock()
            def save(path):
                Path(path).write_bytes(png(FULL[src]))
                self.chat.rows[-1]['images']=['two']
            e.value.save_as.side_effect=save
            yield e
        waits=[]
        def owner(_):
            waits.append(1)
            self.assertFalse(self.dest.exists())
            action.click.assert_called_once()
            if len(waits)==2: self.stop.touch()
        self.wait.side_effect=owner
        with patch('saved_result.observe',side_effect=observe),patch.object(self.chat,'expect_download',side_effect=event),patch.object(g,'_full_size_action',return_value=action):
            with self.assertRaises(WorkerStopRequested):
                worker.download_gemini_image(self.chat,self.dest,src)
        self.assertEqual(len(waits),2)
        action.click.assert_called_once()
        self.assertFalse(self.dest.exists())

    def test_download_recovery_never_overwrites_owner_saved_destination(self):
        src=self._ready_download()
        doc,observe=self._download_proof_fixture(src)
        stale=MagicMock()
        calls=[]
        def action(page,turn,target):
            calls.append(1)
            if len(calls)==1:
                page.rows[-1]['images']=['two']
                return stale
            return page.action(turn,target)
        saved=png((120,150))
        def owner(_):
            self.chat.rows[-1]['images']=[src]
            self.dest.write_bytes(saved)
        self.wait.side_effect=owner
        with patch('saved_result.observe',side_effect=observe),patch.object(g,'_full_size_action',side_effect=action):
            with self.assertRaises(g.Paused):
                worker.download_gemini_image(self.chat,self.dest,src)
        self.wait.assert_called_once()
        self.assertEqual(self.dest.read_bytes(),saved)
        stale.click.assert_not_called()

    def test_recovered_worker_protects_fixed_canvas_canonical_saved_during_continue(self):
        import fixed_canvas as fc
        self.out.mkdir(exist_ok=True)
        plan=fc.FixedCanvas(self.out,(120,150))
        _,observe=self._download_proof_fixture('one')
        stale=MagicMock()
        click=MagicMock(side_effect=lambda **kw:setattr(self.chat,'selected','one'))
        calls=[]
        def action(page,turn,target):
            calls.append(target.get_attribute('src'))
            if len(calls)==1:
                page.rows[-1]['images']=['two']
                return stale
            return MagicMock(click=click)
        saved=[]
        def owner(_):
            self.assertEqual(self.wait.call_count,1)
            close.assert_not_called()
            stale.click.assert_not_called()
            self.assertFalse(self.chat.saved)
            self.chat.rows[-1]['images']=['one']
            Image.new('RGB',plan.size,'red').save(self.dest,'PNG',dpi=(300,300))
            saved.append(self.dest.read_bytes())
        self.wait.side_effect=owner
        with fc.scope(plan), patch('saved_result.observe',side_effect=observe), \
             patch.object(g,'_full_size_action',side_effect=action), \
             patch.object(worker,'close_browser_context') as close:
            result=worker.main()
        self.assertEqual(result,1)
        self.assertEqual(self.result.call_args.args[0]['job']['state'],'stopped')
        self.assertIn('giữ ảnh tải gốc',self.result.call_args.args[0]['stop_reason'])
        self.assertEqual(self.dest.read_bytes(),saved[0])
        plan.require_final(self.dest,decode=True)
        raw=plan.raw_path(self.dest)
        self.assertEqual(raw.read_bytes(),png(FULL['one']))
        click.assert_called_once()
        stale.click.assert_not_called()
        self.assertEqual(self.chat.saved,['one'])
        self.assertEqual(self.chat.sent,[(FIRST,P1),(FIRST,P2),(FIRST,P3)])
        with self.csv.open(encoding="utf-8-sig") as stream:
            self.assertEqual(list(csv.DictReader(stream)),[]) # no worker success for owner's file
        close.assert_called_once()

    def test_recovered_worker_fixed_canvas_absent_publishes_and_next_page_normal(self):
        import fixed_canvas as fc
        self.out.mkdir(exist_ok=True)
        plan=fc.FixedCanvas(self.out,(120,150))
        _,observe=self._download_proof_fixture('one')
        stale=MagicMock()
        calls=[]
        def action(page,turn,target):
            calls.append(page.source)
            if len(calls)==1:
                page.rows[-1]['images']=['two']
                return stale
            return page.action(turn,target)
        def owner(_):
            self.assertEqual(self.wait.call_count,1)
            self.chat.rows[-1]['images']=['one']
        self.wait.side_effect=owner
        with fc.scope(plan), patch('saved_result.observe',side_effect=observe), \
             patch.object(g,'_full_size_action',side_effect=action), \
             patch.object(plan,'publish',wraps=plan.publish) as publish:
            self.assertEqual(worker.main(),0)
            self.assertEqual([c.kwargs.get('replace',True) for c in publish.call_args_list],[False,True])
        self.assertEqual(self.chat.saved,['one','two'])
        self.assertEqual(self.chat.sent,[(name,prompt) for name in (FIRST,SECOND) for prompt in (P1,P2,P3)])
        for i in (1,2):
            plan.require_final(self.out/f'{i:05d}_{i:05d}VN.png',decode=True)
        stale.click.assert_not_called()
        self.wait.assert_called_once()

    def test_worker_does_not_close_browser_during_changed_result_hold(self):
        self.chat.evaluate_handle=MagicMock(return_value=MagicMock())
        self.chat.evaluate_handle.return_value.evaluate.return_value=True
        _,observe=self._download_proof_fixture('one')
        stale=MagicMock()
        calls=[]
        def action(page,turn,target):
            if page.source==FIRST and not calls:
                calls.append(1)
                page.rows[-1]['images']=['two']
                return stale
            return page.action(turn,target)
        def owner(_):
            self.assertEqual(self.wait.call_count, 1, "positive proof should resume after one Continue")
            close.assert_not_called()
            stale.click.assert_not_called()
            self.assertFalse(self.chat.saved)
            self.chat.rows[-1]['images']=['one']
        self.wait.side_effect=owner
        with patch('saved_result.observe',side_effect=observe), \
             patch.object(g,'_full_size_action',side_effect=action), \
             patch.object(worker,'close_browser_context') as close:
            self.verify_batch([P1,P2,P3])
        stale.click.assert_not_called()
        self.wait.assert_called_once()
        close.assert_called_once()

    def test_late_image_from_other_query(self):
        self.prepare()
        self.history()
        self.chat.add(P3, '', 'one')
        self.chat.on_reload = lambda: self.chat.add('other', '', 'old')
        with self.assertRaises(g.Paused):
            g._saved_image(self.chat, self.chat.url, P3)

    def test_copy_retry_is_ambiguous(self):
        self.blocked(lambda: (self.chat.add(P1, 'Garden'), self.history(), self.chat.add(P3, '', 'one')))

    def test_altered_translation(self):
        self.prepare()
        g.submit(self.chat, P1, 'Chép', attached=True)
        self.chat.add('không ' + P2, 'Khu vườn')
        self.wait.side_effect = EOFError()
        with self.assertRaises(g.Paused):
            g.submit(self.chat, P3, 'Tạo ảnh', image=True)
        self.assertEqual(self.chat.sent, [(FIRST, P1)])
        self.wait.assert_called_once()

    def test_user_edit_after_text_only(self):
        # Editing the already submitted P3 is not the same existing result.
        self._auto_text_only_stays_held("edited_prompt")

    def test_new_query_after_text_only(self):
        # A fourth query is not the original P3 and must not be adopted.
        self._auto_text_only_stays_held("extra_query")

    def test_manually_edited_prompt_before_poll(self):
        def after(prompt):
            if self.chat.source == FIRST and prompt == P3:
                self.chat.add(P3 + '.', '', 'one')
                return True
        self.chat.after = after
        self.verify_batch([P1, P2, P3])

    def test_changed_source_before_download(self):
        self.prepare()
        for prompt, stage in zip([P1, P2, P3], ['Chép', 'Dịch', 'Tạo ảnh']):
            src = g.submit(self.chat, prompt, stage, attached=prompt == P1, image=prompt == P3)
        self.chat.rows[0]['alt'] = SECOND
        self.out.mkdir(exist_ok=True)
        with self.assertRaises(g.Paused):
            worker.download_gemini_image(self.chat, self.dest, src)
        self.assertEqual(self.chat.saved, [])

    def test_quota_after_manual_image(self):
        self.prepare()
        self.intervene(lambda: (self.history(), self.chat.add(P3, 'You have reached your image limit')))
        with self.assertRaises(g.QuotaExhausted):
            g.submit(self.chat, P1, 'Chép', attached=True)
        self.assertFalse(self.chat.saved)
        self.assertEqual(self.chat.sent, [(FIRST, P1)])

    def test_pending_image_does_not_resend(self):
        def pending():
            self.history()
            self.chat.add(P3)
        self.blocked(pending)
