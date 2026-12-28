"""Read-only Gemini identity in the live document. Never open or switch accounts."""
import json
import re

from profile_identity import EMAIL

# One synchronous observation. No iframe traversal, UI action, or text search
# across the page. Only an explicitly current direct row can supply menu email.
_SNAPSHOT = r"""() => {
  const result = (category, email='') => ({category, email});
  if (location.origin !== 'https://gemini.google.com' || window !== window.top)
    return result('foreign_origin');
  const clean = s => (s||'').trim().replace(/\s+/g,' ');
  const label = el => clean(el.getAttribute('aria-label'));
  const all = (el,s) => Array.from(el.querySelectorAll(s));
  const forbidden = 'main,article,form,user-query,model-response,rich-textarea,[contenteditable=true],'+
    '[role=main],[role=article],[data-test-id=user-query],[data-test-id=model-response]';
  const visible = el => el.isConnected && !el.closest('[hidden],[inert],[aria-hidden=true]') &&
    el.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
    el.getBoundingClientRect().width>0 && el.getBoundingClientRect().height>0;
  const controls = all(document,'a[aria-label],button[aria-label]').filter(
    el => /^(?:Google Account|Tài khoản Google)(?::|$)/i.test(label(el)));
  if (!controls.length) return result('missing');
  if (controls.length!==1) return result('ambiguous');
  const t=controls[0];
  if (!visible(t) || t.closest(forbidden) || t.matches(':disabled,[aria-disabled=true]'))
    return result('hidden_or_untrusted');
  const emails = s => s.match(/[A-Za-z0-9.!#$%&'*+/=?^_~|-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g)||[];
  if (label(t).length>256) return result('invalid_label');
  const declared=emails(label(t));
  if (declared.length>1 || (label(t).match(/@/g)||[]).length!==declared.length ||
      /[*…•]/.test(label(t))) return result('ambiguous_label');
  const expanded=t.getAttribute('aria-expanded');
  const popup=all(document,'[role=menu],[role=dialog]').filter(visible);
  const manageNames=['Quản lý Tài khoản Google của bạn','Manage your Google Account'];
  const manageName = el => manageNames.includes(label(el)||clean(el.innerText));
  if (popup.length>4 || popup.some(m=>m.querySelectorAll('*').length>160 ||
      m.textContent.length>4096)) return result('oversized');
  const hasMenu=popup.some(m=>all(m,'a,button,[role=link]').some(manageName));
  if (expanded!=='true') {
    if (hasMenu || (expanded!==null && expanded!=='false')) return result('unlinked');
    if (!/^(?:Google Account|Tài khoản Google):/i.test(label(t))) return result('label_without_email');
    return declared.length===1 ? result('direct',declared[0]) : result('label_without_email');
  }
  if (!/^\/app\/[a-f0-9]{12,64}$/.test(location.pathname) || location.search || location.hash ||
      !t.closest('nav,header,[role=navigation],[role=banner]') || !t.matches('button,a[role=button]'))
    return result('not_chat_avatar');
  const unique = id => id && /^[a-zA-Z0-9_:.-]{1,128}$/.test(id) &&
      document.querySelectorAll('#'+CSS.escape(id)).length===1;
  const id=t.getAttribute('aria-controls'), type=t.getAttribute('aria-haspopup');
  if (!unique(t.id) || !unique(id) || !['menu','dialog'].includes(type)) return result('unlinked');
  const m=document.getElementById(id);
  if (!visible(m) || m.getAttribute('role')!==type || m.querySelector('[role=menu],[role=dialog]') || m.getAttribute('aria-labelledby')!==t.id ||
      m.closest(forbidden) || m.parentElement.closest('[role=menu],[role=dialog]') ||
      all(document,'[aria-controls]').filter(e=>e.getAttribute('aria-controls').split(/\s+/).includes(id)).length!==1 ||
      popup.filter(menu=>all(menu,'a,button,[role=link]').some(manageName)).length!==1)
    return result('unlinked');
  const actions=all(m,'a,button,[role=link]').filter(manageName);
  if(actions.length!==1) return result('manage_count');
  const a=actions[0];
  if (a.parentElement!==m || !visible(a) || !a.matches('a[href]') ||
      ![null,'link'].includes(a.getAttribute('role')) || a.hasAttribute('download') ||
      a.matches('[aria-disabled=true],[onclick]') || !manageNames.includes(clean(a.innerText)) ||
      label(a) && label(a)!==clean(a.innerText)) return result('manage_control');
  const url=new URL(a.href);
  if(url.origin!=='https://myaccount.google.com' || url.username || url.password ||
      url.search || url.hash || url.pathname!=='/') return result('manage_origin');
  const rows=all(m,'header,[role=menuitemradio],[role=option],[aria-current],[aria-selected],[aria-checked]');
  if(rows.length!==1) return result('row_count');
  const row=rows[0];
  if(row.parentElement!==m || !visible(row) || row.matches('[aria-disabled=true],[aria-selected]') ||
     !(row.matches('header[aria-current=true]:not([role]):not([aria-checked])') ||
       row.matches('[role=menuitemradio][aria-checked=true]:not([aria-current])')))
    return result('no_current_row');
  const fields=all(m,'[itemprop=email]');
  if(fields.length!==1) return result('email_count');
  const field=fields[0];
  if(field.parentElement!==row || !visible(field) || !field.matches('span,bdi') ||
     field.childElementCount || field.hasAttribute('aria-label') || field.hasAttribute('aria-labelledby') ||
     field.hasAttribute('content') || field.hasAttribute('role')) return result('invalid_field');
  const email=field.textContent.trim();
  if (email.length>254 || field.getAttribute('title') ||
      [field,row,m].some(e=>['::before','::after'].some(p=>
        !['none','normal','""'].includes(getComputedStyle(e,p).content)))) return result('invalid_field');
  if (email!==field.innerText.trim() || !email || (m.textContent.match(/@/g)||[]).length!==1 ||
      all(m,'[aria-label],[title],[href]').some(e=>['aria-label','title','href'].some(k=>(e.getAttribute(k)||'').includes('@'))) ||
      (declared.length && declared[0].toLowerCase()!==email.toLowerCase())) return result('conflicting');
  return result('current',email);
}"""


