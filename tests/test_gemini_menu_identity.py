"""Synthetic controls, mocked origin, intercepted files. No live Google account."""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import gemini_live_identity as identity
import gemini_web as g
import saved_result as s
import run_chatgpt_batch as worker
import test_blob_proof_dom as blob
import test_saved_result_browser as base

MAIL = 'test@example.org'
ANCHOR = '<a href="https://myaccount.google.com/">Quản lý Tài khoản Google của bạn</a>'
ROW = '<header aria-current="true"><span itemprop="email">test@example.org</span></header>'
RADIO = '<div role="menuitemradio" aria-checked="true"><bdi itemprop="email">test@example.org</bdi></div>'
MENU = """
<nav><button id="avatar" aria-label="Tài khoản Google" aria-controls="account"
 aria-expanded="true" aria-haspopup="menu">Avatar</button></nav>
<div role="menu" aria-labelledby="avatar" id="account">
""" + ROW + ANCHOR + """
<button>Thêm tài khoản khác</button><button>Đăng xuất</button></div>"""


# A modal menu blocks the existing download hover guard. Keep this case
# distinct from a nonmodal account panel with an unobstructed image.
PANEL = MENU.replace('aria-haspopup="menu"', 'aria-haspopup="dialog"').replace(
    'role="menu"', 'role="dialog" aria-modal="false"')


