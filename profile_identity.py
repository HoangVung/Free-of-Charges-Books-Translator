"""Read only visible, service-owned account controls, never chat text or session tokens."""
import re
import inspect
from urllib.parse import urlparse
from worker_control import check_stop_requested

EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

def valid_declared_identity(account, profile_dir):
    """An operator declaration is configuration, never provider verification."""
    email = account.get("declared_email", "")
    return (isinstance(profile_dir, str) and bool(profile_dir)
            and account.get("identity_mode") == "manual"
            and account.get("profile_dir") == profile_dir
            and account.get("declared_profile_dir") == profile_dir
            and account.get("declared_workspace") == account.get("expected_workspace")
            and account.get("expected_workspace") in ("Personal", "Business")
            and isinstance(email, str) and len(email) <= 254
            and EMAIL.fullmatch(email) is not None)


def _one_email(values):
    matches = {m.group(0).lower() for value in values for m in EMAIL.finditer(value or "")}
    return next(iter(matches)) if len(matches) == 1 else ""


# Use only explicit selected semantics, never infer an active workspace from
# menu order, a plan badge, the account display name or a decorative checkmark.
WORKSPACE_LABEL = re.compile(
    r"Personal(?: account)?|Business(?: account)?|Cá nhân|Tài khoản cá nhân|Doanh nghiệp",
    re.I,
)
CHECKED_WORKSPACE = (
    '[role="menuitemradio"][aria-checked="true"]:visible, '
    '[role="menuitemradio"][data-state="checked"]:visible, '
    '[data-testid*="workspace" i][aria-checked="true"]:visible, '
    '[data-testid*="workspace" i][aria-selected="true"]:visible, '
    '[data-testid*="workspace" i][aria-current="true"]:visible'
)

def _workspace(rows):
    names = set()
    for label, testid in rows:
        label = " ".join((label or "").split())
        if label and len(label) <= 120 and (
            "workspace" in (testid or "").lower()
            or WORKSPACE_LABEL.fullmatch(label)
        ):
            names.add(label)
    # Preserve the label actually shown, including Personal account.
    return next(iter(names)) if len(names) == 1 else ""

def _linked_profile_snapshot(page, *, strict=False):
    """Resolve a portal/nested menu from current explicit DOM relationships.

    If the avatar is open but its root or submenu cannot be linked, fail
    closed. No document-wide text reads, no clicks and no account/session API.
    """
    return page.evaluate(r"""strict => {
        const visible = e => {
            if (!e || !e.isConnected || !e.getClientRects().length) return false;
            for (let n=e; n && n.nodeType===1; n=n.parentElement) {
                const style=getComputedStyle(n);
                if (style.visibility==='hidden' || style.display==='none' ||
                    n.hidden || n.getAttribute('aria-hidden')==='true') return false;
            }
            return true;
        };
        const tokens=(el,attr)=>(el.getAttribute(attr)||'').trim().split(/\s+/).filter(Boolean);
        const linked=(trigger,menu) => (
            (menu.id && tokens(trigger,'aria-controls').includes(menu.id)) ||
            (trigger.id && tokens(menu,'aria-labelledby').includes(trigger.id))
        );
        const profile=[...document.querySelectorAll('[data-testid="profile-menu-button"]')].filter(visible);
        if (profile.length!==1 || profile[0].getAttribute('aria-expanded')!=='true') return null;
        const menus=[...document.querySelectorAll('[role="menu"]')].filter(visible);
        const roots=menus.filter(m=>linked(profile[0],m));
        if (roots.length!==1) return null;
        const root=roots[0];
        const submenuTriggers=[...root.querySelectorAll('[role="menuitem"][aria-expanded="true"][aria-haspopup="menu"], [role="menuitem"][aria-expanded="true"][aria-haspopup="true"]')]
            .filter(e=>visible(e)&&e.closest('[role="menu"]')===root);
        const children=new Set();
        for (const trigger of submenuTriggers) {
            const matches=menus.filter(m=>m!==root&&linked(trigger,m));
            if (matches.length!==1) return null;
            children.add(matches[0]);
        }
        if (children.size!==1 && !(strict && menus.length===1 && !submenuTriggers.length)) return null;
        const scopes=[root,...children];
        // Ignore all text under any other role=menu, including a nested menu
        // that lacks explicit affiliation to the open profile trigger.
        function ownText(menu) {
            const walker=document.createTreeWalker(menu,NodeFilter.SHOW_TEXT);
            const parts=[];
            while(walker.nextNode()) {
                const node=walker.currentNode, el=node.parentElement;
                if(el && visible(el) && el.closest('[role="menu"]')===menu) parts.push(node.nodeValue);
            }
            return parts.join(' ');
        }
        const rows=[];
        for(const menu of scopes) {
            for(const row of menu.querySelectorAll(
                '[role="menuitemradio"][aria-checked="true"], [role="menuitemradio"][data-state="checked"], [data-testid*="workspace" i][aria-checked="true"], [data-testid*="workspace" i][aria-selected="true"], [data-testid*="workspace" i][aria-current="true"]'
            )) {
                if(!visible(row)||row.closest('[role="menu"]')!==menu) continue;
                if(strict) {
                    if (['aria-checked','aria-current','aria-selected'].some(k=>row.getAttribute(k)==='false') ||
                        row.getAttribute('data-state')==='unchecked') return null;
                    if (!/workspace/i.test(row.getAttribute('data-testid')||'') &&
                        !row.closest('[data-testid*="workspace" i]') &&
                        !submenuTriggers.some(t=>linked(t,menu) && /workspace/i.test(t.id+' '+menu.id+' '+t.getAttribute('data-testid')))) return null;
                    if (row.querySelector('[data-testid*="badge" i], [data-testid*="plan" i], [role="status"]')) return null;
                }
                if(strict && (row.closest('[data-testid*="plan" i],[data-testid*="badge" i]') ||
                    row.querySelector('[aria-hidden="true"]:not(svg):not([role="img"])')?.textContent?.trim())) return null;
                rows.push([row.innerText,row.getAttribute('data-testid')||'']);
            }
        }
        return {emails:scopes.map(ownText),rows};
    }""", strict)


