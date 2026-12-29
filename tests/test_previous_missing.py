"""Synthetic local operator decisions; no provider or production checkpoint."""
import copy
import json
import os
import tempfile
import unittest
import io
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import previous_missing as pm
from progress_utils import PreviousSubmitUnconfirmed,check_previous_submit
from desktop_controller import DesktopController,ProcessLaunch
from test_desktop_controller import FakeScheduler,FakeThread,ProcessFactory


class PreviousMissing(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.output=root/"out";self.output.mkdir()
        src=root/"src";src.mkdir()
        self.images=[src/f"{i}_{i:03}.jpg" for i in (65,66,67,68)]
        for i,p in enumerate(self.images):p.write_bytes(bytes([i])*12)
        self.old=self.images[1]
        self.selected=self.images[2:]
        self.account=dict(id="test",profile_dir=str(root/"profile"),identity_mode="manual",
            expected_workspace="Personal",declared_workspace="Personal",declared_email="test@example.invalid")
        self.context=dict(book="book-3",service="chatgpt",account=self.account,launch_profile=self.account["profile_dir"],prompt_version={"copy":"p1","translate":"p2","generate":"p3"})
        self.prior=dict(version=1,job_id="20261229T155453-3324",batch_id="20261229T155453-3324:main",
            mode="main",stage="transcription_unconfirmed",state="stopped",position=1,
            current_image=self.old.name,images=[x.name for x in self.images],
            batch=[x.name for x in self.images],
            source_fingerprints={x.name:f"{x.stat().st_size}:{x.stat().st_mtime_ns}" for x in self.images},
            output_folder=str(self.output),active_account=copy.deepcopy(self.account),
            account_states={"test":{"state":"available"}},prompt_version=copy.deepcopy(self.context["prompt_version"]),
            send_context={"book":"book-3","step":"transcription_unconfirmed","baseline":None})
        self.path=self.output/"job_checkpoint.json"
        self.write()
        self.exists=lambda x:False
    def write(self):
        self.path.write_bytes(json.dumps(self.prior,indent=2).encode())
    def offer(self,mode="main", selected=None):
        return pm.proposal(self.path,self.images,self.selected if selected is None else selected,mode,self.exists,self.context)
    def commit(self,proposal,challenge,answer):
        return pm.commit(self.path,self.images,self.selected,"main",self.exists,self.context,proposal,challenge,answer)
    def test_exact_local_confirmation_archive_and_durable_missing(self):
        raw=self.path.read_bytes()
        prop=self.offer();self.assertIsNotNone(prop)
        req=pm.request(prop)
        self.assertEqual(self.commit(prop,req,pm.CONFIRM_PREFIX+req["token"]),prop["checkpoint_sha256"])
        self.assertEqual(self.path.read_bytes(),raw)
        folder=self.output/pm.LEDGER_DIR
        record=json.loads(next(folder.glob("missing-*.json")).read_text())
        self.assertEqual((folder/record["archive"]).read_bytes(),raw)
        self.assertEqual(record["decision"],"operator_confirmed_missing_no_replay")
        self.assertEqual(record["old"]["name"],self.old.name)
        self.assertEqual(record["next"]["name"],self.selected[0].name)
        self.assertEqual(record["account"]["id"],self.account["id"])
        # New normal checkpoint may replace only active checkpoint; old evidence persists.
        self.path.write_text('{"stage":"starting"}')
        pm.guard_missing_ledger(self.path,self.images,self.selected,self.exists,self.context)
        with self.assertRaises(PreviousSubmitUnconfirmed):
            pm.guard_missing_ledger(self.path,self.images,self.images,self.exists,self.context)
        # Actual verified owner-supplied output resolves the missing page.
        pm.guard_missing_ledger(self.path,self.images,self.images,lambda p:p==self.old,self.context)
        with self.assertRaises(PreviousSubmitUnconfirmed):
            pm.guard_missing_ledger(self.path,self.images,self.images,lambda p:p==self.old,self.context,mode="force")
    def test_no_approval_wrong_token_plain_enter_cannot_archive(self):
        prop=self.offer();req=pm.request(prop)
        for ans in ("", "yes", pm.CONFIRM_PREFIX+"0"*64, None):
            with self.subTest(ans=ans),self.assertRaises(PreviousSubmitUnconfirmed):
                self.commit(prop,req,ans)
        self.assertFalse((self.output/pm.LEDGER_DIR).exists())
    def test_wrong_challenge_page_job_book(self):
        prop=self.offer();req=pm.request(prop)
        for key,val in (("old","65_065.jpg"),("next","68_068.jpg"),("job","20261229T155454-3324"),("book","book-4")):
            bad={**req,key:val}
            with self.subTest(key=key),self.assertRaises(PreviousSubmitUnconfirmed):
                self.commit(prop,bad,pm.CONFIRM_PREFIX+req["token"])
        self.assertFalse((self.output/pm.LEDGER_DIR).exists())
    def test_mutated_checkpoint_rejected_even_same_stage(self):
        prop=self.offer();req=pm.request(prop)
        self.path.write_bytes(self.path.read_bytes()+b" ")
        with self.assertRaises(PreviousSubmitUnconfirmed):self.commit(prop,req,pm.CONFIRM_PREFIX+req["token"])
        self.assertFalse((self.output/pm.LEDGER_DIR).exists())
    def test_changed_source_content_same_size_same_mtime_rejected_after_offer(self):
        prop=self.offer();req=pm.request(prop);st=self.old.stat()
        self.old.write_bytes(b'x'*st.st_size);os.utime(self.old,ns=(st.st_atime_ns,st.st_mtime_ns))
        with self.assertRaises(PreviousSubmitUnconfirmed):self.commit(prop,req,pm.CONFIRM_PREFIX+req["token"])
    def test_changed_next_source_rejected(self):
        prop=self.offer();req=pm.request(prop);self.selected[0].write_bytes(b"changed")
        with self.assertRaises(PreviousSubmitUnconfirmed):self.commit(prop,req,pm.CONFIRM_PREFIX+req["token"])
    def test_missing_source_rejected(self):
        self.old.unlink();self.assertIsNone(self.offer())
    def test_same_page_force_retry_wrong_range_never_offer(self):
        for mode,selected in (("force", self.selected),("retry",self.selected),("main",self.images[1:]),("main",self.images[:1]),("main",[self.images[3],self.images[2]])):
            self.assertIsNone(self.offer(mode, selected))
    def test_intervening_missing_page_cannot_be_silently_skipped(self):
        self.assertIsNone(self.offer(selected=self.images[3:]))
    def test_wrong_account_profile_book_prompt_or_output(self):
        for key,value in (("id","other"),("profile_dir","other"),("declared_workspace","Business")):
            saved=self.context["account"][key];self.context["account"][key]=value
            self.assertIsNone(self.offer());self.context["account"][key]=saved
        self.context["book"]="book-4";self.assertIsNone(self.offer());self.context["book"]="book-3"
        self.context["launch_profile"]="other";self.assertIsNone(self.offer());self.context["launch_profile"]=self.account["profile_dir"]
        self.context["prompt_version"]={"copy":"different"};self.assertIsNone(self.offer())
    def test_provider_restrictions_and_nonstopped_not_eligible(self):
        for stage in ("waiting_quota","gemini_paused","refusal","browser_closed","starting"):
            self.prior["stage"]=stage;self.write();self.assertIsNone(self.offer())
        self.prior["stage"]="transcription_unconfirmed";self.prior["state"]="running";self.write();self.assertIsNone(self.offer())
        self.prior["state"]="stopped";self.prior["account_states"]["test"]["state"]="exhausted";self.write();self.assertIsNone(self.offer())
    def test_prior_canonical_partial_output_requires_inspection(self):
        (self.output/"00066_00066VN.png").write_bytes(b"partial");self.assertIsNone(self.offer())
    def test_prior_guard_remains_unchanged_without_local_approval(self):
        with self.assertRaises(PreviousSubmitUnconfirmed):
            check_previous_submit(self.path,self.images,self.selected,"main",self.exists,legacy_context=self.context)
    def test_corrupt_ledger_and_archive_block(self):
        prop=self.offer();req=pm.request(prop);self.commit(prop,req,pm.CONFIRM_PREFIX+req["token"])
        folder=self.output/pm.LEDGER_DIR;record=next(folder.glob("missing-*.json"))
        orig=record.read_bytes();data=json.loads(orig);data["old"]["name"]="65_065.jpg";record.write_text(json.dumps(data))
        with self.assertRaises(PreviousSubmitUnconfirmed):
            pm.guard_missing_ledger(self.path,self.images,self.selected,self.exists,self.context)
        record.write_bytes(orig);next(folder.glob("checkpoint-*.json")).write_bytes(b"changed")
        with self.assertRaises(PreviousSubmitUnconfirmed):
            pm.guard_missing_ledger(self.path,self.images,self.selected,self.exists,self.context)


    def exercise_worker(self, approved, explicit=True):
        import run_chatgpt_batch as worker
        self.context["prompt_version"]={"copy":worker.PROMPT_CHEP_LAI,"translate":worker.PROMPT_DICH,"generate":worker.PROMPT_TAO_ANH}
        self.prior["prompt_version"]=dict(self.context["prompt_version"])
        self.write()
        raw=self.path.read_bytes()
        sink=io.StringIO()
        class NewCheckpointReached(Exception):pass
        def answer(_):
            row=next(x for x in sink.getvalue().splitlines() if x.startswith(pm.OFFER_PREFIX))
            challenge=json.loads(row[len(pm.OFFER_PREFIX):])
            return pm.CONFIRM_PREFIX+challenge["token"] if approved else ""
        checkpoint=Mock(side_effect=NewCheckpointReached)
        finish=Mock(return_value=2)
        provider=Mock(side_effect=AssertionError("no live provider"))
        wait=Mock(side_effect=answer)
        from worker_control import STOP_FILE_ENV
        with patch.dict(os.environ,{"BATCH_BOOK_ID":"book-3",pm.EXPLICIT_START_ENV:"1" if explicit else "0",STOP_FILE_ENV:str(self.output/"stop")}), \
             patch.multiple(worker,SERVICE="chatgpt",RUN_MODE="main",START_FROM="67",BATCH_SIZE=10,PROFILE_DIR=self.account["profile_dir"],
               ensure_dirs=Mock(),init_progress=Mock(),get_images=Mock(return_value=self.images),
               apply_start_from=Mock(return_value=self.selected),get_job_state=Mock(return_value={"pending":2}),
               get_next_batch=Mock(return_value=self.selected),get_chatgpt_accounts=Mock(return_value=[{**self.account,"name":"test"}]),
               checkpoint_path=Mock(return_value=self.path),output_file_exists=self.exists,
               wait_for_continue=wait,write_job_checkpoint=checkpoint,finish_batch_result=finish,sync_playwright=provider,
               check_stop_requested=Mock()),redirect_stdout(sink):
            if approved and explicit:
                with self.assertRaises(NewCheckpointReached):worker.main()
                self.assertEqual(checkpoint.call_args.kwargs["current_image"],self.selected[0].name)
                self.assertNotIn(self.old,checkpoint.call_args.kwargs["images"])
                self.assertEqual(len(list((self.output/pm.LEDGER_DIR).glob("missing-*.json"))),1)
                wait.assert_called_once()
            else:
                self.assertEqual(worker.main(),2)
                checkpoint.assert_not_called()
                self.assertFalse((self.output/pm.LEDGER_DIR).exists())
                if not explicit:wait.assert_not_called()
            provider.assert_not_called()
            self.assertEqual(self.path.read_bytes(),raw)
    def test_worker_only_distinct_next_checkpoint_after_exact_local_confirmation(self):
        self.exercise_worker(True)
    def test_worker_plain_enter_no_checkpoint(self):
        self.exercise_worker(False)
    def test_auto_worker_no_confirmation_or_checkpoint(self):
        self.exercise_worker(False,explicit=False)


class LocalController(unittest.TestCase):
    def create(self,auto=False):
        factory=ProcessFactory()
        c=DesktopController(FakeScheduler(),popen_factory=factory,thread_factory=FakeThread)
        self.addCleanup(lambda:c._cleanup_stop_file(c._stop_file))
        c.start("main",ProcessLaunch(["fake"],".",{},0),auto_started=auto)
        req=dict(token="a"*64,old="66_066.jpg",next="67_067.jpg",job="20261229T155453-3324",book="book-3")
        c.handle_worker_output(pm.OFFER_PREFIX+json.dumps(req))
        return c,factory,req
    def test_generic_continue_never_confirms_missing(self):
        c,f,r=self.create()
        self.assertEqual(c.state.previous_missing_offer,r)
        self.assertFalse(c.send_continue())
        self.assertFalse(c.confirm_previous_missing("bad"))
        self.assertEqual(f.processes[0].stdin.writes,[])
        self.assertTrue(c.confirm_previous_missing(r["token"]))
        self.assertEqual(f.processes[0].stdin.writes,[pm.CONFIRM_PREFIX+r["token"]+"\n"])
        self.assertFalse(c.confirm_previous_missing(r["token"]))
    def test_changed_ui_configuration_cannot_accept_offer(self):
        c,f,r=self.create()
        c.mark_run_configuration_changed()
        self.assertFalse(c.confirm_previous_missing(r["token"]))
        self.assertEqual(f.processes[0].stdin.writes,[])
    def test_auto_start_cannot_accept_offer(self):
        c,f,r=self.create(auto=True)
        self.assertIsNone(c.state.previous_missing_offer)
        self.assertFalse(c.confirm_previous_missing(r["token"]))
        self.assertEqual(f.processes[0].stdin.writes,[])
    def test_stale_process_offer_cleared(self):
        c,f,r=self.create()
        c.handle_process_done(2)
        self.assertIsNone(c.state.previous_missing_offer)
        self.assertFalse(c.confirm_previous_missing(r["token"]))


class WebNativeDialog(unittest.TestCase):
    def test_affirmative_native_dialog_only_sends_exact_token(self):
        from desktop.web_api import WebApi
        from test_web_api import FakeScheduler as Scheduler, Factory, FakeThread as Thread
        with tempfile.TemporaryDirectory() as tmp:
            scheduler=Scheduler();factory=Factory()
            controller=DesktopController(scheduler,popen_factory=factory,thread_factory=Thread)
            api=WebApi(controller=controller,scheduler=scheduler,app_dir=Path.cwd(),data_dir=Path(tmp),settings_path=Path(tmp)/"app_settings.json")
            try:
                controller.start("main",ProcessLaunch(["fake"],".",{},0))
                req=dict(token="b"*64,old="66_066.jpg",next="67_067.jpg",job="20261229T155453-3324",book="book-3")
                controller.handle_worker_output(pm.OFFER_PREFIX+json.dumps(req))
                api.window=Mock()
                api.window.create_confirmation_dialog.return_value=False
                denied=api.continue_manual_intervention()
                self.assertTrue(denied["ok"]);self.assertFalse(denied["data"]["continued"])
                self.assertEqual(factory.processes[0].stdin.writes,[])
                api.window.create_confirmation_dialog.return_value=True
                accepted=api.continue_manual_intervention()
                self.assertTrue(accepted["ok"],accepted)
                self.assertEqual(factory.processes[0].stdin.writes,[pm.CONFIRM_PREFIX+req["token"]+"\n"])
                text=api.window.create_confirmation_dialog.call_args.args[1]
                self.assertIn(req["old"],text);self.assertIn(req["next"],text)
            finally:
                controller._cleanup_stop_file(controller._stop_file)
                controller.process.return_code=0
                api._shutdown()
