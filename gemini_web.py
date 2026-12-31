"""Gemini Web operations for the shared batch worker."""
import json
import gemini_blob_proof as blob_proof
import hashlib
import unicodedata
import subprocess
import stat
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error, TimeoutError
from blank_source import TRANSCRIPTION_PROMPT
from worker_control import STOP_FILE_ENV, WorkerStopRequested, check_stop_requested, cooperative_sleep as sleep, wait_for_continue

URL = "https://gemini.google.com/app"
CONFIRM_SECONDS = 45
IMAGE_PROMPT = "tạo lại ảnh gốc với bản dịch"
PROMPT_INPUT = '[data-test-id="prompt-input"][contenteditable=true]:visible'
EDITOR = f'rich-textarea [contenteditable=true]:visible, .ql-editor[contenteditable=true]:visible, {PROMPT_INPUT}'
TURN = 'model-response:visible, section[data-test-id="model-response"]:visible'
QUERY = 'user-query:visible, section[data-test-id="user-query"]:visible'
BUSY = ('button[aria-label*="Stop response" i]:visible, button[aria-label*="Stop generating" i]:visible, '
        'button[data-test-id="stop-button"]:visible, button[data-testid="stop-button"]:visible, '
        'button[aria-label="Ng\u1eebng t\u1ea1o c\u00e2u tr\u1ea3 l\u1eddi"]:visible, '
        'button[aria-label*="Dừng" i]:visible, button.stop:visible, model-response [aria-busy=true]:visible')
DOWNLOAD = re.compile(
    r"^\s*(?:download (?:the )?(?:full[- ](?:size|resolution)(?: image)?|original image)"
    r"|tải ảnh có kích thước đầy đủ xuống"
    r"|tải(?: xuống| về)? (?:(?:(?:hình )?ảnh )?(?:(?:ở|có|với) )?kích thước đầy đủ"
    r"|(?:hình )?ảnh gốc)|tải kích thước gốc)\s*$", re.I)
IMAGE_MENU = re.compile(r"^\s*(?:image options|more (?:image options|options for (?:this |the )?image)"
                        r"|tùy chọn (?:cho )?(?:hình )?ảnh|tùy chọn khác cho (?:hình )?ảnh)\s*$", re.I)
MORE = re.compile(r"^\s*(?:more(?: options)?|thêm(?: tùy chọn)?|(?:tùy|lựa) chọn khác)\s*$", re.I)
IMAGE_EDIT = re.compile(r"^\s*(?:Edit(?: image)?|Chỉnh sửa(?: (?:hình )?ảnh)?)\s*$", re.I)
IMAGE_COPY = re.compile(r"^\s*(?:Copy(?: image)?|Sao chép(?: ảnh)?)\s*$", re.I)
IMAGE_SHARE = re.compile(r"^\s*(?:Share(?: image)?|Chia sẻ(?: ảnh)?)\s*$", re.I)
IMAGE_ANIMATE = re.compile(r"^\s*(?:Animate(?: image)?|Create (?:an? )?(?:animation|GIF)|Tạo ảnh động)\s*$", re.I)
MENU_DOWNLOAD = re.compile(r"^\s*(?:Download(?: image)?|Tải xuống(?: ảnh)?|Tải ảnh xuống)\s*$", re.I)
ELLIPSIS_NAMES = re.compile(r"^\s*(?:\.{3}|…|⋯|more_horiz|more_vert)\s*$", re.I)

IMAGE_CONTAINER = (
    "xpath=ancestor::*[self::generated-image or self::image-generation-output "
    "or @data-test-id='generated-image' or @data-testid='generated-image'][1]"
)
DOWNLOAD_TARGET_TIMEOUT = 2500
DOWNLOAD_CLICK_TIMEOUT = 5000
DOWNLOAD_EVENT_TIMEOUT = 30000

LIMIT = re.compile(r"(?:reached|hit|exceeded|run out of).{0,65}(?:limit|quota|generations)|"
                   r"(?:đạt|vượt|hết).{0,50}(?:giới hạn|hạn mức|lượt)|try again (?:tomorrow|after|in \d)|"
                   r"thử lại (?:vào|sau \d)|too many requests", re.I)
REFUSAL = re.compile(r"^(?:I (?:can't|cannot|can’t|am unable to)|I'm unable to|Tôi không thể|Mình không thể|"
                     r"Yêu cầu của bạn nằm ngoài khả năng|Sorry, I can|Rất tiếc, (?:tôi|mình) không thể)", re.I)


class Paused(RuntimeError):
    """Keep the image pending and prevent automatic resubmission."""


class ProviderResponseError(Paused):
    """Fail-closed provider response; public status is generic, evidence private."""
    def __init__(self, stage, reason, evidence_folder=None):
        self.stage = stage
        self.internal_reason = reason
        self.private_evidence_dir = str(evidence_folder) if evidence_folder else None
        super().__init__(f"{stage} | L\u1ed7i ph\u1ea3n h\u1ed3i Gemini \u2013 c\u1ea7n ki\u1ec3m tra")


class PreSendTabCrash(Paused):
    """A renderer crash reported by new_chat, before upload or prompt submission."""

    def __init__(self, reason, chat_url):
        self.chat_url = chat_url
        super().__init__(reason)


class QuotaExhausted(Paused):
    def __init__(self, stage, evidence):
        self.evidence = evidence
        self.detected_at = time.time()
        self.quota_kind = "gemini"
        super().__init__(f"{stage} • Gemini đã hết lượt")


# A retry timer, temporary throttling or an almost-full warning alone is ambiguous.
EXHAUSTED = re.compile(
    r"\b(?:you(?:['’]ve| have)?|bạn(?: hiện)?(?: đã)?)\s+(?:reached|hit|exceeded|run out of|"
    r"đạt(?: đến)?|vượt(?: quá)?|dùng hết|sử dụng hết|hết)\s+[^.!?\n]{0,65}?"
    r"(?:limit\b|quota\b|generations\b|giới hạn|hạn mức|lượt)|"
    r"\b(?:đã (?:đạt(?: đến)?|vượt(?: quá)?|hết|dùng hết|sử dụng hết)|không còn) "
    r"(?:giới hạn|hạn mức|lượt)|\b(?:limit|quota) (?:has been )?(?:reached|exceeded|exhausted)\b|"
    r"\b(?:giới hạn|hạn mức)[^.!?\n]{0,45} đã (?:hết|đạt|bị vượt)|"
    r"\b(?:you(?:['’]ve| have) used (?:up )?all|you have no more) [^.!?\n]{0,45}(?:generations|requests|images|prompts)", re.I)
USAGE_SECTION = re.compile(r"mức sử dụng hiện tại|hạn mức h[ằà]ng tuần|current usage|weekly limit", re.I)
FULL = re.compile(r"(?:đã sử dụng|used)\s*100\s*%|(?<![\d.,])100\s*%\s*used", re.I)


def exhaustion_notice(text):
    if re.search(r"\b(?:almost|nearly|sắp|gần)\b|(?<!\d)\d{1,2}\s*%", text, re.I):
        return False
    return bool(EXHAUSTED.search(text))


def usage_evidence(text):
    """Keep each percentage and its reset time within its own usage section."""
    sections = list(USAGE_SECTION.finditer(text))
    for index in reversed(range(len(sections))):
        start = sections[index].start()
        end = sections[index + 1].start() if index + 1 < len(sections) else len(text)
        block = " ".join(text[start:end].split())[:200]
        if FULL.search(block):
            return block
    return None


def check_usage(page, stage):
    """Read the signed-in profile in a separate tab, preserving any pending turn."""
    current = urlparse(page.url)
    if current.netloc != "gemini.google.com":
        return
    prefix = re.match(r"^/u/\d+/", current.path)
    usage = None
    try:
        usage = page.context.new_page()
        usage.goto("https://gemini.google.com" + (prefix.group() if prefix else "/") + "usage",
                   wait_until="domcontentloaded", timeout=12000)
        usage.get_by_text(re.compile(r"\d+\s*%")).first.wait_for(timeout=5000)
        dest = urlparse(usage.url)
        if dest.scheme == "https" and dest.netloc == current.netloc and re.fullmatch(r"/(?:u/\d+/)?usage/?", dest.path):
            evidence = usage_evidence(usage.locator("body").inner_text(timeout=2000))
            if evidence:
                raise QuotaExhausted(stage, evidence)
    except Error:
        print("Gemini • chưa đọc được trang hạn mức, theo dõi thông báo trong chat")
    finally:
        if usage is not None:
            try:
                usage.close()
            except Error:
                pass


def has_signin_control(page):
    # "Get started" / "Bắt đầu" can be an onboarding CTA in a signed-in
    # composer. Only block on a genuine sign-in control or Google auth link.
    label = re.compile(r"^(?:sign in|log in|đăng nhập)$", re.I)
    role_signin = page.get_by_role("link", name=label).or_(
        page.get_by_role("button", name=label)).filter(visible=True)
    return bool(role_signin.count() or page.locator(
        '.sign-in-button:visible, '
        'a[href^="https://accounts.google.com/ServiceLogin" i]:visible, '
        'a[href^="https://accounts.google.com/signin" i]:visible, '
        'a[href^="https://accounts.google.com/v3/signin" i]:visible'
    ).count())


def guard(page, stage, *, allow_usage=False):
    check_stop_requested()
    url = urlparse(page.url)
    if url.hostname != "gemini.google.com" or has_signin_control(page):
        raise Paused(f"{stage} • cần đăng nhập lại Google")
    alerts = " ".join(page.locator('[role=alert]:visible, [role=status]:visible, '
                                   'mat-snack-bar-container:visible, [role=dialog]:visible').all_inner_texts())
    if re.search(r"unusual (?:traffic|activity)|lưu lượng truy cập bất thường|verify you are human|xác minh bạn là người", alerts, re.I):
        raise Paused(f"{stage} • Google yêu cầu xác minh")
    if exhaustion_notice(alerts):
        raise QuotaExhausted(stage, alerts[:500])
    if LIMIT.search(alerts) and not re.search(r"\b(?:almost|nearly|sắp|gần)\b|(?<!\d)\d{1,2}\s*%", alerts, re.I):
        raise Paused(f"{stage} • Gemini yêu cầu chờ, chưa xác nhận hết hạn mức")
    # Playwright may deliver a navigation event during any of the checks above.
    url = urlparse(page.url)
    if url.scheme != "https" or url.netloc != "gemini.google.com":
        raise Paused(f"{stage} • cần đăng nhập lại Google")
    if re.fullmatch(r"/(?:u/\d+/)?usage/?", url.path):
        evidence = usage_evidence(page.locator("body").inner_text(timeout=2000))
        if evidence:
            raise QuotaExhausted(stage, evidence)
        if allow_usage:
            return url
    if not re.match(r"^/(?:u/\d+/)?app(?:/|$)", url.path):
        raise Paused(f"{stage} • trang hiện tại không còn là cuộc trò chuyện Gemini")
    return url


def browser_error(exc):
    detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    return detail[:240]


def empty_chat(page, *, recover_draft=False):
    url = urlparse(page.url)
    if url.hostname != "gemini.google.com" or not re.fullmatch(r"/(?:u/\d+/)?app/?", url.path):
        return False
    editor = page.locator(EDITOR)
    if editor.count() != 1 or page.locator(f"{TURN}, {QUERY}, {BUSY}").count():
        return False
    draft = editor.inner_text(timeout=3000).strip()
    if not draft:
        return not attachment_count(page)
    # Gemini can restore the previous upload's unsent prompt even on /app.
    if (recover_draft and draft == TRANSCRIPTION_PROMPT and not attachment_count(page)
            and not page.locator('[role=dialog]:visible, file-preview:visible, '
                                 'uploader-file-preview:visible, .attachment-container:visible').count()):
        guard(page, "Mở chat")
        editor.fill("", timeout=3000)
        print("Gemini • Mở chat • đã dọn nháp lệnh chép không kèm tệp")
        sleep(.5)
        return empty_chat(page)
    return False


def new_chat_control(page):
    name = re.compile(r"new chat|trò chuyện mới", re.I)
    return page.get_by_role("link", name=name).or_(page.get_by_role("button", name=name)).filter(visible=True)


def new_chat(page, timeout=60):
    account = re.match(r"^/u/\d+/", urlparse(page.url).path)
    target = f"https://gemini.google.com{account.group()}app" if account else URL
    # Retry only before attaching a file or submitting any prompt.
    for attempt in range(2):
        check_stop_requested()
        stage = "Mở chat"
        try:
            use_control = False
            if attempt or not empty_chat(page):
                if not attempt and urlparse(page.url).hostname == "gemini.google.com":
                    control = new_chat_control(page)
                    if control.count():
                        guard(page, stage)
                        control.first.click(timeout=3000)
                        use_control = True
                if not use_control:
                    page.goto(target, wait_until="domcontentloaded", timeout=timeout * 1000)
            wait_empty_chat(page, min(timeout, 10) if use_control else timeout, clicked=use_control)
            # Keep the model already selected in Gemini. The composer may have no model menu.
            guard(page, stage)
            if not empty_chat(page):
                raise Paused("Mở chat • cuộc trò chuyện không còn trống")
            return
        except Error as exc:
            detail = browser_error(exc)
            reason = f"{stage} • {detail}"
            if re.fullmatch(r"(?:[\w.]+: )?(?:Target|Page) crashed\.?", detail, re.I):
                # Navigating within a crashed renderer does not replace it.
                raise PreSendTabCrash(reason, target) from exc
            if attempt or page.is_closed():
                raise Paused(reason) from exc
            print(f"Gemini • {reason} • thử mở lại chat một lần")


def wait_empty_chat(page, timeout, *, clicked=False):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        guard(page, "Mở chat")
        if empty_chat(page):
            return
        if not clicked and page.locator(EDITOR).count() == 1:
            control = new_chat_control(page)
            if control.count():
                control.first.click(timeout=3000)
                clicked = True
        sleep(.5)
    if empty_chat(page, recover_draft=True):
        return
    print(f"Gemini • Mở chat • ô nhập={page.locator(EDITOR).count()}, "
          f"lượt={page.locator(f'{TURN}, {QUERY}').count()}, bận={page.locator(BUSY).count()}, "
          f"ảnh={attachment_count(page)}, hộp thoại={page.locator('[role=dialog]:visible').count()}")
    raise Error("chưa xác nhận được cuộc trò chuyện trống")


def prepare_image(page, source):
    """Recover a Usage redirect only before the first prompt is sent."""
    initial = urlparse(page.url)
    account = re.match(r"^/u/\d+/", initial.path)
    target = f"https://gemini.google.com{account.group()}app" if account else URL
    for attempt in range(2):
        try:
            # Nothing from a previous attempt can authorize this upload.
            page._live_result_check = None
            page._live_result_receipt = None
            page._live_upload_fingerprint = None
            page._book_proof_path = None
            page._book_source_path = None
            page._book_saved = None
            page._direct_result = None
            page._download_recovered = False
            page._text_review_download_proof = None
            page._fresh_source = None
            page._blob_document = None
            page._book_upload_proof = None
            page._book_upload_dispatched = False
            page._book_uri_fallback_used = False
            page._book_manual_source_attestation = None
            page._book_upload_proof_status = "not_observed"
            new_chat(page)
            local = _local_source_fingerprint(source)
            page._book_render_turns = False
            page._submitted_blob_node = None
            page._picker_watch = None
            try:
                selection = upload(page, source)
                wait_attached(page)
                guard(page, "Tải lên")
                # This binding is per upload, never shared between pages or workers.
                page._book_source = Path(source).name
                page._book_chat = None
                page._preview_candidate_path = Path(source)
                if selection and local and (selection.get('name') != page._book_source or
                        (selection.get('size'),selection.get('sha')) != local):
                    raise Paused("Tải lên • tệp trình duyệt nhận khác tệp được chọn, chưa gửi")
                proof = _selected_attachment(page, selection, local, page._book_source)
                if proof:
                    reason = "original_file_attached" if proof.get("fresh_file") else "single_picker_attachment"
                else:
                    proof, reason = _verified_local_preview(page, local, page._book_source)
            finally:
                watch = vars(page).pop("_picker_watch", None)
                if watch is not None:
                    try:
                        watch.evaluate("s=>s.stop()")
                        watch.dispose()
                    except Error:
                        pass
                page._preview_candidate_path = None
            if proof and (proof.get("pixels") or proof.get("file_row")):
                page._blob_document = page.evaluate_handle("() => document")
            page._book_proof_path = Path(source) if proof else None
            page._book_upload_proof = proof
            page._book_upload_proof_status = reason
            print("Gemini | source upload proof: " + json.dumps({"status": reason, "verified": bool(proof)}, ensure_ascii=True), flush=True)
            # Commit only the snapshot taken BEFORE upload, never a reread.
            page._live_upload_fingerprint = local
            page._book_source_path = Path(source) if local else None
            return
        except QuotaExhausted:
            raise
        except (Paused, Error) as exc:
            current = urlparse(page.url)
            if (current.scheme != "https" or current.netloc != "gemini.google.com"
                    or not re.fullmatch(r"/(?:u/\d+/)?usage/?", current.path)):
                raise
            check_stop_requested()
            if attempt:
                raise Paused("Tải lên • Gemini tiếp tục chuyển sang trang hạn mức") from exc
            print("Gemini • chuyển sang trang hạn mức trước khi gửi • mở lại chat và tải lại ảnh một lần")
            page.goto(target, wait_until="domcontentloaded", timeout=60000)
            wait_empty_chat(page, 30, clicked=True)


def _choose_once(control, action, source):
    """Observe the one file chosen by this action. Never call the action twice."""
    watch = None
    try:
        watch = control.evaluate_handle("""el => {
            const state = {count:0,events:new Set()};
            if (location.origin!=='https://gemini.google.com' ||
                !el.matches('input[type=file]') || !el.isConnected ||
                el.files.length || document.querySelector(
                  'input-area-v2 img:not(button img),.input-area-container img:not(button img),file-preview img,.attachment-container img,uploader-file-preview img'))
                return {stop(){}};

            // Track the composer's file entry from the native picker transaction.
            // The file itself is authoritative. Its thumbnail can be re-encoded.
            const owner=el.closest('main') || el.closest('input-area-v2,.input-area-container');
            const entries='[aria-label="Tệp đính kèm" i] :is(li,[role=listitem]),' +
                '[aria-label="Attachments" i] :is(li,[role=listitem]),' +
                'file-preview,uploader-file-preview,.attachment-container,'+
                'input-area-v2 [role=listitem]:has(img),.input-area-container [role=listitem]:has(img)';
            const rows=()=>owner ? [...owner.querySelectorAll(entries)].filter(
                r=>!r.closest('user-query,model-response,aside,nav') &&
                !r.parentElement?.closest(entries)) : [];
            let invalid=!owner || rows().length!==0, entry=null, picture=null;
            const inspect=()=>{
                if (invalid) return;
                const list=rows();
                if (list.length>1 || (entry && list[0]!==entry)) {invalid=true;return;}
                if (!list.length) return;
                if (!state.original) {invalid=true;return;}
                entry=list[0];
                const imgs=entry.querySelectorAll('img');
                if (imgs.length>1 || (picture && imgs[0]!==picture)) {invalid=true;return;}
                if (imgs.length) picture=imgs[0];
            };
            const observer=new MutationObserver(inspect);
            if(owner) observer.observe(owner,{subtree:true,childList:true});
            const conflict=e=>{
                if(e.type==='drop' || e.type==='paste' ||
                    (e.target!==el && e.target.matches?.('input[type=file]'))) invalid=true;
            };
            const signals=['drop','paste','input','change'];
            signals.forEach(t=>document.addEventListener(t,conflict,true));
            state.accepted=(row,im)=>{
                inspect();
                return !invalid && owner.isConnected && state.count===1 &&
                    state.events.has('input') && state.events.has('change') &&
                    row===entry && im===picture && row.contains(im) &&
                    (!el.files?.length || (el.files.length===1 && el.files[0]===state.original));
            };
            const record = event => {
                const f = el.files?.length===1 ? el.files[0] : null;
                if (event.target!==el || state.events.has(event.type) ||
                    (state.count && f!==state.original)) { state.count=2; return; }
                state.events.add(event.type);
                if (state.count) return;
                state.count=1;
                state.original=f;
                if (!f || f.size>16777216 || !crypto.subtle || !el.isConnected) return;
                // Hold the File itself during the picker event, before the SPA
                // clears its input. No file data or digest is logged.
                state.file = f.arrayBuffer().then(async bytes=>{
                    const hash=await crypto.subtle.digest('SHA-256',bytes);
                    return {name:f.name,size:f.size,sha:Array.from(new Uint8Array(hash),
                        x=>x.toString(16).padStart(2,'0')).join('')};
                }).catch(()=>null);
            };
            el.addEventListener('input',record,true);
            el.addEventListener('change',record,true);
            state.stop = () => {
                observer.disconnect();
                signals.forEach(t=>document.removeEventListener(t,conflict,true));
                el.removeEventListener('input',record,true);
                el.removeEventListener('change',record,true);
                state.original=null;
            };
            return state;
        }""")
    except (Error, AttributeError, TypeError):
        pass
    selected = None
    try:
        action()
    finally:
        if watch is not None:
            try:
                selected = watch.evaluate("s=>s.count===1 ? s.file : null")
                page = getattr(control, "page", None)
                if page is None and selected and hasattr(control, "owner_frame"):
                    frame = control.owner_frame()
                    page = frame.page if frame else None
                if selected and hasattr(page, "_picker_watch"):
                    page._picker_watch = watch
                else:
                    watch.evaluate("s=>s.stop()")
                    watch.dispose()
            except Error:
                pass
    if isinstance(selected, dict):
        return selected


