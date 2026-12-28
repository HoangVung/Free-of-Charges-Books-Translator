"""Document-only proof for an already decoded, inaccessible Gemini blob preview."""
import base64
import hashlib
import io
import re
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image
from playwright.sync_api import Error

MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 12_000_000
PREVIEW = ('input-area-v2 img, .input-area-container img, file-preview img, '
           '.attachment-container img, uploader-file-preview img')

_ATTACHMENT_IMAGES = r"""(imgs, uri) => {
    // A composer may also contain the current model
    // icon. Ignore only a known decorative icon owned by a distinct control.
    // Unlabelled, hidden, or additional attachment images remain ambiguous.
    if (imgs.length>1 && !imgs.some(i=>i.closest('user-query,[data-test-id="user-query"]'))) {
        imgs=imgs.filter(i=>{
            const button=i.closest('button[aria-label]');
            if(!button || i.closest('file-preview,uploader-file-preview,.attachment-container,[role=listitem]') ||
               !i.matches('img[aria-hidden=true][alt=""]') || (i.currentSrc||i.src)===uri ||
               !(i.currentSrc||i.src).startsWith('https://') || !i.complete ||
               !i.width || !i.height || i.width>32 || i.height>32) return true;
            return !button.matches('[data-test-id="bard-mode-menu-button"]');
        });
    }
    return imgs;
}"""

_COMPARE = r"""async (imgs, {encoded, digest, width, height, expected, uri, original}) => {
    const fail=reason=>({reason});
    if (location.origin!=='https://gemini.google.com') return fail('origin');
    imgs=("""+_ATTACHMENT_IMAGES+""")(imgs,uri);
    if(imgs.length!==1) return fail('preview_count');
    const im=imgs[0];
    function valid() {
        const style=getComputedStyle(im);
        const box=im.getBoundingClientRect();
        return im.isConnected && im.complete && im.naturalWidth===width && im.naturalHeight===height &&
            box.width>=40 && box.height>=40 && style.visibility==='visible' &&
            im.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
            (im.currentSrc||im.src)===uri && uri.startsWith('blob:'+location.origin+'/') &&
            new URL(uri).origin===location.origin && !im.closest('aside,nav,button');
    }
    if(width*height>12000000 || !crypto.subtle) return fail('limits_or_crypto');
    if((im.currentSrc||im.src)!==uri) return fail('uri_changed');
    if(!im.complete || !im.naturalWidth) return fail('not_loaded');
    if(im.naturalWidth!==width || im.naturalHeight!==height) return fail('natural_size_mismatch');
    // Wait for the same decoded element to become opaque during a short
    // attachment transition. Do not switch nodes or weaken visibility checks.
    if(!valid() && im.isConnected && im.getClientRects().length) {
        for(let n=0;n<6&&!valid();n++) await new Promise(r=>setTimeout(r,100));
    }
    if(!valid()) return fail('preview_not_visible_or_changed');
    const alt=im.getAttribute('alt')||'';
    const sha=async b=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',b)),
                                  x=>x.toString(16).padStart(2,'0')).join('');
    async function pixels(source) {
        const canvas=document.createElement('canvas');
        canvas.width=width; canvas.height=height;
        try {
            const ctx=canvas.getContext('2d',{colorSpace:'srgb'});
            ctx.drawImage(source,0,0);
            const data=ctx.getImageData(0,0,width,height).data;
            if(data.byteLength!==width*height*4) throw Error();
            return await sha(data);
        } finally {canvas.width=canvas.height=0;}
    }
    let actual;
    try {actual=await pixels(im);} catch {return fail('canvas_unreadable');}
    if(encoded) {
        const raw=atob(encoded), bytes=new Uint8Array(raw.length);
        for(let i=0;i<raw.length;i++) bytes[i]=raw.charCodeAt(i);
        if(await sha(bytes)!==digest) return fail('local_digest_changed');
        let decoded;
        try {decoded=await createImageBitmap(new Blob([bytes]));}
        catch {return fail('decode_failed');}
        try {
            if(original) {
                if(decoded.width!==original[0] || decoded.height!==original[1]) return fail('decode_dimensions');
                // Explicit, bounded transforms only. Never fit an unknown codec
                // or threshold, or accept visual similarity. Compare ALL RGBA.
                const c=document.createElement('canvas');
                c.width=width;c.height=height;
                try {
                    c.getContext('2d',{colorSpace:'srgb'}).drawImage(decoded,0,0,width,height);
                    expected=await pixels(c);
                    if(actual!==expected) {
                        // Standard canvas JPEG and the tested 0.65 export.
                        for(const quality of [undefined,0.65]) {
                            const b=await new Promise(done=>c.toBlob(done,'image/jpeg',quality));
                            if(!b || b.type!=='image/jpeg') return fail('decode_failed');
                            // Decode via the same HTMLImageElement path as the
                            // preview. ImageBitmap JPEG chroma rounding can differ.
                            const frame=new Image(), url=URL.createObjectURL(b);
                            try {
                                frame.src=url;
                                await frame.decode();
                                if(frame.naturalWidth!==width || frame.naturalHeight!==height) return fail('decode_dimensions');
                                expected=await pixels(frame);
                            } finally {URL.revokeObjectURL(url);}
                            if(actual===expected) break;
                        }
                    }
                } finally {c.width=c.height=0;}
            } else {
                if(decoded.width!==width || decoded.height!==height) return fail('decode_dimensions');
                expected=await pixels(decoded);
            }
        } finally {decoded.close();}
    }
    if(!expected || actual!==expected) return fail('pixel_mismatch');
    if(!valid() || alt!==(im.getAttribute('alt')||'')) return fail('preview_changed');
    return {alt, expected};
}"""


