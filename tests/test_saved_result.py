import json, tempfile, unittest
from pathlib import Path
from unittest.mock import MagicMock,patch
from PIL import Image
import saved_result as s
import os
import receipt_store
import fixed_canvas
import run_chatgpt_batch as worker

class Receipt(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        h=self.h=Path(tmp.name)
        self.src=h/'15_015.jpg'
        self.dst=h/'00015_00015VN.png'
        Image.new('RGB',(120,180),'red').save(self.src)
        self.cfg=dict(service='gemini',fixed_canvas_enabled=True,profile_dir=str(h),image_folder=str(h),
            download_folder=str(h),active_gemini_account_id='abc',gemini_accounts=[
            dict(id='abc',profile_dir=str(h),verified_profile_dir=str(h),verified_email='test@example.org')])
        self.job=dict(job_id='one',batch_id='one:main',current_image=self.src.name,batch=[self.src.name],
             active_account={'id':'abc','profile_dir':str(h)},output_folder=str(h),prompt_version={})
        (h/'job_checkpoint.json').write_text(json.dumps(self.job))
        (h/fixed_canvas.MANIFEST).write_text(json.dumps(dict(version=1, dpi=300,
            size=[1200,1805], reference='',source_folder=os.path.normcase(str(h.resolve())))))
        self.plan=fixed_canvas.FixedCanvas(h,(1200,1805))
        self.g=g=MagicMock()
        self.page=p=MagicMock()
        self.url=p.url=p._book_chat='https://gemini.google.com/app/abcd1234abcd1234'
        p._book_source=self.src.name
        p._book_manual_source_attestation=None
        p._book_uri_fallback_used=False
        src=p.locator.return_value.first.locator.return_value
        src.count.return_value=1
        src.first.evaluate.return_value='1'*64
        g._history.return_value=(self.src.name,['one','two','three'],['x','y','z'])
        g._result_candidates.return_value=['media']
        im=MagicMock()
        im.evaluate.side_effect=lambda script:'2'*64 if 'crypto.subtle' in script else 'media'
        g.latest_responses.return_value.locator.return_value.all.return_value=[im]
        identity=patch.object(s,'visible_identity',return_value=('test@example.org',''))
        self.email=identity.start()
        self.addCleanup(identity.stop)
        self.record=s.capture(g,p,self.cfg,h,self.plan)
        s.store(h,self.record)
        def progress(*row):
            with patch.object(worker,'PROGRESS_FILE',str(h/'progress.csv')):
                worker.write_progress(*row)
        self.progress=MagicMock(side_effect=progress)
        self.download=MagicMock(side_effect=lambda page,raw,url:Image.new('RGB',(300,450),'blue').save(raw,'PNG'))
        self.plan=fixed_canvas.FixedCanvas(h,(1200,1805))

    def run_save(self):
        s.recover(self.g,self.page,self.cfg,self.h,self.download,self.plan,self.progress,15)
    def blocked(self):
        with self.assertRaises(Exception):
            self.run_save()
        self.download.assert_not_called()
        self.g.submit.assert_not_called()
        self.progress.assert_not_called()
        self.assertFalse(self.dst.exists())
    def test_success_one_save(self):
        self.run_save()
        self.plan.require_final(self.dst,decode=True)
        self.g.submit.assert_not_called()
        self.progress.assert_called_once()
        self.assertEqual(self.progress.call_args.args[:4],(15,self.src.name,self.dst.name,'done'))
        self.assertEqual(s.offer(self.cfg,self.h),'')
        self.assertEqual(len(list(self.h.glob('*VN.png'))),1)
        self.dst.unlink()
        self.assertEqual(s.offer(self.cfg,self.h),'')
        self.assertFalse((receipt_store.folder(self.h)/'active.json').exists())
        self.assertTrue((receipt_store.folder(self.h)/(self.record['binding']+'.used')).exists())
        s.store(self.h,self.record)
        self.assertEqual(s.offer(self.cfg,self.h),'')
    def test_acl_unavailable_no_write_or_read(self):
        with patch.object(receipt_store,'_verify',side_effect=PermissionError), patch.object(receipt_store.tempfile,'mkstemp') as tmp:
            with self.assertRaises(PermissionError):
                s.store(self.h,self.record)
            tmp.assert_not_called()
            self.assertEqual(s.offer(self.cfg,self.h),'')
    @unittest.skipUnless(os.name=='nt','Windows ACL')
    def test_existing_inherited_acl_rejected(self):
        other=self.h/'other'
        root=other/'gemini-result-v2'
        root.mkdir(parents=True)
        with self.assertRaises(PermissionError):
            s.store(other,self.record)
        self.assertFalse(list(root.iterdir()))
    def test_changed_reference_and_plan(self):
        self.cfg['fixed_canvas_reference']='different.png'
        self.blocked()
        self.cfg['fixed_canvas_reference']=''
        self.plan=fixed_canvas.FixedCanvas(self.h,(1200,1806))
        self.blocked()
        self.page.goto.assert_not_called()
    def test_changed_manifest(self):
        path=self.h/fixed_canvas.MANIFEST
        path.write_text(path.read_text().replace('1805','1806'))
        self.blocked()
    def test_partial_temp_never_published(self):
        def fail(_,stream):
            stream.write(b'partial')
            raise OSError('disk full')
        with patch.object(s,'stage_image',fail), self.assertRaises(OSError):
            self.run_save()
        self.assertFalse(self.dst.exists())
        self.assertFalse(list(self.h.glob('.restore-*')))
        self.progress.assert_not_called()
    def test_competitor_wins(self):
        original=receipt_store.exclusive
        def race(tmp,final):
            if final==self.dst:
                final.write_bytes(b'other')
            original(tmp,final)
        with patch.object(receipt_store,'exclusive',race), self.assertRaises(FileExistsError):
            self.run_save()
        self.assertEqual(self.dst.read_bytes(),b'other')
        self.progress.assert_not_called()
    def test_crash_between_publish_and_progress(self):
        self.progress.side_effect=OSError('disk full')
        with self.assertRaises(OSError):
            self.run_save()
        self.plan.require_final(self.dst,decode=True)
        self.dst.unlink()
        self.assertEqual(s.offer(self.cfg,self.h),'')
        self.progress.assert_called_once()
    def test_other_url(self):
        self.page.url=self.url+'1'
        self.blocked()
    def test_valid_but_substituted_url(self):
        s.store(self.h,dict(self.record,chat=self.url+'1'))
        self.blocked()
        self.page.goto.assert_not_called()
    def test_different_live_pixels(self):
        self.g.latest_responses.return_value.locator.return_value.all.return_value[0].evaluate.side_effect=lambda script:'4'*64 if 'crypto.subtle' in script else 'media'
        self.blocked()
    def test_offline_worker_never_dispatches(self):
        with patch.object(worker,'RUN_MODE','download_only'),patch.object(worker,'CFG',self.cfg), \
             patch.object(worker,'_receipt_home',return_value=self.h),patch.object(worker,'SERVICE','gemini'), \
             patch.object(worker,'output_file_exists',return_value=False),patch.object(worker,'get_images',return_value=[self.src]), \
             patch.object(worker,'sync_playwright',side_effect=OSError('offline')) as browser, \
             patch.object(worker,'process_one') as submit, fixed_canvas.scope(self.plan):
            self.assertEqual(worker.main(),5)
            browser.assert_called_once()
            submit.assert_not_called()
    def test_redirect_to_login(self):
        self.page.url='https://accounts.google.com/'
        self.blocked()
    def test_malicious_url(self):
        s.store(self.h,dict(self.record,chat=self.url+'?next=abc'))
        self.blocked()
        self.page.goto.assert_not_called()
    def test_wrong_account(self):
        self.email.return_value=('other@example.org','')
        self.blocked()
    def test_wrong_profile(self):
        self.cfg['profile_dir']=str(self.h/'other')
        self.blocked()
        self.page.goto.assert_not_called()
    def test_job_changed(self):
        (self.h/'job_checkpoint.json').write_text(json.dumps(dict(self.job,job_id='two')))
        self.blocked()
    def test_source_changed(self):
        self.src.write_bytes(b'changed')
        self.blocked()
    def test_wrong_result(self):
        s.store(self.h,dict(self.record,result='3'*64))
        self.blocked()
    def test_multiple(self):
        self.g._result_candidates.return_value=['one','two']
        self.blocked()
    def test_no_turn(self):
        self.page.goto.side_effect=TimeoutError
        self.blocked()
    def test_warning(self):
        self.g.guard.side_effect=RuntimeError
        self.blocked()
    def test_missing_receipt_worker_does_not_start(self):
        receipt_store.active(self.h).unlink()
        with patch.object(worker,'RUN_MODE','download_only'),patch.object(worker,'CFG',self.cfg), \
             patch.object(worker,'_receipt_home',return_value=self.h),patch.object(worker,'sync_playwright') as browser, \
             patch.object(worker,'process_one') as submit:
            self.assertEqual(worker.main(),5)
            browser.assert_not_called()
            submit.assert_not_called()

