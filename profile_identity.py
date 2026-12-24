"""Read only visible, service-owned account controls, never chat text or session tokens."""
import re
import inspect
from urllib.parse import urlparse

EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

def _one_email(values):
    matches = {m.group(0).lower() for value in values for m in EMAIL.finditer(value or "")}
    return next(iter(matches)) if len(matches) == 1 else ""

def visible_identity(page, service):
    """Return empty fields rather than infer from profile names or ambiguous menus."""
    url = urlparse(page.url)
    if url.scheme != "https" or url.hostname not in (
        {"gemini.google.com"} if service == "gemini" else {"chatgpt.com", "chat.openai.com"}
    ):
        return "", ""
    try:
        if service == "gemini":
            controls = page.locator('a[aria-label^="Google Account:" i]:visible, button[aria-label^="Google Account:" i]:visible, a[aria-label^="Tài khoản Google:" i]:visible, button[aria-label^="Tài khoản Google:" i]:visible')
            return _one_email([item.get_attribute("aria-label", timeout=1500) for item in controls.all()]), ""
        button = page.locator('[data-testid="profile-menu-button"]:visible')
        if button.count() != 1 or button.get_attribute("aria-expanded", timeout=1500) != "true":
            return "", ""
        # Restrict to the opened profile menu; no document-wide text search.
        menus = page.locator('[role="menu"]:visible')
        if menus.count() != 1:
            return "", ""
        menu = menus.first
        email = _one_email([menu.inner_text(timeout=1500)])
        checked = menu.locator('[role="menuitemradio"][aria-checked="true"]:visible, [data-testid*="workspace" i][aria-selected="true"]:visible, [data-testid*="workspace" i][aria-current="true"]:visible')
        workspaces = set()
        for item in checked.all():
            label = " ".join((item.inner_text(timeout=1500) or "").split())
            testid = item.get_attribute("data-testid", timeout=1500) or ""
            if label and len(label) <= 120 and ("workspace" in testid.lower() or re.fullmatch(r"Personal|Business|Cá nhân", label, re.I)):
                workspaces.add(label)
        return email, next(iter(workspaces)) if len(workspaces) == 1 else ""
    except Exception:
        return "", ""

IDENTITY_PROMPT = "Cho xac nhan kiem tra tai khoan... "


def inspect_login(page, service, wait_for_continue, wait_signed_in_session, emit, account_id, profile_dir):
    """Explicit profile inspection always waits for the user, unlike batch login."""
    page.goto("https://gemini.google.com/app" if service == "gemini" else "https://chatgpt.com/", wait_until="domcontentloaded")
    print("\nMANUAL_ACTION_REQUIRED", flush=True)
    print("Kiem tra/dang nhap tai khoan; mo menu anh dai dien, kiem tra email va workspace (ChatGPT). Sau do bam Tiep tuc trong app.", flush=True)
    # input(prompt) on redirected stdin does not echo the user's newline.
    print(IDENTITY_PROMPT.rstrip(), flush=True)
    wait_for_continue("")
    params = inspect.signature(wait_signed_in_session).parameters
    kwargs = {"service": service, "timeout": 90}
    if "wait_for_transition" in params:
        kwargs["wait_for_transition"] = True
    if "return_page" in params:
        kwargs["return_page"] = True
    ready = wait_signed_in_session(page, **kwargs)
    actual_page = page if ready is True else ready
    email, workspace = visible_identity(actual_page, service) if ready else ("", "")
    emit("account_identity_checked", service=service, account_id=account_id, profile_dir=profile_dir, email=email, workspace=workspace)
    return actual_page if ready else None