def _match(images, proof, allowed, encoded=None):
    data = images.evaluate_all(_COMPARE, dict(encoded=encoded, digest=proof['local'][1],
        width=proof['width'], height=proof['height'], expected=proof.get('pixels'), uri=proof['uri'],
        original=proof.get('original')))
    if not data or data.get('reason') or not allowed(data['alt'], proof['filename']):
        reason = (data or {}).get('reason','alt_conflict')
        if reason not in {'origin','preview_count','limits_or_crypto','uri_changed','not_loaded',
                          'natural_size_mismatch','preview_not_visible_or_changed','local_digest_changed',
                          'decode_failed','decode_dimensions','canvas_unreadable','pixel_mismatch',
                          'preview_changed','alt_conflict'}:
            reason = 'unknown'
        print('Gemini | source pixel diagnostic: '+reason, flush=True)
        return None
    return data['expected']


def establish(page, source, local, uri, allowed, *, derivative=None):
    try:
        if (not local or not 0 < local[0] <= MAX_BYTES
                or urlparse(page.url).netloc != 'gemini.google.com'
                or urlparse(page.url).scheme != 'https'
                or not re.fullmatch(r'blob:https://gemini\.google\.com/[a-fA-F0-9-]{36}', uri)):
            print('Gemini | source pixel diagnostic: uri_or_local_limits', flush=True)
            return None
        path = Path(source)
        with path.open('rb') as stream:
            data = stream.read(MAX_BYTES+1)
        if (len(data), hashlib.sha256(data).hexdigest()) != local:
            print('Gemini | source pixel diagnostic: local_digest_changed', flush=True)
            return None
        with Image.open(io.BytesIO(data), formats=('JPEG','PNG','WEBP')) as image:
            w,h = image.size
            if not 0 < w*h <= MAX_PIXELS or getattr(image,'n_frames',1)!=1:
                print('Gemini | source pixel diagnostic: dimensions_or_frames', flush=True)
                return None
        proof = dict(uri=uri, filename=path.name, local=local, upload_url=page.url, width=w, height=h)
        if derivative:
            dw,dh=derivative
            if not (40<=dw<w and 40<=dh<h and abs(dw*h-dh*w)<=max(w,h)):
                return None
            proof.update(width=dw,height=dh,original=[w,h],picker=True)
        pixels = _match(page.locator(PREVIEW), proof, allowed, base64.b64encode(data).decode('ascii'))
        if not pixels:
            return None
        return dict(proof, pixels=pixels)
    except (Error, OSError, ValueError, TypeError, SyntaxError, Image.DecompressionBombError):
        print('Gemini | source pixel diagnostic: decoder_or_browser_error', flush=True)
        return None


def establish_derivative(page, source, local, allowed):
    """A picker event alone cannot authorize an arbitrary smaller image."""
    row=page.locator(PREVIEW).evaluate_all("""imgs=>{
        imgs=("""+_ATTACHMENT_IMAGES+""")(imgs,null);
        if(imgs.length!==1 || location.origin!=='https://gemini.google.com') return null;
        const i=imgs[0], uri=i.currentSrc||i.src;
        if(!i.complete || !uri.startsWith('blob:https://gemini.google.com/')) return null;
        return [uri,i.naturalWidth,i.naturalHeight];
    }""")
    if not row:
        return None
    uri,w,h=row
    return establish(page,source,local,uri,allowed,derivative=(w,h))


def matches(images, proof, allowed):
    try:
        return bool(proof.get('pixels') and _match(images, proof, allowed) == proof['pixels'])
    except (Error, ValueError, TypeError, KeyError):
        return False

