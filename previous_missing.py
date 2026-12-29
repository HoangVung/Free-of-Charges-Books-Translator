"""Explicit local abandonment of an unresolved source, never a replay permission."""
import json
import os
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from secrets import token_hex

from progress_utils import PreviousSubmitUnconfirmed, get_output_name, parse_source_numbers, find_start_matches, _same_path

OFFER_PREFIX = "__PREVIOUS_MISSING_CONFIRM__="
CONFIRM_PREFIX = "ABANDON_PRIOR "
EXPLICIT_START_ENV = "BATCH_TRANSLATOR_EXPLICIT_START"
LEDGER_DIR = "missing_prior_pages"
STAGES = {"transcription_unconfirmed", "send_unconfirmed"}
HEX = re.compile(r"^[a-f0-9]{64}$")
JOB = re.compile(r"^[0-9]{8}T[0-9]{6}-[0-9]+$")


def _digest(data):
    return sha256(data).hexdigest()


def _source_identity(path):
    path = Path(path)
    before = path.stat()
    if not path.is_file():
        raise ValueError("missing source")
    h = sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("changed source")
    return {"name": path.name, "path": str(path.resolve()), "fingerprint": f"{before.st_size}:{before.st_mtime_ns}", "sha256": h.hexdigest()}


def _account_identity(account):
    if not isinstance(account, dict) or not account.get("id") or not account.get("profile_dir"):
        raise ValueError("missing account")
    result = {"id": account["id"], "profile_dir": str(Path(account["profile_dir"]).resolve())}
    # Preserve all explicit current workspace/identity declarations, not secrets.
    for field in ("identity_mode", "expected_workspace", "declared_email", "declared_workspace", "declared_profile_dir"):
        if field in account:
            result[field] = account[field]
    return result


def _account_equal(a,b):
    return (_same_path(a.get("profile_dir"), b.get("profile_dir")) and a.get("id") == b.get("id")
            and all(a.get(k) == b.get(k) for k in ("identity_mode","expected_workspace","declared_email","declared_workspace","declared_profile_dir")))


def _canonical_absent(output, img):
    return not (output / get_output_name(img)).exists()


def proposal(previous, all_images, images, mode, exists, context):
    """Return exact proposal only for a distinct later selected range, before any provider work."""
    if mode != "main" or not images or not previous.is_file():
        return None
    try:
        raw = previous.read_bytes()
        prior = json.loads(raw.decode("utf-8-sig"))
        name, job = prior.get("current_image"), prior.get("job_id")
        stage = prior.get("stage")
        if (prior.get("version") != 1 or stage not in STAGES or prior.get("state") != "stopped"
                or not isinstance(job,str) or not JOB.fullmatch(job)
                or prior.get("mode") != "main" or prior.get("batch_id") != job+":main"
                or not context.get("book") or context.get("service") not in {"chatgpt","gemini"}
                or not _same_path(prior.get("output_folder"), str(previous.parent))
                or prior.get("prompt_version") != context.get("prompt_version")):
            return None
        send = prior.get("send_context")
        if (not isinstance(send,dict) or send.get("book") != context["book"]
                or send.get("step") not in {"transcription_unconfirmed","send_unconfirmed","transcription","translation","generation"}
                or ("baseline" not in send)
                or (send["baseline"] is not None and (not isinstance(send["baseline"],str) or not HEX.fullmatch(send["baseline"])))):
            return None
        old_account, current_account = _account_identity(prior.get("active_account")), _account_identity(context.get("account"))
        if (not _account_equal(old_account,current_account)
                or not _same_path(current_account.get("profile_dir"),context.get("launch_profile"))):
            return None
        # A known restriction/account wait must never be repurposed as this workflow.
        account_states=prior.get("account_states")
        if not isinstance(account_states,dict):
            return None
        active=account_states.get(old_account["id"])
        if not isinstance(active,dict) or active.get("state") not in {"active","available"}:
            return None
        batch, pos = prior.get("batch"), prior.get("position")
        old_selection = prior.get("images")
        if (not isinstance(batch,list) or not batch or len(set(batch))!=len(batch)
                or not isinstance(old_selection,list) or name not in old_selection
                or type(pos) is not int or not 0<=pos<len(batch) or batch[pos]!=name):
            return None
        all_names=[img.name for img in all_images]
        names=[img.name for img in images]
        if len(set(all_names))!=len(all_names) or name not in all_names or name in names:
            return None
        old_pos=all_names.index(name)
        first_pos=all_names.index(names[0])
        if (first_pos<=old_pos or names!=all_names[first_pos:]
                or any(not exists(x) for x in all_images[old_pos+1:first_pos])
                or next((x.name for x in images if not exists(x)),None)!=names[0]):
            return None
        # Require exact source paths, later selected page, no existing output
        # (including an invalid partial file requiring review).
        old,next_img=all_images[old_pos],all_images[first_pos]
        if (not _same_path(str(old.parent),str(next_img.parent))
                or parse_source_numbers(next_img)[0]<=parse_source_numbers(old)[0]
                or exists(old) or not _canonical_absent(previous.parent,old)
                or not _canonical_absent(previous.parent,next_img)):
            return None
        old_identity,next_identity=_source_identity(old),_source_identity(next_img)
        fps=prior.get("source_fingerprints")
        if not isinstance(fps,dict) or fps.get(name)!=old_identity["fingerprint"]:
            return None
        if previous.read_bytes()!=raw:
            return None
        return {"version":1,"checkpoint_sha256":_digest(raw),"job_id":job,"batch_id":prior["batch_id"],
                "stage":stage,"book":context["book"],"service":context["service"],
                "output_folder":str(previous.parent.resolve()),"account":current_account,
                "old":old_identity,"next":next_identity,"selected_sha256":_digest(json.dumps(names,ensure_ascii=False,separators=(",",":")).encode())}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return None