def workspace_type(label):
    label = " ".join(label.split())
    if not WORKSPACE_LABEL.fullmatch(label):
        return ""
    return "Business" if label.casefold() in ("business", "business account", "doanh nghiệp") else "Personal"


def live_workspace(page):
    """A single read of the expanded, avatar-linked account and selected row."""
    try:
        url = urlparse(page.url)
        if url.scheme != "https" or url.netloc not in ("chatgpt.com", "chat.openai.com"):
            return "", "", ""
        snap = _linked_profile_snapshot(page, strict=True)
        if not snap:
            return "", "", ""
        email = _one_email(snap["emails"][:1])
        if not email or email != _one_email(snap["emails"]):
            return "", "", ""
        label = _workspace(snap["rows"]) if len(snap["rows"]) == 1 else ""
        return email, label, workspace_type(label)
    except Exception:
        return "", "", ""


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
        # One visible menu remains compatible with the original layout.
        # Multiple menus are accepted only when root and one submenu are
        # explicitly connected to the expanded avatar and menu trigger.
        menus = page.locator('[role="menu"]:visible')
        if menus.count() > 1:
            snapshot = _linked_profile_snapshot(page)
            if not snapshot:
                return "", ""
            return _one_email(snapshot["emails"]), _workspace(snapshot["rows"])
        if menus.count() != 1:
            return "", ""
        menu = menus.first
        email = _one_email([menu.inner_text(timeout=1500)])
        checked = menu.locator(CHECKED_WORKSPACE)
        rows = [(item.inner_text(timeout=1500),
                 item.get_attribute("data-testid", timeout=1500))
                for item in checked.all()]
        return email, _workspace(rows)
    except Exception:
        return "", ""

IDENTITY_PROMPT = "Cho xac nhan kiem tra tai khoan... "


def read_chatgpt_menu(page, open_menu=False):
    """Only expand the single profile control. Never activate a menu item."""
    url = urlparse(page.url)
    if url.scheme != "https" or url.netloc not in ("chatgpt.com", "chat.openai.com"):
        return "", "", ""
    avatar = page.locator('[data-testid="profile-menu-button"]:visible')
    if open_menu and avatar.count() == 1 and avatar.get_attribute("aria-expanded") == "false":
        if page.get_by_role("dialog").filter(visible=True).count():
            return "", "", ""
        avatar.click(timeout=1500)
        page.locator('[role="menu"]:visible').first.wait_for(timeout=1500)
    return live_workspace(page)


