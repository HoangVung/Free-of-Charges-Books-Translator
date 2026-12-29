"""Offline proof migration tests; no provider, no user checkpoint."""
import copy
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from progress_utils import check_previous_submit, PreviousSubmitUnconfirmed

class LegacyPresend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.output = self.root / "output"
        self.output.mkdir()
        self.diag = self.output / "composer-diagnostics"
        self.diag.mkdir()
        self.images = []
        for i in (1,2):
            src = self.source / f"{i}.jpg"
            src.write_bytes(bytes(i*10))
            self.images.append(src)
        self.timestamp = "2026-12-29T06:53:14+07:00"
        self.second = int(datetime.fromisoformat(self.timestamp).timestamp())
        self.name = f"{self.second*1_000_000_000+610546300}-82c55ccb.json"
        self.account = dict(id="default", profile_dir=str(self.root/"profile"), expected_workspace="Personal",
                            identity_mode="manual", declared_email="test@example.invalid",
                            declared_workspace="Personal", declared_profile_dir=str(self.root/"profile"))
        self.prompts = dict(copy="copy", translate="translate", generate="generate")
        self.context = dict(service="chatgpt",book="book-1",account=self.account,prompt_version=self.prompts)
        self.prior = dict(version=1,job_id="20261229T065123-56544",
                          batch_id="20261229T065123-56544:main",mode="main",
                          images=[x.name for x in self.images],batch=[x.name for x in self.images],
                          position=0,current_image=self.images[0].name,
                          source_fingerprints={x.name:f"{x.stat().st_size}:{x.stat().st_mtime_ns}" for x in self.images},
                          active_account=copy.deepcopy(self.account),prompt_version=dict(self.prompts),
                          stage="transcription_unconfirmed",state="stopped",updated_at=self.timestamp,
                          output_folder=str(self.output),
                          send_context=dict(book="book-1",step="transcription_unconfirmed",baseline=None))
        self.data = dict(version=3,phase="attachment",reason="attachment_unconfirmed",composer={
            "reason":"ready","editor_count":1,"editable":True,"composer_found":True,
            "attachment_count":0,"preview_count":1,"attachment_state":"unconfirmed",
            "attachment_evidence":["unconfirmed"],"uploading":False,"upload_error":False,"generating":False,
            "attachment_details":[dict(source="data",image_element=True,decoded=True,semantic_image=True,
            named_chip=True,file_marker=False,status_keys=[],explicit_ready=False,ready_elsewhere=False,
            generic_ready=False,server_match=False)]})
        self.path=self.output/"job_checkpoint.json"
        self.archive=self.output/"job_checkpoint.presend-review.20261229T065123-56544.json"

    def write(self, diagnostic=True):
        self.path.write_text(json.dumps(self.prior),encoding="utf-8")
        if diagnostic:
            (self.diag/self.name).write_text(json.dumps(self.data),encoding="utf-8")

    def check(self, mode="main", before=None, seen=()):
        return check_previous_submit(self.path,self.images,self.images,mode,
                   lambda x:x.name in seen,legacy_context=self.context if before is None else before)

    def assert_blocked(self):
        old=self.path.read_bytes()
        with self.assertRaises(PreviousSubmitUnconfirmed):
            self.check()
        self.assertEqual(old,self.path.read_bytes())
        self.assertFalse(self.archive.exists())

    def test_all_four_slots_exact_proof_archives_original_and_never_overwrites(self):
        for slot in ("book-1","book-2","book-3","book-4"):
            with self.subTest(slot=slot):
                self.context["book"]=self.prior["send_context"]["book"]=slot
                self.write()
                old=self.path.read_bytes()
                self.assertEqual(self.check(),self.name)
                self.assertEqual(self.path.read_bytes(),old)
                self.assertEqual(self.archive.read_bytes(),old)
                self.assertEqual(self.check(),self.name)
                self.archive.unlink()

    def test_no_diagnostic_is_uncertain_even_baseline_null(self):
        self.write(False)
        self.assert_blocked()

    def test_send_timeout_baseline_null_different_phase_blocks(self):
        self.data["phase"]="send"
        self.data["reason"]="submit_outcome_unknown"
        self.write()
        self.assert_blocked()

    def test_other_or_later_job_diagnostic_blocks(self):
        self.write()
        (self.diag/self.name).rename(self.diag/f"{(self.second-1)*1_000_000_000}-82c55ccb.json")
        self.assert_blocked()
        self.write()
        (self.diag/f"{(self.second+1)*1_000_000_000}-82c55ccd.json").write_text(json.dumps(self.data),encoding="utf8")
        self.assert_blocked()

    def test_multiple_same_second_block(self):
        self.write()
        (self.diag/(self.name.split("-")[0]+"-12345678.json")).write_text(json.dumps(self.data),encoding="utf8")
        self.assert_blocked()

    def test_wrong_source_fingerprint_blocks(self):
        self.write()
        self.images[0].write_bytes(b"changed")
        self.assert_blocked()

    def test_wrong_account_profile_workspace_or_slot_blocks(self):
        for key,val in (("id","other"),("profile_dir","other"),("declared_workspace","Business"),("declared_email","other@example.invalid")):
            old=self.context["account"][key]
            self.context["account"][key]=val
            self.write()
            self.assert_blocked()
            self.context["account"][key]=old
        self.context["book"]="book-2"
        self.write()
        self.assert_blocked()

    def test_wrong_output_or_prompt_blocks(self):
        self.prior["output_folder"]=str(self.root/"different")
        self.write();self.assert_blocked()
        self.prior["output_folder"]=str(self.output)
        self.prior["prompt_version"]["copy"]="different"
        self.write();self.assert_blocked()

    def test_provider_error_or_receipt_not_legacy_proof(self):
        self.data["composer"]["upload_error"]=True
        self.write();self.assert_blocked()
        self.data["composer"]["upload_error"]=False
        self.data["receipt"]={"failed":True}
        self.write();self.assert_blocked()

    def test_nonnull_baseline_blocks(self):
        self.prior["send_context"]["baseline"]={"count":1}
        self.write();self.assert_blocked()

    def test_progress_row_blocks(self):
        self.write()
        (self.output/"progress.csv").write_text("file,status\n1.jpg,fail\n",encoding="utf-8")
        self.assert_blocked()

    def test_gemini_never_legacy_attachment_recovery(self):
        self.context["service"]="gemini"
        self.write();self.assert_blocked()

    def test_earlier_unfinished_job_not_migrated(self):
        self.prior["position"]=1
        self.prior["current_image"]="2.jpg"
        self.write();self.assert_blocked()

    def test_conflicting_archive_preserved_and_blocked(self):
        self.write()
        self.archive.write_bytes(b"unrelated")
        with self.assertRaises(PreviousSubmitUnconfirmed):
            self.check()
        self.assertEqual(self.archive.read_bytes(),b"unrelated")

    def test_normal_start_without_legacy_context_is_still_blocked(self):
        self.write()
        with self.assertRaises(PreviousSubmitUnconfirmed):
            check_previous_submit(self.path,self.images,self.images,"main",lambda _:False)
