"""Offline profile menu fixtures: all requests intercepted, dummy account only."""
import unittest, os
from playwright.sync_api import sync_playwright
from profile_identity import visible_identity, inspect_login
from unittest.mock import Mock

ROOT='<button data-testid="profile-menu-button" id="profile" aria-haspopup="menu" aria-expanded="true" aria-controls="account-menu">Avatar</button>'
ROOT_MENU='<div role="menu" id="account-menu" aria-labelledby="profile"><div>Example Person</div><div>sample@example.invalid</div><div role="menuitem">Pro</div><div id="workspace-toggle" role="menuitem" aria-haspopup="menu" aria-expanded="true" aria-controls="workspace-menu">Personal account</div></div>'
SUBMENU='<div role="menu" id="workspace-menu" aria-labelledby="workspace-toggle"><div role="menuitemradio" aria-checked="true">Personal account</div><div role="menuitemradio" aria-checked="false">Different Business</div></div>'
COMPOSER='<div id="prompt-textarea" contenteditable="true">never-read@example.invalid</div>'
class PortalTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.pw=sync_playwright().start()
  cls.browser=cls.pw.chromium.launch(headless=True, executable_path=os.getenv("BATCH_TEST_BROWSER"))
 @classmethod
 def tearDownClass(cls):
  cls.browser.close();cls.pw.stop()
 def setUp(self):
  self.ctx=self.browser.new_context()
  self.addCleanup(self.ctx.close)
  self.ctx.route('**/*',lambda route:route.fulfill(status=200,content_type='text/html',body='<html><body></body></html>'))
  self.page=self.ctx.new_page();self.page.goto('https://chatgpt.com/')
 def check(self,markup,expected):
  self.page.set_content(markup+COMPOSER);self.assertEqual(visible_identity(self.page,'chatgpt'),expected)
 def test_avatar_plus_portal_workspace_menu(self):
  self.check(ROOT+ROOT_MENU+SUBMENU,('sample@example.invalid','Personal account'))
 def test_aria_labelledby_portal_without_controls(self):
  self.check(ROOT.replace(' aria-controls="account-menu"','')+ROOT_MENU.replace(' aria-controls="workspace-menu"','')+SUBMENU,('sample@example.invalid','Personal account'))
 def test_two_menus_no_link(self):
  self.check(ROOT+ROOT_MENU+SUBMENU.replace('workspace-menu','unrelated').replace('workspace-toggle','other'),('',''))
 def test_other_menu_not_used(self):
  other='<div role="menu"><div>other@example.invalid</div><div role="menuitemradio" aria-checked="true">Business</div></div>'
  self.check(ROOT+ROOT_MENU+SUBMENU+other,('sample@example.invalid','Personal account'))
 def test_ambiguous_two_active_rows(self):
  self.check(ROOT+ROOT_MENU+SUBMENU.replace('aria-checked="false"','aria-checked="true"').replace('Different Business','Business'),('sample@example.invalid',''))
 def test_no_checked_no_inference_from_pro_badge(self):
  self.check(ROOT+ROOT_MENU+SUBMENU.replace('aria-checked="true"','aria-checked="false"'),('sample@example.invalid',''))
 def test_conflicting_email(self):
  self.check(ROOT+ROOT_MENU+SUBMENU.replace('Personal account</div>','Personal account</div><div>other@example.invalid</div>',1),('','Personal account'))
 def test_no_open_avatar(self):
  self.check(ROOT.replace('aria-expanded="true"','aria-expanded="false"')+ROOT_MENU+SUBMENU,('',''))
 def test_fake_menu_unlinked_root(self):
  self.check(ROOT.replace('aria-controls="account-menu"','aria-controls="absent"')+ROOT_MENU.replace('aria-labelledby="profile"','aria-labelledby="other"')+SUBMENU,('',''))
 def test_existing_single_menu(self):
  self.check(ROOT+'<div role="menu"><div>sample@example.invalid</div><div data-testid="workspace-item" aria-selected="true">Example Business</div></div>',('sample@example.invalid','Example Business'))
 def test_single_menu_personal_account(self):
  self.check(ROOT+'<div role="menu"><div>sample@example.invalid</div><div role="menuitemradio" aria-checked="true">Personal account</div></div>',('sample@example.invalid','Personal account'))
 def test_nested_dom_menu(self):
  self.check(ROOT+ROOT_MENU[:-6]+SUBMENU+'</div>',('sample@example.invalid','Personal account'))
 def test_data_state_checked_radio(self):
  self.check(ROOT+ROOT_MENU+SUBMENU.replace('aria-checked="true"','data-state="checked"'),('sample@example.invalid','Personal account'))
 def test_unselected_decorative_tick_ignored(self):
  self.check(ROOT+ROOT_MENU+SUBMENU.replace('aria-checked="true"','').replace('Personal account</div>','Personal account ✓</div>'),('sample@example.invalid',''))
 def test_unlinked_nested_chat_text_not_read(self):
  extra='<div role="menu"><div>wrong@example.invalid</div><div role="menuitemradio" aria-checked="true">Business</div></div>'
  self.check(ROOT+ROOT_MENU[:-6]+extra+'</div>'+SUBMENU,('sample@example.invalid','Personal account'))
 def test_wrong_origin_no_identity(self):
  self.page.goto('https://example.invalid/');self.page.set_content(ROOT+ROOT_MENU+SUBMENU);self.assertEqual(visible_identity(self.page,'chatgpt'),('',''))
 def test_inspect_login_waits_and_emits_existing_session_identity(self):
  wait=Mock(side_effect=lambda _:self.page.set_content(ROOT+ROOT_MENU+SUBMENU+COMPOSER))
  def ready(page,service,timeout):wait.assert_called_once();return True
  emit=Mock()
  self.assertIs(inspect_login(self.page,'chatgpt',wait,ready,emit,'test-account','dummy-profile'),self.page)
  emit.assert_called_once_with('account_identity_checked',service='chatgpt',account_id='test-account',profile_dir='dummy-profile',email='sample@example.invalid',workspace='Personal account',workspace_type='Personal')
 def test_gemini_unchanged(self):
  self.page.goto('https://gemini.google.com/');self.page.set_content('<button aria-label="Google Account: Example (sample@example.invalid)">Avatar</button>')
  self.assertEqual(visible_identity(self.page,'gemini'),('sample@example.invalid',''))
if __name__=='__main__':unittest.main()
