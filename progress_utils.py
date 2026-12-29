import csv
import json
import os
import re
from datetime import datetime
from collections import Counter
from hashlib import sha256
from pathlib import Path


FAILED_STATUSES = frozenset({"fail", "failed", "manual", "error"})


def read_latest_progress(progress_file):
    """Return the last recorded row for each source file in a progress CSV."""
    latest = {}
    progress_path = Path(progress_file)

    if not progress_path.exists():
        return latest

    with progress_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            file_name = (row.get("file") or "").strip()
            if file_name:
                latest[file_name] = row

    return latest


def latest_failed_rows(progress_file):
    """Return only files whose most recent progress row is a failure."""
    return [
        row
        for row in read_latest_progress(progress_file).values()
        if (row.get("status") or "").strip().lower() in FAILED_STATUSES
    ]


def parse_source_numbers(img):
    parts = img.stem.split("_")
    def number(i):
        try:
            return int(parts[i])
        except (ValueError, IndexError):
            return 999999999
    return number(0), number(1)


def get_output_name(img):
    """
    73_129.jpg -> 00073_00129VN.png
    """
    left, right = parse_source_numbers(img)

    if left == 999999999 or right == 999999999:
        raise Exception(f"Tên file nguồn không đúng dạng số_trang_sốthứtự: {img.name}")

    return f"{left:05d}_{right:05d}VN.png"


def match_start_file(img, start_value):
    if not start_value:
        return False

    value = start_value.lower().strip()
    name = img.name.lower()
    stem = img.stem.lower()

    if value == name:
        return True

    if value == stem:
        return True

    left, right = parse_source_numbers(img)

    if left != 999999999 and value == str(left):
        return True

    if right != 999999999 and value == str(right):
        return True

    return False


def find_start_matches(images, start_value):
    value = start_value.lower().strip()
    exact = [img for img in images if value in {img.name.lower(), img.stem.lower()}]
    if exact:
        return exact
    return [img for img in images if match_start_file(img, start_value)]


class JobImages(list):
    """Selected pages retain the full source index for legacy names."""
    def __init__(self, sources, start):
        super().__init__(sources[start:])
        self.page_counts = Counter(parse_source_numbers(img)[0] for img in sources)


def reconcile(images, latest, exists, legacy):
    counts = getattr(images, "page_counts", None)
    if counts is None:
        counts = Counter(parse_source_numbers(img)[0] for img in images)
    pending, failed, done = [], [], []
    for img in images:
        status = latest.get(img.name, {}).get("status", "")
        if exists(img) or (status == "done" and legacy(img, counts)):
            done.append(img)
        elif status in FAILED_STATUSES:
            failed.append(img)
        else:
            pending.append(img)
    return {
        "total": len(images), "done": len(done), "failed": len(failed),
        "pending": len(pending), "pending_files": pending,
        "state": "complete" if len(done) == len(images) else
                 "needs_retry" if not pending else "pending",
    }


def response_marker(signature):
    """A comparable marker without retaining chat content or download links."""
    return sha256(repr(signature).encode("utf-8")).hexdigest() if signature else None


def select_sources(images, start_from, require_single_match=False):
    if not start_from:
        return images

    matches = find_start_matches(images, start_from)
    if not matches:
        raise ValueError(f"Không tìm thấy ảnh bắt đầu: {start_from}")
    if require_single_match and len(matches) != 1:
        raise ValueError(
            f"'{start_from}' khớp với {len(matches)} ảnh. "
            "Hãy nhập đầy đủ tên file để chạy lại đúng một ảnh."
        )

    first_match = matches[0]
    index = images.index(first_match)
    print(f"▶ Bắt đầu từ ảnh: {first_match.name}")
    return JobImages(images, index)


class PreviousSubmitUnconfirmed(RuntimeError):
    """An unresolved previous job; never clear its checkpoint automatically."""

    def __init__(self, name):
        self.image = name
        super().__init__(f"{name}: Chưa xác nhận đã gửi. Kiểm tra cuộc trò chuyện trước khi chạy lại một ảnh.")


def _same_path(left, right):
    return (isinstance(left, str) and bool(left) and isinstance(right, str) and bool(right)
            and os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right)))


