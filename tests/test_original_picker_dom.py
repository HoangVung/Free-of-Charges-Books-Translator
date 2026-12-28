"""Fully intercepted Chromium regression for a nameless, resized attachment."""
import unittest
from unittest.mock import patch

import gemini_web as g
import test_blob_proof_dom as blob
from test_fresh_chain_dom import NAMED

ANON = NAMED.replace('item.dataset.fileId="fixture-id"; item.title=file.name;', '').replace(
    'im.dataset.fileId=item.dataset.fileId;', 'im.alt="Hình ảnh do bạn tải lên";')


class Original(unittest.TestCase):
    setUpClass = classmethod(blob.Blob.setUpClass.__func__)
    enter = blob.Blob.enter
    fixture = blob.Blob.fixture

    def start(self, script=ANON):
        blob.Blob.start(self, script)

    def run_one(self, mode):
        with patch.object(g.blob_proof, '_match', side_effect=AssertionError('compared preview')), \
                patch.object(g,'_verified_local_preview',side_effect=AssertionError('fetched preview')):
            blob.Blob.worker(self, mode)
        self.assertEqual(self.p._book_upload_proof_status, 'original_file_attached')
        self.assertIsNone(getattr(self.p, "_picker_watch", None))

    def test_legacy_row_cleared_file_input(self):
        script = ANON.replace("list.setAttribute('aria-label','Tệp đính kèm');",
                              "item.setAttribute('role','listitem');photo.value='';")
        self.start(script)
        with patch.object(g, '_verified_local_preview', side_effect=AssertionError('preview read')):
            g.prepare_image(self.p, self.f.source)
        self.assertEqual(self.p._book_upload_proof_status, 'original_file_attached')

    def test_blank_start(self):
        self.run_one('main')

    def test_force(self):
        self.run_one('force')

    def test_replaced_row_before_dispatch(self):
        self.start()
        g.prepare_image(self.p, self.f.source)
        self.assertEqual(self.p._book_upload_proof_status, 'original_file_attached')
        self.p.locator('li').evaluate("li=>li.replaceWith(li.cloneNode(true))")
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=6)
        self.assertEqual(self.p.evaluate('sent'), [])

    def test_interleaved_drop(self):
        self.start(ANON.replace("photo.after(list);", "photo.after(list);photo.dispatchEvent(new Event('drop',{bubbles:true}));"))
        g.prepare_image(self.p, self.f.source)
        self.assertIsNone(self.p._book_upload_proof)

    def test_wrong_label(self):
        self.start(ANON.replace("list.append(item);", "item.title='20_020.jpg';list.append(item);"))
        g.prepare_image(self.p, self.f.source)
        self.assertIsNone(self.p._book_upload_proof)

    def test_changed_after_transcription(self):
        self.start()
        g.prepare_image(self.p, self.f.source)
        g.submit(self.p,g._STEPS[0],'copy',attached=True,stable=.05,timeout=6)
        self.assertTrue(g._history(self.p))
        self.p.locator("user-query img").evaluate('im=>im.src=URL.createObjectURL(photo.files[0])')
        with self.assertRaises(g.Paused):
            g.submit(self.p,g._STEPS[1],'translate',stable=.05,timeout=6)
        self.assertEqual(self.p.evaluate('sent'), [g._STEPS[0]])