def _file_row(page, filename, before=None, *, pinned=None):
    """Read the original in the composer's attachment list, never the thumbnail bytes.

    Only after the picker has delivered the exact File. Require one explicitly
    named or picker-observed upload, the same live row until send, and its immutable, document-
    local object URL on the submitted turn. Never mint a recovery credential.
    """
    rows = page.get_by_role("list", name=re.compile(r"^(Tệp đính kèm|Attachments)$", re.I))
    if rows.count() == 1:
        items = rows.get_by_role("listitem")
    elif not rows.count():
        items = page.locator('file-preview, uploader-file-preview, .attachment-container')
        if not items.count():
            items = page.locator('input-area-v2 [role=listitem]:has(img), .input-area-container [role=listitem]:has(img)')
    else:
        return None
    if items.count() != 1:
        return None
    row = items.element_handle(timeout=1200)
    result = row.evaluate(r"""(li, args) => {
        const shown = el => el.isConnected && el.getClientRects().length &&
            el.checkVisibility({opacityProperty:true, visibilityProperty:true});
        if (!shown(li) || li.closest('aside,nav,user-query,model-response') ||
            !li.closest('main,input-area-v2,.input-area-container') ||
            (args.old && li !== args.old) || li.querySelector('[role=progressbar],[role=alert]')) return null;
        const list = li.querySelectorAll('img');
        if (list.length !== 1) return null;
        const im = list[0], uri = im.currentSrc || im.src;
        if (!shown(im) || !im.complete || !im.naturalWidth ||
            !uri.startsWith('blob:https://gemini.google.com/') ||
            new URL(uri).origin !== location.origin) return null;
        const labels = [li.getAttribute('aria-label'), li.title, li.innerText.trim(),
            ...Array.from(li.querySelectorAll('[data-file-name]'), n=>n.getAttribute('data-file-name'))]
            .filter(Boolean);
        if (labels.some(s => s!==args.name &&
            /\.[a-z0-9]{2,5}(?:$|\s)/i.test(s))) return null;
        // The selected File's digest is already known. Bind the actual upload
        // row to its unique object URL for the lifetime of this document.
        // A label in a response or a generic thumbnail cannot establish this.
        const id = li.getAttribute('data-file-id');
        const fresh=!id && !labels.includes(args.name);
        if (fresh && !(args.old ? args.pin===im : args.picker?.accepted?.(li,im))) return null;
        if (args.pin && args.pin!==im) return null;
        if (id && (!id.trim() || id.length > 256 ||
            Array.from(document.querySelectorAll('[data-file-id]')).filter(
                e=>e.getAttribute('data-file-id')===id).length!==1)) return null;
        if (Array.from(document.images).filter(i=>(i.currentSrc||i.src)===uri).length!==1) return null;
        return {id,uri,alt:im.alt,fresh};
    }""", {"old":before, "pin":pinned, "name":filename,
           "picker":getattr(page, "_picker_watch", None)})
    if not result or not _blob_alt(result["alt"], filename):
        return None
    return row, result["id"], result["uri"], row.query_selector("img") if result["fresh"] and before is None else None


def _selected_attachment(page, selection, local, filename):
    """Bind a resized thumbnail to this fresh picker action, without requiring
    a full-size thumbnail or manual confirmation of an exact derivative.
    Only for this document. No recovery credential or simulated user consent.
    """
    if not (selection and local and selection == {"name":filename,"size":local[0],"sha":local[1]}):
        return None
    try:
        if (not re.fullmatch(r"https://gemini\.google\.com/(?:u/\d+/)?app/?",page.url)
                or attachment_count(page)!=1 or page.locator(QUERY).count()):
            return None
        linked = _file_row(page, filename)
        if linked:
            row, key, uri, pin = linked
            return dict(file_row=row, file_key=key, uri=uri, filename=filename, fresh_file=pin,
                        local=local, upload_url=page.url)
        return blob_proof.establish_derivative(page, page._preview_candidate_path, local, _blob_alt)
    except (Error, OSError, TypeError, ValueError):
        return None


def upload(page, source):
    guard(page, "Tải lên")
    if page.locator(PROMPT_INPUT).count() == 1:
        picker = page.locator('main input[type=file][multiple]:not([capture]):not([webkitdirectory])')
        if picker.count() == 1:
            return _choose_once(picker, lambda: picker.set_input_files(str(source), timeout=5000), source)
    picker = page.locator('input[type=file][accept*="image" i], input[type=file]:not([accept])')
    if picker.count() == 1:
        return _choose_once(picker, lambda: picker.set_input_files(str(source), timeout=5000), source)
    page.get_by_role("button", name=re.compile(
        r"uploads|add files|upload files|nội dung tải lên|thêm tệp|thêm tệp và công cụ", re.I
    )).first.click(timeout=5000)
    more = page.get_by_role("button", name=re.compile("other upload options|lựa chọn tải lên khác", re.I))
    if more.count():
        more.first.click(timeout=3000)
    item = page.get_by_text(re.compile(r"^(upload files?|tải tệp lên|tải tệp từ máy tính)$", re.I))
    with page.expect_file_chooser(timeout=8000) as chooser:
        item.first.click(timeout=5000)
    file_chooser = chooser.value
    return _choose_once(file_chooser.element, lambda: file_chooser.set_files(str(source)), source)


def attachments(page):
    return page.locator('input-area-v2 img:visible, .input-area-container img:visible, '
                        'file-preview img:visible, .attachment-container img:visible, '
                        'uploader-file-preview img:visible').filter(visible=True)


def attachment_count(page):
    if page.locator(PROMPT_INPUT).count() == 1:
        # Count files, not thumbnails (an attachment can render multiple images).
        return page.get_by_role("list", name=re.compile(r"^(Tệp đính kèm|Attachments)$", re.I)
                                ).get_by_role("listitem").filter(visible=True).count()
    return attachments(page).evaluate_all("""imgs => imgs.filter(i =>
        !i.closest('user-query,model-response,aside,nav,button') &&
        i.complete && i.naturalWidth && i.width >= 40 && i.height >= 40 &&
        !/avatar|emoji|data:image\\/svg/i.test(i.src.slice(0,100))).length""")