def request(proposed):
    return {"token":token_hex(32),"old":proposed["old"]["name"],"next":proposed["next"]["name"],
            "job":proposed["job_id"],"book":proposed["book"]}


def valid_request(data):
    return (isinstance(data,dict) and set(data)=={"token","old","next","job","book"}
            and all(isinstance(v,str) and 0<len(v)<=200 and "\n" not in v and "\r" not in v for v in data.values())
            and HEX.fullmatch(data["token"]) is not None and JOB.fullmatch(data["job"]) is not None
            and data["old"]!=data["next"])


def confirmation_message(data):
    return (f"Ảnh {data['old']} của {data['book']}, lô {data['job']} chưa xác nhận gửi.\n\n"
            f"Ghi chính xác ảnh này là THIẾU và chuyển sang {data['next']}?\n"
            "App sẽ giữ bằng chứng cũ, không gửi lại ảnh thiếu, không chuyển tài khoản. "
            "Chỉ xác nhận nếu anh đã kiểm tra và chấp nhận để thiếu ảnh này.")


def _write_exclusive(path,data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if path.read_bytes()!=data:
        raise ValueError("durable evidence mismatch")


def commit(previous, all_images, images, mode, exists, context, proposed, challenge, answer):
    """Record exact bytes and explicit local decision before normal checkpoint advance."""
    if not valid_request(challenge) or answer!=CONFIRM_PREFIX+challenge["token"]:
        raise PreviousSubmitUnconfirmed(proposed["old"]["name"])
    if (challenge["old"],challenge["next"],challenge["job"],challenge["book"])!=(proposed["old"]["name"],proposed["next"]["name"],proposed["job_id"],proposed["book"]):
        raise PreviousSubmitUnconfirmed(proposed["old"]["name"])
    if proposal(previous,all_images,images,mode,exists,context)!=proposed:
        raise PreviousSubmitUnconfirmed(proposed["old"]["name"])
    raw=previous.read_bytes()
    if _digest(raw)!=proposed["checkpoint_sha256"]:
        raise PreviousSubmitUnconfirmed(proposed["old"]["name"])
    folder=previous.parent/LEDGER_DIR
    folder.mkdir(exist_ok=True)
    archive=folder/f"checkpoint-{proposed['job_id']}-{proposed['checkpoint_sha256']}.json"
    if archive.exists():
        if archive.read_bytes()!=raw:raise ValueError("conflicting archived checkpoint")
    else:
        _write_exclusive(archive,raw)
    record={**proposed,"archive":archive.name,"decision":"operator_confirmed_missing_no_replay",
            "confirmed_at":datetime.now(timezone.utc).isoformat(),"challenge_sha256":_digest(challenge["token"].encode())}
    ledger=folder/f"missing-{record['challenge_sha256']}.json"
    _write_exclusive(ledger,json.dumps(record,ensure_ascii=False,indent=2).encode("utf-8"))
    if previous.read_bytes()!=raw or archive.read_bytes()!=raw or proposal(previous,all_images,images,mode,exists,context)!=proposed:
        raise PreviousSubmitUnconfirmed(proposed["old"]["name"])
    return proposed["checkpoint_sha256"]


def guard_missing_ledger(previous, all_images, images, exists, context, *, mode="main"):
    """Never auto-replay an abandoned missing source, even after a normal checkpoint is written."""
    folder=previous.parent/LEDGER_DIR
    if not folder.exists():return
    names={p.name:p for p in all_images}
    selected={p.name for p in images}
    try:
        for file in folder.glob("missing-*.json"):
            record=json.loads(file.read_text(encoding="utf-8"))
            if (record.get("version")!=1 or record.get("decision")!="operator_confirmed_missing_no_replay"
                    or record.get("book")!=context.get("book") or record.get("service")!=context.get("service")
                    or not _same_path(record.get("output_folder"),str(previous.parent))
                    or not isinstance(record.get("checkpoint_sha256"),str) or not HEX.fullmatch(record["checkpoint_sha256"])
                    or not isinstance(record.get("challenge_sha256"),str) or not HEX.fullmatch(record["challenge_sha256"])
                    or file.name!=f"missing-{record['challenge_sha256']}.json"):
                raise ValueError("invalid missing ledger")
            archive=folder/f"checkpoint-{record['job_id']}-{record['checkpoint_sha256']}.json"
            if not JOB.fullmatch(record["job_id"]) or record.get("archive")!=archive.name or _digest(archive.read_bytes())!=record["checkpoint_sha256"]:
                raise ValueError("invalid archived checkpoint")
            prior=json.loads(archive.read_bytes().decode("utf-8-sig"))
            old, nxt=record["old"],record["next"]
            name=old["name"]
            if (prior.get("current_image")!=name or prior.get("job_id")!=record["job_id"]
                    or prior.get("batch_id")!=record.get("batch_id") or prior.get("stage")!=record.get("stage")
                    or prior.get("state")!="stopped" or prior.get("stage") not in STAGES
                    or prior.get("send_context",{}).get("book")!=record["book"]
                    or not _same_path(prior.get("output_folder"),record["output_folder"])
                    or not _account_equal(_account_identity(prior.get("active_account")),record["account"])
                    or prior.get("source_fingerprints",{}).get(name)!=old.get("fingerprint")
                    or not isinstance(old.get("sha256"),str) or not HEX.fullmatch(old["sha256"])
                    or not isinstance(nxt.get("sha256"),str) or not HEX.fullmatch(nxt["sha256"])
                    or name==nxt.get("name") or not _same_path(str(Path(old["path"]).parent),str(Path(nxt["path"]).parent))
                    or Path(old["path"]).name!=name or Path(nxt["path"]).name!=nxt["name"]
                    or parse_source_numbers(Path(nxt["path"]))[0]<=parse_source_numbers(Path(old["path"]))[0]
                    or not isinstance(record.get("confirmed_at"),str)
                    or datetime.fromisoformat(record["confirmed_at"]).tzinfo is None):
                raise ValueError("missing ledger does not match archived evidence")
            # An already abandoned file remains blocked under any run mode and
            # any current account, unless its actual verified output now exists.
            if name in selected and (mode=="force" or name not in names or not exists(names[name])):
                raise PreviousSubmitUnconfirmed(name)
    except PreviousSubmitUnconfirmed:raise
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError) as exc:
        raise PreviousSubmitUnconfirmed("missing ledger") from exc
