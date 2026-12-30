"""Window ownership tests without a real provider, profile or desktop."""
import unittest
from dataclasses import replace
from unittest.mock import Mock
from desktop.active_windows import ActiveWindows, Owner, Process, Window, owner_from_api, _path


class Backend:
    def __init__(self):
        self.ps={}
        self.ws={}
        self.profiles={}
        self.focused=[]
        self.queried=[]
        self.profile_queried=[]
        self.deny=False
    def add(self,pid,parent,created,exe):
        self.ps[pid]=Process(pid,parent,created,_path(exe))
    def parents(self):
        return {x.pid:x.parent for x in self.ps.values()}
    def process(self,pid,parent):
        self.queried.append(pid)
        return self.ps.get(pid)
    def windows(self):
        return [(w.hwnd,w.pid,w.thread,w.class_name) for w in self.ws.values()]
    def window(self,hwnd,*,expected_pid,expected_thread=None,expected_class=None):
        w=self.ws.get(hwnd)
        return w if w and w.pid==expected_pid and (expected_thread is None or w.thread==expected_thread) and (expected_class is None or w.class_name==expected_class) else None
    def profile(self,p):
        self.profile_queried.append(p.pid)
        return self.profiles.get(p.pid,"")
    def focus(self,w):
        if self.deny:return False
        self.focused.append(w)
        return True


class Isolation(unittest.TestCase):
    def setUp(self):
        self.b=Backend()
        self.service=ActiveWindows(r"C:\repo",backend=self.b,app_pid=10)
        self.exe=r"C:\repo\ms-playwright\chromium-1234\chrome-win64\chrome.exe"
        self.b.add(10,1,1,r"C:\python.exe")
        self.b.add(20,10,2,r"C:\python.exe")
        self.b.add(21,20,3,r"C:\node.exe")
        self.b.add(22,21,4,self.exe)
        self.b.add(30,10,2,r"C:\python.exe")
        self.b.add(32,30,4,self.exe)
        self.b.add(40,1,4,self.exe) # other app's bundled Chrome
        self.b.add(42,20,5,r"C:\Program Files\Chrome\chrome.exe")
        self.b.add(44,20,5,self.exe) # unknown/mismatched account
        self.b.add(46,20,5,r"C:\repo\ms-playwright-malicious\chromium-1234\chrome-win64\chrome.exe")
        self.b.add(48,20,1,self.exe) # impossible current parent chronology, reused pid
        self.b.ws[100]=Window(100,10,11,"WinForms","Translator",True)
        self.b.ws[200]=Window(200,22,21,"Chrome_WidgetWin_1","Gemini book 1",True)
        self.b.ws[201]=Window(201,32,31,"Chrome_WidgetWin_1","ChatGPT book 2",False)
        for i,p in enumerate((40,42,44,46,48)):
            self.b.ws[300+i]=Window(300+i,p,p,"Chrome_WidgetWin_1","Unrelated",False)
        self.b.profiles={22:_path(r"C:\profile1"),32:_path(r"C:\profile2"),40:_path(r"C:\profile1"),
                         42:_path(r"C:\profile1"),44:_path(r"C:\profile2"),46:_path(r"C:\profile1"),48:_path(r"C:\profile1")}
        self.a=Owner("book-1",20,"run1","gemini","needs_attention",((_path(r"C:\profile1"),"a","Account A"),))
        self.c=Owner("book-2",30,"run2","chatgpt","running",((_path(r"C:\profile2"),"b","Account B"),))
        self.owners=[self.a,self.c]
        self.hwnd=100
    def snapshot(self):
        return self.owners,self.hwnd
    def discover(self):
        return self.service.discover(*self.snapshot())["windows"]
    def ticket(self,kind,slot=""):
        return next(r["ticket"] for r in self.discover() if r["kind"]==kind and r["slot"]==slot)
    def test_only_own_bundled_processes_correct_slot_and_minimized(self):
        rows=self.discover()
        self.assertEqual([(r["kind"],r["slot"],r["account"],r["minimized"]) for r in rows],
                         [("app","","",True),("chromium","book-1","Account A",True),
                          ("chromium","book-2","Account B",False)])
        self.assertEqual(rows[1]["status"],"needs_attention")
        self.assertNotIn(40,self.b.queried)
        self.assertNotIn(42,self.b.profile_queried)
        self.assertNotIn(46,self.b.profile_queried)
        self.assertNotIn(48,self.b.profile_queried)
        self.assertNotIn("profile",str(rows))
    def test_exact_focus_minimized_browser_and_app(self):
        token=self.ticket("chromium","book-1")
        self.assertEqual(self.service.focus(token,self.snapshot),"focused")
        self.assertEqual(self.b.focused[-1].hwnd,200)
        self.assertTrue(self.b.focused[-1].minimized)
        token=self.ticket("app")
        self.assertEqual(self.service.focus(token,self.snapshot),"focused")
        self.assertEqual(self.b.focused[-1].hwnd,100)
    def test_closed_reused_handle_or_changed_title_rejected(self):
        for change in ("closed","pid","thread","title","created"):
            with self.subTest(change=change):
                original=self.b.ws[200]
                proc=self.b.ps[22]
                token=self.ticket("chromium","book-1")
                if change=="closed":self.b.ws.pop(200)
                elif change=="pid":self.b.ws[200]=replace(original,pid=32)
                elif change=="thread":self.b.ws[200]=replace(original,thread=999)
                elif change=="title":self.b.ws[200]=replace(original,title="Changed")
                else:self.b.ps[22]=replace(proc,created=42)
                self.assertEqual(self.service.focus(token,self.snapshot),"stale")
                self.assertFalse(self.b.focused)
                self.b.ws[200]=original
                self.b.ps[22]=proc
    def test_run_ended_or_restarted_same_pid_rejected(self):
        token=self.ticket("chromium","book-1")
        self.owners=[self.c]
        self.assertEqual(self.service.focus(token,self.snapshot),"stale")
        self.owners=[replace(self.a,run_id="new-run"),self.c]
        self.assertEqual(self.service.focus(token,self.snapshot),"stale")
        self.assertFalse(self.b.focused)
    def test_changed_profile_ambiguous_account_or_owner_rejected(self):
        token=self.ticket("chromium","book-1")
        self.b.profiles[22]=_path(r"C:\profile2")
        self.assertEqual(self.service.focus(token,self.snapshot),"stale")
        self.b.profiles[22]=_path(r"C:\profile1")
        self.owners=[replace(self.a,accounts=self.a.accounts+self.a.accounts),self.c]
        self.assertEqual(self.service.focus(token,self.snapshot),"stale")
        self.owners=[self.a,self.c,replace(self.a,slot="book-4")]
        self.assertEqual(self.service.focus(token,self.snapshot),"stale")
        self.assertFalse(self.b.focused)
    def test_old_ticket_after_refresh_and_forged_handle_rejected(self):
        first=self.ticket("chromium","book-1")
        second=self.ticket("chromium","book-1")
        self.assertEqual(self.service.focus(first,self.snapshot),"stale")
        self.assertEqual(self.service.focus(200,self.snapshot),"stale")
        self.assertEqual(self.service.focus(second,self.snapshot),"focused")
    def test_os_denied_not_reported_focused(self):
        token=self.ticket("chromium","book-1")
        self.b.deny=True
        self.assertEqual(self.service.focus(token,self.snapshot),"foreground_denied")
    def test_minimize_and_hold_state_may_change_without_changing_owner(self):
        token=self.ticket("chromium","book-1")
        self.b.ws[200]=replace(self.b.ws[200],minimized=False)
        self.owners=[replace(self.a,status="running"),self.c]
        self.assertEqual(self.service.focus(token,self.snapshot),"focused")
    def test_app_handle_not_same_process_never_returned(self):
        self.hwnd=200
        self.assertNotIn("app",[row["kind"] for row in self.discover()])


