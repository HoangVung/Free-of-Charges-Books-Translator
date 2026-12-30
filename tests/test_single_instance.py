"""Offline exact shortcut entry, isolated Windows identity/lock doubles."""
import dataclasses
import runpy,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from desktop.active_windows import Process,Window
from desktop import single_instance as si,webview_app

class Backend:
    def __init__(self):
        self.primary=True;self.mapping=None;self.locked=True
        self.sids={10:"S-1-user",20:"S-1-user"};self.sessions={10:1,20:1}
        self.procs={10:Process(10,0,123,"python.exe"),20:Process(20,0,456,"python.exe")}
        self.windows={100:Window(100,10,11,"WinForms","Translator",True)}
        self.claims=[];self.writes=[];self.focused=[];self.closed=[];self.released=[]
        self.focus_result="focused"
    def sid(self,pid):return self.sids[pid]
    def session(self,pid):return self.sessions[pid]
    def claim(self,name):self.claims.append(name);return (1 if self.primary else 3),self.primary
    def create_mapping(self,name):return 2
    def write(self,h,raw):self.writes.append((h,raw));self.mapping=raw
    def read(self,name):return self.mapping
    def is_owned_elsewhere(self,h):return self.locked
    def process(self,pid):return self.procs.get(pid)
    def window(self,hwnd,*,expected_pid,expected_thread=None,expected_class=None):
        w=self.windows.get(hwnd)
        return w if w and w.pid==expected_pid and (expected_thread is None or w.thread==expected_thread) and (expected_class is None or w.class_name==expected_class) else None
    def focus(self,w,validate):
        if not validate():return "unverified"
        self.focused.append(w);return self.focus_result
    def close_handle(self,h):self.closed.append(h)
    def release(self,h):self.released.append(h)