def _snapshot(page):
    try:
        state = page.evaluate(_SNAPSHOT)
        email = state['email'].strip().casefold()
        if state['category'] not in ('direct','current'):
            return '', state['category']
        if (not EMAIL.fullmatch(email) or not re.fullmatch(
                r'[a-z0-9_+%-]+(?:\.[a-z0-9_+%-]+)*@[a-z0-9-]+(?:\.[a-z0-9-]+)+', email)):
            return '', 'masked_or_unknown'
        return email, state['category']
    except Exception:
        return '', 'unreadable'


def visible_identity(page, service):
    return (_snapshot(page)[0], '') if service=='gemini' else ('', '')


_CONTROLS = ','.join(f'{tag}[aria-label^="{label}:" i]'
                     for tag in ('a', 'button') for label in ('Google Account', 'Tài khoản Google'))


def diagnostic(page):
    try:
        controls = page.locator(_CONTROLS).all()
        visible = [item for item in controls if item.is_visible()]
        labels = [item.get_attribute("aria-label", timeout=1000) or "" for item in visible]
        emails = {m.group(0).casefold() for label in labels for m in EMAIL.finditer(label)}
        category = ('missing' if not controls else 'hidden' if not visible else
                    'conflicting' if len(emails) > 1 else 'ambiguous' if len(visible) != 1 else
                    'label_without_email' if not emails else 'single')
        return dict(category=category, controls=len(controls), visible=len(visible), distinct=len(emails))
    except Exception:
        return dict(category='unreadable')


def matches(page, expected):
    observed, category = _snapshot(page)
    if observed and expected and observed == expected:
        return True
    reason = 'account_mismatch' if observed and observed != expected else 'account_unknown'
    info = diagnostic(page)
    info['evidence'] = category
    print('Gemini | live download diagnostic: ' + reason + ' ' + json.dumps(info), flush=True)
    print('Mở ảnh đại diện Google để kiểm tra tài khoản hiện tại trong chat này. '
          'Giữ nguyên tài khoản. Tiếp tục chỉ kiểm tra lại.', flush=True)
    return False
