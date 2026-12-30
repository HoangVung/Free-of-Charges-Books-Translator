"""Windows single-instance shortcut restore, scoped to installation/user/session."""
from __future__ import annotations
import ctypes
from ctypes import wintypes
from dataclasses import dataclass,asdict
import hashlib,json,os,struct,sys,threading,time
from pathlib import Path
from desktop.active_windows import WindowsBackend
from desktop.window_identity import _extract_hwnd

_SIZE=2048
_MAGIC=b"BTWIN01\x00"
_WAIT_OBJECT_0=0
_WAIT_ABANDONED=0x80
_WAIT_TIMEOUT=0x102
_ERROR_ALREADY_EXISTS=183

def _digest(data):
    return hashlib.sha256(data).hexdigest()

def scope_key(app_dir,sid,session):
    return _digest(json.dumps([os.path.normcase(str(Path(app_dir).resolve())),sid,session],
                              ensure_ascii=False).encode("utf8"))

@dataclass(frozen=True)
class Registration:
    key:str
    pid:int
    creation:int
    exe:str
    hwnd:int
    thread:int
    cls:str
    session:int

def encode_registration(record):
    data=json.dumps(asdict(record),sort_keys=True,separators=(",",":")).encode("ascii")
    if len(data)>_SIZE-44:raise ValueError("Invalid registration size")
    return (_MAGIC+struct.pack("<I",len(data))+hashlib.sha256(data).digest()+data).ljust(_SIZE,b"\0")

def decode_registration(raw):
    try:
        if len(raw)!=_SIZE or raw[:8]!=_MAGIC:return None
        size,=struct.unpack("<I",raw[8:12])
        if not 0<size<=_SIZE-44:return None
        data=raw[44:44+size]
        if hashlib.sha256(data).digest()!=raw[12:44]:return None
        r=Registration(**json.loads(data.decode("ascii")))
        if (any(type(x) is not int or x<=0 for x in (r.pid,r.creation,r.hwnd,r.thread))
                or type(r.session) is not int or r.session<0
                or not isinstance(r.cls,str) or not 0<len(r.cls)<256
                or not isinstance(r.key,str) or len(r.key)!=64
                or not isinstance(r.exe,str) or len(r.exe)!=64):return None
        return r
    except (ValueError,TypeError,KeyError,UnicodeError,struct.error):return None

class NativeBackend:
    def __init__(self):
        self.windows=WindowsBackend()
        self.k=ctypes.WinDLL("kernel32",use_last_error=True)
        k=self.k
        k.CreateMutexW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.LPCWSTR]
        k.CreateMutexW.restype=wintypes.HANDLE
        k.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        k.WaitForSingleObject.restype=wintypes.DWORD
        k.ReleaseMutex.argtypes=[wintypes.HANDLE];k.ReleaseMutex.restype=wintypes.BOOL
        k.CloseHandle.argtypes=[wintypes.HANDLE];k.CloseHandle.restype=wintypes.BOOL
        k.CreateFileMappingW.argtypes=[wintypes.HANDLE,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,wintypes.LPCWSTR]
        k.CreateFileMappingW.restype=wintypes.HANDLE
        k.OpenFileMappingW.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.LPCWSTR]
        k.OpenFileMappingW.restype=wintypes.HANDLE
        k.MapViewOfFile.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,ctypes.c_size_t]
        k.MapViewOfFile.restype=ctypes.c_void_p
        k.UnmapViewOfFile.argtypes=[ctypes.c_void_p];k.UnmapViewOfFile.restype=wintypes.BOOL
        k.ProcessIdToSessionId.argtypes=[wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)]
        k.ProcessIdToSessionId.restype=wintypes.BOOL

    @staticmethod
    def sid(pid):
        import win32api,win32security
        process=win32api.OpenProcess(0x1000,False,pid)
        try:
            token=win32security.OpenProcessToken(process,8)
            try:
                user,_=win32security.GetTokenInformation(token,win32security.TokenUser)
                return win32security.ConvertSidToStringSid(user)
            finally:token.Close()
        finally:process.Close()

    def session(self,pid):
        v=wintypes.DWORD()
        if not self.k.ProcessIdToSessionId(pid,ctypes.byref(v)):raise OSError("Cannot verify Windows session")
        return int(v.value)

    def claim(self,name):
        ctypes.set_last_error(0)
        h=self.k.CreateMutexW(None,True,name)
        err=ctypes.get_last_error()
        if not h:raise OSError("Cannot acquire app instance scope")
        if err!=_ERROR_ALREADY_EXISTS:return h,True
        # Reclaim an abandoned/released kernel lock, never wait for a live owner.
        status=self.k.WaitForSingleObject(h,0)
        if status in (_WAIT_OBJECT_0,_WAIT_ABANDONED):return h,True
        if status==_WAIT_TIMEOUT:return h,False
        self.close_handle(h)
        raise OSError("Cannot verify instance lock")

    def create_mapping(self,name):
        ctypes.set_last_error(0)
        h=self.k.CreateFileMappingW(ctypes.c_void_p(-1),None,4,0,_SIZE,name)
        err=ctypes.get_last_error()
        if not h:raise OSError("Cannot register app instance")
        if err==_ERROR_ALREADY_EXISTS:
            self.close_handle(h)
            raise OSError("Previous registration is still in use")
        return h

    def write(self,h,raw):
        addr=self.k.MapViewOfFile(h,2,0,0,_SIZE)
        if not addr:raise OSError("Cannot publish app window")
        try:ctypes.memmove(addr,raw,_SIZE)
        finally:self.k.UnmapViewOfFile(addr)

    def read(self,name):
        h=self.k.OpenFileMappingW(4,False,name)
        if not h:return None
        try:
            addr=self.k.MapViewOfFile(h,4,0,0,_SIZE)
            if not addr:return None
            try:
                a,b=ctypes.string_at(addr,_SIZE),ctypes.string_at(addr,_SIZE)
                return a if a==b else None
            finally:self.k.UnmapViewOfFile(addr)
        finally:self.close_handle(h)

    def is_owned_elsewhere(self,h):
        status=self.k.WaitForSingleObject(h,0)
        if status==_WAIT_TIMEOUT:return True
        if status in (_WAIT_OBJECT_0,_WAIT_ABANDONED):self.k.ReleaseMutex(h)
        return False

    def release(self,h):self.k.ReleaseMutex(h)
    def close_handle(self,h):
        if h:self.k.CloseHandle(h)
    def process(self,pid):return self.windows.process(pid,0)
    def window(self,hwnd,**expected):return self.windows.window(hwnd,**expected)
    def focus(self,window,validate_process):return self.windows.focus(window,validate_process=validate_process)