def wait_attached(page, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        guard(page, "Tải lên")
        count = attachment_count(page)
        if count > 1:
            raise Paused("Tải lên • phát hiện nhiều ảnh đính kèm")
        if count == 1 and not page.locator('input-area-v2 [role=progressbar]:visible, '
                                           '.input-area-container [role=progressbar]:visible').count():
            return True
        sleep(.5)
    raise Paused("Tải lên • chưa xác nhận được ảnh đính kèm")


def candidates(turn):
    return turn.locator("img:visible").evaluate_all("""imgs => imgs.filter(i =>
        !i.closest('user-query,aside,nav,.preview-image-button') && i.complete &&
        i.naturalWidth >= 80 && i.naturalHeight >= 80 && i.width >= 80 && i.height >= 80 &&
        !/avatar|emoji|data:image\\/svg/i.test(i.src.slice(0,100))
    ).map(i => i.currentSrc || i.src)""")


def latest_responses(page):
    """Gemini can render several response blocks for a single user query."""
    query = page.locator(QUERY).last
    container = query.locator("xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),"
                              "' conversation-container ')][1]")
    if container.count():
        return container.locator(TURN)
    # Flat chat markup: only include responses following the last query.
    return query.locator("xpath=following::*[self::model-response or "
                         "(self::section and @data-test-id='model-response')]").filter(visible=True)


def _direct_image(page, old=()):
    """Use the newly rendered answer in place, even if Gemini still shows Busy."""
    urls = set(candidates(latest_responses(page)))
    if len(urls) != 1:
        return None
    src = urls.pop()
    if src in old:
        return None
    page._direct_result = (page.url, src)
    return src


def _secure_private_diagnostic_directory(folder):
    """Protect raw response evidence before writing any bytes; fail closed."""
    try:
        if os.name != "nt":
            folder.chmod(0o700)
            return not bool(stat.S_IMODE(folder.stat().st_mode) & 0o077)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        owner = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"],
                               capture_output=True, text=True, errors="replace",
                               timeout=8, creationflags=flags, check=True)
        match = re.search(r"S-1-(?:[0-9]+-)*[0-9]+", owner.stdout)
        if not match:
            return False
        sid = match.group(0)
        # New directories may inherit broad read access from the temp root.
        # Remove inherited ACEs and allow only the current user and SYSTEM.
        subprocess.run(["icacls.exe", str(folder), "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=8, creationflags=flags, check=True)
        env = dict(os.environ, GEMINI_DIAGNOSTIC_DIR=str(folder), GEMINI_DIAGNOSTIC_OWNER_SID=sid)
        verify = r"""$ErrorActionPreference='Stop'
$acl=[System.IO.Directory]::GetAccessControl($env:GEMINI_DIAGNOSTIC_DIR)
if(-not $acl.AreAccessRulesProtected){exit 1}
$allowed=@($env:GEMINI_DIAGNOSTIC_OWNER_SID,'S-1-5-18')
$seen=@()
foreach($rule in @($acl.Access)){
  $ruleSid=$rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
  if($rule.IsInherited -or $rule.AccessControlType -ne 'Allow' -or $allowed -notcontains $ruleSid){exit 1}
  if(($rule.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::FullControl) -ne [System.Security.AccessControl.FileSystemRights]::FullControl){exit 1}
  if(($rule.InheritanceFlags -band [System.Security.AccessControl.InheritanceFlags]::ObjectInherit) -eq 0){exit 1}
  if(($rule.InheritanceFlags -band [System.Security.AccessControl.InheritanceFlags]::ContainerInherit) -eq 0){exit 1}
  $seen+=$ruleSid
}
if(@($allowed|Where-Object{$seen -notcontains $_}).Count){exit 1}
exit 0"""
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", verify],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                       timeout=10, creationflags=flags, check=True)
        return True
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def _log_refusal_response(stage, text, reason="provider_response_error", *, observe_existing=False):
    """Keep exact provider evidence in private local diagnostics, never UI logs."""
    folder = None
    try:
        folder = Path(tempfile.mkdtemp(prefix="gemini-refusal-"))
        if not _secure_private_diagnostic_directory(folder):
            # Do not write raw response or screenshot into an unprotected directory.
            folder = None
            raise OSError("private diagnostic ACL could not be verified")
        record = {"stage": stage, "internal_reason": reason, "response": text,
                  "observe_existing": bool(observe_existing)}
        (folder / "response.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        print("Gemini | Khong luu duoc bang chung chan doan rieng.", flush=True)
    # Do not expose the original response, label or private evidence path in UI.
    if reason == "Gemini hết thời gian chờ ảnh":
        print(f"Gemini | {stage} | Hết thời gian chờ ảnh – cần kiểm tra", flush=True)
    else:
        print(f"Gemini | {stage} | L\u1ed7i ph\u1ea3n h\u1ed3i Gemini \u2013 c\u1ea7n ki\u1ec3m tra", flush=True)
    return folder


# A narrowly identified capability notice is not proof that a new image exists.
# Only observe the same turn after the user's own intervention; never click retry.
IMAGE_CAPABILITY_NOTICE = re.compile(
    r"^(?:Tôi không thể giúp bạn việc đó, vì tôi chỉ là một mô hình ngôn ngữ nên không thể hiểu điều đó"
    r"|Tôi không thể trợ giúp về điều đó, vì tôi chỉ là một mô hình ngôn ngữ nên không có thông tin hoặc khả năng cần thiết)\.?$",
    re.I,
)


def _image_capability_notice(text):
    # Gemini exposes these five toolbar icon labels in inner_text. Remove
    # only the exact known trailing toolbar; never strip response content.
    text = re.sub(r"\s+thumb_up\s+thumb_down\s+refresh\s+content_copy\s+more_horiz\s*$", "", text)
    return bool(IMAGE_CAPABILITY_NOTICE.fullmatch(" ".join(text.split())))


def _interactive(page):
    return not getattr(page, "_automatic_batch", False) and bool(os.environ.get(STOP_FILE_ENV))


def _pause_for_refusal(page, turn, stage, text, reason, *, observe_existing=False):
    """Keep the confirmed refusal visible until acknowledged; do not resubmit."""
    automatic_review = (stage == "Tạo ảnh" and getattr(page, "_automatic_batch", False)
                        and bool(os.environ.get(STOP_FILE_ENV)))
    if automatic_review:
        # Confirmed restriction: acknowledgement only, no legacy manual recovery.
        observe_existing = False
    folder = _log_refusal_response(stage, text, reason, observe_existing=observe_existing)
    if _interactive(page) or automatic_review:
        if automatic_review:
            restricted = bool(REFUSAL.search(text) or _TEXT_ONLY_RESTRICTION.search(text))
            print("Gemini | Tạo ảnh • " +
                  ("Phản hồi từ chối/hạn chế; chỉ xác nhận đã xem." if restricted else
                   "Chỉ nhận văn bản; chưa đủ điều kiện kiểm tra ảnh hiện có."),
                  flush=True)
        # Capture only the final response, not the browser/account/sidebar.
        try:
            if folder is not None:
                shot = folder / "response.png"
                turn.last.screenshot(path=str(shot), timeout=3000)
        except (Error, OSError):
            print("Gemini | Khong luu duoc anh chan doan rieng.", flush=True)
        try:
            page.bring_to_front()
        except Error:
            pass
        print("\nMANUAL_ACTION_REQUIRED", flush=True)
        print(f"Gemini | {stage} | L\u1ed7i ph\u1ea3n h\u1ed3i Gemini \u2013 c\u1ea7n ki\u1ec3m tra. Giu cua so de kiem tra.", flush=True)
        if observe_existing:
            print("Nếu ảnh đã xuất hiện trong đúng cuộc trò chuyện, bấm Tiếp tục để kiểm tra ảnh hiện có; hoặc bấm Dừng. App không bấm Tạo lại hay gửi thêm lệnh.", flush=True)
        else:
            print("Bấm Tiếp tục để xác nhận đã xem và kết thúc lô, hoặc bấm Dừng. Không gửi lại lệnh.", flush=True)
        try:
            wait_for_continue("Chờ xác nhận đã xem phản hồi Gemini... ")
        except EOFError:
            raise ProviderResponseError(stage, reason, folder)
        check_stop_requested()
        if observe_existing:
            return
    raise ProviderResponseError(stage, reason, folder)



# Known P3 text-only capability notices are eligible for observe-only review
# only if they do not also contain a provider restriction marker.
_TEXT_ONLY_RESTRICTION = re.compile(
    r"copyright|bản quyền|policy|chính sách|safety|an toàn|vi phạm|restricted|"
    r"not allowed|prohibited|không được phép|từ chối|hạn chế|"
    r"unusual (?:traffic|activity)|xác minh|verify you are human|quota|hạn mức", re.I)


def _text_only_source_pixels(page):
    import saved_result
    source = page.locator(QUERY).first.locator("img:visible")
    if source.count() != 1:
        return None
    return saved_result.pixels(source.first)


def _automatic_text_only_review(page, turn, text, prior_history, old, *, timeout_anchor=None):
    """Observe only the original, already sent P3. Never click or submit."""
    stage = "Tạo ảnh"
    timeout_review = timeout_anchor is not None
    reason = "Gemini hết thời gian chờ ảnh" if timeout_review else "Gemini chỉ trả văn bản"
    folder = _log_refusal_response(stage, text, reason, observe_existing=True)
    try:
        if folder is not None:
            turn.last.screenshot(path=str(folder / "response.png"), timeout=3000)
    except (Error, OSError):
        print("Gemini | Khong luu duoc anh chan doan rieng.", flush=True)
    source = getattr(page, "_book_source", None)
    source_path = getattr(page, "_book_source_path", None)
    fingerprint = getattr(page, "_live_upload_fingerprint", None)
    chat = getattr(page, "_book_chat", None)
    document = None
    original_pixels = None
    initial_queries = None
    candidate_uri = None
    eligible = False
    review_status = "document_unavailable"

    def checked_guard():
        try:
            guard(page, stage)
        except QuotaExhausted as exc:
            # The review must never cause an account fallback/replay.
            raise Paused("Tạo ảnh • Gemini đã hết lượt; kết thúc kiểm tra, không chuyển tài khoản") from exc

    def current_history():
        checked_guard()
        if (not source or not source_path or not fingerprint or not chat
                or page.url != chat or page._book_chat != chat
                or page._book_source != source
                or getattr(page, "_book_source_path", None) != source_path
                or getattr(page, "_live_upload_fingerprint", None) != fingerprint
                or Path(source_path).name != source
                or _local_source_fingerprint(source_path) != fingerprint):
            return None
        try:
            h = _history(page)
        except QuotaExhausted as exc:
            raise Paused("Tạo ảnh • Gemini đã hết lượt; kết thúc kiểm tra, không chuyển tài khoản") from exc
        if (not h or not prior_history or len(h[1]) != 3 or len(h[2]) != 3
                or len(prior_history[1]) != 2 or len(prior_history[2]) != 2
                or h[0] != source or h[0] != prior_history[0]
                or h[1][:2] != prior_history[1] or h[2][:2] != prior_history[2]
                or not _exact_step_prompt(h[1][2], 2)
                or (initial_queries is not None and tuple(h[1]) != initial_queries)
                or _TEXT_ONLY_RESTRICTION.search(h[2][2])):
            return None
        return h

    try:
        try:
            document = page.evaluate_handle("() => document")
            if timeout_review:
                checked_guard()
                initial_queries = _timeout_sent_identity(page, prior_history, timeout_anchor)
                original_pixels = timeout_anchor.get("pixels")
                eligible = bool(initial_queries and original_pixels and document.evaluate("d=>d===document"))
                review_status = timeout_anchor.get("sent_status", "missing_original_anchor")
                if not eligible and review_status == "verified":
                    review_status = "document_changed"
            else:
                review_status = "history_or_source_binding"
                before = current_history()
                if before and document.evaluate("d=>d===document"):
                    initial_queries = tuple(before[1])
                    review_status = "source_pixels_unavailable"
                    original_pixels = _text_only_source_pixels(page)
                    review_status = "source_or_history_changed" if original_pixels else review_status
                    eligible = bool(original_pixels and current_history() == before
                                    and document.evaluate("d=>d===document"))
        except (Error, OSError, ValueError, AttributeError, TypeError, KeyError):
            eligible = False
        while True:
            try:
                page.bring_to_front()
            except Error:
                pass
            print("\nMANUAL_ACTION_REQUIRED", flush=True)
            print(("Gemini • Tạo ảnh • Hết thời gian chờ ảnh. Giữ nguyên chat. " if timeout_review else
                   "Gemini • Tạo ảnh • Chỉ nhận văn bản, chưa có ảnh. Giữ nguyên chat. ") +
                  "Tiếp tục chỉ kiểm tra ảnh đã xuất hiện; không gửi thêm lệnh. Bấm Dừng để kết thúc.",
                  flush=True)
            if not eligible:
                category = timeout_anchor.get("capture_status", "not_captured") if timeout_review else "text_only"
                print("Gemini | Kiểm tra ảnh: chưa đủ bằng chứng nguồn ban đầu.", flush=True)
                print("Gemini | review evidence: " + category + "/" + review_status, flush=True)
            try:
                wait_for_continue("Chờ kiểm tra ảnh Gemini... ")
            except EOFError as exc:
                raise ProviderResponseError(stage, reason, folder) from exc
            check_stop_requested()
            checked_guard()
            if not eligible:
                continue
            try:
                current = current_history()
                if (not current or not document.evaluate("d=>d===document")
                        or _text_only_source_pixels(page) != original_pixels
                        or (timeout_review and _timeout_sent_identity(page, prior_history, timeout_anchor) != initial_queries)):
                    continue
                urls = _result_candidates(page)
                if len(urls) != 1 or urls[0] in old:
                    continue
                src = urls[0]
                if candidate_uri is None:
                    candidate_uri = src
                if src != candidate_uri:
                    # A new candidate cannot replace an earlier unverified one.
                    continue
                if (current_history() != current or not document.evaluate("d=>d===document")
                        or _text_only_source_pixels(page) != original_pixels
                        or _result_candidates(page) != [src]):
                    continue
                # Carry a fresh *already present result* proof (not a new
                # source baseline) into the original-image download. This also
                # selects exclusive publication of both RAW and final PNG.
                previous_direct = getattr(page, "_direct_result", None)
                page._direct_result = (chat, src)
                download_proof = _capture_download_proof(page, src)
                if not download_proof:
                    page._direct_result = previous_direct
                    continue
                accepted = False
                try:
                    if (_text_only_source_pixels(page) != original_pixels
                            or not document.evaluate("d=>d===document")
                            or current_history() != current or download_proof[0]() != src
                            or (timeout_review and _timeout_sent_identity(page, prior_history, timeout_anchor) != initial_queries)):
                        continue
                    page._text_review_download_proof = download_proof
                    accepted = True
                    print("Gemini | Đã xác minh ảnh hiện có trong đúng lượt.", flush=True)
                    return src
                finally:
                    if not accepted:
                        page._direct_result = previous_direct
                        try:
                            download_proof[1].dispose()
                        except Error:
                            pass
            except (Error, OSError, ValueError, AttributeError, TypeError, KeyError):
                continue
    finally:
        if document is not None:
            try:
                document.dispose()
            except Error:
                pass


def _timeout_capture_anchor(page, prior_history, anchor):
    """Pin the original two completed turns and local/source pixels before the one P3 dispatch."""
    import saved_result
    anchor["capture_status"] = "source_binding"
    anchor["pixels"] = None
    try:
        source = getattr(page, "_book_source", None)
        path = getattr(page, "_book_source_path", None)
        fingerprint = getattr(page, "_live_upload_fingerprint", None)
        if (not source or not path or not fingerprint or Path(path).name != source
                or _local_source_fingerprint(path) != fingerprint
                or page.url != page._book_chat):
            return
        anchor["capture_status"] = "prior_history"
        if (not prior_history or prior_history[0] != source
                or len(prior_history[1]) != 2 or len(prior_history[2]) != 2
                or _history(page) != prior_history):
            return
        anchor["capture_status"] = "document_shape"
        h = page.evaluate_handle("""() => {
            const nodes=Array.from(document.querySelectorAll('user-query,model-response,section[data-test-id="user-query"],section[data-test-id="model-response"]'));
            const imgs=nodes.flatMap(n=>Array.from(n.querySelectorAll('img')));
            if(nodes.length!==4 || imgs.length!==1) return null;
            return {doc:document,url:location.href,nodes,raw:nodes.map(n=>n.textContent),
                    img:imgs[0],uri:imgs[0].currentSrc||imgs[0].src,query:null,queryRaw:null};
        }""")
        anchor["handle"] = h
        def unchanged():
            return (page.url == page._book_chat
                    and getattr(page, "_book_source", None) == source
                    and getattr(page, "_book_source_path", None) == path
                    and getattr(page, "_live_upload_fingerprint", None) == fingerprint
                    and _local_source_fingerprint(path) == fingerprint
                    and h.evaluate("""s=>{
                      if(!s || s.doc!==document || s.url!==location.href || !s.uri)return false;
                      const nodes=Array.from(document.querySelectorAll('user-query,model-response,section[data-test-id="user-query"],section[data-test-id="model-response"]'));
                      const imgs=nodes.flatMap(n=>Array.from(n.querySelectorAll('img')));
                      return nodes.length===4 && nodes.every((n,i)=>n===s.nodes[i]&&n.isConnected&&n.textContent===s.raw[i])
                          && imgs.length===1 && imgs[0]===s.img && (s.img.currentSrc||s.img.src)===s.uri;
                    }""") and _history(page) == prior_history)
        if not unchanged():
            return
        anchor["capture_status"] = "source_pixels_unavailable"
        try:
            pixels = _text_only_source_pixels(page)
        except saved_result.CanvasUnreadable:
            anchor["capture_status"] = "source_canvas_unreadable"
            return
        except ValueError:
            pixels = None
        if not pixels:
            # One bounded re-observation before dispatch, and only of the
            # already pinned original document, turn nodes, source URI and file.
            # Never rebaseline after dispatch or when canvas access is denied.
            if not unchanged():
                anchor["capture_status"] = "anchor_changed"
                return
            sleep(.25)
            check_stop_requested()
            guard(page, "Tạo ảnh")
            if not unchanged():
                anchor["capture_status"] = "anchor_changed"
                return
            try:
                pixels = _text_only_source_pixels(page)
            except saved_result.CanvasUnreadable:
                anchor["capture_status"] = "source_canvas_unreadable"
                return
            except ValueError:
                return
        if not pixels or not unchanged():
            if pixels:
                anchor["capture_status"] = "anchor_changed"
            return
        anchor.update(source=source,path=path,fingerprint=fingerprint,chat=page.url,pixels=pixels,
                      capture_status="verified")
    except (Error, OSError, ValueError, AttributeError, TypeError, KeyError):
        anchor["pixels"] = None


def _timeout_sent_identity(page, prior_history, anchor):
    """Exact three sent queries, original four DOM nodes, optional late final response."""
    anchor["sent_status"] = "missing_original_anchor"
    try:
        h = anchor.get("handle")
        if (not h or not anchor.get("pixels") or not prior_history):
            return None
        anchor["sent_status"] = "source_binding_changed"
        if (page.url != anchor.get("chat") or page._book_chat != page.url
                or page._book_source != anchor.get("source")
                or getattr(page,"_book_source_path",None) != anchor.get("path")
                or getattr(page,"_live_upload_fingerprint",None) != anchor.get("fingerprint")
                or _local_source_fingerprint(anchor["path"]) != anchor["fingerprint"]):
            return None
        anchor["sent_status"] = "source_pixels_unavailable"
        pixels = _text_only_source_pixels(page)
        if pixels != anchor["pixels"]:
            if pixels:
                anchor["sent_status"] = "source_pixels_differ"
            return None
        # The fifth node must be the original exact P3 query; never adopt a
        # replacement, extra turn, unrelated image, or new document on Continue.
        def stable(pin=False):
            return h.evaluate("""(s,pin) => {
                if(!s || s.doc!==document || s.url!==location.href) return false;
                const nodes=Array.from(document.querySelectorAll('user-query,model-response,section[data-test-id="user-query"],section[data-test-id="model-response"]'));
                const q=n=>n.matches('user-query,section[data-test-id="user-query"]');
                if(![5,6].includes(nodes.length) || nodes.some((n,i)=>q(n)!==(i%2===0))) return false;
                if(!s.nodes.every((n,i)=>n===nodes[i]&&n.isConnected&&n.textContent===s.raw[i])) return false;
                const imgs=nodes.slice(0,5).flatMap(n=>Array.from(n.querySelectorAll('img')));
                if(imgs.length!==1 || imgs[0]!==s.img || (s.img.currentSrc||s.img.src)!==s.uri) return false;
                if(!s.query && pin){s.query=nodes[4];s.queryRaw=nodes[4].textContent;}
                return s.query===nodes[4] && s.queryRaw===nodes[4].textContent;
            }""", pin)
        users=page.locator(QUERY)
        turns=page.locator(TURN)
        anchor["sent_status"] = "turn_count"
        if users.count()!=3 or turns.count() not in (2,3):
            return None
        anchor["sent_status"] = "history_or_original_nodes"
        identity=_query_identity(users, page=page)
        answers=turns.all_inner_texts()
        if (not identity or identity[0]!=prior_history[0] or len(identity[1])!=3
                or identity[1][:2]!=prior_history[1] or answers[:2]!=prior_history[2]
                or not _exact_step_prompt(identity[1][2],2)
                or (len(answers)==3 and (REFUSAL.search(answers[2]) or _TEXT_ONLY_RESTRICTION.search(answers[2])))
                or not stable(pin=True)):
            return None
        if stable():
            anchor["sent_status"] = "verified"
            return tuple(identity[1])
        return None
    except (Error, OSError, ValueError, AttributeError, TypeError, KeyError):
        return None


def _automatic_text_only_eligible(page, image, bound, stage, prompt, text):
    return (image and bound and stage == "Tạo ảnh" and prompt == IMAGE_PROMPT
            and getattr(page, "_automatic_batch", False)
            and bool(os.environ.get(STOP_FILE_ENV))
            and not REFUSAL.search(text) and not _TEXT_ONLY_RESTRICTION.search(text))


def wait_for_missing_turn(page, stage, prompt, counts):
    """Leave the original tab open. Continue only observes the existing turn."""
    editor = page.locator(EDITOR)
    draft = "không thấy ô nhập"
    if editor.count() == 1:
        content = editor.inner_text(timeout=2000).strip()
        draft = "còn nguyên lệnh" if content == prompt else ("trống" if not content else "đã thay đổi")
    print(f"Gemini • {stage} • {counts} • ô nhập: {draft} • số tệp: {attachment_count(page)}")
    if not _interactive(page):
        raise Paused(f"{stage} • {counts}, đã dừng để tránh gửi trùng")
    check_usage(page, stage)
    try:
        page.bring_to_front()
    except Error:
        pass
    print("\nMANUAL_ACTION_REQUIRED")
    print(f"Gemini • {stage} • đang giữ cửa sổ để kiểm tra. Không gửi lại nếu lệnh đã xuất hiện.")
    print("Khi thấy đúng lệnh trong chat này, bấm Tiếp tục để kiểm tra lại. Bấm Dừng để kết thúc lô.", flush=True)
    try:
        wait_for_continue("Chờ kiểm tra Gemini... ")
    except EOFError as exc:
        raise Paused(f"{stage} • mất kết nối với ứng dụng") from exc


SEND_NAME = re.compile(
    r"^\s*(?:send(?: (?:message|prompt))?|gửi(?: (?:tin nhắn|câu lệnh|lời nhắc|yêu cầu))?)\s*$",
    re.I,
)
SEND_READY_SECONDS = 15
SEND_TRIAL_TIMEOUT = 3500


def _bounded_composer_scopes(editor):
    """Discover nearby, structurally isolated wrappers of one visible editor."""
    for level in range(1, 9):
        scope = editor.locator(f"xpath=ancestor::*[{level}]")
        if scope.count() != 1:
            break
        if scope.evaluate("""el => ['BODY','HTML','MAIN'].includes(el.tagName)
                            || ['main','banner','navigation','dialog'].includes(el.getAttribute('role'))"""):
            break
        # Never enlarge the target to any reply, sidebar or other composer.
        if (scope.locator(EDITOR).count() != 1 or scope.locator(QUERY).count()
                or scope.locator(TURN).count()):
            break
        yield scope


def _near_editor(candidate, editor):
    """The send action has to be near the same draft, not a remote toolbar."""
    b = candidate.bounding_box()
    e = editor.bounding_box()
    if not b or not e:
        return False
    x, y = b['x'] + b['width']/2, b['y'] + b['height']/2
    return (b['width'] <= 160 and b['height'] <= 160
            and e['x'] - 40 <= x <= e['x'] + e['width'] + 180
            and e['y'] - 24 <= y <= e['y'] + e['height'] + 160)


def _send_button(page, editor):
    # The send control can sit beside an inner composer, within its known
    # outer composer. Do not select buttons in unrelated conversation turns.
    axis = ("xpath=ancestor::*[self::input-area-v2 or "
            "contains(concat(' ',normalize-space(@class),' '),"
            "' input-area-container ')]")
    def candidates_in(scope, *, composer=False):
        labels = ("Send", "Send message", "Send prompt", "G\u1eedi",
                  "G\u1eedi tin nh\u1eafn", "G\u1eedi c\u00e2u l\u1ec7nh",
                  "G\u1eedi l\u1eddi nh\u1eafc", "G\u1eedi y\u00eau c\u1ea7u")
        attrs = ",".join(f'button[{a}="{label}" i]'
                         for a in ("aria-label", "title", "mattooltip", "data-tooltip")
                         for label in labels)
        explicit = scope.get_by_role("button", name=SEND_NAME).or_(
            scope.locator("button.send-button, button[data-test-id='send-button'],"
                          "button[data-testid='send-button']," + attrs)
        )
        if not composer:
            # Never infer an icon-only button across the entire page.
            return explicit.filter(visible=True)
        # Compact Gemini composers can expose only a Material send/up-arrow icon.
        # Accept exact glyph identifiers only when the surrounding composer
        # contains the draft and the button has no conflicting explicit label.
        unnamed = ("button:is(:not([aria-label]),[aria-label=''])"
                   ":is(:not([title]),[title=''])"
                   ":is(:not([mattooltip]),[mattooltip=''])"
                   ":is(:not([data-tooltip]),[data-tooltip=''])")
        icons = ("mat-icon:text-is('send'),mat-icon:text-is('arrow_upward'),"
                 "mat-icon[fonticon='send'],mat-icon[fonticon='arrow_upward'],"
                 "mat-icon[data-mat-icon-name='send'],mat-icon[data-mat-icon-name='arrow_upward'],"
                 "svg[data-icon='send'],svg[data-icon='arrow-up'],svg[data-icon='arrow_upward'],"
                 "svg[aria-label='Send' i]")
        icon_only = scope.locator(unnamed + ":has(" + icons + ")")
        return explicit.or_(icon_only).filter(visible=True)

    # XPath ancestor positions are nearest-first. Widen only to another
    # recognized composer containing the same sole editor, not an arbitrary
    # ancestor or a different chat.
    composer = editor.locator(axis + "[1]")
    if composer.count() == 1:
        own = candidates_in(composer, composer=True)
        if own.count():
            return own
        outer = editor.locator(axis + "[2]")
        if outer.count() == 1 and outer.locator(EDITOR).count() == 1:
            outer_candidates = candidates_in(outer, composer=True)
            if outer_candidates.count():
                return outer_candidates
    # A compact layout might not have either historical wrapper. Search only
    # bounded single-editor ancestors; exact button semantics and proximity
    # are required, and more than one candidate remains ambiguous.
    for scope in _bounded_composer_scopes(editor):
        possible = candidates_in(scope, composer=True)
        count = possible.count()
        if count > 1:
            return possible
        if count == 1 and _near_editor(possible, editor):
            return possible
    # Preserve exact accessible-name support for older layouts with no
    # historical wrapper, but do not infer global icon-only controls.
    if composer.count() != 1:
        exact = candidates_in(page)
        if exact.count() == 1 and _near_editor(exact, editor):
            return exact
        if exact.count() > 1:
            return exact
    return editor.locator("xpath=self::*[false()]")


def _send_control_diagnostic(editor):
    """Only button metadata near the active draft; no content, URL or screenshots."""
    try:
        scopes = list(_bounded_composer_scopes(editor))
        if not scopes:
            return {"composer": False, "controls": [], "scopes": 0}
        rows = scopes[-1].evaluate("""root => {
          const trim = v => (v || '').slice(0, 80);
          const controls = [...root.querySelectorAll('button,[role=button]')].slice(0,16).map(b => {
            const r=b.getBoundingClientRect(), c=getComputedStyle(b);
            const ico=b.querySelector('mat-icon');
            const svg=b.querySelector('svg');
            const use=svg?.querySelector('use');
            const ref=use?.getAttribute('href') || use?.getAttribute('xlink:href') || '';
            const svgName=trim(svg?.getAttribute('data-icon') || svg?.getAttribute('aria-label') ||
                               (ref.startsWith('#') ? ref : ''));
            const hit=r.width>0 && r.height>0 ? document.elementFromPoint(r.x+r.width/2,r.y+r.height/2):null;
            return {tag:b.tagName.toLowerCase(), role:trim(b.getAttribute('role')),
              aria:trim(b.getAttribute('aria-label')), title:trim(b.getAttribute('title')),
              tooltip:trim(b.getAttribute('mattooltip') || b.getAttribute('data-tooltip')),
              testid:trim(b.getAttribute('data-test-id') || b.getAttribute('data-testid')),
              icon:ico ? trim(ico.getAttribute('fonticon') || ico.getAttribute('data-mat-icon-name') || ico.textContent.trim()):svgName,
              visible:r.width>0 && r.height>0 && c.visibility!=='hidden' && c.display!=='none',
              disabled:!!b.disabled || b.getAttribute('aria-disabled')==='true',
              blocked:!!hit && !b.contains(hit)};
          });
          return {composer:root.matches('input-area-v2,.input-area-container'),
                  scope_tag:root.tagName.toLowerCase(), controls};
        }""")
        rows["scopes"] = len(scopes)
        return rows
    except Error:
        return {"composer": False, "controls": [], "unavailable": True}


def _can_press_translation_enter(page, editor, chat, prompt, users, turns, u, n):
    # An alternate gesture is only allowed before any actual send attempt.
    if (urlparse(page.url) != chat or users.count() != u or turns.count() != n
            or page.locator(BUSY).count() or page.get_by_role("dialog").filter(visible=True).count()
            or editor.count() != 1 or not editor.is_editable()
            or editor.inner_text(timeout=2000).strip() != prompt or attachment_count(page)):
        return False
    return editor.evaluate("(el) => el === document.activeElement")


def _prepare_translation_enter(page, editor, chat, prompt, users, turns, u, n):
    """Re-establish the caret in the existing draft without typing or sending."""
    args = page, editor, chat, prompt, users, turns, u, n
    if not _can_press_translation_enter(*args):
        return False
    try:
        editor.click(timeout=2500)
        if not editor.evaluate("""el => {
            if (document.activeElement !== el) return false;
            const sel = window.getSelection();
            if (!sel) return false;
            sel.selectAllChildren(el);
            sel.collapseToEnd();
            return true;
        }"""):
            return False
        guard(page, "Dịch")
        if not _can_press_translation_enter(*args):
            return False
        return editor.evaluate("""(el, prompt) => {
            const sel = window.getSelection();
            if (document.activeElement !== el || !sel || !sel.isCollapsed ||
                sel.rangeCount !== 1 || !el.contains(sel.focusNode) ||
                el.innerText.trim() !== prompt) return false;
            const tail = sel.getRangeAt(0).cloneRange();
            tail.setEnd(el, el.childNodes.length);
            return !tail.toString().trim();
        }""", prompt)
    except Error:
        return False



_STEPS = (TRANSCRIPTION_PROMPT, "dịch bản chép lại", IMAGE_PROMPT)
_TEXT_ONLY = re.compile(r"(?:tôi|mình) chỉ có thể tạo (?:ra )?văn bản|I can only (?:generate|produce) text", re.I)


_LOCAL_SOURCE_MAX_BYTES = 16 * 1024 * 1024
_GENERIC_SOURCE_ALT = {
    "", "image", "uploaded image", "image uploaded", "image preview", "uploaded image preview",
    "attachment", "attached image", "photo", "picture",
    "anh", "hinh anh", "anh da tai len", "tep dinh kem", "anh dinh kem",
    "\u1ea3nh", "h\u00ecnh \u1ea3nh", "\u1ea3nh \u0111\u00e3 t\u1ea3i l\u00ean", "t\u1ec7p \u0111\u00ednh k\u00e8m", "\u1ea3nh \u0111\u00ednh k\u00e8m",
}


def _allowed_source_alt(alt, filename):
    """Absent/narrow generic alt or exact filename, never an explicit different label."""
    return alt == filename or " ".join((alt or "").split()).casefold() in _GENERIC_SOURCE_ALT


def _local_source_fingerprint(source):
    try:
        path = Path(source)
        size = path.stat().st_size
        if not 0 < size <= _LOCAL_SOURCE_MAX_BYTES:
            return None
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if path.stat().st_size != size:
            return None
        return size, digest.hexdigest()
    except OSError:
        return None


def _blob_alt(alt, name):
    return (_allowed_source_alt(alt, name)
            or _manual_alt_category(alt, name) == "descriptive_non_filename")


def _blob_binding(page):
    proof = getattr(page, "_book_upload_proof", None)
    return proof if isinstance(proof, dict) and (proof.get("pixels") or proof.get("file_row")) else None


def _same_blob_document(page):
    try:
        return page._blob_document.evaluate("d=>d===document")
    except (Error, AttributeError):
        return False


def _verified_local_preview(page, local, filename):
    """Verify exactly one loaded composer preview against local upload bytes.

    Only data:image base64 or a same-origin blob URL is read by JS. No HTTPS,
    provider requests, credentials, screenshot approximation, or URI logging.
    """
    if local is None:
        return None, "local_file_digest_unavailable"
    if attachment_count(page) != 1:
        return None, "attachment_count_unverified"
    try:
        evidence = attachments(page).evaluate_all("""async (imgs, expectedSize) => {
            const rows=imgs.filter(i => !i.closest('user-query,model-response,aside,nav,button') &&
                i.complete && i.naturalWidth && i.width >= 40 && i.height >= 40 &&
                !/avatar|emoji|data:image\\/svg/i.test(i.src.slice(0,100)));
            if(rows.length !== 1) return {reason:'preview_count_unverified'};
            const image=rows[0], uri=image.currentSrc || image.src;
            if(!uri) return {reason:'preview_uri_missing'};
            const data=/^data:image\\/(?:png|jpe?g|webp);base64,/i.test(uri);
            const blob=uri.startsWith('blob:') && new URL(uri).origin === location.origin;
            if(!data && !blob) return {reason:'preview_not_local_data_or_blob'};
            // Inline bytes already belong to the displayed image. Do not issue
            // a second request for a data URL. Require canonical, bounded base64.
            let bytes;
            if(data) {
                const encoded=uri.slice(uri.indexOf(',')+1);
                if(encoded.length!==4*Math.ceil(expectedSize/3)) return {reason:'preview_size_mismatch'};
                try {
                    const raw=atob(encoded);
                    if(raw.length!==expectedSize) return {reason:'preview_size_mismatch'};
                    if(btoa(raw)!==encoded) return {reason:'preview_data_noncanonical'};
                    bytes=new Uint8Array(raw.length);
                    for(let i=0;i<raw.length;i++) bytes[i]=raw.charCodeAt(i);
                } catch {return {reason:'preview_data_decode_failed'};}
            } else {
                try {
                    const response=await fetch(uri,{redirect:'error'});
                    if(!response.ok) return {reason:'preview_blob_unavailable',uri};
                    const file=await response.blob();
                    if(file.size!==expectedSize) return {reason:'preview_size_mismatch'};
                    bytes=await file.arrayBuffer();
                } catch {return {reason:'preview_blob_unavailable',uri};}
            }
            if(!globalThis.crypto?.subtle) return {reason:'preview_crypto_unavailable'};
            const digest=await crypto.subtle.digest('SHA-256',bytes);
            return {uri,alt:image.getAttribute('alt')||'',size:bytes.byteLength,
                digest:[...new Uint8Array(digest)].map(n=>n.toString(16).padStart(2,'0')).join('')};
        }""", local[0])
    except (Error, ValueError):
        return None, "preview_local_digest_unavailable"
    source = getattr(page, "_preview_candidate_path", None)
    if source and evidence and evidence.get("reason") == "preview_blob_unavailable":
        proof = blob_proof.establish(page, source, local, evidence.get("uri"), _blob_alt)
        if proof and proof["filename"] == filename:
            return proof, "preview_blob_pixels_verified"
        return None, "preview_blob_pixels_unverified"
    if not evidence or evidence.get("reason"):
        return None, (evidence or {}).get("reason", "preview_unverified")
    if evidence.get("size") != local[0] or evidence.get("digest") != local[1]:
        return None, "preview_digest_mismatch"
    if not _allowed_source_alt(evidence.get("alt", ""), filename):
        return None, "preview_alt_conflicting"
    return {"uri": evidence["uri"], "filename": filename, "local": local,
            "upload_url": page.url}, "local_preview_verified"


def _unchanged_inline_source(page, proof):
    path = getattr(page, "_book_proof_path", None)
    return bool(path and path.name == proof["filename"] and proof["local"]
                and proof["local"] == getattr(page, "_live_upload_fingerprint", None)
                and _local_source_fingerprint(path) == proof["local"])


def _hold_changed_source_before_dispatch(page, stage):
    """Changed proven upload is unsafe to send, even if attachment count stays one."""
    if not _interactive(page):
        raise Paused(f"{stage}: source preview proof changed before dispatch")
    try:
        page.bring_to_front()
    except Error:
        pass
    while True:
        check_stop_requested()
        guard(page, stage)
        print("\nMANUAL_ACTION_REQUIRED", flush=True)
        print("Gemini | Source preview proof changed before dispatch; no send. Bao toan cua so de kiem tra, bam Dung de ket thuc.", flush=True)
        try:
            wait_for_continue("Cho kiem tra anh nguon Gemini... ")
        except EOFError as exc:
            raise Paused(f"{stage}: source preview proof changed before dispatch") from exc
        # Once proven upload changes, never auto-send this source binding again.
        check_stop_requested()


def _verified_submitted_source(page, users):
    """Strict alternative source identity only from a pre-dispatch local-byte proof."""
    proof = getattr(page, "_book_upload_proof", None) if page else None
    if (not proof or not getattr(page, "_book_upload_dispatched", False)
            or proof["filename"] != page._book_source
            or not page._book_chat or page.url != page._book_chat or not users.count()):
        return None
    before, after = urlparse(proof["upload_url"]), urlparse(page._book_chat)
    if (before.scheme != "https" or before.netloc != "gemini.google.com"
            or after.scheme != before.scheme or after.netloc != before.netloc
            or not re.fullmatch(re.escape(before.path.rstrip("/")) + r"/[\w-]+/?", after.path)):
        return None
    images = users.first.locator('img:visible')
    if images.count() != 1:
        return None
    image = images.first
    try:
        if image.evaluate("(img) => img.currentSrc || img.src") != proof["uri"]:
            return None
        if _blob_binding(page):
            if (not _same_blob_document(page) or not _unchanged_inline_source(page, proof)
                    or users.locator("img").count() != 1):
                return None
            # A blob URL identifies immutable bytes. Once bound, keep the
            # same submitted DOM node through P2, P3 and the download, without
            # re-decoding the book or repainting a canvas for every check.
            pinned = getattr(page, "_submitted_blob_node", None)
            if pinned is None:
                node = image.element_handle(timeout=1500)
                if not proof.get("file_row") and not blob_proof.matches(users.first.locator("img"), proof, _blob_alt):
                    return None
                page._submitted_blob_node = pinned = node
            if proof.get("file_key") and not image.evaluate("""(im,id) => {
                const owner=im.closest('[data-file-id]');
                return !!owner && !!owner.closest('user-query,section[data-test-id="user-query"]') &&
                    owner.getAttribute('data-file-id')===id &&
                    Array.from(document.querySelectorAll('[data-file-id]')).filter(
                       e=>e.getAttribute('data-file-id')===id).length===1;
            }""", proof["file_key"], timeout=1500):
                return None
            alt = image.evaluate("""(im,arg) => im===arg.node && im.isConnected &&
                im.complete && im.naturalWidth && (im.currentSrc||im.src)===arg.uri &&
                im.checkVisibility({opacityProperty:true,visibilityProperty:true}) ? im.alt : null""",
                {"node":pinned, "uri":proof["uri"]}, timeout=1500)
            return image if alt is not None and _blob_alt(alt,proof["filename"]) else None
        alt = image.get_attribute("alt") or ""
        if not _allowed_source_alt(alt, proof["filename"]):
            # A descriptive label is never proof. Only the identical inline
            # image, hashed twice before dispatch, can stand in for a filename.
            if (not proof["uri"].lower().startswith("data:image/")
                    or _manual_alt_category(alt, proof["filename"]) != "descriptive_non_filename"
                    or not _unchanged_inline_source(page, proof)):
                return None
        if not image.evaluate("img => img.complete && img.naturalWidth > 0"):
            return None
    except Error:
        return None
    return image


def _manual_alt_category(alt, filename):
    """Categorize source metadata for *human* verification; never machine proof.

    Any other filename-like token or explicit conflicting filename annotation
    blocks confirmation. NFC-normalized basename must be a whole token, never
    just a substring of another name. Never expose the alt value in diagnostics.
    """
    value = unicodedata.normalize("NFC", alt or "").strip()
    expected = unicodedata.normalize("NFC", filename)
    if not value:
        return "missing"
    if value == expected:
        return "exact_expected_filename"
    if " ".join(value.split()).casefold() in _GENERIC_SOURCE_ALT:
        return "known_generic"
    # Remove only an exact normalized basename token before looking for any
    # other explicit filename token, including formats outside supported images.
    token = re.compile(r"(?<![\w.-])" + re.escape(expected) + r"(?![\w-]|\.[\w.-])", re.I)
    remaining, matched = token.subn(" ", value)
    if re.search(r"(?<![\w.-])[\w.-]+\.[A-Za-z][A-Za-z0-9]{1,9}(?![\w-])", remaining):
        return "conflicting_filename_token"
    if not matched and re.search(r"\b(?:file\s*name|filename|t\u00ean\s*(?:t\u1ec7p|file|\u1ea3nh))\s*[:=]", value, re.I):
        return "conflicting_filename_annotation"
    return "expected_filename_embedded" if matched else "descriptive_non_filename"


def _manual_source_candidate(page, users, *, require_generic=True, diagnostic=None):
    """Identify one source in the current chat without overriding conflicting evidence."""
    def reject(reason, **details):
        if diagnostic is not None:
            diagnostic.update(manual_offer_reason=reason, **details)
        return None
    if not page:
        return reject("page_missing")
    if getattr(page, "_book_upload_proof", None) or getattr(page, "_book_uri_fallback_used", False):
        return reject("machine_proof_present_no_manual_override")
    if not getattr(page, "_book_chat", None) or page.url != page._book_chat:
        return reject("chat_binding_unverified")
    if not getattr(page, "_book_source", None) or not users.count():
        return reject("source_or_query_missing")
    filename = page._book_source
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,127}\.(?:jpe?g|png|webp)", filename, re.I)
            or any(token in filename for token in ("MANUAL_ACTION_REQUIRED", "__ACCOUNT_EVENT__", "__BATCH_RESULT__"))):
        return reject("expected_filename_unsafe")
    named = users.first.locator('img[alt]:not([alt=""])')
    images = users.first.locator('img:visible')
    if diagnostic is not None:
        diagnostic.update(named_first_query_img_count=named.count(), visible_first_query_img_count=images.count())
    if named.count() > 1 or images.count() != 1:
        return reject("first_query_image_count_unverified")
    image = images.first
    try:
        alt = image.get_attribute("alt") or ""
        category = _manual_alt_category(alt, filename)
        if diagnostic is not None:
            diagnostic.update(manual_alt_category=category)
        if category in ("conflicting_filename_token", "conflicting_filename_annotation"):
            return reject("explicit_conflicting_filename")
        if require_generic and category == "exact_expected_filename":
            return reject("exact_filename_already_strict")
        uri = image.evaluate("(img) => img.currentSrc || img.src")
        loaded = bool(image.evaluate("img => img.complete && img.naturalWidth > 0"))
        if diagnostic is not None:
            diagnostic.update(manual_image_loaded=loaded, manual_source_uri_observed=bool(uri))
        if not uri or not loaded:
            return reject("source_image_not_loaded_or_uri_missing")
    except Error:
        return reject("source_locator_unavailable")
    if diagnostic is not None:
        diagnostic.update(manual_offer_reason="attachment_candidate_verified_for_human_review")
    return (filename, page._book_chat, uri)


def _manually_attested_source(page, users, candidate=None):
    """Read only with an explicit, exact same-page attestation or tentative checker."""
    expected = candidate or (getattr(page, "_book_manual_source_attestation", None) if page else None)
    if not expected or _manual_source_candidate(page, users, require_generic=False) != expected:
        return None
    return users.first.locator('img:visible').first


def _normalize_prompt(text):
    """Canonical Unicode/whitespace equivalence, never substring extraction."""
    return " ".join(unicodedata.normalize("NFC", text or "").split()).casefold()


def _exact_step_prompt(text, index):
    allowed = (_STEPS[index],) if index < 2 else (IMAGE_PROMPT, "T\u1ea1o \u1ea3nh v\u1edbi b\u1ea3n d\u1ecbch")
    actual = _normalize_prompt(text)
    return any(actual in (_normalize_prompt(p), _normalize_prompt(p) + ".") for p in allowed)


_SAFE_PROMPT_FORMAT_CHARS = frozenset(("\u200b", "\u2060", "\ufeff"))


def _remove_safe_prompt_format(text):
    return "".join(c for c in (text or "") if c not in _SAFE_PROMPT_FORMAT_CHARS)


def _prompt_format_diagnostic(text, index):
    """Only counts and exact-match flags; no prompt text or codepoint sequence."""
    text = text or ""
    expected = _normalize_prompt(_STEPS[index] if index < 2 else IMAGE_PROMPT)
    safe_count = sum(c in _SAFE_PROMPT_FORMAT_CHARS for c in text)
    other_format_count = sum(unicodedata.category(c)=="Cf" and c not in _SAFE_PROMPT_FORMAT_CHARS for c in text)
    return {"raw_len":len(text), "normalized_len":len(_normalize_prompt(text)),
            "expected_len":len(expected), "safe_format_count":safe_count,
            "other_format_count":other_format_count,
            "combining_count":sum(unicodedata.category(c).startswith("M") for c in text),
            "exact_after_safe_format":_exact_step_prompt(_remove_safe_prompt_format(text),index),
            "nfkc_exact_diagnostic":_exact_step_prompt(unicodedata.normalize("NFKC",text),index)}


def _semantic_prompt_texts(users, legacy, expected_source, diagnostic, *, require_visible=False, render=False):
    """Strict fallback only for known DOM prompt/attachment/UI metadata.

    Never extract an expected substring. A unique live prompt node and its
    full text must agree; all other text must be known UI metadata. In a flat
    layout, the visible text (or visible residual without identified metadata)
    and cleaned whole query must both be exact. Unknown hidden/visible text,
    multiple prompt nodes, or an ambiguous attachment cannot be discarded.
    """
    live = users.all_inner_texts() if require_visible else legacy
    if (not render and len(live)==len(legacy) and all(_exact_step_prompt(t,i) and _exact_step_prompt(live[i],i)
                                      for i,t in enumerate(legacy))):
        if diagnostic is not None:
            diagnostic.update(prompt_dom_reason="legacy_exact", prompt_dom_legacy_exact=True)
        return legacy
    try:
        rows = users.evaluate_all(r"""async (els, args) => {
          const read = (root,index) => {
            const filename=args.filename;
            const clone = root.cloneNode(true);
            // Historical metric only. Never use the stripped copy for dispatch.
            const historical = root.cloneNode(true);
            historical.querySelectorAll('button,[role=button],[aria-hidden=true]').forEach(e=>e.remove());
            const orig = [root,...root.querySelectorAll('*')];
            const copies = [clone,...clone.querySelectorAll('*')];
            const map = new Map(orig.map((n,i)=>[n,copies[i]]));
            const removed=new Set();
            const normalize=t=>String(t||'').normalize('NFC').replace(/\s+/g,' ').trim();
            const visible=n=>{
                if(!n||!n.isConnected||!n.getClientRects().length) return false;
                for(let x=n;x&&x.nodeType===1;x=x.parentElement){
                    const st=getComputedStyle(x);
                    if(st.visibility==='hidden'||st.visibility==='collapse'||st.display==='none'||x.hidden) return false;
                }
                return true;
            };
            const ignore=n=>{if(n && map.get(n) && map.get(n).parentNode){removed.add(n);map.get(n).remove();}};
            const insideRemoved=n=>[...removed].some(x=>x===n||x.contains(n));
            const promptSelector='[data-test-id="user-query-text"],[data-testid="user-query-text"],.query-text,.query-text-line';
            const allPrompts=[...root.querySelectorAll(promptSelector)].filter(n=>visible(n)&&!n.closest('button,[role=button]'));
            const prompts=allPrompts.filter(n=>!allPrompts.some(o=>o!==n&&o.contains(n)));
            const outerPrompt=prompts.length===1?prompts[0]:null;
            const leaves=allPrompts.filter(n=>!allPrompts.some(o=>o!==n&&n.contains(o)));
            const allowed=(args.steps[index]||args.steps[2]).map(t=>normalize(t).toLowerCase());
            const exact=t=>allowed.some(p=>normalize(t).toLowerCase()===p||normalize(t).toLowerCase()===p+'.');
            const nested = !!(outerPrompt && leaves.length===1 && leaves[0]!==outerPrompt
                && exact(leaves[0].innerText) && exact(leaves[0].textContent)
                && !leaves[0].querySelector('img')
                && root.querySelectorAll('img').length===(index===0?1:0));
            const prompt=nested?leaves[0]:outerPrompt;
            const insidePrompt=n=>prompt&&(n===prompt||prompt.contains(n)||n.contains(prompt));
            const actions=new Set(['','edit','copy','edit prompt','copy prompt','content_copy','edit message','copy message',
              'ch\u1ec9nh s\u1eeda','sao ch\u00e9p','ch\u1ec9nh s\u1eeda l\u1eddi nh\u1eafc','sao ch\u00e9p l\u1eddi nh\u1eafc']);
            // Only exact UI action text or empty controls, never arbitrary text.
            for(const n of root.querySelectorAll('button,[role=button]')){
                if(!insidePrompt(n)&&!n.querySelector('img')&&actions.has(normalize(n.textContent).toLowerCase())) ignore(n);
            }
            const roles=new Set(['you said','you said:','b\u1ea1n \u0111\u00e3 n\u00f3i','b\u1ea1n \u0111\u00e3 n\u00f3i:']);
            let roleCount=0;
            const roleSelector='.cdk-visually-hidden,.sr-only,[data-test-id="user-query-role-label"],[data-testid="user-query-role-label"]';
            const roleNodes=[...root.querySelectorAll(roleSelector)];
            // A screen-reader mirror must repeat the entire rendered prompt,
            // with a known speaker label. Neither length nor aria-hidden is proof.
            const mirrorText=n=>!!(nested && [...roles].some(role=>
                normalize(n.textContent).toLowerCase()===role+' '+normalize(prompt.innerText).toLowerCase()));
            // The accessible duplicate may be a heading or a custom element.
            // Prove its semantics, exact text and position, not a tag guessed
            // from the UI. Framework comment anchors carry no rendered text.
            const plainRole=n=>n instanceof HTMLElement && n.childElementCount===0 &&
                !n.isContentEditable && n.tabIndex<0 &&
                !n.closest('button,a,input,textarea,select,summary,label,script,style,template,[aria-hidden="true"],[role=button]') &&
                (!n.hasAttribute('role') || n.matches('[role=heading],[role=note],[role=presentation],[role=none]')) &&
                [...n.childNodes].every(x=>x.nodeType===3||x.nodeType===8) &&
                [...n.childNodes].filter(x=>x.nodeType===3&&normalize(x.nodeValue)).length===1 &&
                (!visible(n)||normalize(n.innerText)===normalize(n.textContent));
            const mirror=nested && allPrompts.length===2 && roleNodes.length===1 &&
                prompt.matches('p[aria-hidden="true"]') &&
                prompt.parentElement===outerPrompt && !outerPrompt.closest('[aria-hidden="true"]') &&
                roleNodes[0].parentElement===outerPrompt && roleNodes[0].nextElementSibling===prompt &&
                plainRole(roleNodes[0]) && mirrorText(roleNodes[0]) &&
                normalize(prompt.innerText)===normalize(prompt.textContent);
            if(mirror){ignore(roleNodes[0]);roleCount++;}
            for(const n of roleNodes){
                if(!insidePrompt(n)&&!n.querySelector('img')&&roles.has(normalize(n.textContent).toLowerCase())){ignore(n);roleCount++;}
            }
            // Remove only a known attachment wrapper tied to the unique first
            // rendered source image, with no prompt and no other metadata text.
            const attachmentSelector='file-preview,uploader-file-preview,.attachment-container,[data-test-id="user-query-attachment"],[data-testid="user-query-attachment"]';
            let attachmentCount=0;
            if(index===0){
                const imgs=[...root.querySelectorAll('img')].filter(visible);
                if(imgs.length===1){
                    const wrappers=[...root.querySelectorAll(attachmentSelector)].filter(n=>n.contains(imgs[0])&&!insidePrompt(n));
                    const outer=wrappers.filter(n=>!wrappers.some(o=>o!==n&&o.contains(n)));
                    if(outer.length===1 && outer[0].querySelectorAll('img').length===1){
                        const n=outer[0], c=map.get(n), label=normalize(c&&c.textContent);
                        if(c && (!label||label===normalize(filename))){ignore(n);attachmentCount=1;}
                    }
                }
            }
            const visibleFull=root.innerText;
            // No spaces invented between text nodes. Unknown hidden text is
            // kept in clone.textContent and must also pass exact comparison.
            const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
            const parts=[];
            while(walker.nextNode()){
                const n=walker.currentNode, parent=n.parentElement;
                if(parent&&visible(parent)&&!insideRemoved(parent)) parts.push(n.nodeValue);
            }
            const visibleResidual=parts.join('');
            let promptVisible=null,promptRaw=null,outsideText=null;
            const cleaned=clone.textContent;
            if(prompt){
                const cp=map.get(prompt);
                if(cp&&cp.parentNode){promptVisible=prompt.innerText;promptRaw=cp.textContent;cp.remove();outsideText=clone.textContent;}
            }
            // Bounded, categorical structural evidence: never emit actual
            // class names, attributes, text, filenames, or image URLs.
            const tag=n=>['DIV','SPAN','P','IMG','BUTTON','SECTION','FILE-PREVIEW','UPLOADER-FILE-PREVIEW'].includes(n.tagName)?n.tagName:'OTHER';
            const lens=t=>normalize(t).length;
            const nodes=outerPrompt?[outerPrompt,...outerPrompt.querySelectorAll('*')]:[];
            const describe=n=>{
                const raw=n.textContent, shown=visible(n)?n.innerText:'';
                const direct=[...n.childNodes].filter(x=>x.nodeType===3&&lens(x.nodeValue));
                return {tag:tag(n),semantic:n.matches(promptSelector),visible:visible(n),
                    attachment:n.matches(attachmentSelector),control:n.matches('button,[role=button]'),
                    role:n.matches(roleSelector),aria_hidden:n.getAttribute('aria-hidden')==='true',
                    role_mirror_text:mirrorText(n),same_prompt_parent:!!prompt&&n.parentElement===prompt.parentElement,
                    precedes_prompt:!!prompt&&n.nextElementSibling===prompt,
                    plain_role:n.matches(roleSelector)&&plainRole(n),
                    screen_reader_class:n.matches('.cdk-visually-hidden,.sr-only'),
                    explicit_role_label:n.matches('[data-test-id="user-query-role-label"],[data-testid="user-query-role-label"]'),
                    contains_image:!!n.querySelector('img')||n.matches('img'),
                    raw_length:lens(raw),visible_length:lens(shown),
                    raw_exact:exact(raw),visible_exact:exact(shown),
                    exact_filename:normalize(raw)===normalize(filename),
                    known_action:actions.has(normalize(raw).toLowerCase()),
                    known_role:roles.has(normalize(raw).toLowerCase()),
                    direct_text_count:direct.length,direct_text_lengths:direct.slice(0,4).map(x=>lens(x.nodeValue)),
                    direct_exact_count:direct.filter(x=>exact(x.nodeValue)).length};
            };
            const nestedMetadata=!!(nested&&[...removed].some(n=>outerPrompt.contains(n)));
            return {legacy_exact:exact(historical.textContent),
                    semantic_count:prompts.length,role_count:roleCount,attachment_wrapper_count:attachmentCount,
                    nested:nested,nested_metadata:nestedMetadata,
                    structure:{semantic_total:allPrompts.length,semantic_leaves:leaves.length,
                        role_mirror_verified:!!mirror,role_candidates:roleNodes.length,
                        node_total:nodes.length,nodes:nodes.slice(0,12).map(describe),
                        raw_residual_length:lens(outsideText),visible_residual_length:lens(visibleResidual)},
                    visible_img_count:[...root.querySelectorAll('img')].filter(visible).length,
                    removed_count:removed.size,visible_full:visibleFull,visible_residual:visibleResidual,
                    cleaned_text:cleaned,prompt_visible:promptVisible,prompt_raw:promptRaw,outside_text:outsideText};
          };
          if (!args.render) return els.map(read);
          // Gemini can skip the layout of offscreen prompts. Inspect each
          // in place, and reject any change to the conversation during the scan.
          const url=location.href;
          const turns=()=>Array.from(document.querySelectorAll(
            'user-query,model-response,section[data-test-id="user-query"],section[data-test-id="model-response"]'));
          const baseline=turns();
          if(els.length<1 || els.length>3 || baseline.length!==2*els.length ||
             !els.every((e,i)=>baseline[2*i]===e)) return [];
          const allImages=()=>baseline.flatMap(n=>Array.from(n.querySelectorAll('img')));
          const images=allImages(), uris=images.map(n=>n.currentSrc||n.src);
          const raw=baseline.map(n=>n.textContent);
          const stable=()=>{
            const nodes=turns(), now=allImages();
            return location.href===url && nodes.length===baseline.length &&
                nodes.every((e,i)=>e===baseline[i] && e.isConnected && e.textContent===raw[i]) &&
                images.length===now.length && now.every((im,i)=>im===images[i] &&
                  (im.currentSrc||im.src)===uris[i]);
          };
          const rows=[];
          for(const [i,q] of els.entries()){
            if(!stable())return [];
            const b=q.getBoundingClientRect();
            if(b.bottom<=0 || b.top>=innerHeight || !q.checkVisibility({contentVisibilityAuto:true})){
                q.scrollIntoView({behavior:'instant',block:'center',inline:'nearest'});
                await new Promise(done=>setTimeout(done,120));
            }
            const r=q.getBoundingClientRect();
            if(!stable() || r.bottom<=0 || r.top>=innerHeight ||
               !q.checkVisibility({opacityProperty:true,visibilityProperty:true,contentVisibilityAuto:true})) return [];
            rows.push(read(q,i));
          }
          return stable()?rows:[];
        }""", {"render":render,"filename":expected_source,"steps":[[_STEPS[0]],[_STEPS[1]],[IMAGE_PROMPT, "T\u1ea1o \u1ea3nh v\u1edbi b\u1ea3n d\u1ecbch"],[IMAGE_PROMPT, "T\u1ea1o \u1ea3nh v\u1edbi b\u1ea3n d\u1ecbch"]]})
    except Error:
        rows = []
    if render and len(rows)!=len(legacy):
        if diagnostic is not None:
            diagnostic.update(prompt_dom_reason="render_history_changed")
        return [""]*len(legacy)
    result = list(legacy)
    for i, old in enumerate(legacy):
        legacy_exact = _exact_step_prompt(old,i)
        if not render and legacy_exact and i<len(live) and _exact_step_prompt(live[i],i):
            continue
        # Human attestation cannot accept a hidden exact prompt when the live
        # visible query contains other text. Failure must remain non-matching.
        if (render or require_visible) and legacy_exact:
            result[i] = ""
        row = rows[i] if i < len(rows) and isinstance(rows[i], dict) else {}
        details = {"prompt_dom_index":i+1,"prompt_dom_legacy_exact":row.get("legacy_exact",legacy_exact),
                   "prompt_dom_semantic_count":row.get("semantic_count",0),
                   "prompt_dom_attachment_wrapper_count":row.get("attachment_wrapper_count",0),
                   "prompt_dom_visible_img_count":row.get("visible_img_count",0),
                   "prompt_dom_ui_role_count":row.get("role_count",0),
                   "prompt_dom_visible_full_exact":_exact_step_prompt(row.get("visible_full"), i),
                   "prompt_dom_visible_residual_exact":_exact_step_prompt(row.get("visible_residual"), i),
                   "prompt_dom_cleaned_exact":_exact_step_prompt(row.get("cleaned_text"), i),
                   "prompt_dom_semantic_visible_exact":_exact_step_prompt(row.get("prompt_visible"), i),
                   "prompt_dom_semantic_raw_exact":_exact_step_prompt(row.get("prompt_raw"), i),
                   "prompt_dom_outside_text_present":bool(_normalize_prompt(row.get("outside_text")))}
        formats = {"visible_full":_prompt_format_diagnostic(row.get("visible_full"),i),
                   "visible_residual":_prompt_format_diagnostic(row.get("visible_residual"),i),
                   "cleaned":_prompt_format_diagnostic(row.get("cleaned_text"),i),
                   "semantic_visible":_prompt_format_diagnostic(row.get("prompt_visible"),i),
                   "semantic_raw":_prompt_format_diagnostic(row.get("prompt_raw"),i)}
        details["prompt_dom_format_diagnostic"] = formats
        details["prompt_dom_structure"] = row.get("structure",{})
        reason="semantic_or_visible_text_unverified"
        if row and row.get("visible_img_count") != int(i==0):
            reason="unexpected_prompt_image_count"
        elif row.get("semantic_count",0)>1:
            reason="multiple_semantic_prompt_nodes"
        elif row.get("semantic_count")==1:
            if (details["prompt_dom_semantic_visible_exact"] and details["prompt_dom_semantic_raw_exact"]
                    and row.get("outside_text") is not None and not details["prompt_dom_outside_text_present"]
                    and (not row.get("nested") or (details["prompt_dom_visible_residual_exact"]
                         and details["prompt_dom_cleaned_exact"]))):
                result[i]=row["prompt_visible"]
                reason=("exact_nested_semantic_with_identified_metadata" if row.get("nested_metadata")
                        else "exact_unique_live_semantic_prompt")
            elif (not row.get("nested") and row.get("outside_text") is not None and not details["prompt_dom_outside_text_present"]
                    and formats["semantic_visible"]["exact_after_safe_format"]
                    and formats["semantic_raw"]["exact_after_safe_format"]
                    and not formats["semantic_visible"]["other_format_count"]
                    and not formats["semantic_raw"]["other_format_count"]
                    and (formats["semantic_visible"]["safe_format_count"] or formats["semantic_raw"]["safe_format_count"])):
                # Both independently observed semantic strings must become the
                # exact known prompt after removing only three format chars.
                # Never accept additional words, a hidden suffix, or other Cf.
                result[i]=_remove_safe_prompt_format(row["prompt_visible"])
                reason="exact_unique_live_semantic_prompt_safe_format"
            else:
                reason="semantic_prompt_or_outside_text_mismatch"
        elif (details["prompt_dom_cleaned_exact"] and
              (details["prompt_dom_visible_full_exact"] or
               (row.get("removed_count",0)>0 and details["prompt_dom_visible_residual_exact"]))):
            result[i]=row["visible_full"] if details["prompt_dom_visible_full_exact"] else row["visible_residual"]
            reason="exact_live_query_with_identified_metadata"
        if diagnostic is not None:
            diagnostic.update(details,prompt_dom_reason=reason)
        if not _exact_step_prompt(result[i],i):
            break
    return result


def _query_identity(users, diagnostic=None, page=None, manual_candidate=None):
    images = users.first.locator('img[alt]:not([alt=""])')
    count = images.count()
    if count > 1:
        if diagnostic is not None:
            diagnostic.update(reason="source_image_count", source_image_count=count)
        return None
    name = images.first.get_attribute("alt") if count == 1 else None
    filename_alt = bool(name and re.search(r"\.(?:jpe?g|png|webp)$", name, re.I))
    sticky = bool(page and getattr(page, "_book_uri_fallback_used", False))
    manually_attested = bool(page and getattr(page, "_book_manual_source_attestation", None))
    fresh = getattr(page, "_fresh_source", None) if page else None
    if fresh and not (manually_attested or manual_candidate):
        if _manual_source_candidate(page, users, require_generic=False) != fresh:
            return None
        name = page._book_source
    elif manually_attested or manual_candidate:
        if _manually_attested_source(page, users, manual_candidate) is None:
            if diagnostic is not None:
                diagnostic.update(reason="manual_source_attestation_mismatch", source_image_count=count)
            return None
        name = page._book_source
    elif not filename_alt or sticky or _blob_binding(page):
        alternative = _verified_submitted_source(page, users)
        if alternative is None:
            if diagnostic is not None:
                reason = ("source_proof_mismatch" if sticky or (page and getattr(page, "_book_upload_proof", None)) else
                          "source_image_count" if count != 1 else "source_alt_missing_or_not_filename")
                diagnostic.update(reason=reason, source_image_count=count,
                                  upload_proof_available=bool(page and getattr(page, "_book_upload_proof", None)),
                                  upload_proof_status=getattr(page, "_book_upload_proof_status", "not_observed") if page else "not_observed")
            return None
        page._book_uri_fallback_used = True
        name = page._book_source
    # Never drop arbitrary aria-hidden text before checking the whole query.
    texts = users.evaluate_all("""els => els.map(el => {
        const copy = el.cloneNode(true);
        return copy.textContent.trim();
    })""")
    if page and getattr(page, "_book_source", None):
        texts = _semantic_prompt_texts(users, texts, page._book_source, diagnostic,
                                       require_visible=bool(manually_attested or manual_candidate or _blob_binding(page)),
                                       render=bool(getattr(page,"_book_render_turns",False) and 1<=len(texts)<=3))
    return name, texts


def _history(page, diagnostic=None, manual_candidate=None):
    """Recognize a strict prefix of this upload, including one manual image retry."""
    def reject(reason, **details):
        if diagnostic is not None:
            diagnostic.update(reason=reason, **details)
        return None
    users, turns = page.locator(QUERY), page.locator(TURN)
    if diagnostic is not None:
        diagnostic.update(query_count=users.count(), response_count=turns.count())
    identity = _query_identity(users, diagnostic, page=page, manual_candidate=manual_candidate) if users.count() else None
    if not identity:
        return reject((diagnostic or {}).get("reason", "source_identity_missing"))
    if identity[0] != page._book_source:
        return reject("source_filename_mismatch")
    if page.locator(BUSY).count():
        return reject("busy")
    name, texts = identity
    if not 1 <= len(texts) <= 4 or users.count() != len(texts):
        return reject("query_count_mismatch")
    # Preserve the original, unnormalized prompts for the reload comparison.
    for i, text in enumerate(texts):
        if not _exact_step_prompt(text, i):
            return reject("prompt_mismatch", prompt_index=i+1, exact_prompt_match=False)
        if i and users.nth(i).locator('img[alt]:not([alt=""])').count():
            return reject("unexpected_prior_attachment", prompt_index=i+1)
    if diagnostic is not None:
        diagnostic.update(exact_prompt_match=True)
    order = page.locator(f"{QUERY}, {TURN}").evaluate_all(
        """els => els.map(e => e.matches('user-query, section[data-test-id="user-query"]'))""")
    answers = turns.all_inner_texts()
    # Only the final image response may consist of multiple blocks.
    extra = len(answers) - len(texts)
    if extra < 0 or (extra and len(texts) < 3) or order != [True, False] * len(texts) + [False] * extra:
        return reject("response_count_or_dom_order")
    for i, answer in enumerate(answers):
        answer = re.split(r"(?im)^\s*(?:Gemini đã nói|Gemini said)\s*$", answer, maxsplit=1)[-1].strip()
        if len(answer) <= 500 and EXHAUSTED.match(answer) and exhaustion_notice(answer):
            raise QuotaExhausted("Tiếp tục", answer)
        if re.search(r"unusual (?:traffic|activity)|lưu lượng truy cập bất thường|verify you are human|xác minh bạn là người", answer[:350], re.I):
            raise Paused("Tiếp tục • Google yêu cầu xác minh")
        if LIMIT.search(answer[:350]):
            raise Paused("Tiếp tục • Gemini yêu cầu chờ")
        if REFUSAL.search(answer):
            reason = "Gemini từ chối yêu cầu"
            folder = _log_refusal_response("Tiếp tục", answer, reason)
            raise ProviderResponseError("Tiếp tục", reason, folder)
        if i < 2 and (not answer or _TEXT_ONLY.search(answer)):
            return reject("empty_or_text_only_prior_response", response_index=i+1,
                          prior_response_kind="empty" if not answer else "text_only")
        if i < len(texts) - 1 and candidates(turns.nth(i)):
            return reject("unexpected_prior_image", response_index=i+1)
        if i == 2 and len(texts) == 4 and not _TEXT_ONLY.search(answer):
            return reject("unexpected_image_retry")
    if diagnostic is not None:
        diagnostic.update(reason="verified")
    return name, texts, answers


def _result_candidates(page):
    """Exclude the uploaded source from result candidates, even after manual steps."""
    users = page.locator(QUERY)
    if not users.count():
        return []
    if getattr(page, "_book_manual_source_attestation", None):
        image = _manually_attested_source(page, users)
        if image is None:
            return []
        source_url = image.evaluate("(img) => img.currentSrc || img.src")
    elif getattr(page, "_book_uri_fallback_used", False):
        image = _verified_submitted_source(page, users)
        if image is None:
            return []
        source_url = image.evaluate("(img) => img.currentSrc || img.src")
    else:
        source = users.first.locator('img[alt]:not([alt=""])')
        if source.count() != 1:
            return []
        source_url = source.first.evaluate("(img) => img.currentSrc || img.src")
    if not source_url:
        return []
    candidates_now = candidates(latest_responses(page))
    if source_url in candidates_now:
        raise Paused("Tải ảnh • ảnh kết quả trùng ảnh nguồn")
    return candidates_now


def _observe_existing(page, stage, step, timeout, stable):
    """Read an already submitted step. Never edit the draft or send from here."""
    url = page._book_chat
    if not url:
        raise Paused(f"{stage} • chưa xác định đúng chat")
    deadline = time.monotonic() + min(timeout, 75)
    previous = None
    while time.monotonic() < deadline:
        guard(page, stage)
        if page.url != url:
            raise Paused(f"{stage} • đã đổi chat")
        if step == 2 and page.locator(QUERY).count() == 3:
            src = _direct_image(page)
            if src:
                return src
        state = _history(page)
        if not state or len(state[1]) <= step:
            previous = None
        elif state != previous:
            previous, since = state, time.monotonic()
        elif time.monotonic() - since >= stable:
            if page.url != url:
                break
            if step == 2:
                urls = _result_candidates(page)
                if len(urls) > 1:
                    raise Paused(f"{stage} • có nhiều ảnh kết quả")
                if not urls:
                    sleep(.5)
                    continue
                page._direct_result = (url, urls[0])
                return urls[0]
            return state[2][step]
        sleep(.5)
    raise Paused(f"{stage} • không xác nhận được lượt thủ công, không gửi lại")


def _draft_attachment_evidence(page):
    """In-memory evidence of the same unsubmitted attached preview; never log it."""
    try:
        rows = attachments(page).evaluate_all("""imgs => imgs.filter(i =>
            !i.closest('user-query,model-response,aside,nav,button') &&
            i.complete && i.naturalWidth && i.width >= 40 && i.height >= 40 &&
            !/avatar|emoji|data:image\\/svg/i.test(i.src.slice(0,100))
        ).map(i => [i.currentSrc || i.src, i.alt || ''])""")
    except Error:
        return None
    if len(rows) != 1 or not rows[0][0]:
        return None
    return tuple(rows[0])


def _hold_pre_dispatch_draft(page, stage, editor, users, turns, u, n, attached):
    """No dispatch has occurred. Preserve the tab and wait for the owner.

    Continue may resume normal submission only after the draft is empty and
    the exact original stage, source attachment, and transcript remain stable.
    A new turn or replaced attachment is not a safe pre-dispatch recovery.
    """
    if not _interactive(page):
        raise Paused(f"{stage}: existing draft; no send")
    url = page.url
    history = _history(page) if u else None
    evidence = _draft_attachment_evidence(page) if attached else None
    uncertain = (attached and evidence is None) or (bool(u) and history is None)
    try:
        page.bring_to_front()
    except Error:
        pass
    while True:
        check_stop_requested()
        guard(page, stage)
        print("\nMANUAL_ACTION_REQUIRED", flush=True)
        print(f"Gemini | {stage} | Dang giu cua so: da co ban nhap. App khong xoa, sua hay gui ban nhap.", flush=True)
        print("Chi khi anh da tu xu ly ban nhap, bam Tiep tuc de kiem tra lai; hoac bam Dung.", flush=True)
        try:
            wait_for_continue("Cho kiem tra ban nhap Gemini... ")
        except EOFError as exc:
            raise Paused(f"{stage}: connection lost while holding draft") from exc
        check_stop_requested()
        guard(page, stage)
        # Never turn a changed chat/turn/source into a new automatic send, even
        # if it subsequently appears empty. No draft data is ever printed.
        if (page.url != url or users.count() != u or turns.count() != n
                or page.locator(BUSY).count() or page.get_by_role("dialog").filter(visible=True).count()
                or attachment_count(page) != int(attached)
                or (u and _history(page) != history)
                or (attached and _draft_attachment_evidence(page) != evidence)):
            uncertain = True
        if (not uncertain and editor.count() == 1 and editor.is_editable()
                and not editor.inner_text(timeout=2000).strip()):
            # This is the original pre-dispatch state, not a resend.
            return
        print("Gemini | Draft still present or state uncertain; kept on hold, no send.", flush=True)


def _prior_source_url(users):
    """Observe existing submitted source URL in-memory, never log or fetch it."""
    if not users.count():
        return None
    images = users.first.locator('img[alt]:not([alt=""])')
    if not images.count():
        images = users.first.locator('img:visible')
    if images.count() != 1:
        return None
    try:
        return images.first.evaluate("(img) => img.currentSrc || img.src") or None
    except Error:
        return None


def _hold_prior_receipt(page, stage, step, users, turns, u, n, diagnostic):
    """Keep an unverified preceding receipt visible. Never replay a prior turn.

    Continue can only permit the next unsubmitted prompt in the originally
    bound chat, with the same source and unchanged preceding text, when the
    existing exact history checker confirms the entire preceding transcript.
    """
    if not _interactive(page):
        raise Paused(f"{stage}: preceding receipt unverified; no send")
    url, source = page.url, page._book_source
    bound_url = page._book_chat
    prior = (users.all_inner_texts(), turns.all_inner_texts())
    source_url = _prior_source_url(users)
    uncertain = (not bound_url or bound_url != url or not source or not source_url or u != step
                 or n != step or attachment_count(page) != 0)
    appended_observed = False
    try:
        page.bring_to_front()
    except Error:
        pass
    while True:
        check_stop_requested()
        guard(page, stage)
        print("\nMANUAL_ACTION_REQUIRED", flush=True)
        summary = dict(diagnostic, expected_prior_count=step, query_count=users.count(),
                       response_count=turns.count(), source_bound=bool(source),
                       prior_source_url_observed=bool(source_url),
                       chat_bound=bool(bound_url), same_chat=page.url == url == bound_url,
                       attachment_count=attachment_count(page),
                       busy=bool(page.locator(BUSY).count()), uncertain=bool(uncertain))
        print("Gemini | prior receipt diagnostic: " + json.dumps(summary, ensure_ascii=True), flush=True)
        why = {
            "source_proof_mismatch": "Tệp đính kèm đã thay đổi hoặc mất liên kết.",
            "source_alt_missing_or_not_filename": "Gemini chưa liên kết tệp gốc với lượt chép.",
            "source_filename_mismatch": "Tên tệp đính kèm khác trang đang chạy.",
            "source_image_count": "Không nhận diện được một tệp duy nhất.",
            "busy": "Gemini chưa trả lời xong.",
            "prompt_mismatch": "Nội dung lệnh trong chat chưa khớp.",
            "response_count_or_dom_order": "Thứ tự hỏi đáp chưa khớp.",
            "chat_binding_missing": "Chưa nhận diện được cuộc trò chuyện.",
        }.get(summary.get("reason"), "Chưa nhận diện đủ các lượt trước.")
        print(f"Gemini • {stage} tạm dừng. {why} Chưa gửi lệnh mới.", flush=True)
        try:
            wait_for_continue("Cho kiem tra cac buoc Gemini... ")
        except EOFError as exc:
            raise Paused(f"{stage}: connection lost while reviewing prior receipt") from exc
        check_stop_requested()
        guard(page, stage)
        queried, answered = users.all_inner_texts(), turns.all_inner_texts()
        current_u, current_n = users.count(), turns.count()
        if current_u > u:
            appended_observed = True
        if (page.url != url or page._book_chat != bound_url or page._book_source != source
                or current_u < u or current_n < n
                or queried[:u] != prior[0] or answered[:n] != prior[1]
                or _prior_source_url(users) != source_url
                or (current_u == u and (current_n != n or appended_observed))
                or attachment_count(page) != 0
                or page.get_by_role("dialog").filter(visible=True).count()):
            uncertain = True
        diagnostic = {}
        # The existing checker retains refusal, verification and quota exceptions.
        # Never accept an invalid or changed receipt by guessing from a screenshot.
        history = _history(page, diagnostic) if users.count() else None
        if (not uncertain and history and page.url == url == page._book_chat
                and not page.locator(BUSY).count()):
            if len(history[1]) == step and not appended_observed:
                return "ready"
            if len(history[1]) > step and appended_observed:
                # The owner has already submitted the requested turn. Observe
                # it using the existing strict receipt path, never type/send.
                return "observe"
        print("Gemini | Prior receipt still unverified or state changed; hold, no send.", flush=True)


def submit(page, prompt, stage, *, image=False, attached=False, timeout=900, stable=4):
    """Observe an existing verified step or make at most one send attempt."""
    anchor = {}
    try:
        return _submit(page, prompt, stage, image=image, attached=attached, timeout=timeout,
                       stable=stable, timeout_anchor=anchor)
    finally:
        if anchor.get("handle") is not None:
            try:
                anchor["handle"].dispose()
            except Error:
                pass


def _submit(page, prompt, stage, *, image=False, attached=False, timeout=900, stable=4, timeout_anchor):
    """Single-dispatch implementation; caller owns the optional timeout proof."""
    prior_history = None
    guard(page, stage)
    users, turns = page.locator(QUERY), page.locator(TURN)
    u, n = users.count(), turns.count()
    bound = bool(getattr(page, "_book_source", None)) and prompt in _STEPS
    if bound:
        step = _STEPS.index(prompt)
        if page._book_chat and page.url != page._book_chat:
            raise Paused(f"{stage} • đã đổi chat")
        if u > step:
            return _observe_existing(page, stage, step, timeout, stable)
        if step:
            diagnostic = {}
            prior_history = _history(page, diagnostic) if u else None
            # Gemini may unload the layout of the preceding question during
            # the delay. Render the existing turns once, never resend them.
            if (not prior_history and u == n == step and page._book_chat == page.url
                    and _blob_binding(page) and not getattr(page, "_book_render_turns", False)
                    and _render_source_turn(page, diagnostic, step)):
                page._book_render_turns = True
                diagnostic = {}
                prior_history = _history(page, diagnostic)
                guard(page, stage)
                if page.url != page._book_chat or users.count()!=u or turns.count()!=n:
                    raise Paused(f"{stage} • chat thay đổi khi hiển thị lượt trước")
            if u < step or not page._book_chat or not prior_history:
                if u < step:
                    diagnostic.setdefault("reason", "missing_preceding_turn")
                elif not page._book_chat:
                    diagnostic["reason"] = "chat_binding_missing"
                disposition = _hold_prior_receipt(page, stage, step, users, turns, u, n, diagnostic)
                if disposition == "observe":
                    return _observe_existing(page, stage, step, timeout, stable)
                guard(page, stage)
                if (page.url != page._book_chat or users.count() != u or turns.count() != n
                        or not _history(page)):
                    raise Paused(f"{stage}: prior receipt changed after review")
    if u != n or page.locator(BUSY).count():
        raise Paused(f"{stage} • lượt trước chưa kết thúc")
    old = set(page.locator('img').evaluate_all('imgs => imgs.map(i => i.currentSrc || i.src)')) if image else set()
    editor = page.locator(EDITOR)
    pre_dispatch_url = page.url
    if bound and not attached and attachment_count(page):
        raise Paused(f"{stage} • có tệp đính kèm ngoài dự kiến")
    if bound:
        if editor.count() != 1 or not editor.is_editable():
            raise Paused(f"{stage}: composer not uniquely editable")
        if attached and attachment_count(page) != 1:
            raise Paused(f"{stage}: expected single source attachment not verified")
        # Ignore layout-only spaces/NBSP/newlines; meaningful text, including
        # the exact expected prompt, is owner-controlled and never auto-sent.
        if editor.inner_text(timeout=2000).strip():
            _hold_pre_dispatch_draft(page, stage, editor, users, turns, u, n, attached)
            guard(page, stage)
            if page.url != pre_dispatch_url:
                raise Paused(f"{stage}: conversation changed after draft review")
    # A contenteditable can show fill() text before Gemini's keyboard-driven
    # composer recognizes a draft. Never type line breaks as submit keys.
    keyboard_prompt = ((stage == "Dịch" and not image and u > 0)
                       or (stage == "Tạo ảnh" and image and u == 2 and prompt == IMAGE_PROMPT))
    if (keyboard_prompt and not attached
            and prompt and prompt.isprintable()):
        chat_before_input = page.url
        if editor.count() != 1 or editor.inner_text(timeout=2000).strip():
            raise Paused(f"{stage} • ô nhập không duy nhất hoặc đã có bản nháp")
        if not page.evaluate("document.hasFocus()"):
            page.bring_to_front()
        editor.focus(timeout=5000)
        guard(page, stage)
        if (page.url != chat_before_input or users.count() != u or turns.count() != n
                or page.locator(BUSY).count() or attachment_count(page)
                or page.get_by_role("dialog").filter(visible=True).count()
                or not editor.is_editable()
                or not editor.evaluate("el => document.hasFocus() && document.activeElement === el && !el.innerText.trim()")):
            raise Paused(f"{stage} • ô nhập hoặc lượt trò chuyện đã thay đổi trước khi gõ")
        editor.press_sequentially(prompt, delay=25, timeout=8000 + 50 * len(prompt))
        if page.url != chat_before_input or users.count() != u or turns.count() != n:
            raise Paused(f"{stage} • lượt trò chuyện thay đổi khi nhập lệnh")
        print(f"Gemini • {stage} • đã gõ vào ô nhập đang nhận phím")
    else:
        if bound and (page.url != pre_dispatch_url or editor.count() != 1 or not editor.is_editable()
                      or editor.inner_text(timeout=2000).strip()
                      or users.count() != u or turns.count() != n
                      or page.locator(BUSY).count()
                      or attachment_count(page) != int(attached)):
            raise Paused(f"{stage}: composer or source changed before typing")
        editor.fill(prompt, timeout=8000)
    if editor.inner_text().strip() != prompt or (attached and attachment_count(page) != 1):
        raise Paused(f"{stage} • chưa xác nhận được nội dung gửi")
    chat = urlparse(page.url)
    can_restore = re.fullmatch(r"/(?:u/\d+/)?app/[\w-]+/?", chat.path)
    can_try_enter = stage == "Dịch" and not image and not attached and u == n and u > 0 and bool(can_restore)
    ready = time.monotonic() + SEND_READY_SECONDS
    button_ready = False
    send_reason = "missing"
    while time.monotonic() < ready:
        guard(page, stage)
        if (urlparse(page.url) != chat or users.count() != u or turns.count() != n
                or page.locator(BUSY).count() or editor.count() != 1
                or editor.inner_text(timeout=2000).strip() != prompt):
            raise Paused(f"{stage}: composer or conversation changed before send")
        send = _send_button(page, editor)
        count = send.count()
        if count != 1:
            send_reason = "missing" if count == 0 else f"ambiguous ({count})"
        elif not send.is_enabled() or send.get_attribute("aria-disabled") == "true":
            send_reason = "disabled"
        else:
            try:
                # Repeat non-dispatching actionability checks only. No real
                # click has occurred at this point.
                send.click(trial=True, timeout=min(SEND_TRIAL_TIMEOUT,
                           max(1, int((ready - time.monotonic()) * 1000))))
                if (send.count() == 1 and send.is_enabled()
                        and send.get_attribute("aria-disabled") != "true"):
                    button_ready = True
                    break
                send_reason = "changed"
            except TimeoutError:
                send_reason = "not actionable"
        sleep(.25)
    if not button_ready:
        print(f"Gemini | {stage} | Send button not ready ({send_reason}); no click dispatched", flush=True)
        print("Gemini | Send control diagnostic: " +
              json.dumps(_send_control_diagnostic(editor), ensure_ascii=True), flush=True)
    else:
        guard(page, stage)
        if (urlparse(page.url) != chat or users.count() != u or turns.count() != n
                or page.locator(BUSY).count() or editor.count() != 1
                or editor.inner_text(timeout=2000).strip() != prompt
                or send.count() != 1 or not send.is_enabled()
                or send.get_attribute("aria-disabled") == "true"):
            raise Paused(f"{stage}: send button or conversation changed before dispatch")
    used_enter = False
    if not button_ready:
        guard(page, stage)
        if not (can_try_enter and _prepare_translation_enter(
                page, editor, chat, prompt, users, turns, u, n)):
            raise Paused(f"{stage} • nút gửi chưa sẵn sàng; không gửi lại")
        used_enter = True
        print(f"Gemini • {stage} • đã kiểm tra con trỏ cuối ô nhập, thử Enter một lần")
    if bound:
        guard(page, stage)
        if (urlparse(page.url) != chat or users.count() != u or turns.count() != n
                or page.locator(BUSY).count() or editor.inner_text(timeout=2000).strip() != prompt
                or (attached and attachment_count(page) != 1)
                or (not attached and attachment_count(page))):
            raise Paused(f"{stage} • chat thay đổi trước khi gửi")
    proof = getattr(page, "_book_upload_proof", None)
    if (bound and proof and proof["uri"].lower().startswith("data:image/")
            and not _unchanged_inline_source(page, proof)):
        _hold_changed_source_before_dispatch(page, stage)
    if bound and not attached and _blob_binding(page):
        # _history already includes the submitted attachment for this chat.
        if not _history(page):
            _hold_changed_source_before_dispatch(page, stage)
    if bound and attached and u == n == 0:
        initial_proof = getattr(page, "_book_upload_proof", None)
        if initial_proof:
            if initial_proof.get("file_row"):
                linked = _file_row(page, page._book_source, initial_proof["file_row"],
                                   pinned=initial_proof.get("fresh_file"))
                if (not linked or linked[1:3] != (initial_proof["file_key"], initial_proof["uri"])
                        or not _same_blob_document(page) or page.url != initial_proof["upload_url"]
                        or not _unchanged_inline_source(page, initial_proof)):
                    _hold_changed_source_before_dispatch(page, stage)
                current_proof = initial_proof
            elif initial_proof.get("pixels"):
                if (not _same_blob_document(page) or page.url != initial_proof["upload_url"]
                        or not _unchanged_inline_source(page, initial_proof)
                        or not blob_proof.matches(page.locator(blob_proof.PREVIEW), initial_proof, _blob_alt)):
                    _hold_changed_source_before_dispatch(page, stage)
                current_proof = initial_proof
            else:
                current_proof, _ = _verified_local_preview(page, initial_proof["local"], page._book_source)
            if current_proof != initial_proof:
                _hold_changed_source_before_dispatch(page, stage)
            guard(page, stage)
            if (urlparse(page.url) != chat or users.count() != u or turns.count() != n
                    or page.locator(BUSY).count() or attachment_count(page) != 1
                    or editor.inner_text(timeout=2000).strip() != prompt):
                _hold_changed_source_before_dispatch(page, stage)
            page._book_upload_dispatched = True
    if (image and bound and stage=="Tạo ảnh" and prompt==IMAGE_PROMPT and u==n==2
            and bool(os.environ.get(STOP_FILE_ENV))):
        _timeout_capture_anchor(page, prior_history, timeout_anchor)
        guard(page, stage)
        if (urlparse(page.url) != chat or users.count()!=u or turns.count()!=n
                or page.locator(BUSY).count() or editor.count()!=1
                or editor.inner_text(timeout=2000).strip()!=prompt or attachment_count(page)
                or send.count()!=1 or not send.is_enabled()
                or send.get_attribute("aria-disabled")=="true"):
            raise Paused(f"{stage} • chat hoặc ô nhập thay đổi trước khi gửi")
    try:
        if used_enter:
            editor.press("Enter", timeout=5000)
        else:
            # Never switch to Enter if this real click times out after possible dispatch.
            send.click(timeout=5000)
    except Error as exc:
        print(f"Gemini • {stage} • chưa xác nhận được thao tác gửi ({type(exc).__name__})")
        # A timeout may happen after dispatch. Observe, never submit twice.
    start = time.monotonic()
    confirm_since = start
    restored = False
    last, since = None, start
    extra_since = None
    checked_usage = False
    reviewed_identity = None
    while time.monotonic() - start < timeout:
        current = guard(page, stage, allow_usage=bool(can_restore))
        if reviewed_identity is not None:
            # A manual response review may only recover the original sent turn.
            # No additional query, new chat, or changed prompt may be accepted.
            if (page.url != reviewed_identity[0] or users.all_inner_texts() != reviewed_identity[1]):
                raise Paused(f"{stage} • cuộc trò chuyện đã thay đổi khi kiểm tra ảnh")
        # The first send starts at /app. Gemini assigns its conversation ID
        # asynchronously, so the pre-click URL alone cannot recover this turn.
        if (not can_restore and u == n == 0 and re.fullmatch(r"/(?:u/\d+/)?app/?", chat.path)
                and re.fullmatch(re.escape(chat.path.rstrip("/")) + r"/[\w-]+/?", current.path)):
            chat = current
            can_restore = True
            confirm_since = time.monotonic()
        if can_restore and re.fullmatch(r"/(?:u/\d+/)?usage/?", current.path):
            check_stop_requested()
            if restored:
                raise Paused(f"{stage} • Gemini tiếp tục chuyển sang trang hạn mức")
            print("Gemini • quay lại chat từ trang hạn mức để kiểm tra lệnh đã gửi")
            page.goto(chat.geturl(), wait_until="domcontentloaded", timeout=30000)
            restored = True
            confirm_since = time.monotonic()
            last = extra_since = None
            continue
        if can_restore and current.path != chat.path:
            raise Paused(f"{stage} • không khôi phục được đúng cuộc trò chuyện")
        if bound and can_restore and not page._book_chat:
            page._book_chat = chat.geturl()
        now = time.monotonic()
        user_count = users.count()
        if image and bound and user_count == u + 1:
            src = _direct_image(page, old)
            if src:
                return src
        if image and user_count > u + 1:
            # During rendering Gemini may briefly duplicate the query as well.
            extra_since = now if extra_since is None else extra_since
            last = None
            if now - extra_since < 3:
                sleep(.5)
                continue
        if user_count > u + 1 or (not image and turns.count() > n + 1):
            if bound and user_count > u + 1:
                return _observe_existing(page, stage, step, timeout - (now - start), stable)
            raise Paused(f"{stage} • có lượt ngoài dự kiến ({user_count} lệnh, {turns.count()} phản hồi)")
        extra_since = None
        queries = users.all_inner_texts()
        if can_restore and urlparse(page.url).path != current.path:
            continue
        if bound and image and user_count == len(queries) == u + 1 and prompt not in queries[-1]:
            return _observe_existing(page, stage, step, timeout - (now - start), stable)
        if user_count != u + 1 or len(queries) != u + 1 or prompt not in queries[-1]:
            last = None
            if now - confirm_since > CONFIRM_SECONDS:
                if page.locator(BUSY).count():
                    sleep(.5)
                    continue
                if (can_restore and not restored and user_count == u and turns.count() == n
                        and not (used_enter and editor.count() == 1
                                 and editor.inner_text(timeout=2000).strip() == prompt)):
                    # If Enter left the draft intact, keep it available for manual intervention.
                    print(f"Gemini • {stage} • mở lại đúng chat để kiểm tra lệnh đã gửi")
                    page.goto(chat.geturl(), wait_until="domcontentloaded", timeout=30000)
                    restored = True
                    confirm_since = time.monotonic()
                    continue
                counts = f"chưa xác nhận được lệnh mới ({user_count}/{u + 1} lệnh, {turns.count()} phản hồi)"
                paused_at = time.monotonic()
                wait_for_missing_turn(page, stage, prompt, counts)
                confirm_since = time.monotonic()
                start += confirm_since - paused_at
                continue
        elif image or turns.count() == n + 1:
            turn = latest_responses(page) if image else turns.last
            # Thinking summaries can precede an empty answer for several seconds.
            text = re.split(r"(?im)^\s*(?:Gemini đã nói|Gemini said)\s*$",
                            "\n".join(turn.all_inner_texts()), maxsplit=1)[-1].strip()
            busy = bool(page.locator(BUSY).count())
            urls = list(dict.fromkeys(src for src in candidates(turn) if src not in old)) if image else []
            state = (text, urls)
            if busy or state != last:
                last, since = state, now
            elif now - since >= stable:
                if can_restore and urlparse(page.url).path != current.path:
                    continue
                if len(urls) > 1:
                    raise Paused(f"{stage} • có nhiều ảnh kết quả")
                if urls:
                    if bound:
                        page._direct_result = (page.url, urls[0])
                        return urls[0]
                    if page.locator(PROMPT_INPUT).count() == 1 and can_restore:
                        return _saved_image(page, chat.geturl(), prompt)
                    return urls[0]
                if len(text) <= 500 and EXHAUSTED.match(text) and exhaustion_notice(text):
                    raise QuotaExhausted(stage, text)
                if image and text and not checked_usage and now - since >= max(10, stable):
                    checked_usage = True
                    check_usage(page, stage)
                if re.search(r"unusual (?:traffic|activity)|lưu lượng truy cập bất thường|verify you are human|xác minh bạn là người", text[:350], re.I):
                    raise Paused(f"{stage} • Google yêu cầu xác minh")
                if LIMIT.search(text[:350]):
                    raise Paused(f"{stage} • Gemini yêu cầu chờ, chưa xác nhận hết hạn mức")
                if image and _TEXT_ONLY.search(text):
                    if _automatic_text_only_eligible(page, image, bound, stage, prompt, text):
                        return _automatic_text_only_review(page, turn, text, prior_history, old)
                    if (bound and page._book_chat and _interactive(page)
                            and not REFUSAL.search(text) and _history(page)):
                        if not checked_usage:
                            check_usage(page, stage)
                        guard(page, stage)
                        if page.url != page._book_chat:
                            raise Paused(f"{stage} • đã đổi chat")
                        print("\nMANUAL_ACTION_REQUIRED")
                        print("Gemini • Chỉ nhận văn bản. Kiểm tra đúng chat và ảnh nguồn. "
                              "Khi có ảnh, bấm Tiếp tục để kiểm tra, hoặc bấm Dừng.", flush=True)
                        try:
                            wait_for_continue("Chờ kiểm tra ảnh Gemini... ")
                        except EOFError as exc:
                            raise Paused(f"{stage} • mất kết nối với ứng dụng") from exc
                        return _observe_existing(page, stage, step, timeout, stable)
                    _pause_for_refusal(page, turn, stage, text, "Gemini chỉ trả văn bản")
                if (image and stage == "Tạo ảnh" and prompt == IMAGE_PROMPT
                        and u == 2 and can_restore and reviewed_identity is None
                        and _image_capability_notice(text)):
                    # A completed text-only response is not an image. Preserve
                    # the original message; after an explicit Continue only
                    # observe a result already produced in this same turn.
                    identity = (page.url, users.all_inner_texts())
                    before_review = time.monotonic()
                    _pause_for_refusal(page, turn, stage, text,
                                       "Gemini trả văn bản thay vì ảnh",
                                       observe_existing=True)
                    reviewed_identity = identity
                    now = time.monotonic()
                    start += now - before_review
                    confirm_since = now
                    last, since = None, now
                    continue
                if image and re.search(r"^(?:tôi|mình) chỉ được thiết kế để xử lý và tạo (?:ra )?văn bản\b", text, re.I):
                    if _automatic_text_only_eligible(page, image, bound, stage, prompt, text):
                        return _automatic_text_only_review(page, turn, text, prior_history, old)
                    _pause_for_refusal(page, turn, stage, text, "Gemini chỉ trả văn bản")
                if REFUSAL.search(text):
                    _pause_for_refusal(page, turn, stage, text, "Gemini từ chối yêu cầu")
                if text and not image:
                    if (bound and attached and u == n == 0 and not restored
                            and getattr(page, "_automatic_batch", False)):
                        # Gemini sometimes replaces the uploaded filename with generic alt
                        # text. Track this turn's unique source only within this upload.
                        page._fresh_source = _manual_source_candidate(page, users)
                    return text
        sleep(.5)
    if image:
        if (bound and stage=="Tạo ảnh" and prompt==IMAGE_PROMPT and u==n==2
                and bool(os.environ.get(STOP_FILE_ENV))):
            # Keep the original browser open even if the receipt is incomplete.
            # Only a verified pre-dispatch anchor and exact sent P3 permit adoption.
            return _automatic_text_only_review(page, latest_responses(page), "",
                                               prior_history, old, timeout_anchor=timeout_anchor)
        raise Paused(f"{stage} • hết thời gian chờ ảnh trong phản hồi mới nhất, không gửi lại")
    raise Paused(f"{stage} • chưa xác nhận được kết quả, đã dừng để tránh gửi trùng")


def _render_source_turn(page, diag, count=3):
    """Request one ordered viewport scan. The scan snapshots all turns before scrolling."""
    if (diag.get("reason") != "prompt_mismatch" or diag.get("prompt_index") not in (1,2,3)
            or diag.get("prompt_dom_reason") != "semantic_prompt_or_outside_text_mismatch"
            or diag.get("query_count") != count or diag.get("response_count") != count):
        return False
    try:
        index = diag["prompt_index"] - 1
        return page.locator(QUERY).nth(index).evaluate("""(q,n) => {
            const box=q.getBoundingClientRect();
            if (!q.isConnected || q.querySelectorAll('img').length!==(n===0?1:0) ||
                !(box.bottom<=0 || box.top>=innerHeight ||
                  !q.checkVisibility({contentVisibilityAuto:true}))) return false;
            return true;
        }""", index, timeout=1500)
    except (Error, AttributeError, TypeError):
        return False


def _saved_image(page, chat_url, prompt):
    """Read the same saved turn, allowing one refresh for delayed image storage."""
    def identity(diagnostic=None):
        users = page.locator(QUERY)
        if getattr(page, "_book_source", None):
            if page.url != chat_url or (page._book_chat and page._book_chat != chat_url):
                return None
            state = _history(page, diagnostic)
            # _history has already validated the exact image command or allowed edit.
            if state and len(state[1]) >= 3 and prompt in (IMAGE_PROMPT, state[1][-1]):
                return state[:2]
            return None
        if (page.url != chat_url or users.count() != 3 or page.locator(TURN).count() != 3
                or page.locator(BUSY).count() or prompt not in users.last.inner_text()):
            return None
        return _query_identity(users)

    source = getattr(page, "_book_source", None)
    attestation = getattr(page, "_book_manual_source_attestation", None)
    observed_render = False
    interactive = (os.environ.get(STOP_FILE_ENV) and source and
                   (attestation or getattr(page, "_capture_saved_result", None)))
    while True:
        check_stop_requested()
        if interactive:
            if (page.url != chat_url or page._book_chat != chat_url or
                    page._book_source != source or
                    getattr(page, "_book_manual_source_attestation", None) != attestation):
                raise Paused("Tải ảnh • đã đổi chat hoặc ảnh nguồn")
            guard(page, "Tải ảnh")
        diag = {}
        original = identity(diag)
        if (original is None and source and not observed_render and
                (attestation or _blob_binding(page)) and page.url == page._book_chat == chat_url
                and _render_source_turn(page, diag)):
            observed_render = True
            page._book_render_turns = True
            print("Gemini | saved image diagnostic: rendering_first_query", flush=True)
            sleep(.4)
            check_stop_requested()
            guard(page, "Tải ảnh")
            if page.url != chat_url or page._book_chat != chat_url or page._book_source != source:
                raise Paused("Tải ảnh • đã đổi chat hoặc ảnh nguồn")
            # Re-read all three turns, the original URI, and the result.
            # Scrolling alone never constitutes evidence or a new attestation.
            continue
        count = len(_result_candidates(page) if source else candidates(latest_responses(page))) if original else None
        if original and count == 1:
            break
        if not interactive:
            raise Paused("Tải ảnh • chưa xác nhận được ảnh nguồn và các lượt Gemini")
        print("\nMANUAL_ACTION_REQUIRED")
        info = {k:diag[k] for k in ("reason","query_count","response_count","prompt_index",
                "prompt_dom_reason","source_image_count","prompt_dom_semantic_count",
                "prompt_dom_visible_img_count","prompt_dom_attachment_wrapper_count",
                "prompt_dom_ui_role_count","prompt_dom_visible_residual_exact",
                "prompt_dom_semantic_visible_exact","prompt_dom_semantic_raw_exact",
                "prompt_dom_cleaned_exact","prompt_dom_outside_text_present") if k in diag}
        structure = diag.get("prompt_dom_structure") or {}
        info.update({k:structure[k] for k in ("role_mirror_verified","role_candidates",
                     "raw_residual_length","visible_residual_length") if k in structure})
        info.update(phase="before_reload",candidate_count=count)
        print("Gemini | saved image diagnostic: " + json.dumps(info), flush=True)
        print("Gemini • Đã thấy ảnh nhưng chưa xác minh được nguồn hoặc lượt tạo. "
              "Giữ nguyên chat. Tiếp tục chỉ kiểm tra lại, không gửi lệnh. "
              "Có thể tải ảnh gốc thủ công trước khi bấm Dừng.", flush=True)
        try:
            wait_for_continue("Chờ kiểm tra ảnh hiện tại... ")
        except EOFError as exc:
            raise Paused("Tải ảnh • mất kết nối với ứng dụng") from exc
    check_stop_requested()
    capture = getattr(page, "_capture_saved_result", None)
    if _blob_binding(page):
        if not source or not capture or attestation or not _same_blob_document(page):
            raise Paused("Tải ảnh • thiếu bằng chứng trong tài liệu hiện tại, không tải lại chat")
        # Deliberately document-only. Never issue a persistent recovery receipt.
        return _live_attested_image(page, chat_url, original, None, lambda: None)
    if attestation and capture and source:
        # A human attested a specific source URI in THIS document. Reload
        # could destroy the sole binding, even if the image looks identical.
        return _live_attested_image(page, chat_url, original, attestation, capture)
    receipt = capture() if capture else None
    page.goto(chat_url, wait_until="domcontentloaded", timeout=30000)
    deadline = time.monotonic() + 75
    refresh_at = deadline - 45
    previous = None
    while True:
        check_stop_requested()
        guard(page, "Tải ảnh")
        if page.url != chat_url:
            break
        if time.monotonic() >= deadline:
            if not (os.environ.get(STOP_FILE_ENV) and getattr(page, "_book_source", None)
                    and getattr(page, "_book_chat", None) == chat_url):
                break
            diag = {}
            state = _history(page, diag)
            same = bool(state and state[:2] == original)
            if state and not same:
                break
            # A saved chat may still be hydrating. Keep the tab available,
            # but never accept another upload or renew the source attestation.
            count = len(_result_candidates(page)) if same else None
            if receipt and same and not count and not page.locator(BUSY).count():
                receipt()
                receipt = None
            print("\nMANUAL_ACTION_REQUIRED")
            print("Gemini | saved image diagnostic: " + json.dumps({
                "history": diag.get("reason"), "same_identity": same,
                "candidate_count": count, "busy": bool(page.locator(BUSY).count())
            }), flush=True)
            print("Gemini • Chưa xác minh được ảnh trong chat đã lưu. Giữ nguyên chat. "
                  "Bấm Tiếp tục để kiểm tra lại ảnh có sẵn hoặc Dừng. Không gửi lại lệnh.", flush=True)
            try:
                wait_for_continue("Chờ kiểm tra ảnh đã lưu... ")
            except EOFError as exc:
                raise Paused("Tải ảnh • mất kết nối với ứng dụng") from exc
            previous, refresh_at, deadline = None, None, time.monotonic() + 15
            continue
        if refresh_at and time.monotonic() >= refresh_at and not previous and not page.locator(BUSY).count():
            refresh_at = None
            page.goto(chat_url, wait_until="domcontentloaded", timeout=30000)
            continue
        urls = (_result_candidates(page) if getattr(page, "_book_source", None) else candidates(latest_responses(page))) if identity() == original else []
        if len(urls) == 1 and urls == previous:
            if getattr(page, "_book_source", None):
                page._book_saved = original
            return urls[0]
        previous = urls
        sleep(1)
    raise Paused("Tải ảnh • không xác nhận được đúng ảnh trong chat đã lưu")


def _live_hold(reason):
    print("Gemini | live download diagnostic: " + reason, flush=True)
    if not os.environ.get(STOP_FILE_ENV):
        raise Paused("Tải ảnh • chưa xác minh được ảnh hiện tại")
    print("\nMANUAL_ACTION_REQUIRED", flush=True)
    print("Giữ nguyên chat. Tiếp tục chỉ kiểm tra lại. Có thể tải ảnh gốc bằng tay trước khi Dừng.", flush=True)
    try:
        wait_for_continue("Chờ kiểm tra ảnh hiện tại... ")
    except EOFError as exc:
        raise Paused("Tải ảnh • mất kết nối với ứng dụng") from exc


def _live_attested_image(page, url, original, attestation, capture):
    history = _history(page)
    urls = _result_candidates(page)
    if not history or history[:2] != original or len(urls) != 1:
        raise Paused("Tải ảnh • lượt đã thay đổi")
    media, = urls
    blob = _blob_binding(page)
    source_uri = blob["uri"] if blob else attestation[2]
    document = page.evaluate_handle("() => document")
    first_image = page.locator(QUERY).first.locator("img:visible").first
    results = latest_responses(page).locator("img:visible")
    # Bind actual DOM nodes too. A swapped node with a reused URL is ambiguous.
    nodes = [im for im in results.all() if im.evaluate("im=>im.currentSrc||im.src") == media]
    if len(nodes) != 1:
        raise Paused("Tải ảnh • không xác định được một ảnh duy nhất")
    handles = [im.element_handle(timeout=2000) for im in (first_image, nodes[0])]
    token = None
    receipt = None

    def check():
        nonlocal token
        while True:
            check_stop_requested()
            guard(page, "Tải ảnh")
            reason = "document_or_media_changed"
            try:
                if (page.url == url == page._book_chat and
                        page._book_manual_source_attestation == attestation and
                        _blob_binding(page) is blob and
                        document.evaluate("d=>d===document") and
                        first_image.evaluate("(im,original)=>im===original",handles[0],timeout=1500) and
                        nodes[0].evaluate("(im,original)=>im===original",handles[1],timeout=1500) and
                        all(h.evaluate("(im,uri)=>im.isConnected && im.complete && im.naturalWidth>0 && im.getClientRects().length && (im.currentSrc||im.src)===uri", uri)
                            for h,uri in zip(handles,(source_uri,media)))):
                    reason = "source_history_or_result_changed"
                    if (_history(page) == history and _result_candidates(page) == [media] and
                            results.evaluate_all("(imgs,url)=>imgs.filter(i=>(i.currentSrc||i.src)===url).length", media) == 1):
                        reason = "profile_or_job_unverified"
                        proof = page._live_job_proof()
                        if receipt:
                            reason = "receipt_mismatch"
                            receipt.verify()
                        if proof and (token is None or token == proof):
                            token = proof
                            return
            except Paused:
                raise
            except (Error, ValueError, OSError, KeyError, AttributeError, TypeError):
                pass
            _live_hold(reason)
    check()
    while True:
        try:
            receipt = capture()
            break
        except ValueError:
            _live_hold("receipt_unverified")
            check()
    check()
    page._book_saved = original
    page._live_result_check = check
    page._live_result_receipt = receipt
    return media


def _download_actions(scope, *, menu=False):
    roles = ("button", "link", "menuitem") if menu else ("button", "link")
    actions = scope.get_by_role(roles[0], name=DOWNLOAD)
    for role in roles[1:]:
        actions = actions.or_(scope.get_by_role(role, name=DOWNLOAD))
    # Icon-only toolbars sometimes provide a title rather than an accessible name.
    titled = scope.get_by_title(DOWNLOAD).and_(scope.locator(
        'button, a[href], [role="button"], [role="menuitem"], [role="link"]'))
    # aria-describedby is common for a tooltip rendered outside the toolbar.
    # Only a control in the current scope can claim that tooltip.
    described = scope.locator(
        'button[aria-describedby], a[href][aria-describedby], '
        '[role="button"][aria-describedby], [role="link"][aria-describedby], '
        '[role="menuitem"][aria-describedby]'
    ).filter(visible=True)
    tooltips = described.evaluate_all(
        """controls => controls.flatMap(control => control.getAttribute('aria-describedby')
            .split(/\\s+/).map(id => control.ownerDocument.getElementById(id))
            .filter(el => el && el.getAttribute('role') === 'tooltip')
            .map(el => [el.id, el.textContent.trim()]))"""
    )
    for tooltip_id, label in tooltips:
        if re.fullmatch(r"[A-Za-z0-9_.:-]+", tooltip_id) and DOWNLOAD.fullmatch(label):
            actions = actions.or_(described.and_(scope.locator(f'[aria-describedby~="{tooltip_id}"]')))
    return actions.or_(titled).filter(visible=True)


def _single_action(actions, description, *, wait=True):
    if wait and not actions.count():
        try:
            actions.first.wait_for(state="visible", timeout=DOWNLOAD_TARGET_TIMEOUT)
        except TimeoutError:
            return None
    count = actions.count()
    if count > 1:
        raise Paused(f"Tải ảnh • có nhiều {description}, không bấm nhầm")
    return actions if count == 1 else None


class DownloadControlMissing(Paused):
    """The full-size action has not been invoked."""


def _image_menu(opener, menus):
    if not menus.count():
        opener.click(timeout=DOWNLOAD_CLICK_TIMEOUT)
        menu = _single_action(menus, "menu đang mở")
        if menu is None:
            raise Paused("Tải ảnh • menu của ảnh không mở")
        return menu

    # On Continue the user may already have opened the image's Material menu.
    # Never toggle it closed or reuse a popup based on its labels alone.
    menu_id = opener.get_attribute("aria-controls") or ""
    if (menus.count() == 1 and opener.get_attribute("aria-expanded") == "true"
            and re.fullmatch(r"[A-Za-z0-9_.:-]+", menu_id)):
        owned = menus.and_(opener.page.locator(f'[id="{menu_id}"]'))
        if owned.count() == 1:
            return owned
    raise Paused("Tải ảnh • menu khác đang mở, không thể xác định lệnh tải")


def _full_size_action(page, turn, target):
    menus = page.get_by_role("menu").filter(visible=True)
    wrappers = target.locator(IMAGE_CONTAINER)

    def direct_actions():
        actions = _download_actions(turn)
        # Portaled toolbars are eligible only when the actual image or its
        # generated-image wrapper explicitly references that toolbar by ID.
        for owner in (target, wrappers):
            if owner.count() != 1:
                continue
            linked = " ".join(owner.get_attribute(attr) or "" for attr in ("aria-controls", "aria-owns"))
            for toolbar_id in set(linked.split()):
                if not re.fullmatch(r"[A-Za-z0-9_.:-]+", toolbar_id):
                    continue
                toolbar = page.get_by_role("toolbar").and_(page.locator(f'[id="{toolbar_id}"]'))
                if toolbar.count() == 1:
                    actions = actions.or_(_download_actions(toolbar))
        return actions

    # An open menu's backdrop blocks hover and can hide the image controls.
    if not menus.count():
        target.hover(timeout=4000)
        direct = _single_action(direct_actions(), "nút tải bản đầy đủ")
        if direct is None:
            # The hover can insert the toolbar or populate its tooltip asynchronously.
            direct = _single_action(direct_actions(), "nút tải bản đầy đủ", wait=False)
        if direct is not None:
            return direct

    # Clicking the image itself can launch Gemini's editing screen. Only use
    # an explicitly named image menu, or a menu within this image's own wrapper.
    opener = turn.get_by_role("button", name=IMAGE_MENU).or_(
        turn.locator('[data-test-id="image-overflow-menu-button"]'))
    if wrappers.count() == 1:
        opener = opener.or_(wrappers.get_by_role("button", name=MORE))
    opener = _single_action(opener.filter(visible=True), "menu của ảnh", wait=False)
    if opener is None:
        # Gemini's inline image overlay may be a plain div next to the image,
        # rather than a generated-image element. Require the sibling Edit
        # control and a unique menu trigger in the smallest such container.
        scopes = target.locator("xpath=ancestor::*[not(self::model-response) "
                                "and ancestor::model-response][position() <= 8]")
        for panel in reversed(scopes.all()):
            edit = panel.get_by_role("button", name=IMAGE_EDIT).filter(visible=True)
            if edit.count() != 1:
                continue
            candidate = panel.get_by_role("button", name=MORE).or_(
                panel.get_by_role("button", name=ELLIPSIS_NAMES)
            ).or_(panel.locator('button[aria-haspopup="menu"], [role="button"][aria-haspopup="menu"]'))
            candidate = candidate.and_(panel.locator('button:not(:has(img)), [role="button"]:not(:has(img))'))
            opener = _single_action(candidate.filter(visible=True), "menu ba chấm trên ảnh", wait=False)
            if opener is not None:
                break
    if opener is None:
        raise DownloadControlMissing("Tải ảnh • không thấy nút tải đầy đủ trên đúng ảnh; không mở trình sửa ảnh")

    menu = _image_menu(opener, menus)
    action = _single_action(_download_actions(menu, menu=True), "lệnh tải trong menu")
    if action is None:
        # The image menu currently labels its original download just “Tải
        # xuống”. A generic download elsewhere must never match.
        def entries(name):
            return menu.get_by_role("menuitem", name=name).or_(
                menu.get_by_role("button", name=name)
            ).or_(menu.get_by_role("link", name=name)).filter(visible=True)
        if all(entries(marker).count() == 1 for marker in (IMAGE_COPY, IMAGE_SHARE, IMAGE_ANIMATE)):
            action = _single_action(entries(MENU_DOWNLOAD), "lệnh tải trong menu ảnh", wait=False)
    if action is None:
        raise DownloadControlMissing("Tải ảnh • menu của ảnh không có lệnh tải bản đầy đủ")
    return action


class DownloadIdentityChanged(Paused):
    """The current result cannot be associated with the original download."""


def _result_dimensions(page, media):
    # Optional additional evidence for the new download-receipt path.
    # If unavailable, retain the existing source/history/pixel proof rather
    # than turning the ordinary stable-URI route into a weaker no-proof path.
    try:
        images = latest_responses(page).locator("img:visible")
        matches = [img for img in images.all()
                   if img.evaluate("im=>im.currentSrc||im.src") == media]
        if len(matches) != 1:
            return None
        size = matches[0].evaluate("im=>[im.naturalWidth,im.naturalHeight]")
        if (not isinstance(size, list) or len(size) != 2
                or any(type(i) is not int for i in size)
                or min(size) < 80 or size[0] * size[1] > 24000000):
            return None
        return tuple(size)
    except (Error, AttributeError, TypeError, ValueError):
        return None



def _offscreen_empty_prior_response(details):
    # This condition only proposes a bounded re-observation. It never treats
    # an empty or text-only answer as valid history.
    return (details.get("reason") == "empty_or_text_only_prior_response"
            and details.get("prior_response_kind") == "empty"
            and details.get("response_index") in (1, 2)
            and details.get("query_count") == details.get("response_count") == 3)


def _render_empty_prior_response(page, details):
    if not _offscreen_empty_prior_response(details):
        return False
    try:
        return page.locator(TURN).nth(details["response_index"] - 1).evaluate("""async r => {
            const b=r.getBoundingClientRect();
            // Require hidden layout/offscreen response with existing raw text.
            // Never read offscreen text as a substitute for the rendered answer.
            if(!r.isConnected || !r.textContent.trim() || r.querySelector('img') ||
                !(b.bottom<=0 || b.top>=innerHeight ||
                  !r.checkVisibility({contentVisibilityAuto:true}))) return false;
            r.scrollIntoView({behavior:'instant',block:'center',inline:'nearest'});
            await new Promise(done=>setTimeout(done,120));
            const now=r.getBoundingClientRect();
            return r.isConnected && now.bottom>0 && now.top<innerHeight &&
                r.checkVisibility({opacityProperty:true,visibilityProperty:true,contentVisibilityAuto:true}) &&
                Boolean(r.innerText.trim());
        }""", timeout=1500)
    except (Error, AttributeError, TypeError):
        return False


def _download_observation(provider, page, chat, observation, *, render_viewport=False, viewport_binding=None):
    """Re-observe only a specifically recognized exact-history viewport condition.

    Reuse the existing ordered viewport binding: it requires all six original
    turn nodes, raw text and image URIs unchanged throughout the scan.
    No navigation, new turn, prompt, or download action is issued.
    """
    import saved_result
    try:
        return saved_result.observe(provider, page, chat, None, None, diagnostic=observation)
    except ValueError:
        details = observation.get("history_detail") or {}
        if (not render_viewport or observation.get("phase") not in ("history", "pixel_or_history_mismatch")
                or getattr(page, "_book_render_turns", False)
                or page.url != chat or page._book_chat != chat
                or viewport_binding is None or not viewport_binding()):
            raise
        prior_response = _offscreen_empty_prior_response(details)
        if prior_response:
            if not _render_empty_prior_response(page, details):
                raise
        elif not _render_source_turn(page, details, 3):
            raise
        guard(page, "Tải ảnh")
        if page.url != chat or page._book_chat != chat or not viewport_binding():
            raise
        # The ordered scan's proof is temporary and must never authorize a
        # later job or change the ordinary pre-dispatch history guard.
        observation["viewport_recheck_attempted"] = True
        original_render = getattr(page, "_book_render_turns", False)
        page._book_render_turns = not prior_response
        try:
            evidence, identity, media = saved_result.observe(
                provider, page, chat, None, None, diagnostic=observation)
            images = page.locator(QUERY).first.locator("img:visible")
            # Recheck the source after the ordered scan, not merely before it.
            if (images.count() != 1 or saved_result.pixels(images.first) != evidence["source"]
                    or page.url != chat or page._book_chat != chat or not viewport_binding()):
                raise ValueError("source changed during viewport scan")
            observation["viewport_recheck_verified"] = True
            return evidence, identity, media
        finally:
            page._book_render_turns = original_render


def _download_history_diagnostic(target, phase, observation):
    """Copy only bounded, known category/count fields (no content/URLs)."""
    details = observation.get("history_detail") or {}
    target[phase+"_history"] = {
        k: v for k,v in details.items() if k in (
            "reason", "query_count", "response_count", "prompt_index",
            "prompt_dom_reason", "response_index", "prior_response_kind")
        and isinstance(v,(str,int))
        and (not isinstance(v,str) or re.fullmatch(r"[a-z0-9_]{1,80}",v))}
    if observation.get("viewport_recheck_attempted"):
        target[phase+"_viewport_attempted"] = True
    if observation.get("viewport_recheck_verified"):
        target[phase+"_viewport_verified"] = True


def _preclick_history_category(observation):
    """Fixed, non-content reason for an initial history proof failure."""
    if observation.get("phase") != "history":
        return observation.get("phase", "observation")
    details = observation.get("history_detail") or {}
    reason = details.get("reason")
    if reason == "empty_or_text_only_prior_response":
        return {"empty": "history_empty_prior_response", "text_only": "history_text_only_prior_response"}.get(
            details.get("prior_response_kind"), "history")
    return {"prompt_mismatch": "history_prompt_mismatch",
            "response_count_or_dom_order": "history_turn_order_mismatch",
            "not_exact_three_turns": "history_turn_order_mismatch",
            "busy": "history_busy",
            "source_identity_missing": "history_source_unverified",
            "source_filename_mismatch": "history_source_unverified"}.get(reason, "history")


def _preclick_reobserve_empty_history(provider, page, chat, src, observation, initial_binding):
    """Only render an exact, already-present prior response before the first hover.

    Pin both source and unique result pixels BEFORE scrolling. This is not
    proof by itself and never licenses a click. The ordinary complete history
    observation must then independently verify all turns and the same pixels.
    """
    import saved_result
    details = observation.get("history_detail") or {}
    source_hash = getattr(observation, "source_pixels", None)
    if (observation.get("phase") != "history" or not _offscreen_empty_prior_response(details)
            or not isinstance(source_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", source_hash)
            or getattr(page, "_book_render_turns", False) or not initial_binding()):
        raise ValueError("initial history not eligible for viewport re-observation")
    guard(page, "Tải ảnh")
    source = page.locator(QUERY).first.locator("img:visible")
    if source.count() != 1 or saved_result.pixels(source.first) != source_hash:
        observation["phase"] = "source_pixels_differ"
        raise ValueError("initial source pixels changed")
    if _result_candidates(page) != [src]:
        observation["phase"] = "result_pixels_identity_changed"
        raise ValueError("initial result not unique")
    images = latest_responses(page).locator("img:visible")
    matches = [im for im in images.all() if im.evaluate('im=>im.currentSrc||im.src') == src]
    if len(matches) != 1:
        observation["phase"] = "result_pixels_identity_changed"
        raise ValueError("initial result not unique")
    result_hash = saved_result.pixels(matches[0])
    if result_hash == source_hash or not initial_binding():
        observation["phase"] = "result_pixels_identity_changed"
        raise ValueError("initial result or document changed")
    if not _render_empty_prior_response(page, details):
        raise ValueError("prior response not rendered")
    check_stop_requested()
    guard(page, "Tải ảnh")
    if not initial_binding():
        observation["phase"] = "source_or_document_binding"
        raise ValueError("original document changed during viewport re-observation")
    observation.clear()
    observed, identity, media = saved_result.observe(provider, page, chat, None, None, diagnostic=observation)
    if (observed.get("source") != source_hash or observed.get("result") != result_hash
            or media != src or not initial_binding()):
        observation["phase"] = "result_pixels_identity_changed"
        raise ValueError("original source/result changed during viewport re-observation")
    observation["viewport_recheck_verified"] = True
    return observed, identity, media


def _capture_download_proof(page, src, diagnostic=None):
    """One pre-hover in-memory proof; never mint a new baseline after ambiguity."""
    import saved_result
    import sys
    provider = sys.modules[__name__]
    source = getattr(page, "_book_source", None)
    path = getattr(page, "_book_source_path", None)
    fingerprint = getattr(page, "_live_upload_fingerprint", None)
    chat = getattr(page, "_book_chat", None)
    direct = getattr(page, "_direct_result", None)
    attestation = getattr(page, "_book_manual_source_attestation", None)
    document = None
    keep = False
    diagnostic = diagnostic if diagnostic is not None else {}
    diagnostic["capture"] = "source_binding"
    try:
        if (not source or not path or not fingerprint or not chat or page.url != chat
                or Path(path).name != source or _local_source_fingerprint(path) != fingerprint):
            return None
        diagnostic["capture"] = "document"
        document = page.evaluate_handle("""() => {
            const query='user-query,section[data-test-id="user-query"]';
            const response='model-response,section[data-test-id="model-response"]';
            const turns=Array.from(document.querySelectorAll(query+','+response));
            const shape=turns.length===6 && turns.every((n,i)=>n.matches(i%2?response:query));
            const imgs=turns.flatMap(n=>Array.from(n.querySelectorAll('img')));
            return {doc:document,viewport:shape ? {turns,raw:turns.map(n=>n.textContent),
                imgs,uris:imgs.map(n=>n.currentSrc||n.src),url:location.href} : null};
        }""")
        def viewport_binding():
            try:
                return document.evaluate("""s=>{
                    if(s.doc!==document || !s.viewport)return false;
                    const v=s.viewport;
                    const nodes=Array.from(document.querySelectorAll(
                        'user-query,model-response,section[data-test-id="user-query"],section[data-test-id="model-response"]'));
                    const imgs=nodes.flatMap(n=>Array.from(n.querySelectorAll('img')));
                    return location.href===v.url && nodes.length===6 && nodes.every((n,i)=>
                        n===v.turns[i] && n.isConnected && n.textContent===v.raw[i]) &&
                        imgs.length===v.imgs.length && imgs.every((im,i)=>
                        im===v.imgs[i] && (im.currentSrc||im.src)===v.uris[i]);
                }""")
            except (Error, AttributeError, TypeError):
                return False
        def initial_binding():
            return (viewport_binding() and page.url == chat and page._book_chat == chat
                    and page._book_source == source
                    and getattr(page, "_book_source_path", None) == path
                    and getattr(page, "_live_upload_fingerprint", None) == fingerprint
                    and getattr(page, "_direct_result", None) == direct
                    and getattr(page, "_book_manual_source_attestation", None) == attestation
                    and _local_source_fingerprint(path) == fingerprint)
        dimensions = _result_dimensions(page, src)
        pending_binding = {}
        observation = saved_result.PreDownloadObservation(pending_binding)
        try:
            try:
                evidence, identity, media = saved_result.observe(
                    provider, page, chat, None, None, diagnostic=observation)
            except saved_result.PixelProofUnavailable as exc:
                # Only the first exact candidate's ordinary incomplete decode
                # may be re-observed, BEFORE hover/menu/any identity ambiguity.
                # No retry for tainted canvas, changed node, or generic error.
                if (exc.category != "pending_decode" or
                        observation.get("phase") != "result_pixels_pending" or
                        not pending_binding or not viewport_binding()):
                    raise
                sleep(.25)
                check_stop_requested()
                guard(page, "Tải ảnh")
                if not initial_binding():
                    observation["phase"] = "result_pixels_identity_changed"
                    raise ValueError("original result changed before decode")
                observation = saved_result.PreDownloadObservation(pending_binding)
                evidence, identity, media = saved_result.observe(
                    provider, page, chat, None, None, diagnostic=observation)
                if not initial_binding():
                    observation["phase"] = "result_pixels_identity_changed"
                    raise ValueError("original result changed during decode")
            except ValueError:
                # No viewport retry for refusal, text-only, ambiguous history,
                # missing source proof, or after any hover/menu interaction.
                if observation.get("phase") != "history" or not _offscreen_empty_prior_response(
                        observation.get("history_detail") or {}):
                    raise
                evidence, identity, media = _preclick_reobserve_empty_history(
                    provider, page, chat, src, observation, initial_binding)
        finally:
            diagnostic["capture"] = _preclick_history_category(observation)
            _download_history_diagnostic(diagnostic, "capture", observation)
        if (media != src or not document.evaluate("d=>d.doc===document")
                or (dimensions is not None and _result_dimensions(page, src) != dimensions)):
            return None

        def recheck(*, allow_viewport_recheck=False):
            guard(page, "Tải ảnh")
            diagnostic["recheck"] = "source_or_document_binding"
            try:
                if (page.url != chat or page._book_chat != chat or page._book_source != source
                        or getattr(page, "_direct_result", None) != direct
                        or getattr(page, "_book_manual_source_attestation", None) != attestation
                        or getattr(page, "_book_source_path", None) != path
                        or getattr(page, "_live_upload_fingerprint", None) != fingerprint
                        or _local_source_fingerprint(path) != fingerprint
                        or not document.evaluate("d=>d.doc===document")
                        or (allow_viewport_recheck and not viewport_binding())):
                    return None
                observation = {}
                try:
                    observed, current_identity, current_media = _download_observation(
                        provider, page, chat, observation, render_viewport=allow_viewport_recheck,
                        viewport_binding=viewport_binding)
                finally:
                    diagnostic["recheck"] = observation.get("phase", "observation")
                    _download_history_diagnostic(diagnostic, "recheck", observation)
                if observed.get("source") != evidence.get("source"):
                    diagnostic["recheck"] = "source_pixels_differ"
                elif observed.get("result") != evidence.get("result"):
                    diagnostic["recheck"] = "result_pixels_differ"
                elif observed.get("history") != evidence.get("history") or current_identity != identity:
                    diagnostic["recheck"] = "history_differ"
                elif dimensions is not None and _result_dimensions(page, current_media) != dimensions:
                    diagnostic["recheck"] = "result_dimensions_differ"
                if (observed == evidence and current_identity == identity
                        and (dimensions is None or _result_dimensions(page, current_media) == dimensions)
                        and document.evaluate("d=>d.doc===document") and page.url == chat
                        and _local_source_fingerprint(path) == fingerprint
                        and (not allow_viewport_recheck or viewport_binding())):
                    diagnostic["recheck"] = "verified"
                    return current_media
            except (Error, OSError, ValueError, AttributeError, TypeError, KeyError):
                pass
            return None

        keep = True
        diagnostic["capture"] = "verified"
        return recheck, document, evidence["result"], dimensions
    except (Error, OSError, ValueError, AttributeError, TypeError, KeyError):
        return None
    finally:
        if document is not None and not keep:
            try:
                document.dispose()
            except Error:
                pass



def _download_original_status(download, page, raw_bytes, proof, diagnostic=None):
    """Bind the one observed download to the original decoded browser result.

    Different-size/full-resolution images, unavailable pixel proof, animated
    files, or cross-page events cannot provide this stronger evidence.
    Never search a browser artifact directory or fetch a new image.
    """
    if not proof:
        return "original_proof_unavailable"
    try:
        from io import BytesIO
        from PIL import Image
        if download.page is not page:
            return "event_owner_unverified"
        if not proof[3] or not re.fullmatch(r"[a-f0-9]{64}", proof[2]):
            return "original_pixels_unavailable"
        with Image.open(BytesIO(raw_bytes)) as image:
            width, height = image.size
            if diagnostic is not None:
                diagnostic["preview_dimensions"] = list(proof[3])
                diagnostic["download_dimensions"] = [width,height]
            if (width, height) != proof[3]:
                return "download_dimensions_differ"
            if (min(width, height) < 80 or width * height > 24000000
                    or getattr(image, "n_frames", 1) != 1):
                return "download_image_shape_unverified"
            image.load()
            return ("original_pixels_verified" if
                    hashlib.sha256(image.convert("RGBA").tobytes()).hexdigest() == proof[2]
                    else "download_pixels_differ")
    except (Error, OSError, ValueError, TypeError, AttributeError, IndexError):
        return "download_pixels_unreadable"


def _hold_download(page, reason, *, uncertain_click=False):
    """Keep the owning worker/browser alive; Continue only permits re-observation."""
    print("Gemini | live download diagnostic: " + reason, flush=True)
    try:
        page.bring_to_front()
    except Error:
        pass
    print("\nMANUAL_ACTION_REQUIRED", flush=True)
    if uncertain_click:
        print("Gemini • Chưa xác nhận Chrome đã tải ảnh. Giữ nguyên chat; không bấm tải lại tự động. "
              "Kiểm tra tệp đã tải hoặc lưu ảnh gốc thủ công rồi bấm Dừng. "
              "Tiếp tục chỉ kiểm tra phiên hiện tại.", flush=True)
    else:
        print("Gemini • Kết quả tải ảnh chưa được xác minh. Giữ nguyên chat. "
              "Tiếp tục chỉ kiểm tra lại đúng ảnh và nguồn; không gửi lại lệnh. "
              "Có thể lưu ảnh gốc thủ công rồi bấm Dừng.", flush=True)
    try:
        wait_for_continue("Chờ kiểm tra ảnh hiện tại... ")
    except EOFError as exc:
        raise Paused("Tải ảnh • mất kết nối với ứng dụng") from exc


def download(page, destination, src, normalize, validate):
    """Download only the full-size result of the latest Gemini image request."""
    path = Path(destination)
    page._download_recovered = False
    chat = getattr(page, "_book_chat", None)
    live = getattr(page, "_live_result_check", None)
    direct = getattr(page, "_direct_result", None)
    original_src = src
    interactive = bool(os.environ.get(STOP_FILE_ENV) and getattr(page, "_automatic_batch", False)
                       and chat and getattr(page, "_book_source", None))
    # Only an in-process, positively reviewed result can carry a proof from
    # the P3 text-only hold. Never mint a replacement if it becomes invalid.
    proof = getattr(page, "_text_review_download_proof", None)
    page._text_review_download_proof = None
    proof_diagnostic = {}
    capture_attempted = bool(proof)
    recovered = bool(proof)
    download_events = []
    listening = False
    download_receipt = None
    download_url = None
    viewport_retry_attempted = False
    pre_click_stage = "not_observed"

    def record_download(event):
        download_events.append(event)

    def same_event():
        return (listening and len(download_events) == 1
                and download_events[0] is download_receipt
                and isinstance(download_url, str) and bool(download_url.strip())
                and download_receipt.url == download_url and download_receipt.page is page)

    def check_chat():
        if live:
            live()
        guard(page, "Tải ảnh")
        if chat and page.url != chat:
            raise DownloadIdentityChanged("Tải ảnh • đã đổi chat")
        if recovered and (not proof or proof[0]() != src):
            raise DownloadIdentityChanged("Tải ảnh • chưa chứng minh ảnh hiện tại là kết quả ban đầu")
        if direct:
            if direct != (page.url, original_src) or getattr(page, "_direct_result", None) != direct:
                raise DownloadIdentityChanged("Tải ảnh • chat hoặc ảnh đã đổi")
            return
        saved = getattr(page, "_book_saved", None)
        if getattr(page, "_book_source", None) and not saved:
            raise DownloadIdentityChanged("Tải ảnh • chưa xác minh ảnh đã lưu trong đúng chat")
        if saved and (not page.locator(QUERY).count() or _query_identity(page.locator(QUERY), page=page) != saved
                      or page.locator(BUSY).count() or not _history(page)
                      or _result_candidates(page) != [src]):
            raise DownloadIdentityChanged("Tải ảnh • ảnh nguồn hoặc lệnh đã thay đổi")

    def locate_action():
        nonlocal proof, capture_attempted, pre_click_stage
        pre_click_stage = "chat_source_identity"
        check_chat()
        pre_click_stage = "unique_result"
        responses = latest_responses(page)
        matching = [block for block in responses.all() if src in candidates(block)]
        if len(matching) != 1 or set(candidates(responses)) != {src}:
            raise DownloadIdentityChanged("Tải ảnh • không còn xác định được đúng ảnh")
        turn = matching[0]
        imgs = turn.locator("img:visible")
        index = imgs.evaluate_all("(imgs, src) => imgs.findIndex(i => (i.currentSrc || i.src) === src)", src)
        if index < 0:
            raise DownloadIdentityChanged("Tải ảnh • ảnh đã thay đổi")
        pre_click_stage = "original_proof"
        if interactive and not capture_attempted:
            capture_attempted = True
            # Existing live attestation already pins nodes and cannot be renewed.
            if not live:
                proof = _capture_download_proof(page, src, proof_diagnostic)
        target = imgs.nth(index)
        pre_click_stage = "download_control"
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    action = _full_size_action(page, turn, target)
                    break
                except DownloadControlMissing:
                    if not direct or time.monotonic() >= deadline:
                        raise
                    sleep(.5)
                    check_chat()
        except DownloadControlMissing:
            if direct or not os.environ.get(STOP_FILE_ENV):
                raise
            if live:
                check_chat()
                if not page._live_result_receipt:
                    print("Gemini | live download diagnostic: no_receipt_no_reload", flush=True)
            original_chat = page.url
            try:
                page.bring_to_front()
            except Error:
                pass
            print("\nMANUAL_ACTION_REQUIRED")
            print("Gemini • Tải ảnh • giữ nguyên cuộc trò chuyện và ảnh đã tạo. Không gửi lại lệnh.", flush=True)
            print("Bấm Tiếp tục để dò lại nút tải của đúng ảnh, hoặc bấm Dừng.", flush=True)
            try:
                wait_for_continue("Chờ kiểm tra nút tải Gemini... ")
            except (WorkerStopRequested, EOFError) as exc:
                if live and page._live_result_receipt:
                    page._live_result_receipt()
                if isinstance(exc, WorkerStopRequested):
                    raise
                raise Paused("Tải ảnh • mất kết nối với ứng dụng") from exc
            check_stop_requested()
            if page.url != original_chat or set(candidates(latest_responses(page))) != {src}:
                raise DownloadIdentityChanged("Tải ảnh • đã rời cuộc trò chuyện hoặc ảnh đã thay đổi")
            while True:
                check_chat()
                try:
                    action = _full_size_action(page, turn, target)
                    break
                except DownloadControlMissing:
                    if not live:
                        raise
                    try:
                        _live_hold("official_action_missing")
                    except WorkerStopRequested:
                        if page._live_result_receipt:
                            page._live_result_receipt()
                        raise
        # Do not click a stale turn after menu/hover or re-submit anything.
        pre_click_stage = "post_hover_identity"
        check_chat()
        try:
            same_target = target.evaluate("(img) => img.currentSrc || img.src",
                                          timeout=DOWNLOAD_CLICK_TIMEOUT) == src
            same_candidates = set(candidates(latest_responses(page))) == {src}
        except Error as exc:
            if not interactive or page.is_closed():
                raise
            raise DownloadIdentityChanged("Tải ảnh • kết quả chưa xác minh, không bấm tải") from exc
        if not same_target or not same_candidates:
            raise DownloadIdentityChanged("Tải ảnh • kết quả đã đổi, không bấm tải")
        return action

    def after_download_candidate():
        nonlocal recovered, viewport_retry_attempted
        if not proof:
            return None
        candidate = proof[0]()
        if candidate:
            return candidate
        details = proof_diagnostic.get("recheck_history") or {}
        if (not same_event() or viewport_retry_attempted
                or details.get("query_count") != 3 or details.get("response_count") != 3
                or not (_offscreen_empty_prior_response(details) or (
                    details.get("reason") == "prompt_mismatch" and
                    details.get("prompt_dom_reason") == "semantic_prompt_or_outside_text_mismatch"))):
            return None
        # One bounded viewport scan when the ordinary exact proof failed
        # for a specifically recognized offscreen history condition.
        viewport_retry_attempted = True
        candidate = proof[0](allow_viewport_recheck=True)
        if candidate and same_event():
            recovered = True  # preserve any competing RAW/canonical
            return candidate
        return None

    def wait_recheck(reason, *, allow_changed_uri, completed_event=False):
        nonlocal src, recovered, capture_attempted
        capture_attempted = True
        while True:
            _hold_download(page, reason + (" original_proof_present" if proof else " original_proof_missing"))
            check_stop_requested()
            guard(page, "Tải ảnh")
            # A missing/tainted original pixel proof cannot be created after
            # the change. No automatic adoption of another image or chat.
            candidate = after_download_candidate() if completed_event else (proof[0]() if proof else None)
            changed_allowed = allow_changed_uri() if callable(allow_changed_uri) else allow_changed_uri
            if candidate and (candidate == src or (direct and changed_allowed)):
                src = candidate
                recovered = True
                return

    phase = "định vị nút tải"
    try:
        while True:
            try:
                action = locate_action()
                break
            except (DownloadIdentityChanged, DownloadControlMissing):
                if not interactive:
                    raise
                print("Gemini | live download pre-click: " + pre_click_stage + "; capture=" +
                      proof_diagnostic.get("capture", "not_observed") + "; recheck=" +
                      proof_diagnostic.get("recheck", "not_observed"), flush=True)
                wait_recheck("result_or_action_unverified", allow_changed_uri=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            raw, png = Path(folder) / "raw", Path(folder) / "verified.png"
            # Keep a scoped event count as well as expect_download's exact
            # receipt. Multiple downloads must never authorize a URI rebind.
            if interactive:
                page.on("download", record_download)
                listening = True
            with page.expect_download(timeout=DOWNLOAD_EVENT_TIMEOUT) as event:
                phase = "bấm nút tải"
                action.click(timeout=DOWNLOAD_CLICK_TIMEOUT)
                phase = "chờ Chrome bắt đầu tải"
            phase = "lưu và kiểm tra ảnh"
            download_receipt = event.value
            download_url = download_receipt.url
            download_receipt.save_as(str(raw))
            raw_bytes = raw.read_bytes()
            receipt_status = _download_original_status(download_receipt, page, raw_bytes, proof, proof_diagnostic)
            original_pixels = receipt_status == "original_pixels_verified"
            png.write_bytes(normalize(raw_bytes))
            if not validate(png):
                raise ValueError("PNG không hợp lệ")
            clicked_src = src
            while True:
                try:
                    check_chat()
                    if interactive and (download_receipt.page is not page or len(download_events) > 1):
                        raise DownloadIdentityChanged("Tải ảnh • biên nhận tải ảnh không duy nhất hoặc sai trang")
                    if (src != clicked_src and not (original_pixels and same_event())):
                        raise DownloadIdentityChanged("Tải ảnh • biên nhận tải ảnh không còn duy nhất")
                    if interactive and (set(candidates(latest_responses(page))) != {src}
                                        or (proof and after_download_candidate() != src)):
                        raise DownloadIdentityChanged("Tải ảnh • kết quả đổi sau khi bấm tải")
                    break
                except DownloadIdentityChanged:
                    if not interactive:
                        raise
                    # The completed event's bytes are staged. A rotated URI
                    # is acceptable ONLY if the downloaded pixels and the
                    # current unique result independently match our original
                    # in-memory proof. Never invoke the download action again.
                    candidate = after_download_candidate() if original_pixels and same_event() and proof else None
                    if candidate and candidate != src:
                        src = candidate
                        recovered = True
                        # Re-run every existing check, including guard(), before
                        # publication. If it changes again, fail closed below.
                        try:
                            check_chat()
                            if (set(candidates(latest_responses(page))) == {src}
                                    and proof[0]() == src and same_event()):
                                print("Gemini | live download diagnostic: original_download_pixels_reverified", flush=True)
                                break
                        except DownloadIdentityChanged:
                            pass
                    # Continue may reobserve the same completed event. A new
                    # URI needs exact raw-pixel evidence, never just a new DOM.
                    print("Gemini | live download receipt: " +
                          receipt_status + "; " +
                          ("single_event_verified" if same_event() else "event_count_unverified") +
                          "; capture=" + proof_diagnostic.get("capture", "not_observed") +
                          "; recheck=" + proof_diagnostic.get("recheck", "not_observed") +
                          "; history=" + json.dumps(proof_diagnostic.get("recheck_history", {}),
                                                   ensure_ascii=True,separators=(",",":")) +
                          "; preview=" + str(proof_diagnostic.get("preview_dimensions", "unknown")) +
                          "; downloaded=" + str(proof_diagnostic.get("download_dimensions", "unknown")),
                          flush=True)
                    wait_recheck("downloaded_result_unverified",
                                 allow_changed_uri=lambda: original_pixels and same_event(),
                                 completed_event=True)
            if live or recovered:
                # A human may have saved the file while the worker was held.
                # Recovery must never overwrite that competing output.
                from receipt_store import exclusive
                exclusive(png, path)
            else:
                os.replace(png, path)
            # The worker may still need to publish its fixed-canvas canonical
            # PNG from this raw result. It must preserve any competing file.
            page._download_recovered = recovered
    except (Error, OSError, ValueError) as exc:
        if interactive and isinstance(exc, TimeoutError) and phase in (
                "bấm nút tải", "chờ Chrome bắt đầu tải"):
            # Dispatch may have succeeded. An absent download receipt never
            # authorizes a second click or a publish; keep the browser open.
            while True:
                _hold_download(page, "download_event_unconfirmed", uncertain_click=True)
                guard(page, "Tải ảnh")
        raise Paused(f"Tải ảnh • lỗi ở bước {phase} ({type(exc).__name__}); giữ nguyên tệp cũ") from exc
    finally:
        if listening:
            try:
                page.remove_listener("download", record_download)
            except Error:
                pass
        if proof:
            try:
                proof[1].dispose()
            except Error:
                pass
    return True
