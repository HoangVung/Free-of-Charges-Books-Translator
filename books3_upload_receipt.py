"""Observe only the current web upload. Never issue requests or persist identifiers."""
import hashlib
from upload_stream_observer import WATCH
import json
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit


def _records(body):
    for line in body.splitlines():
        try:
            value = json.loads(line.removeprefix("data:").strip())
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


class UploadReceipt:
    def __init__(self, page, path, *, diagnostic_directory=None):
        self.page = page
        self.path = path
        self.size = path.stat().st_size
        self.pending = []
        self.file_id = None
        self.awaiting_readback = False
        self.complete = False
        self.failed = False
        self.matched = False
        self.started = False
        self.finalized = False
        self.name_ok = self.size_ok = self.linked = False
        self.last_flags = None
        self._last_visible_status = None
        self._diagnostic_write_warned = False
        # Keep observations separate from legacy root-level incident JSON.
        # This local random name contains no provider/file/account identifiers.
        self._diagnostic_file = (
            Path(diagnostic_directory) / "composer-diagnostics" / "upload-receipts"
            / (f"{time.time_ns()}-{uuid.uuid4().hex[:8]}.jsonl")
            if diagnostic_directory is not None else None
        )
        self.preview = None
        self.shape = {}
        self.selected = self.converted = False
        self.upload_name = None
        self.storage = None
        self.stored = self.stream_closed = False
        self.selection = page.evaluate_handle("""() => {
            const s={count:0};
            s.listen=e=>{
                if(e.target.type!=='file') return;
                const files=e.target.files;
                s.count++;
                s.file=files.length===1?files[0]:null;
            };
            document.addEventListener('change',s.listen,true);
            return s;
        }""")
        self.selection.evaluate(WATCH)
        self.listener = self._finished
        page.on("requestfinished", self.listener)
        page.on("requestfailed", self.listener)

    def close(self):
        try:
            self.selection.evaluate("s=>{s.restore?.();document.removeEventListener('change',s.listen,true)}")
            self.selection.dispose()
        except Exception:
            pass  # navigation cleared the previous document
        for event in ("requestfinished", "requestfailed"):
            self.page.remove_listener(event, self.listener)
        if self.preview is not None:
            self.preview.dispose()

    def _finished(self, request):
        if request.method == "PUT":
            url = urlsplit(request.url)
            if url.scheme == "https" and (url.hostname == "files.oaiusercontent.com" or
                    (url.hostname or "").endswith((".blob.core.windows.net",".oaiusercontent.com"))):
                self.pending.append(("storage",request))
            return
        # A provider-initiated, successful file read may confirm the same
        # upload even when Chromium discarded the streamed response body.
        if request.method == "GET":
            url = urlsplit(request.url)
            if (url.scheme == "https" and url.hostname in ("chatgpt.com", "chat.openai.com")
                    and re.fullmatch(r"/backend-api/files/file[-_][\w-]+", url.path)):
                self.pending.append(("file_read", request))
            return
        if request.method != "POST":
            return
        url = urlsplit(request.url)
        if url.scheme != "https" or url.hostname not in ("chatgpt.com", "chat.openai.com"):
            return
        path = url.path.rstrip("/")
        if path in ("/backend-api/files", "/backend-api/files/process_upload_stream") or re.fullmatch(
                r"/backend-api/files/file[-_][\w-]+/uploaded", path):
            self.pending.append((path, request))

    def _same_source(self):
        # Compare the original File from the change event, never the web derivative.
        # Keep both hashes in memory and do not send the reference to the page.
        digest = self.selection.evaluate("""async s => {
            if (s.count !== 1 || !s.file || !globalThis.crypto?.subtle) return null;
            const original = s.file;
            const bytes = await original.arrayBuffer();
            const hash = await crypto.subtle.digest("SHA-256", bytes);
            if (s.count !== 1 || original !== s.file) return null;
            return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2,"0")).join("");
        }""")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return False
        return digest == hashlib.sha256(self.path.read_bytes()).hexdigest()

    def _consume(self, path, request):
        if request.frame != self.page.main_frame:
            return
        if path == "file_read":
            if (not self.stored or not self.file_id or
                    urlsplit(request.url).path.split("/")[-1] != self.file_id):
                return
            if request.failure or self.failed:
                self.shape["read_failed_or_prior_error"] = True
                self.failed = True
                return
            reply = request.response()
            if not reply or reply.status != 200:
                self.failed = True
                return
            meta = reply.json()
            self.shape["matching_read_observed"] = True
            if meta.get("error") or meta.get("status") in ("error","failed","cancelled","rejected","blocked"):
                self.failed = True
                return
            if (meta.get("file_id",meta.get("id")) == self.file_id and
                    meta.get("file_name",meta.get("filename")) == self.upload_name and
                    meta.get("file_size",meta.get("bytes")) == self.expected_size and
                    meta.get("status") in ("ready","processed","completed") and not meta.get("error")):
                self.shape["confirmed_read"] = True
                self.awaiting_readback = False
                self.complete = self.linked = True
            elif self.awaiting_readback and meta.get("status") not in ("pending","processing"):
                self.failed = True
            return
        phase = ("store" if path == "storage" else
                 "init" if path == "/backend-api/files" else "final")
        self.shape["phase"] = phase
        if phase == "final":
            self.shape["stream_requested"] = path.endswith("/process_upload_stream")
            self.shape["store_seen_at_final"] = self.stored
        if phase == "final" and self.finalized:
            self.failed = True
            return
        aborted = request.failure == "net::ERR_ABORTED"
        if request.failure:
            self.shape["transport_failed"] = True
            self.shape["aborted"] = aborted
            if not (aborted and path.endswith("/process_upload_stream") and
                    self.stored and self.selected and self.matched and self.file_id):
                self.failed = True
                return
        if path == "storage":
            target = urlsplit(request.url)
            if self.storage != (target.hostname,target.path):
                return
            response = request.response()
            self.shape["stored_ok"] = bool(response and response.status in (200,201,204))
            # Chrome can report a zero requestBodySize for a streamed Blob.
            # Read only the size of this exact image write, never other headers.
            sent = request.sizes()["requestBodySize"]
            if sent <= 0:
                length = request.header_value("content-length")
                self.shape["length_present"] = bool(length)
                if length and length.isdecimal():
                    sent = int(length)
            self.stored = self.shape["stored_ok"] and sent == self.expected_size
            self.shape["stored_bytes"] = sent
            if not self.stored:
                self.failed = True
            return
        response = request.response()
        if not response or not response.ok:
            self.shape["http_error"] = True
            self.failed = True
            return
        payload = request.post_data_json
        keys = ("file_name","file_size","name","size","file_size_bytes","filename","fileName","fileSize","id","file_id","files","file_ids","status","success","error","event","type","result","data","file","metadata","upload_status")
        def shape(obj):
            return [k for k in keys if k in obj] if isinstance(obj,dict) else []
        if path == "/backend-api/files":
            if self.started:
                self.failed = True
                return
            self.started = True
            self.shape["init"] = shape(payload)
            self.shape["reply"] = shape(response.json())
            self.shape["name_keys"] = [k for k in keys if payload.get(k)==self.path.name]
            self.shape["size_keys"] = [k for k in keys if payload.get(k)==self.size]
            self.shape["stem_ok"] = str(payload.get("file_name","")).startswith(self.path.stem+".")
            self.name_ok = payload.get("file_name") == self.path.name
            self.size_ok = payload.get("file_size") == self.size
            declared = payload.get("file_size")
            self.shape["source_bytes"] = self.size
            self.shape["declared_bytes"] = declared if type(declared) is int else None
            self.shape["declared_type"] = type(declared).__name__
            # A different length alone never establishes a legitimate conversion.
            self.shape["same_name_size_mismatch"] = self.name_ok and not self.size_ok
            self.upload_name = payload.get("file_name")
            allowed_names = {prefix + ext for prefix in (self.path.stem, self.path.name)
                             for ext in (".jpg", ".jpeg", ".png", ".webp", ".JPG", ".JPEG")}
            allowed_names.add(self.path.name)
            plausible = type(declared) is int and declared > 0 and self.upload_name in allowed_names
            self.selected = self.selection.evaluate(
                "(s,p)=>s.count===1 && !!s.file && s.file.name===p.name && s.file.size===p.size",
                dict(name=self.path.name,size=self.size)) is True
            if plausible and self.selected:
                self.shape["source_verified"] = self._same_source()
            self.matched = bool(plausible and self.selected and self.shape.get("source_verified"))
            self.converted = self.matched and not (self.name_ok and self.size_ok)
            if not self.matched:
                self.failed = True
            identifier = response.json().get("file_id")
            target = urlsplit(response.json().get("upload_url") or "")
            if target.scheme == "https" and target.hostname and target.path:
                self.storage = (target.hostname,target.path)
                self.expected_size = payload.get("file_size")
            if isinstance(identifier, str) and re.fullmatch(r"file[-_][\w-]+", identifier):
                self.file_id = identifier
            return
        self.finalized = True
        self.shape["final"] = shape(payload)
        self.shape["stream"] = path.endswith("stream")
        if payload.get("files"):
            self.shape["entry"] = shape(payload["files"][0])
        if not self.file_id:
            self.failed = True
            return
        if path.endswith("/uploaded"):
            same = path.split("/")[-2] == self.file_id
        else:
            files = payload.get("files", [payload])
            same = len(files) == 1 and files[0].get("id", files[0].get("file_id")) == self.file_id
        if not same:
            self.failed = True
            return
        self.linked = True
        if self.converted and payload.get("file_name") != self.upload_name:
            self.failed = True
            return
        if aborted:
            # Cancellation alone proves nothing. Require a matching terminal event
            # from the response, or a subsequent confirmed read of this exact file.
            self.complete = self.stream_closed = False
            self.awaiting_readback = True
            if response.status != 200 or payload.get("file_name") != self.upload_name:
                self.failed = True
            return
        try:
            events = list(_records(response.body().decode("utf-8-sig")))
        except Exception:
            self.shape['body_unavailable'] = True
            # Chrome does not keep streamed bodies. Require the exact storage
            # write AND the subsequent file-specific processing request to finish.
            if self.stored and path.endswith("process_upload_stream") and response.status == 200:
                self.stream_closed = True
                return
            raise
        self.shape["events"] = [shape(e) for e in events[:5]]
        for item in events:
            if item.get("error") or item.get("status") in ("error", "failed", "cancelled", "rejected"):
                self.failed = True
            if item.get("file_id", item.get("id", self.file_id)) != self.file_id:
                self.failed = True
            if item.get("status") in ("success", "completed", "ready", "processed", "uploaded"):
                self.complete = True

    def update(self):
        # Drain outside the event callback to avoid re-entering sync Playwright.
        while self.pending:
            try:
                self._consume(*self.pending.pop(0))
            except Exception:
                self.shape["read_error"] = True
                self.shape["read_error_phase"] = self.shape.get("phase", "unknown")
                # Exception messages can include private request data.
                self.failed = True

    def _stream_result(self):
        if not self.finalized or not self.shape.get("stream") or not self.linked or not self.stored:
            return
        result = self.selection.evaluate("(s,id)=>{s.restore?.();return s.summary?.(id)}", self.file_id)
        if not isinstance(result,dict) or not result.get("seen"):
            return
        self.shape["observed"] = result
        if result.get("rejected") or result["seen"] != 1 or (result["id_count"] and not result["linked"]):
            self.failed=True
            return
        if self.failed or not self.matched:
            return
        if not result["ended"]:
            self.stream_closed = False
            return
        if result["terminal"] and result["linked"]:
            self.shape["terminal_confirmed"]=True
            self.awaiting_readback=False
            self.complete=True
        elif not self.shape.get("confirmed_read"):
            self.stream_closed = False
            self.complete = False

    def flags(self):
        return dict(awaiting_readback=self.awaiting_readback, shape=self.shape.copy(), storage=bool(self.storage),stored=self.stored,stream_closed=self.stream_closed, selected=self.selected, converted=self.converted, started=self.started, matched=self.matched, identified=bool(self.file_id),
                    name_ok=self.name_ok, size_ok=self.size_ok, linked=self.linked,
                    finalized=self.finalized, complete=self.complete, failed=self.failed)

    def verify(self, probe, state):
        verified = False
        try:
            verified = self._verify(probe, state)
            return verified
        finally:
            # Best-effort presentation/evidence must not change the guard result.
            try:
                self._observe(state, verified)
            except Exception:
                pass

    def _observe(self, state, verified):
        if not state["preview_count"]:
            return
        flags = self.flags()
        if flags != self.last_flags:
            self.last_flags = flags
            if self._diagnostic_file is not None:
                try:
                    self._diagnostic_file.parent.mkdir(parents=True, exist_ok=True)
                    with self._diagnostic_file.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(flags, ensure_ascii=False) + "\n")
                except (OSError, ValueError, TypeError):
                    if not self._diagnostic_write_warned:
                        self._diagnostic_write_warned = True
                        print("⚠ ChatGPT • Không lưu được chẩn đoán tải tệp.", flush=True)
        status = "verified" if verified else "failed" if self.failed else "pending"
        if status != self._last_visible_status:
            self._last_visible_status = status
            messages = {
                "verified": "✓ ChatGPT • Đã xác minh ảnh tải lên.",
                "failed": "⚠ ChatGPT • Không xác minh được ảnh tải lên.",
                "pending": "ChatGPT • Đang xác minh ảnh tải lên.",
            }
            print(messages[status], flush=True)

    def _verify(self, probe, state):
        self.update()
        try:
            self._stream_result()
        except Exception:
            self.failed=True
            self.shape["observer_unavailable"]=True
        if (state["preview_count"] != 1 or state["attachment_state"] != "unconfirmed"
                or not self.matched or (self.converted and not self.stored)
                or state["reason"] != "ready" or self.failed or self.awaiting_readback or not (self.complete or self.stream_closed)):
            return False
        self.shape['one_selection'] = self.selection.evaluate("s=>s.count===1") is True
        if not self.shape['one_selection']:
            return False
        # Pin the exact chip and thumbnail for the second check immediately before send.
        if self.preview is None:
            self.preview = self.page.evaluate_handle(
                "() => {const p=(" + probe + ")().preview; return p && [p,p.currentSrc||p.src]}")
        same = self.page.evaluate(
            "old => {const p=(" + probe + ")().preview; return !!(p && old && old[0]===p && "
            "old[1]===(p.currentSrc||p.src) && p.complete && p.naturalWidth>0)}", self.preview)
        self.update()
        self.shape['same_preview'] = bool(same)
        if self.stream_closed or self.shape.get('confirmed_read') or self.shape.get('terminal_confirmed'):
            from books34_composer import send_ready
            self.shape['send_ready'] = send_ready(self.page)
            self.shape['chip_clear'] = self.page.evaluate(
                "()=>{const p=("+probe+")().preview; const root=p?.closest('.composer-attachment-surface,[data-testid*=attachment]');"
                "return !!root && ![...root.querySelectorAll('.animate-spin,progress,[role=progressbar],[role=alert]')]"
                ".some(el=>el.getClientRects().length && getComputedStyle(el).visibility==='visible');}")
            if not self.shape['send_ready'] or not self.shape['chip_clear']:
                return False
        return same and not self.failed and not self.awaiting_readback