def _chatgpt_login_identity(page, expected, *, open_menu):
    """Wait briefly for the linked menu to render, never use cached identity."""
    for attempt in range(6):
        check_stop_requested()
        try:
            email, label, kind = read_chatgpt_menu(page, open_menu and not attempt)
        except Exception:
            return "", "", ""
        if email and (kind or not expected):
            return email, label, kind
        if attempt != 5:
            page.wait_for_timeout(120)
    return email, label, kind


def inspect_login(page, service, wait_for_continue, wait_signed_in_session, emit, account_id, profile_dir,
                  *, accounts=()):
    """Explicit profile inspection always waits for the user, unlike batch login."""
    page.goto("https://gemini.google.com/app" if service == "gemini" else "https://chatgpt.com/", wait_until="domcontentloaded")
    print("\nMANUAL_ACTION_REQUIRED", flush=True)
    selected = [a for a in accounts if isinstance(a, dict) and a.get("id") == account_id]
    manual = service == "chatgpt" and len(selected) == 1 and selected[0].get("identity_mode") == "manual"
    if manual:
        if not valid_declared_identity(selected[0], profile_dir):
            print("Cấu hình nhập tay chưa gắn đúng hồ sơ. Dừng để nhập lại email và workspace.", flush=True)
            return None
        print("Đăng nhập đúng hồ sơ đã khai báo. Sau đó bấm Tiếp tục; ứng dụng chỉ kiểm tra phiên đăng nhập, không xác minh email/workspace.", flush=True)
    else:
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
    extra = {}
    if service == 'chatgpt':
        rows = [a for a in accounts if isinstance(a, dict) and a.get("id") == account_id]
        if accounts and (len(rows) != 1 or rows[0].get("profile_dir") != profile_dir):
            print("Hồ sơ ChatGPT đã thay đổi. Dừng xác minh.", flush=True)
            return None
        expected = rows[0].get("expected_workspace", "") if rows else ""
        if expected not in ("", "Business", "Personal"):
            return None
        if manual:
            check_stop_requested()
            ready = wait_signed_in_session(page, **kwargs)
            if not ready:
                print("Chưa vào được ChatGPT. Cấu hình nhập tay không thay thế đăng nhập.", flush=True)
                return None
            actual_page = page if ready is True else ready
            from response_reader import stop_on_unusual_activity
            stop_on_unusual_activity(actual_page)
            check_stop_requested()
            print("Phiên đăng nhập sẵn sàng; email/workspace do người dùng khai báo, không xác minh tự động.", flush=True)
            return actual_page
        open_menu = True
        while True:
            check_stop_requested()
            ready = wait_signed_in_session(page, **kwargs)
            if not ready:
                print("Chưa vào được ChatGPT. Chưa lưu kết quả xác minh.", flush=True)
                return None
            actual_page = page if ready is True else ready
            email, workspace, kind = _chatgpt_login_identity(actual_page, expected, open_menu=open_menu)
            open_menu = False
            if email and (not expected or kind == expected):
                if kind:
                    extra["workspace_type"] = kind
                break
            print("\nMANUAL_ACTION_REQUIRED", flush=True)
            if not email:
                print("Đã đăng nhập ChatGPT nhưng chưa đọc được email. Giữ menu tài khoản có email mở rồi bấm Tiếp tục.", flush=True)
            elif not kind:
                print("Đã đọc được email. Mở danh sách workspace để hiện mục đang chọn rồi bấm Tiếp tục.", flush=True)
            else:
                print(f"Workspace đang dùng là {kind}, hồ sơ yêu cầu {expected}. Bấm Dừng để xem lại cấu hình.", flush=True)
            print(IDENTITY_PROMPT.rstrip(), flush=True)
            wait_for_continue("")
    else:
        ready = wait_signed_in_session(page, **kwargs)
        actual_page = page if ready is True else ready
        email, workspace = visible_identity(actual_page, service) if ready else ("", "")
    emit("account_identity_checked", service=service, account_id=account_id, profile_dir=profile_dir, email=email, workspace=workspace, **extra)
    return actual_page if ready else None
