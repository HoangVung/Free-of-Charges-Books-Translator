import io
from contextlib import redirect_stdout
import unittest
import test_gemini_web as fixtures
from gemini_live_identity import diagnostic, matches


class Identity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GeminiWebTests.setUpClass()
        cls.addClassCleanup(fixtures.GeminiWebTests.doClassCleanups)

    def test_categories_never_trust_menu_text_or_print_email(self):
        f = fixtures.GeminiWebTests('test_three_turns_full_resolution_normalized_and_recorded')
        f.setUp()
        self.addCleanup(f.doCleanups)
        p = f.page
        button = '<button aria-label="Google Account: Name (a@example.org)">Avatar</button>'
        for html, category in [
            ('', 'missing'), ('<div hidden>'+button+'</div>', 'hidden'),
            ('<a aria-label="Tài khoản Google: Name">a@example.org</a>', 'label_without_email'),
            (button*2, 'ambiguous'), (button+button.replace('a@','b@'), 'conflicting'),
            (button, 'single')]:
            with self.subTest(category=category):
                p.set_content(html+'<div role="menu">a@example.org</div>')
                self.assertEqual(diagnostic(p)['category'], category)
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(matches(p, 'a@example.org'), category == 'single')
                    self.assertFalse(matches(p, 'b@example.org'))
                self.assertNotIn('@', out.getvalue())
                self.assertNotIn('Name', out.getvalue())