def _legacy_attachment_proof(previous, prior, all_images, images, mode, context, exists):
    """Recognize only the terminal pre-send attachment diagnostic from legacy code.

    Old wait_upload_attached emitted exactly this diagnostic immediately before
    raising TranscriptionNotConfirmedError, before the first prompt. Other
    transcription timeouts, including after a click, may have baseline=None
    and are NOT proof. Never infer from baseline or thumbnail alone.
    """
    if not context or context.get("service") != "chatgpt" or mode != "main":
        return None
    if prior.get("version") != 1 or prior.get("stage") != "transcription_unconfirmed" or prior.get("state") != "stopped":
        return None
    name = prior.get("current_image")
    job = prior.get("job_id")
    if not isinstance(job, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}-[0-9]+", job):
        return None
    if prior.get("mode") != "main" or prior.get("batch_id") != job + ":main":
        return None
    if prior.get("send_context") != {"book": context.get("book"), "step": "transcription_unconfirmed", "baseline": None}:
        return None
    if not context.get("book") or not _same_path(prior.get("output_folder"), str(previous.parent)):
        return None
    if prior.get("prompt_version") != context.get("prompt_version"):
        return None
    old, now = prior.get("active_account"), context.get("account")
    if not isinstance(old, dict) or not isinstance(now, dict) or not old.get("id") or old.get("id") != now.get("id"):
        return None
    if not _same_path(old.get("profile_dir"), now.get("profile_dir")):
        return None
    identity = old.get("identity_mode", "automatic")
    if identity != now.get("identity_mode", "automatic") or old.get("expected_workspace") != now.get("expected_workspace"):
        return None
    if identity == "manual":
        if (not old.get("declared_email") or old.get("declared_email") != now.get("declared_email")
                or old.get("declared_workspace") not in {"Personal", "Business"}
                or old.get("declared_workspace") != now.get("declared_workspace")
                or not _same_path(old.get("declared_profile_dir"), old.get("profile_dir"))
                or not _same_path(now.get("declared_profile_dir"), now.get("profile_dir"))):
            return None
    elif identity != "automatic":
        return None
    batch = prior.get("batch")
    pos = prior.get("position")
    if (not isinstance(batch, list) or not batch or len(set(batch)) != len(batch)
            or type(pos) is not int or not 0 <= pos < len(batch) or batch[pos] != name
            or next((img.name for img in images if not exists(img)), None) != name
            or [img.name for img in images] != prior.get("images")):
        return None
    fingerprints = prior.get("source_fingerprints")
    by_name = {img.name: img for img in all_images}
    if not isinstance(fingerprints, dict) or set(fingerprints) != set(batch):
        return None
    for src in batch:
        stat = by_name[src].stat()
        if fingerprints[src] != f"{stat.st_size}:{stat.st_mtime_ns}":
            return None
    # No progress row for a previously attempted or completed image.
    if name in read_latest_progress(previous.parent / "progress.csv"):
        return None
    stamp = datetime.fromisoformat(prior["updated_at"])
    if stamp.tzinfo is None or stamp.microsecond:
        return None
    second = int(stamp.timestamp())
    started = datetime.strptime(job.split("-")[0], "%Y%m%dT%H%M%S").replace(tzinfo=stamp.tzinfo)
    if started > stamp:
        return None
    # Filename created by diagnostic() using time.time_ns, before the same
    # checkpoint update. A unique same-second, latest diagnostic is required.
    candidates = []
    folder = previous.parent / "composer-diagnostics"
    for file in folder.iterdir():
        match = re.fullmatch(r"([0-9]{19})-[0-9a-f]{8}\.json", file.name)
        if not match or not file.is_file():
            continue
        observed = int(match[1]) // 1_000_000_000
        if observed > second:
            return None
        if observed == second:
            candidates.append(file)
    if len(candidates) != 1:
        return None
    diagnostic = candidates[0]
    data = json.loads(diagnostic.read_text(encoding="utf-8-sig"))
    if (data.get("version"), data.get("phase"), data.get("reason")) != (3, "attachment", "attachment_unconfirmed"):
        return None
    # Restrict legacy repair to the exact old no-receipt image state: a decoded
    # local thumbnail alone, no provider terminal error and no prompt running.
    if "receipt" in data:
        return None
    state = data.get("composer")
    expected = {"reason": "ready", "editor_count": 1, "editable": True,
                "composer_found": True, "attachment_count": 0, "preview_count": 1,
                "attachment_state": "unconfirmed", "attachment_evidence": ["unconfirmed"],
                "uploading": False, "upload_error": False, "generating": False}
    if not isinstance(state, dict) or any(state.get(k) != v for k,v in expected.items()):
        return None
    details = state.get("attachment_details")
    if not isinstance(details, list) or len(details) != 1:
        return None
    expected_detail = {"source": "data", "image_element": True, "decoded": True,
                       "semantic_image": True, "named_chip": True, "file_marker": False,
                       "status_keys": [], "explicit_ready": False, "ready_elsewhere": False,
                       "generic_ready": False, "server_match": False}
    if not isinstance(details[0], dict) or any(details[0].get(k) != v for k,v in expected_detail.items()):
        return None
    return diagnostic


def check_previous_submit(previous, all_images, images, mode, exists, *, legacy_context=None):
    """Never silently clear an uncertain submission; archive exact proven pre-send evidence."""
    if not previous.is_file():
        return None
    raw = previous.read_bytes()
    prior = json.loads(raw.decode("utf-8-sig"))
    if prior.get("stage") not in {"send_unconfirmed", "transcription_unconfirmed"}:
        return None
    name = prior.get("current_image")
    if mode == "force" and images and images[0].name == name:
        return None
    if not any(img.name == name and not exists(img) for img in all_images):
        return None
    try:
        evidence = _legacy_attachment_proof(previous, prior, all_images, images, mode, legacy_context, exists)
        if evidence is not None and previous.read_bytes() == raw:
            # Preserve the original checkpoint, including the historical stage.
            # The ordinary worker can subsequently write its normal new job.
            archive = previous.with_name(f"job_checkpoint.presend-review.{prior['job_id']}.json")
            if archive.exists():
                if archive.read_bytes() != raw:
                    raise ValueError("Conflicting archived checkpoint")
            else:
                with archive.open("xb") as handle:
                    handle.write(raw)
            if archive.read_bytes() == raw and previous.read_bytes() == raw:
                return evidence.name
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        pass
    raise PreviousSubmitUnconfirmed(name)


class PromptSendUncertainError(RuntimeError):
    """A submit may have happened. Never schedule an automatic retry."""


def submit_once(send, page, prompt, step, baseline, **kwargs):
    try:
        return send(page, prompt, **kwargs)
    except PromptSendUncertainError as exc:
        exc.step = step
        exc.baseline = response_marker(baseline)
        raise
