"""Offline static Chromium fixtures; all requests intercepted, no provider."""
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import gemini_web as g
import run_chatgpt_batch as worker
import test_saved_result_browser as fixture
from worker_control import WorkerStopRequested


class DownloadViewport(unittest.TestCase):
    setUpClass = classmethod(fixture.Browser.setUpClass.__func__)
    fixture = fixture.Browser.fixture

    def prepare(self, scenario):
        f,p,h,cfg,canvas = self.fixture(upload=True)
        p._book_chat=p.url
        p._book_source=f.source.name
        p._automatic_batch=True
        src=p.locator("model-response img").evaluate("im=>im.currentSrc||im.src")
        p._direct_result=(p.url,src)
        p.evaluate("""scenario=>{
            const q=document.querySelector('user-query'), im=q.querySelector('img');
            const text=q.textContent;
            q.replaceChildren(im);
            const outer=document.createElement('div');
            outer.className='query-text';
            outer.innerHTML='<h2 class="cdk-visually-hidden"></h2><p class="query-text-line" aria-hidden="true"><span></span></p>';
            outer.firstChild.textContent='Bạn đã nói '+text;
            outer.lastChild.firstChild.textContent=text;
            q.append(outer);
            const spacer=document.createElement('div');spacer.style.height='3000px';q.after(spacer);
            window.downloads=0;window.viewportScans=0;
            let clicked=false;
            window.addEventListener('scroll',()=>{
                if(clicked && q.getBoundingClientRect().bottom>0){
                    window.viewportScans++;
                    if(scenario==='node_replaced'){
                        q.replaceWith(q.cloneNode(true));
                        return;
                    }
                    if(scenario==='text_changed')outer.lastChild.firstChild.textContent='Different message';
                    outer.lastChild.style.display='block';
                }
            });
            const download=document.querySelector('button[aria-label="Download full size"]');
            download.onclick=()=>{
                downloads++;
                clicked=true;
                if(scenario!=='stable'){
                    outer.lastChild.style.display='none';
                    window.scrollTo(0,document.body.scrollHeight);
                }
                if(scenario==='extra_hidden_turn'){
                    const extra=document.createElement('user-query');
                    extra.style.display='none';extra.textContent='Unknown fourth turn';
                    document.body.append(extra);
                }
                if(scenario==='changed_source')im.src=im.src+'#different-src';
                if(scenario==='changed_result_uri'){
                    const ri=document.querySelector('model-response img');
                    ri.src=ri.src+'#different-src';
                }
                if(scenario==='count_changed')document.querySelector('model-response').remove();
                location.href='/file';
            }
        }""",scenario)
        diag={}
        self.assertTrue(g._history(p,diag),diag)
        return f,p,h,canvas,src

    def exercise(self,scenario,success):
        f,p,h,canvas,src=self.prepare(scenario)
        raw=canvas.raw_path(f.dest)
        log=io.StringIO()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(h/'stop')}), \
             patch.object(g,'submit',side_effect=AssertionError("no dispatch")), \
             patch.object(g,'wait_for_continue',side_effect=WorkerStopRequested) as wait, redirect_stdout(log):
            if success:
                worker.download_gemini_image(p,raw,src)
                self.assertEqual(raw.read_bytes(),f.data)
                self.assertEqual(p._download_recovered,scenario!='stable')
                wait.assert_not_called()
            else:
                with self.assertRaises((WorkerStopRequested,g.Paused)):
                    worker.download_gemini_image(p,raw,src)
                self.assertFalse(raw.exists())
                wait.assert_called_once()
        self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])
        self.assertFalse(p._book_render_turns)
        self.assertNotIn(p.url,log.getvalue())
        self.assertNotIn(g.TRANSCRIPTION_PROMPT,log.getvalue())
        return p,log.getvalue()

    def test_stable_uri_accepts_full_size_as_before(self):
        self.exercise('stable',True)

    def test_exact_offscreen_history_reobserved_accepts_same_uri_full_size(self):
        p,log=self.exercise('viewport',True)
        self.assertGreater(p.evaluate('viewportScans'),0)

    def test_added_hidden_turn_during_viewport_fails_closed(self):
        self.exercise('extra_hidden_turn',False)

    def test_edited_prompt_during_viewport_fails_closed(self):
        self.exercise('text_changed',False)

    def test_replaced_node_during_viewport_fails_closed(self):
        self.exercise('node_replaced',False)

    def test_removed_response_fails_closed(self):
        self.exercise('count_changed',False)

    def test_changed_source_uri_fails_closed(self):
        self.exercise('changed_source',False)

    def test_rotated_result_uri_full_size_mismatch_fails_closed(self):
        self.exercise('changed_result_uri',False)

    def exercise_prior_response(self, scenario, success):
        f,p,h,canvas,src=self.prepare('stable')
        p.evaluate("""scenario=>{
            const response=document.querySelector('model-response');
            response.style.cssText='display:block;min-height:48px';
            const body=document.createElement('span');
            body.textContent=response.textContent;
            response.replaceChildren(body);
            const spacer=document.createElement('div');spacer.style.height='4000px';
            response.after(spacer);
            let clicked=false;
            window.responseScans=0;
            window.addEventListener('scroll',()=>{
                const b=response.getBoundingClientRect();
                if(clicked && b.bottom>0 && b.top<innerHeight){
                    window.responseScans++;
                    if(scenario==='never_render')return;
                    if(scenario==='changed_text')body.textContent='Different answer';
                    if(scenario==='replaced_node'){response.replaceWith(response.cloneNode(true));return;}
                    body.style.display='inline';
                }
            });
            const download=document.querySelector('button[aria-label="Download full size"]');
            download.onclick=()=>{
                downloads++;clicked=true;
                if(scenario==='text_only')body.textContent='I can only generate text';
                else if(scenario==='refusal')body.textContent='I cannot do that';
                else body.style.display='none';
                window.scrollTo(0,document.body.scrollHeight);
                if(scenario==='changed_uri')document.querySelector('model-response img').src+='x';
                if(scenario==='changed_source')document.querySelector('user-query img').src+='x';
                if(scenario==='changed_chat')history.pushState({},'', '/app/aaaaaaaaaaaa');
                if(scenario==='absent_raw')body.textContent='';
                if(scenario==='extra_turn')document.body.append(document.createElement('model-response'));
                location.href='/file';
            };
        }""",scenario)
        diag={}
        self.assertTrue(g._history(p,diag),diag)
        raw=canvas.raw_path(f.dest)
        log=io.StringIO()
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(h/'stop')}), \
             patch.object(g,'submit',side_effect=AssertionError('no dispatch')), \
             patch.object(g,'wait_for_continue',side_effect=WorkerStopRequested) as wait, redirect_stdout(log):
            if success:
                worker.download_gemini_image(p,raw,src)
                self.assertEqual(raw.read_bytes(),f.data)
                wait.assert_not_called()
            else:
                with self.assertRaises((WorkerStopRequested,g.Paused)):
                    worker.download_gemini_image(p,raw,src)
                self.assertFalse(raw.exists())
        self.assertEqual(p.evaluate('[downloads,sent]'),[1,[]])
        self.assertNotIn(p.url,log.getvalue())
        return p,log.getvalue()

    def test_render_exact_prior_response_after_download(self):
        p,log=self.exercise_prior_response('render',True)
        self.assertGreater(p.evaluate('responseScans'),0)

    def test_prior_response_remains_empty(self):
        self.exercise_prior_response('never_render',False)

    def test_prior_response_text_only_never_accepted(self):
        self.exercise_prior_response('text_only',False)

    def test_prior_response_refusal_never_accepted(self):
        self.exercise_prior_response('refusal',False)

    def test_prior_response_changed_text_never_accepted(self):
        self.exercise_prior_response('changed_text',False)

    def test_prior_response_replaced_node_never_accepted(self):
        self.exercise_prior_response('replaced_node',False)

    def test_prior_response_changed_result_uri_never_accepted_for_full_size(self):
        self.exercise_prior_response('changed_uri',False)

    def test_prior_response_extra_turn_never_accepted(self):
        self.exercise_prior_response('extra_turn',False)

    def test_prior_response_changed_source_never_accepted(self):
        self.exercise_prior_response('changed_source',False)

    def test_prior_response_changed_chat_never_accepted(self):
        self.exercise_prior_response('changed_chat',False)

    def test_prior_response_missing_raw_never_accepted(self):
        self.exercise_prior_response('absent_raw',False)
