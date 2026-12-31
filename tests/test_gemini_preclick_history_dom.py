"""Offline intercepted Chromium pre-hover history proof fixtures."""
import unittest
from unittest.mock import patch
import gemini_web as g
import test_gemini_download_viewport_dom as fixture_module


class PreclickHistoryDOM(unittest.TestCase):
    setUpClass = classmethod(fixture_module.DownloadViewport.setUpClass.__func__)
    fixture = fixture_module.DownloadViewport.fixture
    prepare = fixture_module.DownloadViewport.prepare

    def exercise(self, scenario, accepted):
        f,p,h,canvas,src=self.prepare('stable')
        p.evaluate("""scenario=>{
          const response=document.querySelector('model-response');
          response.style.cssText='display:block;min-height:48px';
          const body=document.createElement('span');body.textContent=response.textContent;
          response.replaceChildren(body);
          const spacer=document.createElement('div');spacer.style.height='4000px';response.after(spacer);
          body.style.display='none';
          if(scenario==='absent_raw')body.textContent='';
          window.historyScans=0;
          window.addEventListener('scroll',()=>{
            const b=response.getBoundingClientRect();
            if(b.bottom>0 && b.top<innerHeight){
              historyScans++;
              if(scenario==='never_render')return;
              if(scenario==='changed_text')body.textContent='Different answer';
              if(scenario==='changed_source')document.querySelector('user-query img').src+='x';
              if(scenario==='changed_result')document.querySelector('model-response img').src+='x';
              if(scenario==='changed_nodes'){response.replaceWith(response.cloneNode(true));return;}
              body.style.display='inline';
            }
          });
          window.scrollTo(0,document.body.scrollHeight);
        }""",scenario)
        diag={};self.assertIsNone(g._history(p,diag),diag)
        self.assertEqual(diag.get('prior_response_kind'),'empty',diag)
        result_diag={}
        with patch.object(g,'submit',side_effect=AssertionError('no dispatch')):
            proof=g._capture_download_proof(p,src,result_diag)
        self.assertEqual(bool(proof),accepted,result_diag)
        if accepted:
            self.assertEqual(result_diag['capture'],'verified')
            self.assertGreater(p.evaluate('historyScans'),0)
            proof[1].dispose()
        self.assertEqual(p.evaluate('[downloads,sent]'),[0,[]])
        self.assertFalse(f.dest.exists())

    def test_existing_offscreen_prior_render_pins_original_pixels(self):self.exercise('render',True)
    def test_missing_raw_stays_unverified(self):self.exercise('absent_raw',False)
    def test_never_render_stays_unverified(self):self.exercise('never_render',False)
    def test_changed_text_stays_unverified(self):self.exercise('changed_text',False)
    def test_changed_node_stays_unverified(self):self.exercise('changed_nodes',False)
    def test_changed_source_stays_unverified(self):self.exercise('changed_source',False)
    def test_changed_result_stays_unverified(self):self.exercise('changed_result',False)

if __name__=='__main__':unittest.main()
