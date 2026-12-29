import hashlib
import json
import unittest
import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from books3_upload_receipt import UploadReceipt


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.page = Mock()
        control = patch("books34_composer.send_ready",return_value=True)
        self.send = control.start()
        self.addCleanup(control.stop)
        self.page.evaluate.return_value = True
        self.page.evaluate_handle.return_value.evaluate.return_value = True
        path = Mock()
        path.stem = "sample"
        path.name = "sample.jpg"
        path.stat.return_value.st_size = 456
        path.read_bytes.return_value = bytes(456)
        self.page.evaluate_handle.return_value.evaluate.side_effect = (
            lambda script,*args: hashlib.sha256(bytes(456)).hexdigest()
            if 'crypto.subtle.digest' in script else True)
        self.r = UploadReceipt(self.page, path)

    def emit(self, suffix, payload, result, ok=True):
        req = Mock(method="POST", url="https://chatgpt.com/backend-api/files" + suffix,
                   frame=self.page.main_frame, post_data_json=payload, failure=None)
        res = req.response.return_value
        res.ok = ok
        res.json.return_value = result
        res.body.return_value = ("data: " + json.dumps(result)).encode()
        self.r._finished(req)

    def start(self, size=456):
        self.emit("", dict(file_name="sample.jpg", file_size=size), dict(file_id="file-1"))

    def finish(self, identifier="file-1", status="success", ok=True):
        self.emit("/process_upload_stream", dict(files=[dict(id=identifier)]), dict(status=status), ok)

    def ready(self, count=1, reason="ready", state="unconfirmed"):
        return self.r.verify("", dict(preview_count=count, reason=reason, attachment_state=state))

    def test_preview_then_complete(self):
        self.assertFalse(self.ready())
        self.start()
        self.assertFalse(self.ready())
        self.finish()
        self.assertTrue(self.ready())
        self.assertFalse(self.ready(count=2))
        self.assertFalse(self.ready(reason="uploading"))
        self.assertFalse(self.ready(state="failed"))
        self.page.evaluate.return_value = False
        self.assertFalse(self.ready())

    def test_wrong_file(self):
        self.start(123)
        self.finish()
        self.assertFalse(self.ready())

    def test_wrong_id(self):
        self.start()
        self.finish("file-other")
        self.assertFalse(self.ready())

    def test_pending(self):
        self.start()
        self.finish(status="pending")
        self.assertFalse(self.ready())

    def test_failed(self):
        self.start()
        self.finish(ok=False)
        self.assertFalse(self.ready())

    def test_duplicate(self):
        self.start()
        self.start()
        self.finish()
        self.assertFalse(self.ready())

    def test_converted_image(self):
        self.stored_image("sample.jpeg",789)
        self.emit("/process_upload_stream",dict(file_id="file-1",file_name="sample.jpeg"),dict(status="success"))
        self.assertTrue(self.ready())
        self.r.selection.evaluate.side_effect=None
        self.r.selection.evaluate.return_value=False
        self.assertFalse(self.ready())

    def streamed(self, size, length=None, failure=None):
        url = "https://files.oaiusercontent.com/file-1"
        self.emit("",dict(file_name="sample.jpeg",file_size=789),dict(file_id="file-1",upload_url=url))
        put = Mock(method="PUT",url=url,frame=self.page.main_frame,failure=None)
        put.response.return_value.status=201
        put.sizes.return_value={"requestBodySize":size}
        put.header_value.return_value=length
        self.r._finished(put)
        self.emit("/process_upload_stream",dict(file_id="file-1",file_name="sample.jpeg"),{})
        res = self.r.pending[-1][1].response.return_value
        self.r.pending[-1][1].failure=failure
        res.body.side_effect=RuntimeError()
        res.status=200
        return self.ready()

    def test_streamed(self):
        self.assertTrue(self.streamed(789))
        self.assertFalse(self.ready(reason="uploading"))
        self.send.return_value=False
        self.assertFalse(self.ready())

    def test_short_write(self):
        self.assertFalse(self.streamed(788))

    def test_blob(self):
        self.assertTrue(self.streamed(0,"789"))

    def test_short_blob(self):
        self.assertFalse(self.streamed(0,"788"))

    def test_broken_stream(self):
        self.assertFalse(self.streamed(789,failure="interrupted"))

    def test_aborted_after_storage(self):
        self.assertFalse(self.streamed(789,failure="net::ERR_ABORTED"))
        self.assertTrue(self.r.shape["aborted"])
        self.assertEqual(self.r.shape["phase"], "final")

    def readback(self, status, file_id="file-1"):
        self.emit("", dict(file_name="sample.jpg",file_size=456),dict(file_id="file-1",upload_url="https://files.oaiusercontent.com/file-1"))
        put=Mock(method="PUT",frame=self.page.main_frame,url="https://files.oaiusercontent.com/file-1",failure=None)
        put.response.return_value.status=201
        put.sizes.return_value={"requestBodySize":456}
        self.r._finished(put)
        req=Mock(method="GET",frame=self.page.main_frame,url="https://chatgpt.com/backend-api/files/file-1",failure=None)
        req.response.return_value.status=200
        req.response.return_value.json.return_value=dict(file_id=file_id,file_name="sample.jpg",file_size=456,status=status)
        self.r._finished(req)
        return self.ready()

    def test_readback(self):
        self.assertTrue(self.readback("ready"))

    def test_readback_pending(self):
        self.assertFalse(self.readback("processing"))

    def test_readback_other_id(self):
        self.assertFalse(self.readback("ready","file-2"))

    def followup_read(self, status="ready", name="sample.jpeg", size=789, identifier="file-1", http=200):
        req=Mock(method="GET",frame=self.page.main_frame,url="https://chatgpt.com/backend-api/files/file-1",failure=None)
        req.response.return_value.status=http
        req.response.return_value.json.return_value=dict(file_id=identifier,file_name=name,file_size=size,status=status)
        self.r._finished(req)
        return self.ready()

    def test_aborted_requires_separate_positive_read(self):
        self.assertFalse(self.streamed(789,failure="net::ERR_ABORTED"))
        self.assertTrue(self.r.awaiting_readback)
        self.assertFalse(self.followup_read(status="processing"))
        self.assertTrue(self.followup_read())
        self.assertFalse(self.ready(count=2))
        self.send.return_value=False
        self.assertFalse(self.ready())

    def test_wrong_metadata_cannot_recover_abort(self):
        for kw in [dict(name="wrong.jpg"),dict(size=788),dict(identifier="file-2"),
                   dict(status="rejected"),dict(http=403),dict(status="failed")]:
            with self.subTest(**kw):
                self.r=UploadReceipt(self.page,self.r.path)
                self.assertFalse(self.streamed(789,failure="net::ERR_ABORTED"))
                self.assertFalse(self.followup_read(**kw))
                self.assertFalse(self.followup_read())

    def test_other_network_failure_stays_failed(self):
        self.assertFalse(self.streamed(789,failure="net::ERR_CONNECTION_RESET"))
        self.assertFalse(self.followup_read())
    def test_same_name_mismatch_never_recovers_by_size_alone(self):
        self.r.path.read_bytes.return_value = b"x"*456
        self.emit("",dict(file_name="sample.jpg",file_size=123),dict(file_id="file-1",upload_url="https://files.oaiusercontent.com/file-1"))
        put=Mock(method="PUT",frame=self.page.main_frame,url="https://files.oaiusercontent.com/file-1",failure=None)
        put.response.return_value.status=201
        put.sizes.return_value={"requestBodySize":123}
        self.r._finished(put)
        self.finish()
        self.r.pending[-1][1].failure="net::ERR_ABORTED"
        self.assertFalse(self.ready())
        self.assertTrue(self.r.failed and self.r.selected and self.r.stored)
        self.assertFalse(self.r.matched or self.r.complete)
        self.assertTrue(self.r.shape["same_name_size_mismatch"])
        self.assertTrue(self.r.shape["stream_requested"])
        self.assertTrue(self.r.shape["aborted"])
        self.assertEqual([self.r.shape[k] for k in ("source_bytes","declared_bytes","stored_bytes")],[456,123,123])
        self.assertFalse(self.followup_read(name="sample.jpg",size=123))

    def test_invalid_size_type(self):
        self.start("456")
        self.finish()
        self.assertFalse(self.ready())
        self.assertEqual(self.r.shape["declared_type"],"str")
        self.assertIsNone(self.r.shape["declared_bytes"])

    def test_does_not_send_on_lost_selection_context(self):
        self.start()
        self.r.selection.evaluate.side_effect=RuntimeError("navigation")
        self.finish()
        self.assertFalse(self.ready())
        self.assertTrue(self.r.failed)
        self.assertEqual(self.r.shape["read_error_phase"],"init")

    def test_unfinished_stream_timeout(self):
        self.start()
        self.assertFalse(self.ready())
        self.assertFalse(self.ready())
        self.assertFalse(self.r.complete or self.r.finalized)

    def stored_image(self, name, size):
        url="https://files.oaiusercontent.com/file-1"
        self.emit("",dict(file_name=name,file_size=size),dict(file_id="file-1",upload_url=url))
        put=Mock(method="PUT",frame=self.page.main_frame,url=url,failure=None)
        put.response.return_value.status=201
        put.sizes.return_value={"requestBodySize":size}
        self.r._finished(put)

    def test_web_recompresses_same_name(self):
        self.stored_image("sample.jpg",123)
        self.emit("/process_upload_stream",dict(file_id="file-1",file_name="sample.jpg"),dict(status="completed"))
        self.assertTrue(self.ready())
        self.assertTrue(self.r.shape["source_verified"] and self.r.converted)
        self.assertFalse(self.r.size_ok)

    def test_visible_log_concise_private_receipt_and_success(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()) as output:
            self.r = UploadReceipt(self.page, self.r.path, diagnostic_directory=directory)
            self.assertFalse(self.ready())
            self.assertFalse(self.ready())
            self.stored_image("sample.jpg",123)
            self.emit("/process_upload_stream",dict(file_id="file-1",file_name="sample.jpg"),dict(status="completed"))
            self.assertTrue(self.ready())
            self.assertTrue(self.ready())
            visible = output.getvalue()
            self.assertEqual(visible.count("Đang xác minh ảnh tải lên"), 1)
            self.assertEqual(visible.count("Đã xác minh ảnh tải lên"), 1)
            for token in ("{", "awaiting_readback", "source_bytes", "declared_bytes", "terminal_confirmed"):
                self.assertNotIn(token, visible)
            root = Path(directory) / "composer-diagnostics"
            self.assertEqual(list(root.glob("*.json")), [])  # legacy recovery root unaffected
            files = list((root / "upload-receipts").glob("*.jsonl"))
            self.assertEqual(len(files), 1)
            rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
            final = rows[-1]
            self.assertEqual(final, self.r.flags())
            self.assertTrue(final["complete"] and final["converted"] and final["stored"])
            self.assertFalse(final["size_ok"])  # valid source-verified conversion
            self.assertEqual(final["shape"]["source_bytes"], 456)
            self.assertEqual(final["shape"]["declared_bytes"], 123)
            raw = files[0].read_text(encoding="utf-8")
            self.assertNotIn("file-1", raw)
            self.assertNotIn("sample.jpg", raw)

    def test_visible_log_concise_private_failure(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()) as output:
            self.r = UploadReceipt(self.page, self.r.path, diagnostic_directory=directory)
            self.start(123)
            self.finish()
            self.assertFalse(self.ready())
            self.assertFalse(self.ready())
            visible = output.getvalue()
            self.assertEqual(visible.count("Không xác minh được ảnh tải lên"), 1)
            self.assertNotIn("Đã xác minh ảnh tải lên", visible)
            self.assertNotIn("{", visible)
            files = list((Path(directory) / "composer-diagnostics" / "upload-receipts").glob("*.jsonl"))
            self.assertEqual(len(files), 1)
            final = json.loads(files[0].read_text(encoding="utf-8").splitlines()[-1])
            self.assertTrue(final["failed"])
            self.assertEqual(final, self.r.flags())

    def test_legacy_composer_incident_remains_complete_without_visible_json(self):
        import books34_composer as composer
        page = Mock()
        state = {"reason": "ready", "preview_count": 1, "attachment_state": "unconfirmed"}
        page.evaluate.return_value = state
        page._book3_receipt = self.r
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()) as output:
            composer.diagnostic(page, directory, "attachment", "attachment_unconfirmed")
            visible = output.getvalue()
            self.assertIn("Ảnh đính kèm chưa được xác nhận", visible)
            self.assertNotIn("{", visible)
            self.assertNotIn("awaiting_readback", visible)
            files = list((Path(directory) / "composer-diagnostics").glob("*.json"))
            self.assertEqual(len(files), 1)
            self.assertRegex(files[0].name, r"^[0-9]{19}-[0-9a-f]{8}\.json$")
            payload = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(payload, {"version": 3, "phase": "attachment", "reason": "attachment_unconfirmed", "composer": state, "receipt": self.r.flags()})

    def test_receipt_logging_failure_cannot_change_guard(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()) as output:
            unavailable = Path(directory) / "file-not-directory"
            unavailable.write_text("cannot create child")
            self.r = UploadReceipt(self.page, self.r.path, diagnostic_directory=unavailable)
            self.assertFalse(self.ready())
            self.stored_image("sample.jpg",123)
            self.emit("/process_upload_stream",dict(file_id="file-1",file_name="sample.jpg"),dict(status="completed"))
            self.assertTrue(self.ready())
            self.assertTrue(self.ready())
            self.assertEqual(output.getvalue().count("Không lưu được chẩn đoán tải tệp"), 1)
            self.assertNotIn("{", output.getvalue())

    def test_same_name_and_size_different_source(self):
        self.r.path.read_bytes.return_value=b"z"*456
        self.stored_image("sample.jpg",456)
        self.finish()
        self.assertFalse(self.ready())

    def test_web_recompresses_but_aborts(self):
        self.stored_image("sample.jpg",123)
        self.emit("/process_upload_stream",dict(file_id="file-1",file_name="sample.jpg"),{})
        req=self.r.pending[-1][1]
        req.failure="net::ERR_ABORTED"
        req.response.return_value.status=200
        self.assertFalse(self.ready())
        self.assertTrue(self.r.awaiting_readback)
        self.assertFalse(self.followup_read(name="sample.jpg",size=123,status="processing"))
        self.assertTrue(self.followup_read(name="sample.jpg",size=123))
    def observed(self, **change):
        result=dict(seen=1,ended=True,records=1,terminal=True,linked=True,id_count=1,rejected=False)
        result.update(change)
        self.r.selection.evaluate.side_effect=lambda code,*args: result if "summary?." in code else True
        return self.ready()

    def test_aborted_positive_terminal_event_for_same_file(self):
        self.assertFalse(self.streamed(789,failure="net::ERR_ABORTED"))
        self.assertTrue(self.observed())
        self.assertFalse(self.r.awaiting_readback)
        self.send.return_value=False
        self.assertFalse(self.ready())

    def test_aborted_no_terminal_or_wrong_event(self):
        for change in [dict(terminal=False),dict(ended=False),dict(linked=False),dict(seen=2),
                       dict(rejected=True),dict(linked=False,id_count=0)]:
            with self.subTest(**change):
                self.page.evaluate_handle.return_value.evaluate.side_effect=lambda code,*args: hashlib.sha256(bytes(456)).hexdigest() if 'crypto.subtle.digest' in code else True
                self.r=UploadReceipt(self.page,self.r.path)
                self.assertFalse(self.streamed(789,failure="net::ERR_ABORTED"))
                self.assertFalse(self.observed(**change))

    def test_terminal_event_does_not_revive_failed_write(self):
        self.assertFalse(self.streamed(788,failure="net::ERR_ABORTED"))
        self.assertFalse(self.observed())
