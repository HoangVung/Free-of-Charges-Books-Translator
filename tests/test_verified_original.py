import os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch,Mock

from playwright.sync_api import sync_playwright, Error as PlaywrightError
from PIL import Image

from books3_upload_receipt import UploadReceipt
import run_chatgpt_batch_books34 as worker

class VerifySource(unittest.TestCase):
    def test_original_bytes(self):
        with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
            try:
                b = pw.chromium.launch(executable_path=os.environ.get('BATCH_TEST_BROWSER'), headless=True)
            except PlaywrightError as exc:
                if os.environ.get("BATCH_TEST_BROWSER"):
                    raise
                self.skipTest(str(exc))
            p=b.new_page()
            origin = 'https://fixture.invalid/'
            p.route('**/*', lambda r: r.fulfill(status=200, content_type="text/html", body="<title>Local test</title>") if r.request.url == origin else r.abort())
            p.goto(origin)
            p.set_content('<input type=file>')
            f=Path(d)/'sample.jpg'
            Image.linear_gradient("L").resize((730,910)).save(f,quality=97)
            other=Path(d)/'copy'/f.name
            other.parent.mkdir()
            other.write_bytes(f.read_bytes().replace(b'JFIF',b'JFIf',1))
            for src in (f,other):
                p.set_content('<input type=file>')
                receipt=UploadReceipt(p,f)
                p.locator('input').set_input_files(src)
                self.assertEqual(receipt._same_source(),src==f)
                receipt.close()
            b.close()
    def test_final_poll(self):
        with patch.object(worker,'wait_if_cloudflare'),patch.object(worker.composer,'get_upload_quota_evidence',return_value=None),patch.object(worker,'sleep'),patch.object(worker.time,'monotonic',side_effect=[0,0,1]),patch.object(worker.composer,'inspect',side_effect=[dict(preview_count=1,attachment_count=0,upload_error=False,reason='ready',attachment_state='unconfirmed'),dict(preview_count=1,attachment_count=1,upload_error=False,reason='ready',attachment_state='ready')]):
            self.assertTrue(worker.wait_upload_attached(Mock(),timeout=1))
    def test_still_aborted(self):
        p=Mock()
        p._book3_receipt=Mock(awaiting_readback=True,failed=False)
        with patch.object(worker,'wait_if_cloudflare'),patch.object(worker.composer,'get_upload_quota_evidence',return_value=None),patch.object(worker.composer,'diagnostic'),patch.object(worker.composer,'inspect',return_value=dict(preview_count=1,attachment_count=0,upload_error=False,reason='ready',attachment_state='unconfirmed')):
            with self.assertRaisesRegex(worker.composer.AttachmentUnconfirmed,"Chưa gửi lệnh"):
                worker.wait_upload_attached(p,timeout=0)
