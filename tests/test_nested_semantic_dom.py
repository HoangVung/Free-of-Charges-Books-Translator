"""Nested semantic metadata proof; offline intercepted Chromium only."""
import test_semantic_prompt_dom as base

class NestedSemanticDom(base.SemanticPromptDom):
    def nested(self):
        self.markup('attachment')
        self.query.evaluate("""q=>{
            const outer=q.querySelector('.query-text'), wrapper=q.querySelector('file-preview');
            outer.prepend(wrapper);
            const role=document.createElement('span');role.className='cdk-visually-hidden';role.style.display='none';
            role.textContent='You said';outer.append(role);
        }""")
    def test_nested_exact_child_known_metadata_manual_p2_auto_p3(self):
        self.nested()
        self.finish('exact_nested_semantic_with_identified_metadata')
        self.assertIn('prompt_dom_structure',self.stream.getvalue())
        self.assertNotIn('You said',self.stream.getvalue())
    def test_nested_unknown_visible_residual_blocked(self):
        self.nested();self.query.locator('.query-text').evaluate("n=>n.prepend('extra user text')")
        self.deny('semantic_prompt_or_outside_text_mismatch')
        log=self.stream.getvalue();self.assertIn('prompt_dom_structure',log);self.assertNotIn('extra user text',log)
    def test_nested_unknown_hidden_residual_blocked(self):
        self.nested();self.query.locator('.query-text').evaluate("n=>{const x=document.createElement('span');x.style.display='none';x.textContent='hidden unknown text';n.append(x)}")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('hidden unknown text',self.stream.getvalue())
    def test_nested_wrong_attachment_name_blocked(self):
        self.nested();self.query.locator('file-preview span').evaluate("n=>n.textContent='foreign-file.jpg'")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('foreign-file.jpg',self.stream.getvalue())
    def test_nested_two_semantic_leaves_blocked(self):
        self.nested();self.query.locator('.query-text').evaluate("n=>{const x=n.querySelector('.query-text-line').cloneNode(true);n.append(x)}")
        self.deny('semantic_prompt_or_outside_text_mismatch')
    def test_nested_nonsemantic_exact_leaf_not_enough(self):
        self.nested();self.query.locator('.query-text-line').evaluate("n=>{n.className='unidentified';}")
        # The outer semantic node itself is exact after known wrappers removal only
        # when wrapper is outside the selected semantic node; here it is not.
        self.deny('semantic_prompt_or_outside_text_mismatch')
    def test_nested_unknown_aria_hidden_label_not_removed(self):
        self.nested();self.query.locator('.query-text').evaluate("n=>{const x=document.createElement('span');x.setAttribute('aria-hidden','true');x.textContent='foreign hidden aria label';n.append(x)}")
        self.deny('semantic_prompt_or_outside_text_mismatch');self.assertNotIn('foreign hidden aria label',self.stream.getvalue())
    def test_nested_hidden_extra_within_exact_leaf_blocked(self):
        self.nested();self.query.locator('.query-text-line').evaluate("n=>{const x=document.createElement('span');x.hidden=true;x.textContent='hidden inside';n.append(x)}")
        self.deny('semantic_prompt_or_outside_text_mismatch')