class Instance:
    def __init__(self,backend,key,session,mutex,mapping,pid):
        self.backend,self.key,self.session=backend,key,session
        self.mutex,self.mapping,self.pid=mutex,mapping,pid
        self._lock=threading.Lock()
    def register(self,target):
        """Publish only this shell's exact main HWND after it becomes visible."""
        with self._lock:
            if not self.mapping:return False
            try:
                hwnd=_extract_hwnd(target)
                if not hwnd:return False
                w=self.backend.window(hwnd,expected_pid=self.pid)
                p=self.backend.process(self.pid)
                if not w or not p or w.pid!=self.pid:return False
                r=Registration(self.key,p.pid,p.created,_digest(p.executable.encode("utf8")),
                               w.hwnd,w.thread,w.class_name,self.session)
                self.backend.write(self.mapping,encode_registration(r))
                return True
            except Exception:return False
    def close(self):
        with self._lock:
            if self.mapping:
                try:self.backend.close_handle(self.mapping)
                finally:self.mapping=None
            if self.mutex:
                try:self.backend.release(self.mutex)
                finally:
                    self.backend.close_handle(self.mutex)
                    self.mutex=None

def _restore(backend,mutex,mapping_name,key,sid,session,own_pid,wait_seconds):
    # Bounded startup read. No arbitrary title discovery or second UI/worker.
    deadline=time.monotonic()+wait_seconds
    for i in range(max(1,int(wait_seconds/.1)+1)):
        if not backend.is_owned_elsewhere(mutex):return "starting_or_exited"
        r=decode_registration(backend.read(mapping_name) or b"")
        if r is not None:
            if r.key!=key or r.session!=session or r.pid==own_pid:return "unverified"
            try:
                def validate():
                    p=backend.process(r.pid)
                    return bool(backend.is_owned_elsewhere(mutex)
                        and backend.read(mapping_name)==encode_registration(r)
                        and p and p.created==r.creation
                        and _digest(p.executable.encode("utf8"))==r.exe
                        and backend.sid(r.pid)==sid and backend.session(r.pid)==session)
                if not validate():return "unverified"
                w=backend.window(r.hwnd,expected_pid=r.pid,expected_thread=r.thread,expected_class=r.cls)
                if not w or (w.pid,w.thread,w.class_name)!=(r.pid,r.thread,r.cls):return "unverified"
                if not validate():return "unverified"
                return backend.focus(w,validate)
            except Exception:return "unverified"
        if time.monotonic()>=deadline or i>=int(wait_seconds/.1):break
        time.sleep(min(.1,max(0,deadline-time.monotonic())))
    return "starting_or_exited"

def acquire_instance(app_dir,*,backend=None,pid=None,wait_seconds=3.0):
    """Return primary Instance or status; secondary never opens a UI."""
    own_pid=os.getpid() if pid is None else pid
    mutex=mapping=None
    primary=False
    try:
        backend=backend or NativeBackend()
        sid,session=backend.sid(own_pid),backend.session(own_pid)
        if not sid or type(session) is not int or session<0:return None,"unverified"
        key=scope_key(app_dir,sid,session)
        prefix="Local\\BatchWebAI.Translator."+key
        mutex,primary=backend.claim(prefix+".mutex")
        if primary:
            mapping=backend.create_mapping(prefix+".window")
            instance=Instance(backend,key,session,mutex,mapping,own_pid)
            mutex=mapping=None
            return instance,"primary"
        return None,_restore(backend,mutex,prefix+".window",key,sid,session,own_pid,wait_seconds)
    except Exception:return None,"unverified"
    finally:
        if backend is not None:
            if mapping:backend.close_handle(mapping)
            if mutex:
                if primary:backend.release(mutex)
                backend.close_handle(mutex)

def report_secondary(status):
    """A verified open/restored app stays quiet; unresolved identity is visible."""
    if status in {"focused","restored_unverified","visible_unverified"}:return 0
    messages={"starting_or_exited":"Ứng dụng đang khởi động hoặc vừa đóng. Chờ vài giây rồi bấm lại shortcut.",
              "foreground_denied":"Đã tìm thấy app nhưng Windows chưa cho mở cửa sổ. Kiểm tra taskbar."}
    message=messages.get(status,"Chưa xác minh được phiên ứng dụng hiện có hoặc khóa phiên. Không mở thêm app để tránh chạy trùng.")
    try:
        if sys.platform=="win32":ctypes.windll.user32.MessageBoxW(None,message,"Free-of-Charges-Books-Translator",0x30)
        elif sys.stderr:print(message,file=sys.stderr)
    except Exception:pass
    return 2
