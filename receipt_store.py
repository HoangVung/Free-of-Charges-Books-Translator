"""Private session-local storage. Never change permissions of an existing object."""
import json
import os
import stat
import tempfile
from pathlib import Path


def check(ok):
    if not ok:
        raise PermissionError("Không xác minh được quyền riêng tư của thư mục khôi phục.")


def _windows(path, create, directory):
    import win32api
    import win32file
    import win32security as sec
    import pywintypes
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    try:
        user = sec.GetTokenInformation(token, sec.TokenUser)[0]
    finally:
        token.Close()
    sid = sec.ConvertSidToStringSid(user)
    system = "S-1-5-18"
    check(sid != system)
    if create and not path.exists():
        # Install the protected DACL at creation, before any temporary file.
        sa = pywintypes.SECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)", 1)
        win32file.CreateDirectory(str(path), sa)
    info = path.lstat()
    check(not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    check(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    sd = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT,
                                  sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION)
    check(sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) == sid)
    if directory:
        check(sd.GetSecurityDescriptorControl()[0] & 0x1000)  # SE_DACL_PROTECTED
    acl = sd.GetSecurityDescriptorDacl()
    check(acl is not None and acl.GetAceCount() == 2)
    seen = set()
    for i in range(2):
        (kind, flags), mask, trustee = acl.GetAce(i)
        check(kind == sec.ACCESS_ALLOWED_ACE_TYPE and mask == 0x1F01FF)
        check(flags == (3 if directory else 16))  # OI|CI or INHERITED_ACE
        seen.add(sec.ConvertSidToStringSid(trustee))
    check(seen == {sid, system})


def _verify(path, create=False, directory=False):
    if os.name == 'nt':
        _windows(path, create, directory)
        return
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    check(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0)
    check(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)


def folder(home, create=False):
    path = Path(home).resolve(strict=True) / 'gemini-result-v2'
    _verify(path, create, True)
    return path


def active(home):
    path = folder(home) / 'active.json'
    _verify(path)
    return path


def store(home, record):
    root = folder(home, True)
    fd, name = tempfile.mkstemp(dir=root)
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            _verify(Path(name))
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        check(root == folder(home))
        os.replace(name, root/'active.json')
    finally:
        Path(name).unlink(missing_ok=True)


def exclusive(temp, final):
    # Same volume only. No overwrite and no fallback to copying.
    if os.name == 'nt':
        os.rename(temp, final)
    else:
        os.link(temp, final)
        temp.unlink()


def claim(home, record):
    path = active(home)
    pending = path.with_name(record['binding'] + '.pending')
    exclusive(path, pending)
    _verify(pending)
    check(json.loads(pending.read_text('utf8')) == record)
    return pending

