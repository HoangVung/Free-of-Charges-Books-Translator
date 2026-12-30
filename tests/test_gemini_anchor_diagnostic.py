"""Offline stable pre-dispatch anchor and presentation tests."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import gemini_web as g
import saved_result
from desktop.web_api import _display_log


class Anchor(unittest.TestCase):
    def setUp(self):
        self.page=Mock()
        self.page._book_source="7_007.jpg"
        self.page._book_source_path=Path("/test/7_007.jpg")
        self.page._live_upload_fingerprint=(12,"fingerprint")
        self.page.url=self.page._book_chat="https://gemini.google.com/app/23ef6033a09d41ad"
        self.prior=("7_007.jpg",["copy","translate"],["answer1","answer2"])
        self.page.evaluate_handle.return_value.evaluate.return_value=True
        self.anchor={}
        self.patches=[patch.object(g,"_local_source_fingerprint",return_value=(12,"fingerprint")),
                      patch.object(g,"_history",return_value=self.prior),
                      patch.object(g,"guard"),patch.object(g,"sleep"),patch.object(g,"check_stop_requested")]
        self.mocks=[x.start() for x in self.patches]
        for x in self.patches:self.addCleanup(x.stop)
    def capture(self,evidence):
        with patch.object(g,"_text_only_source_pixels",side_effect=evidence) as read:
            g._timeout_capture_anchor(self.page,self.prior,self.anchor)
        return read.call_count
    def test_ordinary_verified_anchor_no_extra_wait(self):
        self.assertEqual(self.capture(["a"*64]),1)
        self.assertEqual(self.anchor["capture_status"],"verified")
        self.mocks[3].assert_not_called()
        self.assertEqual(self.anchor["pixels"],"a"*64)
    def test_exact_unreadable_then_decoded_once_before_dispatch(self):
        self.assertEqual(self.capture([ValueError("not decoded"),"a"*64]),2)
        self.mocks[3].assert_called_once_with(.25)
        self.mocks[2].assert_called_once_with(self.page,"Tạo ảnh")
        self.assertEqual(self.anchor["capture_status"],"verified")
        self.assertEqual(self.anchor["pixels"],"a"*64)
    def test_tainted_canvas_no_retry(self):
        self.assertEqual(self.capture([saved_result.CanvasUnreadable()]),1)
        self.mocks[3].assert_not_called()
        self.assertEqual(self.anchor["capture_status"],"source_canvas_unreadable")
        self.assertIsNone(self.anchor["pixels"])
    def test_changed_original_nodes_or_source_uri_no_retry(self):
        self.page.evaluate_handle.return_value.evaluate.side_effect=[True,False]
        self.assertEqual(self.capture([None]),1)
        self.mocks[3].assert_not_called()
        self.assertEqual(self.anchor["capture_status"],"anchor_changed")
        self.assertIsNone(self.anchor["pixels"])
    def test_changed_chat_during_wait_no_second_read(self):
        def change(*_):self.page.url="https://gemini.google.com/app/aaaaaaaaaaaa"
        self.mocks[3].side_effect=change
        self.assertEqual(self.capture([None]),1)
        self.assertEqual(self.anchor["capture_status"],"anchor_changed")
        self.assertIsNone(self.anchor["pixels"])
    def test_changed_file_or_history_during_wait_no_second_read(self):
        for changed in (0,1):
            self.anchor={}
            # Post-wait original binding check must fail before read, not mint.
            self.page.evaluate_handle.return_value.evaluate.reset_mock(side_effect=True)
            self.page.evaluate_handle.return_value.evaluate.return_value=True
            self.mocks[3].side_effect=None
            # Changing at the exact wait boundary avoids order assumptions.
            def change(*_):self.mocks[changed].side_effect=None;self.mocks[changed].return_value=None
            self.mocks[changed].side_effect=None
            self.mocks[changed].return_value=self.page._live_upload_fingerprint if changed==0 else self.prior
            self.mocks[3].side_effect=change
            self.assertEqual(self.capture([None]),1)
            self.assertIsNone(self.anchor["pixels"])
            self.mocks[0].return_value=self.page._live_upload_fingerprint
            self.mocks[1].return_value=self.prior
    def test_unavailable_twice_does_not_mint_anchor(self):
        self.assertEqual(self.capture([None,None]),2)
        self.assertIsNone(self.anchor["pixels"])
        self.assertIsNone(g._timeout_sent_identity(self.page,self.prior,self.anchor))
        self.assertEqual(self.anchor["sent_status"],"missing_original_anchor")


    def test_guarded_viewport_scan_only_with_original_anchor(self):
        # Exact original pinned DOM + source; transient history readback.
        self.anchor.update(pinned=True,pixels="a"*64)
        self.page._book_render_turns=False
        diag=dict(reason="prompt_mismatch", prompt_index=1, query_count=3,
                  response_count=3,prompt_dom_reason="semantic_prompt_or_outside_text_mismatch")
        history=(self.page._book_source,["copy","translate","image"],["a","b","c"])
        def read(page, details=None):
            if details is not None:details.update(diag)
            return history if page._book_render_turns else None
        self.mocks[1].side_effect=read
        with patch.object(g,"_timeout_anchor_nodes",return_value=True) as bound, \
             patch.object(g,"_render_source_turn",return_value=True) as render, \
             patch.object(g,"_text_only_source_pixels",return_value="a"*64):
            self.assertEqual(g._review_history(self.page,self.anchor,allow_render=True),history)
            render.assert_called_once_with(self.page,diag,3)
            self.assertFalse(self.page._book_render_turns)
            bound.side_effect=[True,False]
            self.assertIsNone(g._review_history(self.page,self.anchor,allow_render=True))
            self.assertFalse(self.page._book_render_turns)
            render.reset_mock()
            bound.side_effect=None;bound.return_value=False
            self.assertIsNone(g._review_history(self.page,self.anchor,allow_render=True))
            render.assert_not_called()

    def test_no_new_viewport_source_evidence_without_pinned_query(self):
        self.mocks[1].return_value=None
        with patch.object(g,"_render_source_turn") as render:
            self.assertIsNone(g._review_history(self.page,{},allow_render=True))
            render.assert_not_called()


class Presentation(unittest.TestCase):
    def test_pre_post_and_unknown_event_are_distinct(self):
        prefix="Gemini | live download diagnostic: "
        self.assertIn("trước khi bấm",_display_log(prefix+"result_or_action_unverified original_proof_missing\n"))
        self.assertIn("Thiếu bằng chứng gốc",_display_log(prefix+"result_or_action_unverified original_proof_missing\n"))
        self.assertIn("Chrome đã tải tệp",_display_log(prefix+"downloaded_result_unverified original_proof_present\n"))
        self.assertIn("Chưa nhận được biên nhận",_display_log(prefix+"download_event_unconfirmed\n"))
    def test_diagnostic_categories_short_not_raw(self):
        self.assertIn("nút tải",_display_log("Gemini | live download pre-click: download_control; capture=SECRET\n"))
        self.assertIn("cấu trúc chat",_display_log("Gemini | review evidence: document_shape/missing_original_anchor\n"))
        self.assertNotIn("SECRET",_display_log("Gemini | live download pre-click: download_control; capture=SECRET\n"))
        self.assertEqual("",_display_log("Gemini | review evidence: SECRET/SECRET\n"))
        self.assertEqual("",_display_log("Gemini | live download receipt: SECRET\n"))
