"""Real static Chromium P3 timeout fixtures; every request intercepted."""
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import gemini_web as g
import run_chatgpt_batch as worker
import test_saved_result_browser as fixture
from worker_control import WorkerStopRequested


class TimeoutReview(unittest.TestCase):
    setUpClass = classmethod(fixture.Browser.setUpClass.__func__)
    fixture = fixture.Browser.fixture

    def exercise(self, scenario, *, no_response=False, interactive=True, delayed_readback=False):
        f,p,h,cfg,canvas=self.fixture(upload=True)
        p._automatic_batch=True
        p.evaluate("""noResponse=>{
            const q=document.querySelectorAll('user-query')[2], r=document.querySelectorAll('model-response')[2];
            window.lateHtml=r.innerHTML; q.remove();r.remove(); window.downloads=0;
            send.onclick=()=>{
                const e=document.querySelector('.ql-editor'), u=document.createElement('user-query');
                sent.push(e.innerText);u.textContent=e.innerText;e.innerText='';document.body.append(u);
                if(!noResponse)document.body.append(document.createElement('model-response'));
            };
            window.late=()=>{
                let r=document.querySelectorAll('model-response')[2];
                if(!r){r=document.createElement('model-response');document.body.append(r);}
                r.innerHTML=lateHtml;
                r.querySelector('button[aria-label="Download full size"]').addEventListener('click',()=>downloads++);
            };
        }""",no_response)
        self.assertTrue(g._history(p))
        log=io.StringIO()
        calls=[]
        def owner(_):
            calls.append(1)
            self.assertFalse(p.is_closed())
            self.assertEqual(p.evaluate('sent'),[g.IMAGE_PROMPT])
            self.assertFalse(f.dest.exists())
            if len(calls)>1:
                raise WorkerStopRequested()
            if scenario=='no_image':
                return
            p.evaluate("late()")
            if scenario=='edited_prior':
                p.evaluate("document.querySelector('model-response').textContent='changed'")
            elif scenario=='changed_source':
                p.evaluate("document.querySelector('user-query img').src += '#changed'")
            elif scenario=='changed_chat':
                p.evaluate("history.pushState({},'','/app/aaaaaaaaaaaa')")
            elif scenario=='changed_p3':
                p.evaluate("document.querySelectorAll('user-query')[2].append(' changed')")
            elif scenario=='replaced_p3':
                p.evaluate("const q=document.querySelectorAll('user-query')[2];q.replaceWith(q.cloneNode(true))")
            elif scenario=='refusal':
                p.evaluate("document.querySelectorAll('model-response')[2].textContent='I cannot fulfill this request due to copyright policy.'")
            elif scenario=='quota':
                p.evaluate("document.querySelectorAll('model-response')[2].textContent='You have reached your image generation limit.'")
            elif scenario=='security':
                p.evaluate("document.querySelectorAll('model-response')[2].textContent='Unusual activity. Verify you are human.'")
        # Simulate the transient semantic readback failure while keeping the
        # actual browser's immutable pre-dispatch and sent-query DOM proof.
        identity=g._timeout_sent_identity
        observed=[]
        def readback(*args, **kwargs):
            if delayed_readback and not observed:
                anchor=args[2]
                self.assertTrue(anchor["pinned"])
                self.assertTrue(anchor["pixels"])
                self.assertFalse(kwargs.get("allow_pin",True))
                observed.append(1)
                anchor["sent_status"]="history_or_original_nodes"
                return None
            return identity(*args,**kwargs)
        # All browser traffic is fixture data; no actual Gemini request.
        with patch.object(g,'_timeout_sent_identity',side_effect=readback), patch.dict(os.environ,{g.STOP_FILE_ENV:str(h/'stop')} if interactive else {},clear=False), \
             patch.object(g,'wait_for_continue',side_effect=owner) as wait, \
             patch.object(g,'check_usage'), redirect_stdout(log):
            if not interactive:
                os.environ.pop(g.STOP_FILE_ENV,None)
                with self.assertRaises(g.Paused):
                    g.submit(p,g.IMAGE_PROMPT,"Tạo ảnh",image=True,timeout=.8,stable=.1)
                wait.assert_not_called()
            elif scenario=='late':
                src=g.submit(p,g.IMAGE_PROMPT,"Tạo ảnh",image=True,timeout=.8,stable=.1)
                self.assertTrue(src)
                raw=canvas.raw_path(f.dest)
                worker.download_gemini_image(p,raw,src)
                self.assertEqual(raw.read_bytes(),f.data)
                self.assertTrue(p._download_recovered)
                wait.assert_called_once()
            else:
                with self.assertRaises((WorkerStopRequested,g.Paused,g.ProviderResponseError)) as raised:
                    g.submit(p,g.IMAGE_PROMPT,"Tạo ảnh",image=True,timeout=.8,stable=.1)
                self.assertGreaterEqual(len(calls),1)
                self.assertNotIsInstance(raised.exception,g.QuotaExhausted)
                if scenario in ('quota','security','refusal'): self.assertEqual(len(calls),1)
                self.assertFalse(f.dest.exists())
        self.assertEqual(p.evaluate('sent'),[g.IMAGE_PROMPT])
        self.assertEqual(p.evaluate('downloads'),1 if scenario=='late' else 0)
        if interactive:self.assertIn('MANUAL_ACTION_REQUIRED',log.getvalue())

    def test_late_exact_image(self):self.exercise('late')
    def test_late_exact_image_without_response_at_timeout(self):self.exercise('late',no_response=True)
    def test_late_exact_image_after_initial_history_unavailable(self):
        self.exercise('late',delayed_readback=True)
    def test_replaced_p3_after_initial_history_unavailable_is_not_adopted(self):
        self.exercise('replaced_p3',delayed_readback=True)
    def test_refusal_after_initial_history_unavailable_is_not_adopted(self):
        self.exercise('refusal',delayed_readback=True)
    def test_no_image_stays_held(self):self.exercise('no_image')
    def test_changed_prior_stays_held(self):self.exercise('edited_prior')
    def test_changed_source_stays_held(self):self.exercise('changed_source')
    def test_changed_chat_stays_held(self):self.exercise('changed_chat')
    def test_changed_p3_stays_held(self):self.exercise('changed_p3')
    def test_replaced_p3_stays_held(self):self.exercise('replaced_p3')
    def test_refusal_not_saved(self):self.exercise('refusal')
    def test_quota_not_saved(self):self.exercise('quota')
    def test_security_not_saved(self):self.exercise('security')
    def test_noninteractive_timeout(self):self.exercise('no_image',interactive=False)