class Menu(unittest.TestCase):
    setUpClass = classmethod(base.Browser.setUpClass.__func__)
    fixture = base.Browser.fixture
    enter = blob.Blob.enter

    def start(self):
        blob.Blob.start(self)
        self.p.evaluate('n=>window.observationTurn=n',getattr(self,'open_at',3))
        self.p.evaluate("""html=>{
            send.addEventListener('click',()=>{
                if(sent.length!==window.observationTurn) return;
                document.querySelector('a')?.remove();
                document.body.insertAdjacentHTML('beforeend',html);
            });
            document.addEventListener('click',e=>{
                if (e.target.closest('#account,nav')) window.wrong=true;
            }, true)}""",self.markup)

    def test_account_dialog_during_prompt_stops_dispatch(self):
        self.markup = PANEL
        self.open_at = 1
        with self.assertRaises(g.Paused):
            blob.Blob.worker(self,'force')
        self.assertEqual(self.p.evaluate('sent'),[g._STEPS[0]])
        self.assertFalse(self.f.dest.exists())

    def test_active_menu_blocks_hover_no_retry(self):
        self.markup = MENU
        with self.assertRaises(blob.WorkerStopRequested):
            blob.Blob.worker(self,'force')
        self.assertEqual(self.p.evaluate('sent'),list(g._STEPS))
        self.assertFalse(self.f.dest.exists())
        self.assertFalse(self.p.evaluate("!!window.wrong"))

    def test_live_account_changes_on_click(self):
        self.markup = PANEL
        start = self.start
        def bind_change():
            start()
            self.p.evaluate("""document.addEventListener("click", ev=>{
                if(ev.target.closest('button[aria-label="Download full size"]')){
                    window.clickCount=(window.clickCount||0)+1;
                    document.querySelector('[itemprop=email]').textContent="other@example.org";
                }
            },true)""")
        with patch.object(self,"start",bind_change), self.assertRaises(blob.WorkerStopRequested):
            blob.Blob.worker(self,'force')
        self.assertEqual(self.p.evaluate('sent'),list(g._STEPS))
        self.assertEqual(self.p.evaluate('window.clickCount'),1)
        self.assertFalse(self.f.dest.exists())
        self.assertFalse((self.home/'progress.csv').exists())

    def test_live_account_changes_at_publish(self):
        self.markup = PANEL
        publish=worker._publish_live
        def change(*args):
            report=publish(*args)
            self.p.locator('[itemprop=email]').evaluate("e=>e.textContent='other@example.org'")
            return report
        with patch.object(worker,'_publish_live',change), self.assertRaises(g.Paused):
            blob.Blob.worker(self,'force')
        self.assertEqual(self.p.evaluate('sent'),list(g._STEPS))
        self.canvas.require_final(self.f.dest,decode=True)
        self.assertFalse((self.home/'progress.csv').exists())

    def test_main_linked_panel(self):
        self.markup = PANEL
        blob.Blob.worker(self,'main')
        self.assertFalse(self.p.evaluate("!!window.wrong"))

    def test_force_active_row(self):
        self.markup = PANEL.replace(ROW,RADIO)
        blob.Blob.worker(self,'force')
        self.assertFalse(self.p.evaluate("!!window.wrong"))

    def test_wrong_account_no_download(self):
        self.markup = PANEL.replace(MAIL,'someone@example.org')
        blob.Blob.worker(self,'force',True)

    def test_unlinked_no_download(self):
        self.markup = PANEL.replace('aria-controls="account"','aria-controls="other"')
        blob.Blob.worker(self,'force',True)

    def test_header_and_row(self):
        _,p,*_=self.fixture()
        for html in (MENU, MENU.replace(ROW,RADIO),
                     MENU.replace('Tài khoản Google','Google Account',1).replace(
                         'Quản lý Tài khoản Google của bạn','Manage your Google Account')):
            p.set_content(html)
            self.assertTrue(identity.matches(p,MAIL))
            self.assertEqual(identity.visible_identity(p,'gemini'),(MAIL,''))

    def test_deny_ambiguous_or_not_current(self):
        _,p,*_=self.fixture()
        cases = {
            'foreign_action': MENU.replace('myaccount.google.com','myaccount.google.com.example.org'),
            'redirect': MENU.replace('com/','com/?continue=elsewhere'),
            'action_text': MENU.replace('Quản lý Tài khoản Google của bạn','Manage'),
            'manage_button': MENU.replace(ANCHOR,'<button>Manage your Google Account</button>'),
            'wrong_role': MENU.replace('<a href','<a role="button" href'),
            'hidden_action': MENU.replace('<a href','<a hidden href'),
            'no_link': MENU.replace('aria-controls="account"',''),
            'unlabelled': MENU.replace('aria-labelledby="avatar"',''),
            'unselected': MENU.replace('aria-current="true"',''),
            'other_selected': MENU.replace(ROW, RADIO.replace('"true"','"false"')),
            'extra_account': MENU.replace(ROW, ROW+RADIO.replace(MAIL,'other@example.org')),
            'duplicate_row': MENU.replace(ROW, ROW*2),
            'duplicate_trigger': MENU+MENU,
            'id_collision': MENU+'<div id="account"></div>',
            'alternative': MENU.replace(ROW, ROW+'<span>other@example.org</span>'),
            'display_name': MENU.replace('itemprop="email"','itemprop="name"'),
            'badge': MENU.replace(ROW, '<span>Pro test@example.org</span>'),
            'masked': MENU.replace(MAIL,'te***@example.org'),
            'partial': MENU.replace(MAIL,'t…@example.org'),
            'hidden_field': MENU.replace('<span','<span hidden'),
            'hidden_menu': MENU.replace('role="menu"', 'role="menu" aria-hidden="true"'),
            'transparent': MENU.replace('<header','<header style="opacity:0"'),
            'nested_alternative': MENU.replace(ROW,'<div>'+ROW+'</div>'),
            'unrelated_trigger': MENU.replace('Tài khoản Google','Open menu'),
            'closed': MENU.replace('aria-expanded="true"','aria-expanded="false"'),
            'contradictory': MENU.replace('Tài khoản Google"', 'Tài khoản Google: other@example.org"'),
            'prompt_content': '<model-response>'+MENU+'</model-response>',
            'sidebar_text_only': '<nav>'+MAIL+'</nav>',
        }
        for label, html in cases.items():
            with self.subTest(case=label):
                p.set_content(html)
                out=io.StringIO()
                with redirect_stdout(out):
                    self.assertFalse(identity.matches(p,MAIL))
                    self.assertEqual(identity.visible_identity(p,'gemini'),('',''))
                for secret in ('@','example.org','https://',p.url):
                    self.assertNotIn(secret,out.getvalue())

    def test_not_a_chat(self):
        _,p,*_=self.fixture()
        p.set_content(MENU)
        p.evaluate("history.replaceState({},'', '/app/download?entry_point=sidenav_signed_in_button')")
        self.assertEqual(identity.visible_identity(p,'gemini'),('',''))

    def test_capture_chat_binding(self):
        f,p,h,cfg,canvas=self.fixture()
        p.locator('a').evaluate('(el,html)=>el.outerHTML=html',MENU)
        record=s.capture(g,p,cfg,h,canvas)
        self.assertEqual(record['image'],f.source.name)
        p.locator('[itemprop=email]').evaluate("el=>el.innerText='other@example.org'")
        with self.assertRaises(ValueError):
            s.capture(g,p,cfg,h,canvas)
        self.assertEqual(p.evaluate("sent"),[])

    def test_recovery(self):
        self.recover('normal')

    def test_change_after_download(self):
        self.recover('download')

    def test_change_after_publish(self):
        self.recover('publish')

    def recover(self,change):
        f,p,h,cfg,canvas=self.fixture()
        p.locator('a').evaluate('(el,html)=>el.outerHTML=html',PANEL)
        s.store(h,s.capture(g,p,cfg,h,canvas))
        goto=p.goto
        def refresh(*args,**kwargs):
            goto(*args,**kwargs)
            p.locator('a').evaluate('(el,html)=>el.outerHTML=html',PANEL)
        def swap():
            p.locator('[itemprop=email]').evaluate("el=>el.innerText='other@example.org'")
        def download(*args):
            worker.download_gemini_image(*args)
            if change=='download':
                swap()
        exclusive=s.receipt_store.exclusive
        def publish(*args):
            exclusive(*args)
            if change=='publish':
                swap()
        def restore():
            s.recover(g,p,cfg,h,download,canvas,worker.write_progress,1)
        with patch.object(g,'submit',side_effect=AssertionError('no dispatch')), \
                patch.object(p,'goto',refresh),patch.object(s.receipt_store,'exclusive',publish), \
                patch.object(worker,'PROGRESS_FILE',str(h/'progress.csv')):
            if change=='normal':
                restore()
                self.assertEqual((h/'progress.csv').read_text('utf-8-sig').count(f.dest.name),1)
            else:
                with self.assertRaises(ValueError):
                    restore()
                self.assertFalse((h/'progress.csv').exists())
        self.assertEqual(p.evaluate('sent'),[])
        self.assertEqual(f.dest.exists(),change!='download')
        if f.dest.exists():
            canvas.require_final(f.dest,decode=True)
            self.assertFalse(s.offer(cfg,h))

