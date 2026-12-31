"""Local one-job Gemini result receipt. No prompts, cookies or media URLs on disk."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from progress_utils import get_output_name, read_latest_progress
import fixed_canvas
import receipt_store
from receipt_store import store
from gemini_live_identity import visible_identity

def require(ok):
    if not ok:
        raise ValueError("Không xác minh được ảnh đã lưu. Không gửi lại lệnh.")

def digest(value):
    return hashlib.sha256(value).hexdigest()

def valid_chat(url):
    return isinstance(url, str) and re.fullmatch(r'https://gemini\.google\.com/app/[a-f0-9]{12,64}', url)

def receipt_key(key, record):
    facts = [record[k] for k in ('version','chat','image','manual','source','result','history')]
    return digest(json.dumps([key, facts]).encode())

def canvas_key(cfg, plan=None):
    out = Path(cfg['download_folder']).resolve()
    manifest = (out/fixed_canvas.MANIFEST).read_bytes()
    data = json.loads(manifest)
    reference = str(cfg.get('fixed_canvas_reference') or '').strip()
    require(data['version']==1 and data['dpi']==fixed_canvas.DPI and data['reference']==reference
            and data['source_folder']==os.path.normcase(str(Path(cfg['image_folder']).resolve())))
    size = fixed_canvas.FixedCanvas(out, data['size']).size
    if plan is not None:
        require(plan.directory.resolve()==out and plan.size==size)
    return [reference, size, digest(manifest)]

def binding(cfg, home, image):
    return _bound_files(cfg, home, image, published=False)


def live_files(cfg, home, image, *, published):
    return _bound_files(cfg, home, image, published=published, live=True)


def _bound_files(cfg, home, image, *, published, live=False):
    require(cfg.get('service') == 'gemini')
    account = cfg['active_gemini_account_id']
    a, = [x for x in cfg['gemini_accounts'] if x['id'] == account]
    email = '' if live else a['verified_email'].strip().casefold()
    profile = Path(a['profile_dir']).resolve()
    require(profile == Path(cfg['profile_dir']).resolve())
    if not live:
        require('@' in email and profile == Path(a['verified_profile_dir']).resolve())
    src = Path(cfg['image_folder']) / image
    require(image == Path(image).name and src.is_file() and not src.is_symlink())
    out = Path(cfg['download_folder']).resolve()
    job = json.loads((out/'job_checkpoint.json').read_text('utf8'))
    require(job['current_image'] == image and image in job['batch'] and job['job_id']
            and Path(job['active_account']['profile_dir']).resolve()==profile
            and Path(job['output_folder']).resolve() == out and job['active_account']['id'] == account)
    target = out/get_output_name(src)
    require(not target.is_symlink())
    require(target.is_file() if published else not target.exists())
    keys = [canvas_key(cfg),str(home.resolve()),str(profile),account,email,str(src.resolve()),str(target),
            job['job_id'],job['batch_id'],job['prompt_version'],digest(src.read_bytes())]
    return digest(json.dumps(keys,sort_keys=True).encode()), email, src, target

def load(cfg, home):
    path = receipt_store.active(home)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 4096)
    r = json.loads(path.read_text('utf8'))
    require(r['version']==2 and valid_chat(r['chat']) and type(r['manual']) is bool)
    require(all(re.fullmatch('[a-f0-9]{64}',r[k]) for k in ('binding','source','result','history')))
    key, mail, src, dest = binding(cfg,home,r['image'])
    key = receipt_key(key,r)
    require(key == r['binding'])
    require(not (path.parent/(key+'.pending')).exists())
    require(not (path.parent/(key+'.used')).exists())
    return r,mail,src,dest

def offer(cfg,home):
    try:
        return load(cfg,home)[2].name
    except Exception:
        return ''

class CanvasUnreadable(ValueError):
    """The browser explicitly denied canvas readback. Never a pixel proof."""


class PixelProofUnavailable(ValueError):
    """Bounded image-read failure category, never a pixel proof."""
    def __init__(self, category):
        self.category = category


def pixels(image):
    # No remote fetch. Fail closed for tainted canvases or undecoded images.
    value = image.evaluate("""async im=>{
      if(!im.isConnected) return 'identity_changed';
      if(!im.complete) return 'pending_decode';
      if(!im.naturalWidth || !im.naturalHeight ||
         im.naturalWidth*im.naturalHeight>24000000) return 'invalid_shape';
      const uri=im.currentSrc||im.src; const width=im.naturalWidth, height=im.naturalHeight;
      const c=document.createElement('canvas'); c.width=im.naturalWidth;c.height=im.naturalHeight;
      const ctx=c.getContext('2d');ctx.drawImage(im,0,0);
      let bytes;
      try { bytes=ctx.getImageData(0,0,c.width,c.height).data; }
      catch (e) { if (e.name==="SecurityError") return "tainted"; throw e; }
      const hash=await crypto.subtle.digest('SHA-256',bytes);
      if(!im.isConnected || (im.currentSrc||im.src)!==uri ||
         im.naturalWidth!==width || im.naturalHeight!==height) return 'identity_changed';
      return Array.from(new Uint8Array(hash),x=>x.toString(16).padStart(2,'0')).join('');
    }""")
    if value == 'tainted':
        raise CanvasUnreadable()
    if value in ('pending_decode', 'invalid_shape', 'identity_changed'):
        raise PixelProofUnavailable(value)
    require(re.fullmatch('[a-f0-9]{64}',value))
    return value

class PreDownloadObservation(dict):
    """Diagnostic mapping with an ephemeral non-mapping binding for the initial read."""
    def __init__(self, pending_result_binding):
        super().__init__()
        self.pending_result_binding = pending_result_binding
        self.source_pixels = None


def observe(g,page,url,email,manual,diagnostic=None):
    pending_result_binding = (diagnostic.pending_result_binding
                              if isinstance(diagnostic, PreDownloadObservation) else None)
    def mark(phase):
        if diagnostic is not None:
            diagnostic["phase"] = phase
    mark("chat")
    require(valid_chat(url) and page.url == url and page._book_chat == url)
    g.guard(page,'Tải ảnh')
    # Only a reopened chat needs account evidence. Live downloads retain
    # the original document, source and result handles throughout.
    if email is not None:
        mark("account")
        require(visible_identity(page,'gemini')[0].strip().casefold()==email)
    users=page.locator(g.QUERY)
    source=users.first.locator('img:visible')
    require(source.count()==1)
    mark("source_pixels")
    src_hash=pixels(source.first)
    if isinstance(diagnostic, PreDownloadObservation):
        diagnostic.source_pixels = src_hash
    mark("history")
    if manual:
        require(src_hash==manual)
        candidate=g._manual_source_candidate(page,users,require_generic=False)
        require(candidate and candidate[0]==page._book_source and candidate[1]==url)
        page._book_manual_source_attestation=candidate
    def observed_history():
        # Keep the short, bounded categories for callers; never export the
        # actual prompt/answer or the verbose per-node diagnostic object.
        details = {}
        history = g._history(page, details)
        if diagnostic is not None:
            diagnostic["history_detail"] = {k: details[k] for k in (
                "reason", "query_count", "response_count", "prompt_index",
                "prompt_dom_reason", "response_index", "prior_response_kind") if k in details}
        if history and (len(history[1]) != 3 or len(history[2]) != 3):
            if diagnostic is not None:
                diagnostic["history_detail"]["reason"] = "not_exact_three_turns"
        return history
    history=observed_history()
    require(history and len(history[1])==3 and len(history[2])==3)
    urls=g._result_candidates(page)
    require(len(urls)==1)
    images=g.latest_responses(page).locator('img:visible')
    matches=[im for im in images.all() if im.evaluate('im=>im.currentSrc||im.src')==urls[0]]
    require(len(matches)==1)
    mark("result_pixels")
    # Keep this binding only in the caller's temporary memory. It is not a
    # receipt and must never be logged or persisted. It pins source pixels,
    # all prior turns, and the exact original result during a pre-hover wait.
    binding = (src_hash, digest(json.dumps(history).encode()), urls[0])
    if pending_result_binding:
        require(pending_result_binding.get("binding") == binding)
    try:
        result=pixels(matches[0])
    except CanvasUnreadable:
        mark("result_pixels_tainted")
        raise
    except PixelProofUnavailable as exc:
        mark({"pending_decode": "result_pixels_pending", "invalid_shape": "result_pixels_shape",
              "identity_changed": "result_pixels_identity_changed"}.get(exc.category, "result_pixels"))
        if exc.category == "pending_decode" and pending_result_binding is not None:
            pending_result_binding.setdefault("binding", binding)
        raise
    except Exception:
        # Log only the fixed category, never exception text/URI/content.
        mark("result_pixels_read_failed")
        raise
    mark("pixel_or_history_mismatch")
    require(result!=src_hash and page.url==url and observed_history()==history)
    if email is not None:
        require(visible_identity(page,'gemini')[0].strip().casefold()==email)
    require(page.url==url==page._book_chat)
    return dict(source=src_hash,result=result,history=digest(json.dumps(history).encode())),history[:2],urls[0]

def capture_live(g,page,cfg,home,plan,diagnostic=None):
    if diagnostic is not None:
        diagnostic["phase"] = "canvas"
    require(plan is not None)
    canvas_key(cfg,plan)
    if diagnostic is not None:
        diagnostic["phase"] = "job_or_profile"
    key,_,src,_=live_files(cfg,home,page._book_source,published=False)
    url=page._book_chat
    evidence,_,_=observe(g,page,url,None,None,diagnostic)
    require(not getattr(page,'_book_uri_fallback_used',False))
    require(live_files(cfg,home,src.name,published=False)[0]==key)
    record=dict(version=2,chat=url,image=src.name,
                manual=bool(getattr(page,'_book_manual_source_attestation',None)),**evidence)
    return key,record

def recovery_record(cfg,home,live_key,record):
    # Bind to the configured email only when preparing a later recovery.
    require(live_files(cfg,home,record['image'],published=False)[0]==live_key)
    key,_,_,_=binding(cfg,home,record['image'])
    return dict(record,binding=receipt_key(key,record))

def capture(g,page,cfg,home,plan,diagnostic=None):
    return recovery_record(cfg,home,*capture_live(g,page,cfg,home,plan,diagnostic))

def recover(g,page,cfg,home,download,canvas,progress,index):
    require(canvas is not None)
    canvas_key(cfg,canvas)
    record,email,src,dest=load(cfg,home)
    url=record['chat']
    page.goto(url,wait_until='domcontentloaded',timeout=30000)
    page._book_source=src.name
    page._book_chat=url
    page._book_manual_source_attestation=None
    page._book_saved=None
    page.locator(g.TURN).nth(2).wait_for(state='visible',timeout=20000)
    def verify():
        observed,identity,media=observe(g,page,url,email,record['source'] if record['manual'] else None)
        require(all(observed[k]==record[k] for k in ('source','result','history')))
        require(load(cfg,home)[0]==record)
        return identity,media
    identity,media=verify()
    page._book_saved=identity
    with tempfile.TemporaryDirectory(dir=receipt_store.folder(home)) as folder:
        raw=Path(folder)/'result.raw'
        download(page,raw,media)
        require(verify()==(identity,media))
        final=Path(folder)/dest.name
        canvas.publish(raw,final,src)
        canvas.require_final(final,decode=True)
        def recheck(published):
            key,current,source,target=_bound_files(cfg,home,record['image'],published=published)
            require((current,source,target)==(email,src,dest) and receipt_key(key,record)==record['binding'])
            evidence,turn,asset=observe(g,page,url,email,None)
            require((turn,asset)==(identity,media))
            require(all(evidence[k]==record[k] for k in ('source','result','history')))
        publish(cfg,home,record,src,dest,canvas,final,progress,index,recheck=recheck)


def stage_image(final, temp):
    import shutil
    with final.open('rb') as reader:
        shutil.copyfileobj(reader,temp)
    temp.flush()
    os.fsync(temp.fileno())


def publish(cfg,home,record,src,dest,canvas,final,progress,index,*,recheck=None):
    canvas_key(cfg,canvas)
    expected=digest(final.read_bytes())
    temp=tempfile.NamedTemporaryFile(dir=dest.parent, prefix='.restore-', suffix='.part',
                                     delete=False)
    staged=Path(temp.name)
    try:
        with temp:
            stage_image(final,temp)
        canvas.require_final(staged,decode=True)
        require(digest(staged.read_bytes())==expected)
        require(load(cfg,home)[0]==record)
        # A crash or race after this point requires reconciliation, never a retry.
        if recheck: recheck(False)
        pending=receipt_store.claim(home,record)
        receipt_store.exclusive(staged,dest)
        canvas.require_final(dest,decode=True)
        require(digest(dest.read_bytes())==expected)
        if recheck: recheck(True)
        note='Recovered existing Gemini image; no prompt · '+record['binding'][:16]
        progress(index,src.name,dest.name,'done',note)
        row=read_latest_progress(dest.parent/'progress.csv').get(src.name,{})
        require(row.get('output')==dest.name and row.get('status')=='done' and row.get('note')==note)
        used=pending.with_suffix('.used')
        with used.open('xb') as marker:
            marker.write(b'consumed')
            marker.flush()
            os.fsync(marker.fileno())
        pending.unlink()
    finally:
        staged.unlink(missing_ok=True)