class OwnerSnapshot(unittest.TestCase):
    def test_running_held_login_and_dead_controller(self):
        a=Mock()
        a.run_id="run"
        a.session_id="book-4"
        a.controller.process.pid=123
        a.controller.is_running.return_value=True
        a.controller.state.manual_action_required=True
        a.settings={"service":"gemini","gemini_accounts":[{"id":"p","name":"Friend","profile_dir":"profile"}]}
        self.assertEqual(owner_from_api(a).status,"needs_attention")
        a.controller.state.manual_action_required=False
        a.controller.state.current_run_mode="login"
        self.assertEqual(owner_from_api(a).status,"login")
        a.controller.is_running.return_value=False
        self.assertIsNone(owner_from_api(a))


class NativeFocusCalls(unittest.TestCase):
    def setUp(self):
        from desktop.active_windows import WindowsBackend
        self.b=WindowsBackend.__new__(WindowsBackend)
        self.b.gui=Mock()
        self.b.user32=Mock()
        self.b.window=Mock()
        self.w=Window(200,22,11,"Chrome_WidgetWin_1","Gemini",True)
        self.b.window.return_value=self.w
        self.b.gui.IsIconic.side_effect=[True,False,False]
        self.b.user32.ShowWindowAsync.return_value=True
        self.b.gui.GetForegroundWindow.return_value=200
    def test_restore_and_foreground_exact_window(self):
        self.assertTrue(self.b.focus(self.w))
        self.b.user32.ShowWindowAsync.assert_called_once_with(200,9)
        self.b.gui.SetForegroundWindow.assert_called_once_with(200)
    def test_failed_restore_no_focus(self):
        self.b.user32.ShowWindowAsync.return_value=False
        self.assertFalse(self.b.focus(self.w))
        self.b.gui.SetForegroundWindow.assert_not_called()
    def test_foreground_denied_not_success(self):
        self.b.gui.GetForegroundWindow.return_value=999
        self.assertFalse(self.b.focus(self.w))
    def test_reused_hwnd_no_restore_no_focus(self):
        self.b.window.return_value=None
        self.assertFalse(self.b.focus(self.w))
        self.b.user32.ShowWindowAsync.assert_not_called()
        self.b.gui.SetForegroundWindow.assert_not_called()
