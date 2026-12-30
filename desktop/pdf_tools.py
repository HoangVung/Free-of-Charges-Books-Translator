"""Open the known sibling Vung PDF Tools app, or focus its exact existing window.

No PDF, browser, account or folder operations. Only targeted process discovery
and one explicit, user-requested launch/focus. No executable search/PATH.
"""
from __future__ import annotations
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from desktop.active_windows import Process, Window, _path
from desktop.single_instance import NativeBackend

_TITLE = {"Vung-Pdf-Tools", "Vung-Pdf-Tools - Công cụ xử lý PDF & Hình ảnh"}
_SCRIPT = "pdf_merger_modern.py"
_EXE = "Vung-Pdf-Tools.exe"

@dataclass(frozen=True)
class Row:
    pid: int
    parent: int
    name: str
    args: tuple[str, ...] | None

@dataclass(frozen=True)
class Candidate:
    process: Process
    parent: int
    kind: str

@dataclass(frozen=True)
class Target:
    candidate: Candidate
    window: Window

@dataclass(frozen=True)
class Launch:
    argv: tuple[str, ...]
    cwd: str

class PdfBackend:
    def __init__(self):
        self.identity = NativeBackend()
        self.windows = self.identity.windows
        self.sid = self.identity.sid(os.getpid())
        self.session = self.identity.session(os.getpid())

    @staticmethod
    def _argv(command):
        if not isinstance(command,str) or not command:
            return None
        shell = ctypes.WinDLL("shell32",use_last_error=True)
        kernel = ctypes.WinDLL("kernel32",use_last_error=True)
        parse = shell.CommandLineToArgvW
        parse.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_int)]
        parse.restype=ctypes.POINTER(wintypes.LPWSTR)
        count=ctypes.c_int()
        argv=parse(command,ctypes.byref(count))
        if not argv:return None
        try:return tuple(argv[i] for i in range(count.value))
        finally:
            kernel.LocalFree.argtypes=[ctypes.c_void_p]
            kernel.LocalFree(ctypes.cast(argv,ctypes.c_void_p))

    def rows(self):
        """Ask WMI only for PDF-name processes and Python rows mentioning the official script."""
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            wmi=win32com.client.Dispatch("WbemScripting.SWbemLocator").ConnectServer(".","root\\cimv2")
            packaged=list(wmi.ExecQuery("SELECT ProcessId, ParentProcessId, Name FROM Win32_Process WHERE Name = 'Vung-Pdf-Tools.exe'"))
            # The command-line predicate is applied by WMI; no unrelated
            # Python arguments are returned or read, and nothing is logged.
            sources=list(wmi.ExecQuery("SELECT ProcessId, ParentProcessId, Name, CommandLine FROM Win32_Process "
                "WHERE (Name = 'python.exe' OR Name = 'pythonw.exe') AND CommandLine LIKE '%pdf_merger_modern.py%'"))
            rows=[Row(int(r.ProcessId),int(r.ParentProcessId),str(r.Name),None) for r in packaged]
            rows.extend(Row(int(r.ProcessId),int(r.ParentProcessId),str(r.Name),self._argv(r.CommandLine)) for r in sources)
            return rows
        finally:pythoncom.CoUninitialize()

    def process(self,pid):
        return self.identity.process(pid)
    def same_user_session(self,pid):
        return self.identity.sid(pid)==self.sid and self.identity.session(pid)==self.session
    def window_rows(self):
        return self.windows.windows()
    def window(self,hwnd,**kw):
        return self.windows.window(hwnd,**kw)
    def focus(self,window,validate):
        return self.windows.focus(window,validate_process=validate)
    @staticmethod
    def launch(spec):
        return subprocess.Popen(list(spec.argv),cwd=spec.cwd,shell=False,creationflags=subprocess.CREATE_NO_WINDOW)

