import unittest
from unittest.mock import MagicMock
from profile_identity import visible_identity, inspect_login
from desktop.runtime import normalize_chatgpt_accounts, make_default_settings, apply_form_settings
from pathlib import Path
import tempfile

class TestIdentity(unittest.TestCase):
    def test_redirected_login_starts_event_on_own_line(self):
        import io
        from contextlib import redirect_stdout
        stream = io.StringIO()
        with redirect_stdout(stream):
            inspect_login(MagicMock(), "gemini", lambda prompt: print(prompt, end=""),
                          lambda page, **kwargs: False,
                          lambda event, **kwargs: print("__ACCOUNT_EVENT__=" + event), "a", "p")
        self.assertEqual(stream.getvalue().splitlines()[-2:], [
            "Cho xac nhan kiem tra tai khoan...", "__ACCOUNT_EVENT__=account_identity_checked"])

    def test_gemini_avatar_not_chat(self):
        page=MagicMock(url="https://gemini.google.com/app")
        avatar=MagicMock()
        avatar.get_attribute.return_value="Google Account: Example (sample@example.com)"
        page.locator.return_value.all.return_value=[avatar]
        self.assertEqual(visible_identity(page,"gemini"),("sample@example.com",""))
        other=MagicMock(); other.get_attribute.return_value="Google Account: Second (second@example.com)"
        page.locator.return_value.all.return_value=[avatar,other]
        self.assertEqual(visible_identity(page,"gemini"),("",""))

    def test_chatgpt_requires_open_profile_menu_and_selected_workspace(self):
        page=MagicMock(url="https://chatgpt.com/")
        button=MagicMock(); button.count.return_value=1; button.get_attribute.return_value="true"
        menu=MagicMock(); menu.count.return_value=1
        menu.first.inner_text.return_value="Example sample@example.com Personal Example Business"
        checked=MagicMock(); checked.inner_text.return_value="Example Business"
        checked.get_attribute.return_value="workspace-switcher"
        menu.first.locator.return_value.all.return_value=[checked]
        page.locator.side_effect=[button,menu]
        self.assertEqual(visible_identity(page,"chatgpt"),("sample@example.com","Example Business"))
        button.get_attribute.return_value="false"
        page.locator.side_effect=[button]
        self.assertEqual(visible_identity(page,"chatgpt"),("",""))
    
    def test_no_other_origin(self):
        page=MagicMock(url="https://example.com/")
        self.assertEqual(visible_identity(page,"chatgpt"),("",""))
        page.locator.assert_not_called()

    def test_inspection_waits_before_readiness_even_existing_session(self):
        page=MagicMock(url="https://gemini.google.com/app")
        wait=MagicMock(); check=MagicMock(return_value=page); emit=MagicMock()
        def assert_waited(*a,**kw): wait.assert_called_once(); return page
        check.side_effect=assert_waited
        self.assertTrue(inspect_login(page,"gemini",wait,check,emit,"x","profile"))
        wait.assert_called_once_with("")
        emit.assert_called_once()
    
    def test_legacy_worker_signature_returns_page(self):
        page=MagicMock(url="https://gemini.google.com/app")
        def old_check(page, service="chatgpt", timeout=30):
            return True
        self.assertIs(inspect_login(page,"gemini",MagicMock(),old_check,MagicMock(),"x","profile"),page)

    def test_identity_bound_to_profile_and_keeps_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            s=make_default_settings(path)
            a=s["chatgpt_accounts"][0]
            a.update(verified_email="sample@example.com",verified_workspace="Personal",verified_profile_dir=a["profile_dir"],verified_at="2026-12-24T01:00:00Z")
            self.assertEqual(normalize_chatgpt_accounts(s,path)[0]["verified_workspace"],"Personal")
            changed=apply_form_settings(s,{"profile_dir":str(path/"other")},path)
            self.assertNotIn("verified_email",changed["chatgpt_accounts"][0])

if __name__ == "__main__": unittest.main()
