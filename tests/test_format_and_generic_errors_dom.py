"""Online-service DOM simulated locally; no provider calls or account access."""
import io,json,os,unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from PIL import Image
import gemini_web as g
import run_chatgpt_batch as worker
import test_gemini_web as fixture_mod
from worker_control import WorkerStopRequested

class FormatPromptDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass();cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded');self.f.setUp();self.addCleanup(self.f.doCleanups);self.page=self.f.page
        self.p1,self.p2,self.p3=g._STEPS;self.stop=self.f.root/'stop';self.stream=io.StringIO()
        g.prepare_image(self.page,self.f.source);g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05)
        self.query=self.page.locator(g.QUERY).first;self.query.locator('img').evaluate("el=>el.alt='uploaded image description'")
    def markup(self,prompt,semantic=True):
        self.query.evaluate("""(q,args)=>{const img=q.querySelector('img');q.replaceChildren(img);if(args[1]){const n=document.createElement('div');n.className='query-text';n.textContent=args[0];q.append(n);}else{q.append(document.createTextNode(args[0]));}}""",[prompt,semantic])
    def next(self,cb):
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=cb),redirect_stdout(self.stream):
            return g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
    def deny(self):
        def owner(_):
            self.assertNotIn('XAC NHAN ANH NGUON',self.stream.getvalue());self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.next(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1])
        self.assertIn('prompt_dom_format_diagnostic',self.stream.getvalue());self.assertNotIn('data:image/',self.stream.getvalue())
    def test_only_safe_invisible_chars_both_semantic_strings_exact_manual_p2_auto_p3(self):
        prompt='\uFEFF'+self.p1[:4]+'\u200B'+self.p1[4:10]+'\u2060'+self.p1[10:]
        self.markup(prompt);calls=[]
        def owner(_):
            calls.append(1);log=self.stream.getvalue();self.assertIn('XAC NHAN ANH NGUON',log);self.assertIn('exact_unique_live_semantic_prompt_safe_format',log)
            self.assertIn('exact_after_safe_format',log);self.assertNotIn(prompt,log)
            self.page.locator(g.EDITOR).fill(self.p2);self.page.locator('#send').click()
        self.next(owner);self.assertEqual(calls,[1]);self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2])
        src=g.submit(self.page,self.p3,'Create image',image=True,timeout=6,stable=.05);worker.download_gemini_image(self.page,self.f.dest,src)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2,self.p3]);self.assertTrue(self.f.dest.exists())
        with Image.open(self.f.dest) as im:self.assertEqual((im.format,im.size),('PNG',(840,480)))
    def test_bidi_control_not_removed(self): self.markup(self.p1[:5]+'\u202e'+self.p1[5:]);self.deny()
    def test_zwj_not_removed(self): self.markup(self.p1[:5]+'\u200d'+self.p1[5:]);self.deny()
    def test_zwnj_not_removed(self): self.markup(self.p1[:5]+'\u200c'+self.p1[5:]);self.deny()
    def test_soft_hyphen_not_removed(self): self.markup(self.p1[:5]+'\u00ad'+self.p1[5:]);self.deny()
    def test_extra_words_beside_safe_chars_not_removed(self): self.markup('\u200b'+self.p1+' foreign text');self.deny()
    def test_nfkc_diagnostic_not_an_acceptance(self):
        self.markup('Ｃ'+self.p1[1:]);self.deny();self.assertIn('nfkc_exact_diagnostic',self.stream.getvalue())
    def test_semantic_raw_hidden_extra_words_rejected(self):
        self.markup('\u200b'+self.p1);self.query.locator('.query-text').evaluate("n=>{const span=document.createElement('span');span.style.display='none';span.textContent='hidden foreign';n.append(span)}");self.deny()
    def test_flat_layout_no_semantic_format_skip(self): self.markup('\u200b'+self.p1,False);self.deny()

class GenericRefusalUiDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass();cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded');self.f.setUp();self.addCleanup(self.f.doCleanups);self.page=self.f.page
        self.response='I cannot transcribe this copyrighted material.';self.p1,self.p2,self.p3=g._STEPS
    def test_generic_visible_error_preserves_private_refusal_and_no_retry(self):
        self.page.evaluate("""msg=>{const old=send.onclick;send.onclick=()=>{old();document.querySelector('model-response').innerText=msg}}""",self.response)
        stream=io.StringIO();calls=[]
        def owner(_):
            calls.append(1);self.assertFalse(self.page.is_closed());self.assertNotIn(self.response,stream.getvalue());self.assertIn('Lỗi phản hồi Gemini',stream.getvalue());self.assertEqual(self.page.evaluate('sent'),[self.p1])
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.f.root/'stop')}),patch.object(g.tempfile,'gettempdir',return_value=str(self.f.root)),patch.object(g,'wait_for_continue',side_effect=owner),redirect_stdout(stream):
            g.prepare_image(self.page,self.f.source)
            with self.assertRaises(g.ProviderResponseError) as err:g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05)
        self.assertEqual(calls,[1]);self.assertEqual(self.page.evaluate('sent'),[self.p1]);self.assertNotIn('copyright',str(err.exception).lower());self.assertIn('từ chối',err.exception.internal_reason)
        records=list(self.f.root.glob('gemini-refusal-*/response.json'));self.assertEqual(len(records),1);self.assertEqual(json.loads(records[0].read_text(encoding='utf8'))['response'],self.response)
        self.assertTrue((records[0].parent/'response.png').is_file());self.assertFalse(self.f.dest.exists())
    def test_current_history_assessed_independently_of_prior_private_event(self):
        with patch.object(g.tempfile,'gettempdir',return_value=str(self.f.root)),redirect_stdout(io.StringIO()):
            old=g._log_refusal_response('Copy',self.response,'provider_refusal')
        self.assertTrue((old/'response.json').exists())
        g.prepare_image(self.page,self.f.source)
        self.assertEqual(g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05),'Garden')
        self.assertIsNotNone(g._history(self.page));g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2]);self.assertTrue((old/'response.json').exists())

    def test_unverified_private_directory_never_writes_raw_evidence(self):
        stream=io.StringIO()
        with patch.object(g.tempfile,'gettempdir',return_value=str(self.f.root)),patch.object(g,'_secure_private_diagnostic_directory',return_value=False),redirect_stdout(stream):
            folder=g._log_refusal_response('Copy',self.response,'provider_refusal')
        self.assertIsNone(folder);self.assertNotIn(self.response,stream.getvalue());self.assertIn('Lỗi phản hồi Gemini',stream.getvalue())
        self.assertEqual(list(self.f.root.glob('gemini-refusal-*/response.json')),[])
        self.assertEqual(list(self.f.root.glob('gemini-refusal-*/response.png')),[])
