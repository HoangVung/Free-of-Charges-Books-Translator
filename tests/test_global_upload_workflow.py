"""Slot-independent upload evidence and canonical worker regression tests, offline."""
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import books34_composer as composer
import run_chatgpt_batch as worker


class GlobalUploadTests(unittest.TestCase):
    def test_receipt_is_installed_for_every_slot_and_replaces_stale_receipt(self):
        for slot in ("book-1", "book-2", "book-3", "book-4", "local"):
            with self.subTest(slot=slot), patch.dict(os.environ, {"BATCH_BOOK_ID": slot}):
                page = Mock()
                previous = Mock()
                page._book3_receipt = previous
                receipt = Mock()
                state = {"reason": "ready", "preview_count": 0, "uploading": False, "upload_error": False}
                with patch("books3_upload_receipt.UploadReceipt", return_value=receipt) as factory, \
                    patch.object(composer, "inspect", return_value=state), \
                    patch.object(composer, "_raise_upload_quota"), \
                    patch.object(composer, "_try_upload_input", return_value=True) as upload:
                    composer.upload(page, Path("exact.png"))
                previous.close.assert_called_once()
                factory.assert_called_once_with(page, Path("exact.png"), diagnostic_directory=None)
                self.assertIs(page._book3_receipt, receipt)
                upload.assert_called_once_with(page, Path("exact.png"))

    def test_both_workers_write_receipts_to_current_book_output(self):
        import run_chatgpt_batch_books34 as specialized
        for slot in ("book-1", "book-2", "book-3", "book-4"):
            current = worker if slot in ("book-1", "book-2") else specialized
            with self.subTest(slot=slot), patch.dict(os.environ, {"BATCH_BOOK_ID": slot}), \
                 patch.object(current, "DOWNLOAD_FOLDER", f"output-{slot}"), \
                 patch.object(current, "wait_if_cloudflare"), \
                 patch.object(composer, "upload") as upload:
                page = Mock()
                current.upload_image(page, Path("exact.png"), service="chatgpt")
                upload.assert_called_once_with(page, Path("exact.png"), diagnostic_directory=f"output-{slot}")

    def test_receipt_does_not_trust_thumbnail_and_proof_remains_per_page(self):
        state = dict(reason="ready", preview_count=1, attachment_count=1,
                     attachment_state="unconfirmed", attachment_evidence=["unconfirmed"])
        for slot in ("book-1", "book-2", "book-3", "book-4"):
            with self.subTest(slot=slot), patch.dict(os.environ, {"BATCH_BOOK_ID": slot}):
                a, b = Mock(), Mock()
                a.evaluate.return_value = dict(state); b.evaluate.return_value = dict(state)
                a._book3_receipt = Mock(failed=False, awaiting_readback=False)
                a._book3_receipt.verify.return_value = True
                b._book3_receipt = Mock(failed=False, awaiting_readback=False)
                b._book3_receipt.verify.return_value = False
                self.assertEqual(composer.inspect(a)["attachment_state"], "ready")
                self.assertEqual(composer.inspect(b)["attachment_state"], "unconfirmed")
                a.evaluate.return_value = dict(state, attachment_state="ready")
                a._book3_receipt.verify.return_value = False
                a._book3_receipt.failed = True
                self.assertEqual(composer.inspect(a)["attachment_state"], "unconfirmed")
                a._book3_receipt.failed = False
                a._book3_receipt.awaiting_readback = True
                self.assertEqual(composer.inspect(a)["attachment_state"], "unconfirmed")

    def test_receipt_pending_or_failed_must_not_auto_reupload_missing_preview(self):
        for slot in ("book-1", "book-2", "book-3", "book-4"):
            for field in ("pending", "failed", "started", "awaiting_readback"):
                with self.subTest(slot=slot, field=field), patch.dict(os.environ, {"BATCH_BOOK_ID": slot}):
                    page=Mock(); receipt=Mock(awaiting_readback=False, failed=False, selected=False, started=False, pending=[])
                    setattr(receipt, field, True)
                    page._book3_receipt=receipt
                    state=dict(reason="ready", preview_count=0, attachment_count=0,
                               upload_error=False, uploading=False, composer_found=True)
                    with patch.object(worker, "SERVICE", "chatgpt"), \
                        patch.object(worker, "wait_if_cloudflare"), \
                        patch.object(composer, "get_upload_quota_evidence", return_value=""), \
                        patch.object(composer, "inspect", return_value=state), \
                        patch.object(composer, "diagnostic"):
                        with self.assertRaises(composer.AttachmentUnconfirmed) as exc:
                            worker.wait_upload_attached(page, timeout=0)
                    self.assertNotIsInstance(exc.exception, composer.MissingPreview)

    def test_gemini_keeps_provider_upload_and_wait(self):
        for slot in ("book-1", "book-2", "book-3", "book-4"):
            with self.subTest(slot=slot), patch.dict(os.environ, {"BATCH_BOOK_ID": slot}), \
                patch.object(worker, "SERVICE", "gemini"), \
                patch.object(worker.gemini_web, "upload", return_value="ok") as send, \
                patch.object(worker.gemini_web, "wait_attached", return_value="ready") as wait, \
                patch.object(composer, "upload") as chatgpt_upload:
                page=Mock()
                self.assertEqual(worker.upload_image(page, "a.jpg"), "ok")
                self.assertEqual(worker.wait_upload_attached(page, 1), "ready")
                send.assert_called_once_with(page, "a.jpg")
                wait.assert_called_once_with(page, 1)
                chatgpt_upload.assert_not_called()
