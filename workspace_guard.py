"""Verify a pinned ChatGPT workspace without selecting accounts or workspaces."""
from profile_identity import EMAIL, read_chatgpt_menu as _read, valid_declared_identity
from worker_control import WorkerStopRequested, check_stop_requested


def metadata(raw):
    keys = ("expected_workspace", "verified_email", "verified_workspace",
            "verified_workspace_type", "verified_at", "verified_profile_dir")
    result = {k: raw[k] for k in keys if isinstance(raw.get(k), str)}
    if valid_declared_identity(raw, raw.get("profile_dir")):
        for key in ("identity_mode", "declared_email", "declared_workspace", "declared_profile_dir"):
            result[key] = raw[key]
    return result


def pinned(cfg):
    # Never fall back into or out of a pinned workspace.
    return any(isinstance(a, dict) and a.get("expected_workspace", "") != ""
               for a in cfg.get("chatgpt_accounts") or [])


def check(page, cfg, profile, wait, security, *, draft=None, expected_text=None):
    if not pinned(cfg):
        return
    rows = [a for a in cfg["chatgpt_accounts"] if isinstance(a, dict) and
            a.get("id") == cfg.get("active_chatgpt_account_id")]
    if len(rows) != 1 or rows[0].get("profile_dir") != profile:
        raise WorkerStopRequested("ChatGPT profile changed")
    required = rows[0].get("expected_workspace", "")
    if required == "":
        return
    email = rows[0].get("verified_email") or ""
    bound = (required in ("Personal", "Business") and
             rows[0].get("verified_profile_dir") == profile and
             isinstance(email, str) and EMAIL.fullmatch(email))
    first = True
    try:
        url = page.url
        document = page.evaluate_handle("() => document")
        turns = page.locator('[data-message-author-role="user"]')
        count = turns.count()
        changed = False
        while True:
            check_stop_requested()
            security(page)
            try:
                actual, label, kind = _read(page, first)
            except Exception:
                actual, label, kind = "", "", ""
            first = False
            if not changed:
                try:
                    changed = (page.url != url or not document.evaluate("d => d === document")
                               or turns.count() != count or (draft is not None and draft() != expected_text))
                except Exception:
                    changed = True
            if changed:
                reason = "Phiên, cuộc trò chuyện hoặc nội dung đã thay đổi. Bấm Dừng để kiểm tra."
            elif bound and actual == email.lower() and label and required == kind:
                try:
                    _close_menu(page)
                except Exception:
                    print("\nMANUAL_ACTION_REQUIRED", flush=True)
                    print("Kiểm tra lại menu tài khoản rồi bấm Tiếp tục. Chưa gửi.", flush=True)
                    wait("")
                    continue
                security(page)
                check_stop_requested()
                if (page.url == url and document.evaluate("d => d === document")
                        and turns.count() == count and (draft is None or draft() == expected_text)):
                    return
                changed = True
                reason = "Phiên, cuộc trò chuyện hoặc nội dung đã thay đổi. Bấm Dừng để kiểm tra."
            elif not bound:
                reason = "Thiếu email đã xác minh cho hồ sơ này. Bấm Dừng rồi xác minh bằng Đăng nhập."
            else:
                reason = f"Cần đúng email và workspace {required}. Mở menu ảnh đại diện và danh sách workspace."
            print("\nMANUAL_ACTION_REQUIRED", flush=True)
            print(reason + " Tiếp tục chỉ kiểm tra lại. Chưa gửi.", flush=True)
            wait("")
    except Exception as exc:
        # Don't let a failed check enter the prompt retry loop.
        raise WorkerStopRequested("Workspace verification interrupted") from exc
    finally:
        try:
            document.dispose()
        except Exception:
            pass


def _close_menu(page):
    for _ in range(2):
        if page.locator('[data-testid="profile-menu-button"][aria-expanded="true"]:visible').count():
            page.keyboard.press("Escape")
    page.locator('[data-testid="profile-menu-button"][aria-expanded="false"]:visible').wait_for(timeout=1500)
