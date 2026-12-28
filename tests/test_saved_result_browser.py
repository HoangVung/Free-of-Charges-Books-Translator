"""Intercept every request, including the download. No provider profile."""
import json
from worker_control import WorkerStopRequested
from contextlib import ExitStack, redirect_stdout
import io
import os
import unittest
from unittest.mock import patch
import test_gemini_web as fixtures
import gemini_web as g
import saved_result as s
import run_chatgpt_batch as worker
from fixed_canvas import FixedCanvas

class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixtures.GeminiWebTests.doClassCleanups)

    def fixture(self, *, upload=False):
        f=fixtures.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        self.addCleanup(f.doCleanups)
        f.setUp()
        p=f.page
        url=g.URL+'/abcd1234abcd1234'
        h=f.root
        cfg=dict(service='gemini',fixed_canvas_enabled=True,profile_dir=str(h),image_folder=str(h),
            download_folder=str(h),active_gemini_account_id='abc',gemini_accounts=[
            dict(id='abc',profile_dir=str(h),verified_profile_dir=str(h),verified_email='test@example.org')])
        job=dict(job_id='one',batch_id='one:main',current_image=f.source.name,batch=[f.source.name],
            active_account={'id':'abc','profile_dir':str(h)},output_folder=str(h),prompt_version={})
        (h/'job_checkpoint.json').write_text(json.dumps(job))
        html=f.html.replace('/app/fixture-', '/app/abcd1234abcd1234')
        html+='<a aria-label="Google Account: Test (test@example.org)">Test</a>'
        for i,prompt in enumerate(g._STEPS):
            html+='<user-query>'+prompt
            if not i:
                html+='<img alt="1_001.png" src="'+fixtures.image_url(size=(120,150))+'">'
            html+='</user-query><model-response>'
            if i==2:
                html+='<button><img src="'+fixtures.image_url(size=(210,120))+'"></button><button aria-label="Download full size" onclick="location.href=\'/file\'">↓</button>'
            else:
                html+='Garden'
            html+='</model-response>'
        p.route(url,lambda r:r.fulfill(content_type='text/html; charset=utf-8',body=html))
        if upload:
            g.prepare_image(p,f.source)
        p.goto(url)
        p._book_chat=url
        p._book_source=f.source.name
        canvas=FixedCanvas(h,(1200,1805))
        (h/'fixed_canvas.json').write_text(json.dumps(dict(version=1,dpi=300,size=[1200,1805],
            reference='',source_folder=os.path.normcase(str(h.resolve())))))
        return f,p,h,cfg,canvas

    def test_closed_and_reopened_same_chat(self):
        f,p,h,cfg,canvas=self.fixture()
        s.store(h,s.capture(g,p,cfg,h,canvas))
        p.goto(g.URL)
        progress=[]
        def log(*row):
            progress.append(row)
            worker.write_progress(*row)
        with patch.object(g,'submit',side_effect=AssertionError('no dispatch')),patch.object(worker,'PROGRESS_FILE',str(h/'progress.csv')):
            s.recover(g,p,cfg,h,worker.download_gemini_image,canvas,log,1)
        self.assertEqual(len(progress),1)
        self.assertEqual(p.evaluate('sent'),[])
        self.assertTrue(f.dest.exists())


    def live(self):
        f,p,h,cfg,canvas=self.fixture(upload=True)
        scope=ExitStack()
        self.addCleanup(scope.close)
        scope.enter_context(patch.dict(os.environ,{g.STOP_FILE_ENV:str(h/'stop')}))
        scope.enter_context(patch.object(worker,'CFG',cfg))
        scope.enter_context(patch.object(worker,'_receipt_home',return_value=h))
        scope.enter_context(patch.object(worker.fixed_canvas,'active_plan',return_value=canvas))
        scope.enter_context(patch.object(g,'submit',side_effect=AssertionError("no prompts")))
        scope.enter_context(patch.object(p,'goto',side_effect=AssertionError("no reload")))
        self.wait=scope.enter_context(patch.object(g,'wait_for_continue',side_effect=WorkerStopRequested))
        p.locator('user-query img').evaluate("im=>im.alt='uploaded image'")
        p._book_manual_source_attestation=g._manual_source_candidate(p,p.locator(g.QUERY),require_generic=True)
        self.assertTrue(p._book_manual_source_attestation)
        p._live_job_proof=lambda:worker._live_job_proof(p,f.source,f.dest)
        p._capture_saved_result=lambda:worker._capture_result(p)
        p.evaluate("window.downloads=0;document.querySelector('button[aria-label=\"Download full size\"]').addEventListener('click',()=>downloads++)")
        return f,p,canvas

    def test_live_success_without_pixel_receipt(self):
        f,p,canvas=self.live()
        out=io.StringIO()
        with patch.object(s,'pixels',side_effect=s.CanvasUnreadable), redirect_stdout(out):
            src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        self.assertIn("source_pixels",out.getvalue())
        self.assertNotIn(p.url,out.getvalue())
        self.assertNotIn("test@example",out.getvalue())
        raw=canvas.raw_path(f.dest)
        worker.download_gemini_image(p,raw,src)
        worker._publish_live(canvas,raw,f.dest,f.source,p._live_result_check)
        canvas.require_final(f.dest,decode=True)
        self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])
        self.wait.assert_not_called()
        self.assertEqual(raw.read_bytes(),f.data)

    def test_changed_after_live_check(self):
        for change in ("document.querySelector('user-query img').alt='foreign.jpg'",
                       "document.querySelector('user-query img').src+='x'",
                       "document.querySelector('model-response img').src+='x'",
                       "document.querySelector('user-query').append('another')",
                       "history.pushState({},'','/app/aaaaaaaaaaaa')",
                       "document.querySelector('model-response img').replaceWith(document.querySelector('model-response img').cloneNode())"):
            with self.subTest(change=change):
                f,p,canvas=self.live()
                src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
                p.evaluate(change)
                with self.assertRaises((WorkerStopRequested,g.Paused)):
                    worker.download_gemini_image(p,canvas.raw_path(f.dest),src)
                self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])
                self.assertFalse(f.dest.exists())
                self.doCleanups()

    def test_official_control_missing_stop_without_reload(self):
        f,p,canvas=self.live()
        with patch.object(s,'pixels',side_effect=s.CanvasUnreadable):
            src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        with patch.object(g,'_full_size_action',side_effect=g.DownloadControlMissing("missing")),self.assertRaises(WorkerStopRequested):
            worker.download_gemini_image(p,canvas.raw_path(f.dest),src)
        self.wait.assert_called_once()
        self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])

    def test_existing_canonical_not_replaced(self):
        f,p,canvas=self.live()
        src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        raw=canvas.raw_path(f.dest)
        worker.download_gemini_image(p,raw,src)
        f.dest.write_bytes(b"owner")
        with self.assertRaises(WorkerStopRequested):
            worker._publish_live(canvas,raw,f.dest,f.source,p._live_result_check)
        self.assertEqual(f.dest.read_bytes(),b"owner")
        self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])

    def test_continue_finds_official_action_once(self):
        f,p,canvas=self.live()
        src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        self.wait.side_effect=None
        with patch.object(g,"_full_size_action",side_effect=[g.DownloadControlMissing("absent"),g.DownloadControlMissing("absent"),
                p.get_by_role("button",name="Download full size")]):
            worker.download_gemini_image(p,canvas.raw_path(f.dest),src)
        self.assertEqual(self.wait.call_count,2)
        self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])
        self.assertFalse(s.offer(worker.CFG,f.root))

    def test_stop_saves_verified_receipt_only(self):
        f,p,canvas=self.live()
        src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        with patch.object(g,"_full_size_action",side_effect=g.DownloadControlMissing("absent")),self.assertRaises(WorkerStopRequested):
            worker.download_gemini_image(p,canvas.raw_path(f.dest),src)
        self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])
        self.assertEqual(s.offer(worker.CFG,f.root),f.source.name)

    def test_later_pixel_mismatch_blocks_click(self):
        f,p,canvas=self.live()
        src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        with patch.object(s,"pixels",side_effect=["a"*64,"b"*64]),self.assertRaises(WorkerStopRequested):
            worker.download_gemini_image(p,canvas.raw_path(f.dest),src)
        self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])

    def test_real_tainted_canvas_is_not_a_receipt(self):
        f,p,canvas=self.live()
        p.route("https://offline.invalid/preview",lambda route:route.fulfill(body=f.data,content_type="image/jpeg"))
        p.locator("model-response img").evaluate("async im=>{im.src='https://offline.invalid/preview';await im.decode()}")
        with self.assertRaises(s.CanvasUnreadable):
            s.pixels(p.locator("model-response img"))
        src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
        self.assertIsNone(p._live_result_receipt)
        self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])

    def test_hidden_account_downloads_without_reload(self):
        f,p,canvas=self.live()
        p.locator('a').evaluate("e=>e.hidden=true")
        with patch.object(s,'visible_identity',side_effect=AssertionError("no account lookup")):
            src=g._saved_image(p,p.url,g.IMAGE_PROMPT)
            self.assertIsNotNone(p._live_result_receipt)
            p.locator('a').evaluate("e=>e.remove()")
            worker.download_gemini_image(p,canvas.raw_path(f.dest),src)
        self.wait.assert_not_called()
        self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])

    def test_failed_attempt_clears_live_state(self):
        f,p,_,_,_=self.fixture(upload=True)
        self.assertTrue(p._live_upload_fingerprint)
        with patch.object(g,"new_chat"), patch.object(g,"upload",side_effect=g.Paused("offline")), self.assertRaises(g.Paused):
            g.prepare_image(p,f.source)
        self.assertIsNone(p._live_upload_fingerprint)
        self.assertIsNone(p._live_result_check)
        self.assertIsNone(p._live_result_receipt)

    def run_worker(self, *, mutate=False, fixed=True, verified=True):
        f,p,h,cfg,canvas=self.fixture()
        if not verified:
            del cfg['gemini_accounts'][0]['verified_email']
            del cfg['gemini_accounts'][0]['verified_profile_dir']
        cfg.update(after_translation_seconds=0, after_transcription_seconds=0,
                   fixed_canvas_enabled=fixed)
        original=f.source.read_bytes()
        # The result appears while Gemini still displays the Stop button.
        f.html=f.html.replace("im.alt=photo.files[0].name", "im.alt='uploaded image'").replace(
            "'/app/fixture-' + photo.files[0].name.replace(/[^a-zA-Z0-9_-]/g, '_')", "'/app/abcdef1234567890'")
        f.html+="""
        <a hidden aria-label="Google Account: Test (test@example.org)">Test</a>
        <button hidden aria-label="Tài khoản Google: Test (test@example.org)">Test</button>
        <button aria-label="Tải xuống" onclick="window.wrong=true">Outside</button>
        <div role="menu" id="pop" hidden>
          <button role="menuitem" onclick="downloads++;location.href='/file'">Tải xuống</button>
          <button role="menuitem">Sao chép</button>
          <button role="menuitem">Chia sẻ</button>
          <button role="menuitem">Tạo ảnh động</button>
        </div>
        <script>
        window.downloads=0;
        send.addEventListener('click',()=>{
          if (sent.length!==3) return;
          const r=document.querySelector('model-response:last-of-type');
          const im=r.querySelector('img');
          const box=document.createElement('div');
          box.append(im);
          box.insertAdjacentHTML('beforeend','<div><button>Chỉnh sửa</button><button aria-haspopup="menu" onclick="pop.hidden=false">⋯</button></div>');
          r.replaceChildren(box);
          r.insertAdjacentHTML('beforeend','<button aria-label="Stop generating">Stop</button>');
        });
        </script>"""
        p.goto(g.URL)
        out=io.StringIO()
        submit=g.submit
        def fast(*args,**kwargs):
            result=submit(*args,**dict(kwargs,stable=.05,timeout=8))
            if mutate and kwargs.get("image"):
                f.source.write_bytes(fixtures.image_bytes(size=(200,230)))
            return result
        settings=h/'run_configs'/'offline.json'
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ,{g.STOP_FILE_ENV:str(h/'stop'),
                "BATCH_TRANSLATOR_SETTINGS_FILE":str(settings)}))
            stack.enter_context(patch.multiple(worker,CFG=cfg,SERVICE='gemini',DOWNLOAD_FOLDER=str(h),
                PROGRESS_FILE=str(h/'progress.csv'),RUN_MODE='main'))
            stack.enter_context(patch.object(worker.fixed_canvas,'active_plan',return_value=canvas if fixed else None))
            stack.enter_context(patch.object(g,'submit',fast))
            stack.enter_context(patch.object(g,'sleep',lambda seconds:p.wait_for_timeout(min(100,seconds*1000))))
            wait=stack.enter_context(patch.object(g,'wait_for_continue',side_effect=AssertionError("no confirmation")))
            stack.enter_context(patch.object(p,'goto',side_effect=AssertionError('no reload')))
            stack.enter_context(redirect_stdout(out))
            try:
                if mutate:
                    with self.assertRaisesRegex(g.Paused,"tệp nguồn đã thay đổi"):
                        worker.process_one(p,{f.source:1},f.source)
                else:
                    worker.process_one(p,{f.source:1},f.source)
            except BaseException:
                print(out.getvalue()[-900:],file=__import__('sys').stderr)
                raise
        self.assertEqual(p.evaluate('sent'),list(g._STEPS))
        self.assertEqual(p._live_upload_fingerprint,(len(original),s.digest(original)))
        self.assertFalse(p.evaluate("!!window.wrong"))
        self.assertFalse(s.offer(cfg,h))
        wait.assert_not_called()
        self.assertNotIn("MANUAL_ACTION_REQUIRED",out.getvalue())
        if mutate:
            self.assertFalse(f.dest.exists())
            self.assertEqual(p.evaluate("downloads"),0)
        else:
            self.assertEqual(p.evaluate("downloads"),1)
            if fixed:
                canvas.require_final(f.dest,decode=True)
                self.assertEqual(canvas.raw_path(f.dest).read_bytes(),f.data)
            else:
                self.assertTrue(worker.is_valid_image_file(f.dest))
            self.assertEqual((h/'progress.csv').read_text('utf-8-sig').count(f.dest.name),1)

    def test_worker_full_upload_busy_live_menu(self):
        self.run_worker()

    def test_worker_without_cached_email(self):
        self.run_worker(verified=False)

    def test_worker_changed_local_source(self):
        self.run_worker(mutate=True)

    def test_worker_nonfixed_downloads(self):
        self.run_worker(fixed=False)
