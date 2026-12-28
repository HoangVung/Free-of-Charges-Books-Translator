"""No network requests or real account data."""
import unittest
from unittest.mock import Mock
from profile_identity import inspect_login
from worker_control import WorkerStopRequested
import test_profile_identity_portal_offline as fixture

ACCOUNT=dict(id="s3", profile_dir="active", expected_workspace="Business")
MENU=fixture.ROOT_MENU+fixture.SUBMENU.replace("Personal account","Business")


class LoginEvidence(unittest.TestCase):
    setUpClass=classmethod(fixture.PortalTests.setUpClass.__func__)
    tearDownClass=classmethod(fixture.PortalTests.tearDownClass.__func__)
    setUp=fixture.PortalTests.setUp

    def inspect(self, markup, expected_waits=1, fix=None, account=ACCOUNT):
        self.emit=Mock()
        self.calls=0
        def manual(_):
            self.calls+=1
            self.emit.assert_not_called()
            if self.calls==1:
                self.page.set_content(markup + fixture.COMPOSER)
            elif fix and self.calls==2:
                self.page.set_content(fix+fixture.COMPOSER)
            else:
                raise WorkerStopRequested()
        result=inspect_login(self.page,'chatgpt',manual,lambda *a,**kw:True,
                             self.emit,'s3','active',accounts=[account])
        self.assertEqual(self.calls,expected_waits)
        return result

    def test_closed_menu_expands_once_without_any_switch(self):
        trigger=fixture.ROOT.replace('expanded="true"','expanded="false"')
        html=trigger+"<div hidden id='box'>"+MENU+"</div>"+"""
        <script>
            window.clicks=[];
            document.onclick=(e)=>{
                clicks.push(e.target.id);
                if(e.target.id==='profile'){
                    e.target.setAttribute('aria-expanded','true');
                    document.querySelector('#box').hidden=false;
                }
            }
        </script>"""
        self.assertIs(self.inspect(html),self.page)
        self.emit.assert_called_once_with('account_identity_checked',service='chatgpt',
            account_id='s3',profile_dir='active',email='sample@example.invalid',
            workspace='Business',workspace_type='Business')
        self.assertEqual(self.page.evaluate('clicks'),['profile'])

    def test_unreadable_then_rechecked(self):
        self.assertIs(self.inspect(fixture.ROOT+MENU.replace('sample@example.invalid',''),2,
                                   fixture.ROOT+MENU),self.page)
        self.emit.assert_called_once()
        self.assertEqual(self.emit.call_args.kwargs['email'],'sample@example.invalid')

    def test_same_email_wrong_workspace_stays_open_until_stop(self):
        with self.assertRaises(WorkerStopRequested):
            self.inspect(fixture.ROOT+fixture.ROOT_MENU+fixture.SUBMENU)
        self.emit.assert_not_called()

    def test_no_profile_menu_cannot_succeed_or_read_sidebar_badge(self):
        with self.assertRaises(WorkerStopRequested):
            self.inspect('<aside>Business test@example.invalid</aside>')
        self.emit.assert_not_called()

    def test_wrong_profile(self):
        self.assertIsNone(self.inspect(fixture.ROOT+MENU,account=dict(ACCOUNT,profile_dir='other')))
        self.emit.assert_not_called()