class PdfTools:
    def __init__(self,app_dir,*,backend=None,local_appdata=None,clock=None,sleep=None):
        self.root=Path(app_dir).resolve().parent/"Vung-Pdf-Tools"
        self.packaged=self.root/"dist"/_EXE
        self.script=self.root/_SCRIPT
        local=local_appdata if local_appdata is not None else os.environ.get("LOCALAPPDATA")
        self.python_dirs=[self.root/".venv"/"Scripts"]
        if local:
            self.python_dirs.append(Path(local)/"Programs"/"Python"/"Python312")
        self.backend=backend
        self.clock=clock or time.monotonic
        self.sleep=sleep or time.sleep
        self._lock=threading.Lock()
        self._pending_until=0
        self._spawned=None

    def _backend(self):
        if self.backend is None:self.backend=PdfBackend()
        return self.backend

    def _allowed_python(self):
        return {_path(d/name) for d in self.python_dirs for name in ("python.exe","pythonw.exe")}

    @staticmethod
    def _official_file(path,parent):
        # Only the exact expected sibling file, not a symlink to another app.
        try:return path.is_file() and path.resolve().parent==parent.resolve() and path.resolve().name==path.name
        except (OSError,ValueError):return False

    def _launch_spec(self):
        if self._official_file(self.packaged,self.root/"dist"):
            return Launch((str(self.packaged),),str(self.packaged.parent))
        if self._official_file(self.script,self.root):
            for d in self.python_dirs:
                exe=d/"pythonw.exe"
                if self._official_file(exe,d):
                    return Launch((str(exe),str(self.script)),str(self.root))
        return None

    def _inspect(self):
        backend=self._backend()
        candidates={}
        for row in backend.rows():
            if row.pid in candidates:
                return "ambiguous",None
            p=backend.process(row.pid)
            if not p:
                # Snapshot may have raced process exit; never infer absence.
                return "starting",None
            # Only the explicitly authorized sibling release executable or
            # exact absolute official sibling source command can identify it.
            if row.name.casefold()==_EXE.casefold():
                if p.executable!=_path(self.packaged):
                    return "ambiguous",None
                kind="packaged"
            elif row.name.casefold() in {"python.exe","pythonw.exe"}:
                a=row.args
                if (p.executable not in self._allowed_python() or not a or len(a)<2
                        or _path(a[0]) not in self._allowed_python() or not ntpath.isabs(a[1])
                        or _path(a[1])!=_path(self.script)):
                    return "ambiguous",None
                # A self-test/worker is not an interactive PDF window. It
                # conservatively blocks another launch until its process exits.
                if any(x.startswith("--glass-self-test") for x in a[2:]):
                    return "starting",None
                kind="source"
            else:
                return "ambiguous",None
            if not backend.same_user_session(p.pid):
                return "foreign",None
            candidates[p.pid]=Candidate(p,row.parent,kind)
        if not candidates:return "none",None
        # Allow only one related bootloader/source/worker process tree, with
        # monotonically newer children. Multiple independent instances block.
        roots=[]
        for c in candidates.values():
            seen={c.process.pid};child=c;parent=c.parent
            while parent in candidates:
                if parent in seen or candidates[parent].process.created>child.process.created:
                    return "ambiguous",None
                seen.add(parent);child=candidates[parent];parent=child.parent
            roots.append(child.process.pid)
        if None in roots or len(set(roots))!=1:return "ambiguous",None
        matches=[]
        for hwnd,pid,thread,cls in backend.window_rows():
            if pid not in candidates:continue
            # Only owned candidate windows' title is read, never other apps.
            w=backend.window(hwnd,expected_pid=pid,expected_thread=thread,expected_class=cls)
            if not w:continue
            if w.title in _TITLE:
                matches.append(Target(candidates[pid],w))
        if len(matches)>1:return "ambiguous",None
        if not matches:return "starting",None
        return "ready",matches[0]

    @staticmethod
    def _same_target(a,b):
        return (a.candidate==b.candidate and
                (a.window.hwnd,a.window.pid,a.window.thread,a.window.class_name,a.window.title)==
                (b.window.hwnd,b.window.pid,b.window.thread,b.window.class_name,b.window.title))

    def _focus(self,target):
        backend=self._backend()
        # Reinspect entire targeted app set before any activation.
        status,current=self._inspect()
        if status!="ready" or not self._same_target(target,current):
            return status if status in {"ambiguous","foreign","starting"} else "stale"
        p=target.candidate.process
        def validate():
            return backend.process(p.pid)==p and backend.same_user_session(p.pid)
        if not validate():return "stale"
        return backend.focus(current.window,validate)

    def _wait(self):
        # Bounded re-observation only; no further launch or activation attempts.
        for _ in range(10):
            status,target=self._inspect()
            if status=="ready":return self._focus(target)
            if status not in {"none","starting"}:return status
            self.sleep(.2)
        return "starting"

    def open(self):
        if self.backend is None and sys.platform!="win32":return "unsupported"
        if not self._lock.acquire(blocking=False):return "busy"
        try:
            status,target=self._inspect()
            if status=="ready":return self._focus(target)
            if status=="starting":return self._wait()
            if status!="none":return status
            if self.clock()<self._pending_until:return "starting"
            if self._spawned is not None and self._spawned.poll() is None:return "starting"
            spec=self._launch_spec()
            if not spec:return "not_installed"
            # Recheck exact process set immediately before the one launch.
            status,target=self._inspect()
            if status=="ready":return self._focus(target)
            if status!="none":return status
            self._pending_until=self.clock()+30
            try:self._spawned=self._backend().launch(spec)
            except OSError:return "launch_failed"
            return self._wait()
        except Exception:
            return "unavailable"
        finally:self._lock.release()