class Registry(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.backend=Backend()
    def primary(self):
        instance,status=si.acquire_instance(self.root,backend=self.backend,pid=10)
        self.assertEqual(status,"primary");self.assertIsNotNone(instance);self.addCleanup(instance.close)
        return instance
    def second(self):
        self.backend.primary=False
        with patch("desktop.single_instance.time.sleep"):
            return si.acquire_instance(self.root,backend=self.backend,pid=20,wait_seconds=.2)
    def registered(self):
        instance=self.primary();self.assertTrue(instance.register(100));return instance
    def test_same_scope_exact_window_only(self):
        self.registered();r=si.decode_registration(self.backend.mapping)
        self.assertEqual((r.pid,r.creation,r.hwnd,r.thread,r.session),(10,123,100,11,1))
        self.assertEqual(self.second(),(None,"focused"))
        self.assertEqual([w.hwnd for w in self.backend.focused],[100])
        self.assertEqual(self.backend.claims[0],self.backend.claims[1])
        self.assertEqual(len(self.backend.writes),1);self.assertIn(3,self.backend.closed)
    def test_multiple_other_windows_same_title_never_selected(self):
        self.registered()
        self.backend.windows[200]=Window(200,20,21,"WinForms","Translator",True)
        self.backend.windows[101]=Window(101,10,12,"WinForms","Translator",True)
        self.assertEqual(self.second(),(None,"focused"));self.assertEqual([w.hwnd for w in self.backend.focused],[100])
    def test_minimized_unconfirmed_not_duplicate(self):
        self.registered();self.backend.focus_result="restored_unverified"
        self.assertEqual(self.second(),(None,"restored_unverified"))
        self.assertTrue(self.backend.focused[0].minimized)
        self.assertEqual(si.report_secondary("restored_unverified"),0)
    def test_closed_or_reused_window_rejected(self):
        self.registered();old=self.backend.windows[100]
        for new in (None,dataclasses.replace(old,pid=20),dataclasses.replace(old,thread=99),dataclasses.replace(old,class_name="Other")):
            self.backend.windows[100]=new;self.assertEqual(self.second(),(None,"unverified"))
        self.assertEqual(self.backend.focused,[])
    def test_pid_reused_or_executable_changed(self):
        self.registered();p=self.backend.procs[10]
        for new in (dataclasses.replace(p,created=999),dataclasses.replace(p,executable="other.exe")):
            self.backend.procs[10]=new;self.assertEqual(self.second(),(None,"unverified"))
        self.assertEqual(self.backend.focused,[])
    def test_foreign_scope_session_owner_rejected(self):
        self.registered();r=si.decode_registration(self.backend.mapping)
        for bad in (dataclasses.replace(r,key="0"*64),dataclasses.replace(r,session=8)):
            self.backend.mapping=si.encode_registration(bad);self.assertEqual(self.second(),(None,"unverified"))
        self.backend.mapping=si.encode_registration(r);self.backend.sids[10]="foreign"
        self.assertEqual(self.second(),(None,"unverified"))
        self.backend.sids[10]="S-1-user";self.backend.sessions[10]=9
        self.assertEqual(self.second(),(None,"unverified"));self.assertEqual(self.backend.focused,[])
    def test_distinct_scope(self):
        k=si.scope_key(self.root,"S-1-user",1)
        for x in (si.scope_key(self.root/"other","S-1-user",1),si.scope_key(self.root,"foreign",1),si.scope_key(self.root,"S-1-user",2)):
            self.assertNotEqual(k,x)
    def test_corrupt_registration_fail_closed(self):
        self.registered();raw=self.backend.mapping
        for invalid in (None,b"bad",raw[:-1],raw[:44]+b"x"+raw[45:]):
            self.backend.mapping=invalid;self.assertEqual(self.second(),(None,"starting_or_exited"))
        self.assertEqual(self.backend.focused,[])
    def test_startup_race_wait_then_exact_restore(self):
        self.registered();raw=self.backend.mapping
        with patch.object(self.backend,"read",side_effect=[None,raw,raw,raw,raw]):
            self.assertEqual(self.second(),(None,"focused"))
    def test_exiting_owner_no_duplicate(self):
        self.registered();self.backend.locked=False
        self.assertEqual(self.second(),(None,"starting_or_exited"));self.assertEqual(self.backend.focused,[])
    def test_registration_changes_before_activation(self):
        self.registered();r=si.decode_registration(self.backend.mapping)
        with patch.object(self.backend,"read",side_effect=[self.backend.mapping,si.encode_registration(dataclasses.replace(r,hwnd=999))]):
            self.assertEqual(self.second(),(None,"unverified"))
        self.assertEqual(self.backend.focused,[])
    def test_primary_foreign_hwnd_not_published_releases(self):
        instance=self.primary();self.assertFalse(instance.register(999));self.assertEqual(self.backend.writes,[])
        instance.close();instance.close()
        self.assertEqual(self.backend.released,[1]);self.assertEqual(self.backend.closed,[2,1])
    def test_stale_mapping_fail_closed_releases(self):
        with patch.object(self.backend,"create_mapping",side_effect=OSError("stale")):
            self.assertEqual(si.acquire_instance(self.root,backend=self.backend,pid=10),(None,"unverified"))
        self.assertEqual(self.backend.released,[1]);self.assertEqual(self.backend.closed,[1])

class KernelClaim(unittest.TestCase):
    def test_abandoned_existing_can_claim_primary(self):
        b=si.NativeBackend.__new__(si.NativeBackend);b.k=Mock();b.k.CreateMutexW.return_value=1
        b.k.WaitForSingleObject.return_value=si._WAIT_ABANDONED
        with patch("desktop.single_instance.ctypes.set_last_error",create=True),patch("desktop.single_instance.ctypes.get_last_error",return_value=si._ERROR_ALREADY_EXISTS,create=True):
            self.assertEqual(b.claim("scope"),(1,True))
        b.k.WaitForSingleObject.assert_called_once_with(1,0)
    def test_live_existing_does_not_claim(self):
        b=si.NativeBackend.__new__(si.NativeBackend);b.k=Mock();b.k.CreateMutexW.return_value=1
        b.k.WaitForSingleObject.return_value=si._WAIT_TIMEOUT
        with patch("desktop.single_instance.ctypes.set_last_error",create=True),patch("desktop.single_instance.ctypes.get_last_error",return_value=si._ERROR_ALREADY_EXISTS,create=True):
            self.assertEqual(b.claim("scope"),(1,False))

class AppEntry(unittest.TestCase):
    script=Path(__file__).resolve().parents[1]/"app.pyw"
    def test_actual_source_duplicate_exits_before_ui(self):
        with patch.object(sys,"platform","win32"),patch.object(sys,"argv",[str(self.script)]),patch.object(si,"acquire_instance",return_value=(None,"focused")) as claim,patch.object(si,"report_secondary",return_value=0) as report,patch.object(webview_app,"run_webview") as ui:
            with self.assertRaises(SystemExit) as ex:runpy.run_path(str(self.script),run_name="__main__")
        self.assertEqual(ex.exception.code,0);claim.assert_called_once_with(self.script.parent)
        report.assert_called_once_with("focused");ui.assert_not_called()
    def test_actual_source_primary_starts_one_shell(self):
        primary=Mock()
        with patch.object(sys,"platform","win32"),patch.object(sys,"argv",[str(self.script)]),patch.object(si,"acquire_instance",return_value=(primary,"primary")),patch("atexit.register") as cleanup,patch.object(webview_app,"run_webview") as ui:
            with self.assertRaises(SystemExit) as ex:runpy.run_path(str(self.script),run_name="__main__")
        self.assertEqual(ex.exception.code,0);cleanup.assert_called_once_with(primary.close);ui.assert_called_once_with(instance=primary)
    def test_selftest_bypasses_claim(self):
        with patch.object(sys,"platform","win32"),patch.object(sys,"argv",[str(self.script),"--self-test"]),patch.object(si,"acquire_instance") as claim,patch.object(webview_app,"run_self_test",return_value=0):
            with self.assertRaises(SystemExit):runpy.run_path(str(self.script),run_name="__main__")
        claim.assert_not_called()
    def test_direct_portable_duplicate_never_launches(self):
        with patch.object(sys,"platform","win32"),patch.object(si,"acquire_instance",return_value=(None,"focused")),patch.object(si,"report_secondary",return_value=0),patch.object(webview_app,"run_webview") as ui:
            with self.assertRaises(SystemExit):webview_app.main()
        ui.assert_not_called()
    def test_direct_portable_primary_releases(self):
        primary=Mock()
        with patch.object(sys,"platform","win32"),patch.object(si,"acquire_instance",return_value=(primary,"primary")),patch.object(webview_app,"run_webview") as ui:
            webview_app.main()
        ui.assert_called_once_with(instance=primary);primary.close.assert_called_once()
    def test_worker_role_bypasses_guard_before_tk_import(self):
        source=self.script.read_text(encoding="utf8").split("\nimport tkinter as tk",1)[0]
        ns={"__name__":"__main__","__file__":str(self.script)}
        with patch.object(sys,"platform","win32"),patch.object(sys,"argv",[str(self.script),"--worker"]),patch.object(si,"acquire_instance") as claim:
            exec(compile(source,str(self.script),"exec"),ns)
        self.assertEqual(ns["_LAUNCH_MODE"],"worker");claim.assert_not_called()
