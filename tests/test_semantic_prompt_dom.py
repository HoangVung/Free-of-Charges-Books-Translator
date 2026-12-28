"""Semantic exact prompt extraction, intercepted local Chromium fixtures only."""
import io,os,unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from PIL import Image
import gemini_web as g
import run_chatgpt_batch as worker
import test_gemini_web as fixture_mod
from test_image_results import image_url
from worker_control import WorkerStopRequested

class SemanticPromptDom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_mod.GeminiWebTests.setUpClass();cls.addClassCleanup(fixture_mod.GeminiWebTests.doClassCleanups)
    def setUp(self):
        self.f=fixture_mod.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded');self.f.setUp();self.addCleanup(self.f.doCleanups);self.page=self.f.page
        self.p1,self.p2,self.p3=g._STEPS;self.stop=self.f.root/'stop';self.stream=io.StringIO()
        g.prepare_image(self.page,self.f.source);g.submit(self.page,self.p1,'Copy',attached=True,timeout=6,stable=.05)
        self.query=self.page.locator(g.QUERY).first;self.query.locator('img').evaluate("el=>el.alt='localized description'")
    def markup(self,mode):
        self.query.evaluate("""(q,args)=>{
            const image=q.querySelector('img');const prompt=args[0];q.replaceChildren();
            if(args[1]==='attachment'){
                const wrap=document.createElement('file-preview');wrap.append(image);const label=document.createElement('span');label.textContent=args[2];wrap.append(label);q.append(wrap);
            }else q.append(image);
            if(args[1]==='flat')q.append(document.createTextNode(prompt));
            else {const section=document.createElement('div');section.className='query-text';const line=document.createElement('p');line.className='query-text-line';line.textContent=prompt;section.append(line);q.append(section);}
            if(args[1]==='role'||args[1]==='flat'){
                const role=document.createElement('span');role.className='cdk-visually-hidden';role.style.display='none';role.textContent='You said';q.append(role);
            }
        }""",[self.p1,mode,self.f.source.name])
    def submit_next(self,cb):
        with patch.dict(os.environ,{g.STOP_FILE_ENV:str(self.stop)}),patch.object(g,'wait_for_continue',side_effect=cb),redirect_stdout(self.stream):
            return g.submit(self.page,self.p2,'Translate',timeout=6,stable=.05)
    def finish(self,reason):
        calls=[]
        def owner(_):
            calls.append(1); log=self.stream.getvalue();self.assertIn('XAC NHAN ANH NGUON',log);self.assertIn(reason,log)
            self.assertIsNone(self.page._book_manual_source_attestation)
            self.page.locator(g.EDITOR).fill(self.p2);self.page.locator('#send').click()
        self.submit_next(owner);self.assertEqual(calls,[1]);self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2]);self.assertTrue(self.page._book_manual_source_attestation)
        src=g.submit(self.page,self.p3,'Create image',image=True,timeout=6,stable=.05);worker.download_gemini_image(self.page,self.f.dest,src)
        self.assertEqual(self.page.evaluate('sent'),[self.p1,self.p2,self.p3]);self.assertTrue(self.f.dest.exists())
        with Image.open(self.f.dest) as im:self.assertEqual((im.format,im.size),('PNG',(840,480)))
    def deny(self,reason):
        def owner(_):
            log=self.stream.getvalue();self.assertNotIn('XAC NHAN ANH NGUON',log);self.assertIn(reason,log);self.stop.touch()
        with self.assertRaises(WorkerStopRequested):self.submit_next(owner)
        self.assertIsNone(self.page._book_manual_source_attestation);self.assertEqual(self.page.evaluate('sent'),[self.p1]);self.assertNotIn('data:image/',self.stream.getvalue())
    def test_actual_like_visible_prompt_hidden_role_metadata_manual_p2_auto_p3(self):
        self.markup('role');self.finish('exact_unique_live_semantic_prompt');self.assertNotIn('You said',self.stream.getvalue())
    def test_semantic_prompt_with_exact_attachment_filename_chip(self):
        self.markup('attachment');self.finish('exact_unique_live_semantic_prompt')
    def test_flat_live_query_exact_only_known_hidden_role_removed(self):
        self.markup('flat');self.finish('exact_live_query_with_identified_metadata')
    def test_canonically_equivalent_nfd_vietnamese_prompt(self):
        self.markup('semantic');self.query.locator('.query-text-line').evaluate('el=>el.textContent=el.textContent.normalize("NFD")')
        self.finish('legacy_exact')
    def test_foreign_visible_prefix_outside_prompt_node_blocked(self):
        self.markup('role');self.query.evaluate("q=>{const n=document.createElement('span');n.innerText='foreign prefix';q.prepend(n)}")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('foreign prefix',self.stream.getvalue())
    def test_foreign_visible_suffix_within_prompt_node_blocked(self):
        self.markup('role');self.query.locator('.query-text-line').evaluate("el=>el.append(' extra visible user words')")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('extra visible user words',self.stream.getvalue())
    def test_unknown_hidden_user_text_outside_prompt_blocked(self):
        self.markup('role');self.query.evaluate("q=>{const n=document.createElement('span');n.style.display='none';n.textContent='unknown hidden words';q.append(n)}")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('unknown hidden words',self.stream.getvalue())
    def test_unknown_hidden_user_text_inside_prompt_blocked(self):
        self.markup('role');self.query.locator('.query-text-line').evaluate("q=>{const n=document.createElement('span');n.style.display='none';n.textContent='unknown hidden words';q.append(n)}")
        self.deny('semantic_prompt_or_outside_text_mismatch')
    def test_multiple_distinct_semantic_nodes_blocked(self):
        self.markup('role');self.query.evaluate("q=>{const n=document.createElement('div');n.className='query-text';n.textContent='foreign second node';q.append(n)}")
        self.deny('multiple_semantic_prompt_nodes')
    def test_foreign_attachment_label_not_removed(self):
        self.markup('attachment');self.query.locator('file-preview span').evaluate("n=>n.textContent='other-file.png'")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('other-file.png',self.stream.getvalue())
    def test_fake_semantic_prompt_without_visible_exact_blocked(self):
        self.markup('role');self.query.locator('.query-text-line').evaluate("el=>{el.style.display='none';const n=document.createElement('span');n.textContent='actual foreign text';el.parentElement.parentElement.append(n)}")
        self.deny('semantic_prompt_or_outside_text_mismatch')

    def test_hidden_exact_legacy_prompt_with_foreign_visible_aria_text_blocked(self):
        self.markup('semantic');self.query.locator('.query-text').evaluate("el=>el.style.display='none'")
        self.query.evaluate("q=>{const n=document.createElement('span');n.setAttribute('aria-hidden','true');n.textContent='foreign visible words';q.append(n)}")
        # Legacy detached clone used to match exactly after deleting aria-hidden.
        self.deny('semantic_or_visible_text_unverified')
        self.assertIn('"manual_history_prompt_dom_legacy_exact": true',self.stream.getvalue())
    def test_flat_visible_exact_but_unknown_hidden_user_text_blocked(self):
        self.markup('flat');self.query.evaluate("q=>{const n=document.createElement('span');n.style.display='none';n.textContent='unknown hidden words';q.append(n)}")
        self.deny('semantic_or_visible_text_unverified')
