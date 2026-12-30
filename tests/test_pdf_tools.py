"""Offline PDF Tools button tests: no provider, app launch or file conversion."""
import unittest,tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock,patch
from desktop.active_windows import Process,Window,_path
from desktop.pdf_tools import PdfTools,Row,Launch

class Backend:
    def __init__(self):
        self.procs={};self.rs=[];self.ws={};self.foreign=set();self.focused=[];self.launched=[]
        self.focus_status="focused";self.launch_process=Mock();self.launch_process.poll.return_value=None
    def rows(self):return list(self.rs)
    def process(self,pid):return self.procs.get(pid)
    def same_user_session(self,pid):return pid not in self.foreign
    def window_rows(self):return [(w.hwnd,w.pid,w.thread,w.class_name) for w in self.ws.values()]
    def window(self,hwnd,**expected):
        w=self.ws.get(hwnd)
        return w if w and all(getattr(w,"class_name" if k=="expected_class" else k.removeprefix("expected_"))==v for k,v in expected.items()) else None
    def focus(self,w,validate):
        if not validate():return "stale"
        self.focused.append(w);return self.focus_status
    def launch(self,spec):self.launched.append(spec);return self.launch_process

class Tools(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.b=Backend();self.now=0
        self.tools=PdfTools(root/"translator",backend=self.b,local_appdata=root/"Local",
                           clock=lambda:self.now,sleep=lambda _:None)
        self.tools.root.mkdir()
    def packaged(self,pid=20,parent=1,created=10,window=True):
        p=Process(pid,0,created,_path(self.tools.packaged))
        self.b.procs[pid]=p;self.b.rs.append(Row(pid,parent,"Vung-Pdf-Tools.exe",None))
        if window:self.b.ws[pid+100]=Window(pid+100,pid,pid+1,"WindowsForms","Vung-Pdf-Tools",True)
        return p
    def source(self,pid=20,parent=1,created=10,window=True):
        exe=self.tools.python_dirs[0]/"pythonw.exe"
        self.b.procs[pid]=Process(pid,0,created,_path(exe))
        self.b.rs.append(Row(pid,parent,"pythonw.exe",(str(exe),str(self.tools.script))))
        if window:self.b.ws[pid+100]=Window(pid+100,pid,pid+1,"QtWindow","Vung-Pdf-Tools - Công cụ xử lý PDF & Hình ảnh",True)
    def install_packaged(self):
        self.tools.packaged.parent.mkdir();self.tools.packaged.touch()
    def install_source(self):
        self.tools.script.touch()
        d=self.tools.python_dirs[0];d.mkdir(parents=True)
        (d/"pythonw.exe").touch()
    def test_existing_packaged_minimized_focus_only(self):
        self.packaged();self.assertEqual(self.tools.open(),"focused")
        self.assertEqual([x.hwnd for x in self.b.focused],[120])
        self.assertTrue(self.b.focused[0].minimized);self.assertFalse(self.b.launched)
    def test_existing_source_exact_abs_script_focus_only(self):
        self.source();self.assertEqual(self.tools.open(),"focused")
        self.assertEqual([x.hwnd for x in self.b.focused],[120]);self.assertFalse(self.b.launched)
    def test_venv_redirect_to_known_system_python_still_exact_source(self):
        self.source()
        original=self.b.procs[20]
        self.b.procs[20]=replace(original,executable=_path(self.tools.python_dirs[1]/"pythonw.exe"))
        self.assertEqual(self.tools.open(),"focused")
        self.assertFalse(self.b.launched)
    def test_unknown_python_cannot_be_used_as_pdf_tools(self):
        self.source()
        self.b.procs[20]=replace(self.b.procs[20],executable=_path(r"C:\unknown\pythonw.exe"))
        self.assertEqual(self.tools.open(),"ambiguous")
        self.assertFalse(self.b.focused)
        self.assertFalse(self.b.launched)

    def test_packaged_parent_child_related_single_window(self):
        self.packaged(pid=20,window=False)
        self.packaged(pid=21,parent=20,created=11)
        self.assertEqual(self.tools.open(),"focused");self.assertEqual(self.b.focused[0].pid,21)
    def test_inverted_parent_chronology_ambiguous(self):
        self.packaged(pid=20,created=20,window=False)
        self.packaged(pid=21,parent=20,created=10)
        self.assertEqual(self.tools.open(),"ambiguous");self.assertFalse(self.b.focused)
    def test_multiple_independent_or_multiple_owned_windows_ambiguous(self):
        self.packaged();self.packaged(pid=21,parent=1)
        self.assertEqual(self.tools.open(),"ambiguous")
        self.b.rs=[self.b.rs[0]];self.b.ws.pop(121)
        self.b.ws[130]=Window(130,20,21,"WindowsForms","Vung-Pdf-Tools",False)
        self.assertEqual(self.tools.open(),"ambiguous");self.assertFalse(self.b.focused);self.assertFalse(self.b.launched)
    def test_foreign_owner_session_never_focus_or_launch(self):
        self.packaged();self.b.foreign.add(20)
        self.assertEqual(self.tools.open(),"foreign");self.assertFalse(self.b.focused);self.assertFalse(self.b.launched)
    def test_foreign_path_same_title_never_focus_or_launch(self):
        p=self.packaged();self.b.procs[20]=replace(p,executable=_path(r"C:\other\Vung-Pdf-Tools.exe"))
        self.assertEqual(self.tools.open(),"ambiguous");self.assertFalse(self.b.focused);self.assertFalse(self.b.launched)
    def test_source_relative_or_wrong_script_never_focus_or_launch(self):
        self.source();r=self.b.rs[0]
        for script in ("pdf_merger_modern.py",r"C:\other\pdf_merger_modern.py"):
            self.b.rs=[replace(r,args=(r.args[0],script))]
            self.assertEqual(self.tools.open(),"ambiguous")
        self.assertFalse(self.b.focused);self.assertFalse(self.b.launched)
    def test_missing_process_snapshot_or_query_failure_no_launch(self):
        self.packaged();self.b.procs.clear();self.install_packaged()
        self.assertEqual(self.tools.open(),"starting")
        with patch.object(self.b,"rows",side_effect=OSError("query unavailable")):
            self.assertEqual(self.tools.open(),"unavailable")
        self.assertFalse(self.b.launched)
    def test_no_install_never_searches_other_executable(self):
        self.assertEqual(self.tools.open(),"not_installed");self.assertFalse(self.b.launched)
    def test_official_release_launch_once_then_startup_click_no_duplicate(self):
        self.install_packaged()
        self.assertEqual(self.tools.open(),"starting")
        self.assertEqual(self.b.launched,[Launch((str(self.tools.packaged),),str(self.tools.packaged.parent))])
        self.assertEqual(self.tools.open(),"starting");self.assertEqual(len(self.b.launched),1)
        self.packaged();self.assertEqual(self.tools.open(),"focused");self.assertEqual(len(self.b.launched),1)
    def test_source_fallback_only_exact_venv_pythonw(self):
        self.install_source();self.assertEqual(self.tools.open(),"starting")
        self.assertEqual(self.b.launched,[Launch((str(self.tools.python_dirs[0]/"pythonw.exe"),str(self.tools.script)),str(self.tools.root))])
    def test_release_preferred_when_both_installed(self):
        self.install_source();self.install_packaged();self.tools.open()
        self.assertEqual(self.b.launched[0].argv,(str(self.tools.packaged),))
    def test_launch_failure_no_repeat_while_pending(self):
        self.install_packaged()
        with patch.object(self.b,"launch",side_effect=OSError("failed")) as launch:
            self.assertEqual(self.tools.open(),"launch_failed")
            self.assertEqual(self.tools.open(),"starting")
            launch.assert_called_once()
    def test_process_started_between_initial_scan_and_launch(self):
        self.install_packaged()
        original=self.b.rows
        calls=0
        def scan():
            nonlocal calls
            calls+=1
            if calls==2:self.packaged()
            return original()
        with patch.object(self.b,"rows",side_effect=scan):
            self.assertEqual(self.tools.open(),"focused")
        self.assertFalse(self.b.launched)
    def test_existing_startup_without_window_never_launches(self):
        self.packaged(window=False);self.install_packaged()
        self.assertEqual(self.tools.open(),"starting");self.assertFalse(self.b.launched)
    def test_stale_window_or_process_before_focus_rejected(self):
        p=self.packaged();original=self.b.rows
        calls=0
        def scan():
            nonlocal calls
            calls+=1
            if calls==2:self.b.procs[20]=replace(p,created=99)
            return original()
        with patch.object(self.b,"rows",side_effect=scan):
            self.assertEqual(self.tools.open(),"stale")
        self.assertFalse(self.b.focused);self.assertFalse(self.b.launched)
    def test_unrelated_matching_title_not_used(self):
        self.packaged(window=False);self.b.ws[999]=Window(999,99,100,"WinForms","Vung-Pdf-Tools",True)
        self.assertEqual(self.tools.open(),"starting");self.assertFalse(self.b.focused)
    def test_os_foreground_unconfirmed_preserved(self):
        self.packaged();self.b.focus_status="restored_unverified"
        self.assertEqual(self.tools.open(),"restored_unverified");self.assertFalse(self.b.launched)
    def test_click_while_locked_returns_busy(self):
        self.assertTrue(self.tools._lock.acquire(False))
        try:self.assertEqual(self.tools.open(),"busy")
        finally:self.tools._lock.release()
