"""Read-only discovery and user-requested focus of this app's own Windows."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ntpath
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time

from browser_profiles import effective_profile_dir
from desktop.window_identity import _extract_hwnd


def _path(value):
    return ntpath.normcase(ntpath.normpath(str(value))) if value else ""


def _bounded_text(value, limit=160):
    return " ".join(str(value or "").split())[:limit]


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    created: int
    executable: str


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    thread: int
    class_name: str
    title: str
    minimized: bool


@dataclass(frozen=True)
class Owner:
    slot: str
    worker_pid: int
    run_id: str
    service: str
    status: str
    # effective profile -> (actual configured account ID, friendly label)
    accounts: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Binding:
    window: Window
    process: Process
    owner: Owner | None
    worker: Process | None
    account_id: str = ""
    account_name: str = ""
    profile: str = ""

    def owner_identity(self):
        return (None if not self.owner else (self.owner.slot, self.owner.worker_pid,
                self.owner.run_id, self.owner.service), self.worker, self.account_id, self.profile)

    def identity(self, *, include_title=True):
        w = self.window
        # Title changes are admitted separately, only for a unique verified
        # Chromium window. Minimize/status are never ownership evidence.
        return (w.hwnd, w.pid, w.thread, w.class_name,
                w.title if include_title else None, self.process, self.owner_identity())


def owner_from_api(api, *, normalize=True):
    controller = api.controller
    process = controller.process
    if not process or not controller.is_running() or not getattr(api, "run_id", None):
        return None
    pid = getattr(process, "pid", None)
    if type(pid) is not int or pid <= 0:
        return None
    service = api.settings.get("service")
    if service not in {"chatgpt", "gemini"}:
        return None
    accounts = []
    for account in api.settings.get(service + "_accounts", []):
        try:
            if account.get("profile_dir") and account.get("id"):
                accounts.append((str(account["profile_dir"]), str(account["id"]),
                                 _bounded_text(account.get("name"))))
        except (OSError, ValueError, TypeError):
            continue
    status = ("needs_attention" if controller.state.manual_action_required else
              "login" if controller.state.current_run_mode == "login" else "running")
    owner = Owner(api.session_id, pid, api.run_id, service, status, tuple(accounts))
    return normalize_owner(owner) if normalize else owner


def normalize_owner(owner):
    # effective_profile_dir may touch a cloud-drive path, so callers should
    # normalize the copied values outside the shared four-worker lock.
    from dataclasses import replace
    accounts = []
    for path, ident, label in owner.accounts:
        try:
            accounts.append((_path(effective_profile_dir(path)), ident, label))
        except (OSError, ValueError, TypeError):
            continue
    return replace(owner, accounts=tuple(accounts))


class WindowsBackend:
    """Win32 only. No keyboard input, process termination, browser APIs or URL inspection."""

    def __init__(self):
        if sys.platform != "win32":
            raise OSError("Windows window discovery unavailable")
        import win32gui
        import win32process
        self.gui, self.wp = win32gui, win32process
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)

    def parents(self):
        # Toolhelp enumerates only PID/parent PID, not unrelated command lines.
        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
        k = self.k32
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        k.Process32FirstW.restype = wintypes.BOOL
        k.Process32NextW.argtypes = k.Process32FirstW.argtypes
        k.Process32NextW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k.CreateToolhelp32Snapshot(2, 0)
        if handle == ctypes.c_void_p(-1).value or not handle:
            return {}
        try:
            item = Entry()
            item.dwSize = ctypes.sizeof(item)
            out = {}
            ok = k.Process32FirstW(handle, ctypes.byref(item))
            while ok:
                out[int(item.th32ProcessID)] = int(item.th32ParentProcessID)
                ok = k.Process32NextW(handle, ctypes.byref(item))
            return out
        finally:
            k.CloseHandle(handle)

    def process(self, pid, parent):
        k = self.k32
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k.GetProcessTimes.restype = wintypes.BOOL
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            values = [wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
                return None
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            created = (values[0].dwHighDateTime << 32) | values[0].dwLowDateTime
            return Process(pid, parent, created, _path(buf.value))
        finally:
            k.CloseHandle(handle)

    def windows(self):
        result = []
        def collect(hwnd, _):
            try:
                if not self.gui.IsWindowVisible(hwnd):
                    return True
                thread, pid = self.wp.GetWindowThreadProcessId(hwnd)
                # Do not read unrelated window titles here.
                result.append((int(hwnd), int(pid), int(thread), self.gui.GetClassName(hwnd)))
            except Exception:
                pass
            return True
        self.gui.EnumWindows(collect, None)
        return result

    def window(self, hwnd, *, expected_pid, expected_thread=None, expected_class=None):
        try:
            if not self.gui.IsWindow(hwnd) or not self.gui.IsWindowVisible(hwnd):
                return None
            thread, pid = self.wp.GetWindowThreadProcessId(hwnd)
            if int(pid) != expected_pid or (expected_thread is not None and int(thread) != expected_thread):
                return None
            cls = self.gui.GetClassName(hwnd)
            if expected_class is not None and cls != expected_class:
                return None
            return Window(hwnd, int(pid), int(thread), cls,
                          self.gui.GetWindowText(hwnd), bool(self.gui.IsIconic(hwnd)))
        except Exception:
            return None

    def profile(self, process):
        # Query exactly ONE already verified bundled browser descendant.
        # Command line stays in memory; only one unambiguous profile is returned.
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
            wmi = locator.ConnectServer(".", "root\\cimv2")
            rows = list(wmi.ExecQuery("SELECT ProcessId, CommandLine FROM Win32_Process WHERE ProcessId = "
                                      + str(int(process.pid))))
            if len(rows) != 1 or int(rows[0].ProcessId) != process.pid:
                return ""
            command = rows[0].CommandLine
            if not isinstance(command, str) or not command:
                return ""
            count = ctypes.c_int()
            parse = self.shell32.CommandLineToArgvW
            parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
            parse.restype = ctypes.POINTER(wintypes.LPWSTR)
            argv = parse(command, ctypes.byref(count))
            if not argv:
                return ""
            try:
                args = [argv[i] for i in range(count.value)]
                if (not args or _path(args[0]) != process.executable
                        or any(a == "--type" or a.startswith("--type=") for a in args)
                        or "--user-data-dir" in args):
                    return ""
                profiles = [a.partition("=")[2] for a in args if a.startswith("--user-data-dir=")]
                # Playwright always supplies exactly one explicit user-data-dir.
                if len(profiles) != 1 or not ntpath.isabs(profiles[0]):
                    return ""
                return _path(profiles[0])
            finally:
                self.k32.LocalFree.argtypes = [ctypes.c_void_p]
                self.k32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))
        except Exception:
            return ""
        finally:
            pythoncom.CoUninitialize()

    def unique_browser_window(self, window):
        # Count even windows which might not have yielded readable titles or
        # profiles. A second top-level Chromium HWND under the same process
        # makes title relaxation unsafe.
        return [entry for entry in self.windows()
                if entry[1] == window.pid and entry[3] == "Chrome_WidgetWin_1"] == [
                    (window.hwnd, window.pid, window.thread, window.class_name)]

    def focus(self, window, *, allow_title_change=False, validate_process=lambda: True):
        # One activation request only. Windows foreground restrictions remain
        # in effect; no synthetic keys, retries or input-thread attachment.
        try:
            def current_matches():
                if not validate_process():
                    return False
                current = self.window(window.hwnd, expected_pid=window.pid,
                                      expected_thread=window.thread, expected_class=window.class_name)
                return bool(current and (current.title == window.title or
                            (allow_title_change and self.unique_browser_window(window))))
            if not current_matches():
                return "stale"
            restored = False
            if self.gui.IsIconic(window.hwnd):
                self.user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
                self.user32.ShowWindowAsync.restype = wintypes.BOOL
                if not self.user32.ShowWindowAsync(window.hwnd, 9):  # SW_RESTORE
                    return "foreground_denied"
                for _ in range(10):
                    if not current_matches():
                        return "stale"
                    if not self.gui.IsIconic(window.hwnd):
                        restored = True
                        break
                    time.sleep(.05)
                else:
                    return "foreground_denied"
            if not current_matches():
                return "stale"
            try:
                self.gui.SetForegroundWindow(window.hwnd)
            except Exception:
                # Windows can deny activation or complete asynchronously.
                # Never send a second activation, simply observe the result.
                pass
            deadline = time.monotonic() + .5
            for i in range(11):
                if not current_matches():
                    return "stale"
                if self.gui.GetForegroundWindow() == window.hwnd and not self.gui.IsIconic(window.hwnd):
                    return "focused"
                remaining = deadline - time.monotonic()
                if i == 10 or remaining <= 0:
                    break
                time.sleep(min(.05, remaining))
            if not current_matches():
                return "stale"
            if not self.gui.IsIconic(window.hwnd):
                return "restored_unverified" if restored else "visible_unverified"
            return "foreground_denied"
        except Exception:
            return "foreground_denied"


class ActiveWindows:
    def __init__(self, app_dir, *, backend=None, app_pid=None):
        self.browser_root = _path(Path(app_dir) / "ms-playwright")
        self.app_pid = os.getpid() if app_pid is None else app_pid
        self.backend = backend
        self._lock = threading.Lock()
        self._tickets = {}

    @staticmethod
    def supported():
        return sys.platform == "win32"

    def _backend(self):
        if self.backend is None:
            self.backend = WindowsBackend()
        return self.backend

    def _bundled(self, exe):
        try:
            relative = ntpath.relpath(exe, self.browser_root)
        except ValueError:
            return False
        parts = relative.split("\\")
        return (len(parts) == 3 and re.fullmatch(r"chromium-\d+", parts[0]) is not None
                and parts[1] in {"chrome-win", "chrome-win64", "chrome-win32", "chrome-win-arm64"}
                and parts[2] == "chrome.exe")

    def _bindings(self, owners, app_hwnd):
        backend = self._backend()
        parents = backend.parents()
        cache = {}
        def process(pid):
            if pid not in cache:
                cache[pid] = backend.process(pid, parents.get(pid, 0))
            return cache[pid]
        # The app HWND must be the handle returned by the attached shell, not a title search.
        found = []
        app = backend.window(app_hwnd, expected_pid=self.app_pid) if app_hwnd else None
        if app and app.pid == self.app_pid and (p := process(app.pid)):
            found.append(Binding(app, p, None, None))
        for hwnd, pid, thread, cls in backend.windows():
            if cls != "Chrome_WidgetWin_1" or pid == self.app_pid:
                continue
            # Only inspect candidate PIDs that descend from exactly one live worker.
            chain = [pid]
            while len(chain) < 64 and parents.get(chain[-1], 0) not in {0, *chain}:
                chain.append(parents[chain[-1]])
            matches = [o for o in owners if o.worker_pid in chain[1:]]
            if len(matches) != 1:
                continue
            owner = matches[0]
            p = process(pid)
            if not p or not self._bundled(p.executable):
                continue
            worker = process(owner.worker_pid)
            if not worker:
                continue
            # Validate every relevant parent identity: a reused PID must not
            # appear to parent an older child. Missing/access-denied fails closed.
            ancestry = [process(i) for i in chain[:chain.index(owner.worker_pid)+1]]
            if (any(x is None for x in ancestry) or any(
                    a.created < b.created or a.parent != b.pid
                    for a,b in zip(ancestry, ancestry[1:]))):
                continue
            profile = backend.profile(p)
            account = [(i,n) for path,i,n in owner.accounts if profile and path == profile]
            if len(account) != 1:
                continue
            # Recheck process identity after the targeted command-line query.
            if backend.process(pid, parents.get(pid,0)) != p:
                continue
            window = backend.window(hwnd, expected_pid=pid, expected_thread=thread, expected_class=cls)
            if not window or (window.pid,window.thread,window.class_name) != (pid,thread,cls):
                continue
            found.append(Binding(window,p,owner,worker,account[0][0],account[0][1],profile))
        return found

    def discover(self, owners, app_hwnd):
        if self.backend is None and not self.supported():
            return {"supported": False, "windows": []}
        with self._lock:
            self._tickets.clear()
            try:
                bindings = self._bindings(owners, app_hwnd)
            except Exception:
                return {"supported": True, "windows": [], "unavailable": True}
            rows = []
            for binding in bindings:
                ticket = secrets.token_hex(24)
                owner = binding.owner
                try:
                    unique = bool(owner and sum(b.owner_identity() == binding.owner_identity() for b in bindings) == 1
                                  and self._backend().unique_browser_window(binding.window))
                except Exception:
                    unique = False
                self._tickets[ticket] = (binding, unique, time.monotonic())
                rows.append({"ticket":ticket,"kind":"chromium" if owner else "app",
                             "slot":owner.slot if owner else "",
                             "service":owner.service if owner else "",
                             "account":binding.account_name,
                             "status":owner.status if owner else "app",
                             "title":_bounded_text(binding.window.title),
                             "minimized":binding.window.minimized})
            return {"supported":True,"windows":rows}

    def focus(self, ticket, snapshot):
        if not isinstance(ticket,str) or re.fullmatch(r"[0-9a-f]{48}",ticket) is None:
            return "stale"
        with self._lock:
            entry = self._tickets.get(ticket)
            if entry is None:
                return "stale"
            old, was_unique, listed_at = entry
            try:
                owners, app_hwnd = snapshot()
                bindings = self._bindings(owners, app_hwnd)
                matches = [b for b in bindings if b.identity(include_title=False) == old.identity(include_title=False)]
                if len(matches) != 1:
                    return "stale"
                item = matches[0]
                # A title is display metadata when the same exact Chromium
                # HWND is the sole verified window for this owner/profile,
                # both at listing and activation. Short age bounds reuse risk.
                allow_title_change = bool(item.owner and was_unique and time.monotonic()-listed_at <= 30
                    and sum(b.owner_identity() == item.owner_identity() for b in bindings) == 1
                    and self._backend().unique_browser_window(item.window))
                if item.window.title != old.window.title and not allow_title_change:
                    return "stale"
                # Revalidate the current run once more immediately before focus.
                owners, app_hwnd = snapshot()
                if item.owner:
                    if not any((o.slot,o.worker_pid,o.run_id,o.service)==(
                            item.owner.slot,item.owner.worker_pid,item.owner.run_id,item.owner.service)
                            and (item.profile,item.account_id,item.account_name) in o.accounts for o in owners):
                        return "stale"
                elif app_hwnd != item.window.hwnd:
                    return "stale"
                def validate_process():
                    return (self._backend().process(item.process.pid,item.process.parent) == item.process
                            and (not item.worker or self._backend().process(item.worker.pid,item.worker.parent) == item.worker))
                if not validate_process():
                    return "stale"
                return self._backend().focus(item.window, allow_title_change=allow_title_change,
                                             validate_process=validate_process)
            except Exception:
                return "stale"
