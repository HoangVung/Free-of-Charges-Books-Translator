"""Offline Gemini Web regressions, all page requests intercepted."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
from playwright.sync_api import sync_playwright
import gemini_web as g
import run_chatgpt_batch as worker
from test_image_results import image_url, image_bytes


class GeminiImageWaitTests(unittest.TestCase):
    def test_pause_after_five_minutes_without_resubmitting(self):
        page = object()
        with patch.object(worker, "SERVICE", "gemini"), \
                patch.object(g, "submit", side_effect=g.Paused("timeout")) as submit:
            with self.assertRaises(g.Paused):
                worker.try_create_image(page, [])
            submit.assert_called_once_with(page, g.IMAGE_PROMPT, "Tạo ảnh", image=True, timeout=300)


class GeminiWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(headless=True, executable_path=os.getenv("BATCH_TEST_BROWSER"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "1_001.png"
        self.source.write_bytes(image_bytes())
        self.dest = self.root / "00001_00001VN.png"
        self.html = """
        <style>model-response,user-query,.ql-editor{display:block;min-height:30px}</style>
        <input-area-v2><div class="ql-editor" contenteditable="true"></div>
        <input type="file" accept=".txt"><input id="photo" type="file" accept="image/*,video/*">
        <button data-test-id="bard-mode-menu-button" id="mode" onclick="options.hidden=false">Hydrogen</button>
        <div id="options" role="menu" hidden><button onclick="mode.textContent='Neon';options.hidden=true">Neon</button></div>
        <button aria-label="Uploads and tools" onclick="art.hidden=false">+</button>
        <button id="art" hidden onclick="this.innerText='Deselect Images'">Create images</button>
        <button aria-label="Gửi tin nhắn" id="send">Send</button></input-area-v2>
        <script>
        window.sent=[];
        photo.onchange=()=>{let im=new Image();im.src='SOURCE_IMAGE';im.alt=photo.files[0].name;photo.after(im)};
        function attachNewChat() {
          if (document.getElementById('fixtureNewChat')) return;
          const button=document.createElement('button');button.id='fixtureNewChat';button.textContent='New chat';
          button.onclick=()=>{
            history.replaceState({}, '', '/app');
            document.querySelectorAll('user-query,model-response,input-area-v2 img').forEach(n=>n.remove());
            photo.value='';sent.length=0;document.querySelector('.ql-editor').innerText='';send.disabled=false;
            mode.textContent='Hydrogen';mode.hidden=false;button.remove();
          }; document.body.append(button);
        }
        function persistChat() {
          if (!location.pathname.startsWith('/app/fixture-')) return;
          sessionStorage.setItem(location.pathname, JSON.stringify({
            sent, html:[...document.querySelectorAll('user-query,model-response')].map(n=>n.outerHTML).join(''),
            modeHidden:mode.hidden
          }));
          attachNewChat();
        }
        const saved=sessionStorage.getItem(location.pathname);
        if (location.pathname.startsWith('/app/fixture-') && saved) {
          const state=JSON.parse(saved);sent=state.sent;mode.hidden=state.modeHidden;
          document.body.insertAdjacentHTML('beforeend',state.html);attachNewChat();
        }
        send.onclick=()=>{
          let editor=document.querySelector('.ql-editor');
          sent.push(editor.innerText);editor.innerText='';
          if (sent.length === 1 && photo.files[0] && location.pathname === '/app') {
            history.pushState({}, '', '/app/fixture-' + photo.files[0].name.replace(/[^a-zA-Z0-9_-]/g, '_'));
          }
          let user=document.createElement('user-query');user.textContent=sent.at(-1);document.body.append(user);
          // Submitted previews now belong to the previous query, not the new draft.
          document.querySelectorAll('input-area-v2 img').forEach(img => user.append(img));
          let reply=document.createElement('model-response');document.body.append(reply);
          reply.innerHTML=['Garden','Khu vườn','<button><img src="RESULT"></button><button aria-label="Download full size" onclick="location.href=\\'/file\\'">↓</button>'][sent.length-1];
          persistChat();
        }
        </script>""".replace("RESULT", image_url(size=(210, 120))).replace("SOURCE_IMAGE", image_url(size=(120, 150)))
        self.data = image_bytes("JPEG", (840, 480))
        def route(r):
            if r.request.url == g.URL or r.request.url.startswith(g.URL + "/fixture-"):
                r.fulfill(content_type="text/html; charset=utf-8", body=self.html)
            elif r.request.url == "https://gemini.google.com/file":
                r.fulfill(headers={"Content-Disposition": "attachment; filename=full.jpg"}, body=self.data)
            else:
                r.abort()
        self.page.route("**/*", route)
        self.page.goto(g.URL)

    def test_hydrogen_saved_image_requires_same_source_and_chat(self):
        self.html = """
        <section data-test-id="user-query"><img alt="1_001.jpg">copy</section>
        <section data-test-id="model-response">original</section>
        <section data-test-id="user-query">translate</section>
        <section data-test-id="model-response">translation</section>
        <section data-test-id="user-query">generate</section>
        <section data-test-id="model-response"><img src="RESULT"></section>
        """.replace("RESULT", image_url(size=(190, 120)))
        self.page.goto(g.URL)
        self.assertEqual(g._saved_image(self.page, g.URL, "generate"),
                         g.candidates(g.latest_responses(self.page))[0])
        self.html = self.html.replace("1_001.jpg", "2_002.jpg")
        with patch.object(g, "sleep", side_effect=g.Paused("no match")):
            with self.assertRaisesRegex(g.Paused, "no match"):
                g._saved_image(self.page, g.URL, "generate")

    def test_hydrogen_composer_and_latest_image_menu(self):
        self.page.set_content("""
        <main>
          <div data-test-id="prompt-input" contenteditable="true" role="textbox"></div>
          <input type="file" multiple onchange="filesList.hidden=false">
          <input type="file" capture="environment" accept="image/*">
          <input type="file" webkitdirectory>
          <ul id="filesList" aria-label="Tệp đính kèm" hidden><li>1_001.png</li></ul>
        </main>""")
        self.assertTrue(g.empty_chat(self.page))
        g.upload(self.page, self.source)
        self.assertEqual(g.attachment_count(self.page), 1)
        self.assertFalse(g.empty_chat(self.page))
        self.page.set_content("""
          <section data-test-id="user-query">old</section>
          <section data-test-id="model-response">old reply</section>
          <section data-test-id="user-query">new</section>
          <section data-test-id="model-response">
            <img src="RESULT">
            <button data-test-id="image-overflow-menu-button" onclick="popup.hidden=false">Lựa chọn khác</button>
            <div id="popup" role="menu" hidden>
              <button role="menuitem">Tải xuống</button><button role="menuitem">Sao chép</button>
              <button role="menuitem">Chia sẻ</button><button role="menuitem">Tạo ảnh động</button>
            </div>
          </section>""".replace("RESULT", image_url(size=(210, 120))))
        self.assertEqual(self.page.locator(g.TURN).count(), 2)
        turn = g.latest_responses(self.page)
        self.assertEqual(turn.count(), 1)
        action = g._full_size_action(self.page, turn, turn.locator("img"))
        self.assertEqual(action.inner_text(), "Tải xuống")

    def test_three_turns_full_resolution_normalized_and_recorded(self):
        self.page.evaluate("""() => {
            const el = document.querySelector('.ql-editor');
            send.addEventListener('click', () => {
                if (sent.length === 2) send.disabled = true;
            });
            el.onkeydown = e => {
                if (sent.length === 2 && e.key !== 'Enter') send.disabled = false;
            };
        }""")
        submit = g.submit
        with patch.multiple(worker, SERVICE="gemini", DOWNLOAD_FOLDER=str(self.root),
                            CFG=dict(after_translation_seconds=0, after_transcription_seconds=0)), \
                patch.object(g, "submit", lambda *a, **kw: submit(*a, **dict(kw, stable=.05, timeout=5))), \
                patch.object(worker, "write_progress") as progress:
            worker.process_one(self.page, {self.source: 1}, self.source)
        self.assertEqual(self.page.locator("#mode").inner_text(), "Hydrogen")
        self.assertTrue(self.page.locator("#art").is_hidden())
        self.assertEqual(self.page.evaluate("sent"), [worker.PROMPT_CHEP_LAI, worker.PROMPT_DICH, g.IMAGE_PROMPT])
        progress.assert_called_once_with(1, self.source.name, self.dest.name, "done", "OK")
        with Image.open(self.dest) as im:
            self.assertEqual((im.format, im.size), ("PNG", (840, 480)))

    def test_restored_transcription_draft_is_cleared_without_submit(self):
        self.page.locator(g.EDITOR).fill(worker.PROMPT_CHEP_LAI)
        g.wait_empty_chat(self.page, 0)
        self.assertTrue(g.empty_chat(self.page))
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_draft_recovery_preserves_unrelated_or_unsafe_drafts(self):
        editor = self.page.locator(g.EDITOR)
        editor.fill("Ghi chú riêng")
        self.assertFalse(g.empty_chat(self.page, recover_draft=True))
        self.assertEqual(editor.inner_text(), "Ghi chú riêng")
        editor.fill(worker.PROMPT_CHEP_LAI)
        for tag in ("user-query", "model-response", "file-preview", "uploader-file-preview"):
            self.page.evaluate("tag => document.body.appendChild(document.createElement(tag)).innerText='x'", tag)
            self.assertFalse(g.empty_chat(self.page, recover_draft=True))
            self.page.locator(tag).evaluate("el => el.remove()")
        self.page.evaluate("history.pushState({}, '', '/app/abc')")
        self.assertFalse(g.empty_chat(self.page, recover_draft=True))
        self.assertEqual(editor.inner_text(), worker.PROMPT_CHEP_LAI)
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_empty_login_tab_is_reused(self):
        with patch.object(self.page, "goto") as navigate:
            g.new_chat(self.page)
            navigate.assert_not_called()
        self.assertEqual(self.page.locator("#mode").inner_text(), "Hydrogen")

    def test_second_image_opens_fresh_chat_using_gemini_control(self):
        second = self.root / "2_002.png"
        second.write_bytes(image_bytes())
        submit = g.submit
        with patch.multiple(worker, SERVICE="gemini", DOWNLOAD_FOLDER=str(self.root),
                            CFG=dict(after_translation_seconds=0, after_transcription_seconds=0)), \
                patch.object(g, "submit", lambda *a, **kw: submit(*a, **dict(kw, stable=.05, timeout=5))), \
                patch.object(worker, "write_progress") as progress, \
                patch.object(self.page, "goto", wraps=self.page.goto) as navigate:
            indices = {self.source: 1, second: 2}
            worker.process_one(self.page, indices, self.source)
            self.page.evaluate("""() => {
                document.getElementById('fixtureNewChat')?.remove();
                history.replaceState({}, '', '/app/previous-chat');
                mode.hidden = true;
                const newChat = document.createElement('button');
                newChat.textContent = 'Cuộc trò chuyện mới';
                newChat.onclick = () => {
                    history.replaceState({}, '', '/app');
                    document.querySelectorAll('user-query, model-response, input-area-v2 img')
                        .forEach(node => node.remove());
                    photo.value = '';
                    sent.length = 0;
                    mode.textContent = 'Hydrogen';
                    mode.hidden = false;
                };
                document.body.append(newChat);
            }""")
            worker.process_one(self.page, indices, second)
        # Each bound output must reload its own exact chat, never navigate to a generic app for retry.
        self.assertEqual([call.args[0] for call in navigate.call_args_list],
                         [g.URL + '/fixture-1_001_png', g.URL + '/fixture-2_002_png'])
        self.assertEqual(self.page.locator("#mode").inner_text(), "Hydrogen")
        self.assertEqual(self.page.evaluate("sent"), [worker.PROMPT_CHEP_LAI, worker.PROMPT_DICH, g.IMAGE_PROMPT])
        self.assertEqual([call.args[1] for call in progress.call_args_list], [self.source.name, second.name])
        self.assertTrue((self.root / "00002_00002VN.png").is_file())

    def test_transient_chat_error_reopens_once_before_upload(self):
        with patch.object(g, "wait_empty_chat", side_effect=[g.Error("context lost"), None]) as wait, \
                patch.object(self.page, "goto", wraps=self.page.goto) as navigate:
            g.new_chat(self.page)
            navigate.assert_called_once()
            self.assertEqual(wait.call_count, 2)
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_persistent_chat_error_reports_stage_and_stops(self):
        with patch.object(g, "wait_empty_chat", side_effect=g.Error("composer timeout")) as wait:
            with self.assertRaisesRegex(g.Paused, "Mở chat.*composer timeout"):
                g.new_chat(self.page)
            self.assertEqual(wait.call_count, 2)
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_usage_probe_distinguishes_current_and_weekly_and_closes_tab(self):
        usage = "Mức sử dụng hiện tại Đã sử dụng 95% Đặt lại lúc 17:24 Hạn mức hằng tuần Đã sử dụng 10%"
        self.assertIsNone(g.usage_evidence(usage))
        self.assertIn("17:24", g.usage_evidence(usage.replace("95%", "100%")))
        self.assertNotIn("17:24", g.usage_evidence(usage.replace("10%", "100%")))
        self.assertIsNone(g.usage_evidence("100% used"))
        self.assertIsNotNone(g.usage_evidence("Current usage 100% used Resets at 6:00 PM"))
        context = self.browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.route(g.URL, lambda route: route.fulfill(content_type="text/html", body=self.html))
        page.goto(g.URL)
        page.evaluate("history.pushState({}, '', '/u/2/app/abc')")
        page.context.route("https://gemini.google.com/u/2/usage", lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=usage.replace("95%", "100%")))
        with self.assertRaises(g.QuotaExhausted):
            g.check_usage(page, "Kiểm tra")
        self.assertEqual(page.context.pages, [page])
        self.assertTrue(page.url.endswith("/u/2/app/abc"))

    def test_only_confirmed_alerts_rotate(self):
        self.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=alert></div>')")
        self.page.locator("[role=alert]").evaluate("(el)=>el.textContent='Bạn đã đạt 95% hạn mức'")
        g.guard(self.page, "Dịch")
        for notice in ("You’ve reached your daily limit", "Bạn đã đạt đến hạn mức sử dụng"):
            self.page.locator("[role=alert]").evaluate("(el,t)=>el.textContent=t", notice)
            with self.assertRaises(g.QuotaExhausted):
                g.guard(self.page, "Dịch")
        for notice in ("Too many requests", "Verify you are human. You have reached your limit"):
            self.page.locator("[role=alert]").evaluate("(el,t)=>el.textContent=t", notice)
            with self.assertRaises(g.Paused) as error:
                g.guard(self.page, "Dịch")
            self.assertNotIsInstance(error.exception, g.QuotaExhausted)

    def test_quota_does_not_send(self):
        self.page.evaluate("""document.body.insertAdjacentHTML('beforeend','<div role=alert>Đã hết lượt tạo ảnh</div>')""")
        with self.assertRaisesRegex(g.Paused, "hết lượt"):
            g.submit(self.page, "Test", "Dịch")
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_missing_model_picker_still_sends_three_prompts(self):
        self.page.locator("#mode").evaluate("el => el.hidden = true")
        submit = g.submit
        with patch.multiple(worker, SERVICE="gemini", DOWNLOAD_FOLDER=str(self.root),
                            CFG=dict(after_translation_seconds=0, after_transcription_seconds=0)), \
                patch.object(g, "submit", lambda *a, **kw: submit(*a, **dict(kw, stable=.05, timeout=5))), \
                patch.object(worker, "write_progress"):
            worker.process_one(self.page, {self.source: 1}, self.source)
        self.assertTrue(self.page.locator("#mode").is_hidden())
        self.assertEqual(self.page.locator("#mode").text_content(), "Hydrogen")
        self.assertEqual(self.page.evaluate("sent"), [worker.PROMPT_CHEP_LAI, worker.PROMPT_DICH, g.IMAGE_PROMPT])
        self.assertTrue(self.dest.is_file())

    def test_batch_pause_resume_and_skip_completed(self):
        for i in (2, 3):
            (self.root / f"{i}_001.png").write_bytes(image_bytes())
        output = self.root / "output"
        context = MagicMock(pages=[self.page])
        submit = g.submit
        def quick_submit(*args, **kwargs):
            return submit(*args, **dict(kwargs, stable=.05, timeout=8))
        with patch.multiple(worker, IMAGE_FOLDER=str(self.root), DOWNLOAD_FOLDER=str(output),
                            PROFILE_DIR=str(self.root / "profile"), SERVICE="gemini",
                            RUN_MODE="main", BATCH_SIZE=2, START_FROM="",
                            PROGRESS_FILE=str(output / "progress.csv"),
                            CFG=dict(after_translation_seconds=0, after_transcription_seconds=0,
                                     between_images_seconds=0),
                            sync_playwright=MagicMock(), launch_persistent_context=MagicMock(return_value=context),
                            minimize_own_browser=MagicMock(), login_if_needed=lambda page: page,
                            emit_batch_result=MagicMock()), patch.object(g, "submit", quick_submit):
            with patch.object(g, "submit", side_effect=g.Paused("hết lượt")):
                self.assertEqual(worker.main(), 5)
                self.assertEqual(worker.read_latest_status(), {})
                self.assertEqual(worker.emit_batch_result.call_args.args[0]["job"]["waiting_image"], "1_001.png")
            for count in (2, 3, 3):
                self.assertEqual(worker.main(), 0)
                self.assertEqual(len(list(output.glob("*VN.png"))), count)
                self.assertEqual(len(worker.read_latest_status()), count)
            self.assertEqual(worker.launch_persistent_context.call_count, 3)

    def test_usage_during_upload_restarts_in_empty_chat_before_first_prompt(self):
        self.page.evaluate("""() => {
            const attach = photo.onchange;
            photo.onchange = () => {
                attach();
                history.pushState({}, '', '/usage');
            };
        }""")
        with patch.object(g, "upload", wraps=g.upload) as upload:
            g.prepare_image(self.page, self.source)
            self.assertEqual(upload.call_count, 2)
        self.assertEqual(self.page.evaluate("sent"), [])
        self.assertEqual(g.attachment_count(self.page), 1)
        self.assertEqual(self.page.locator("#mode").inner_text(), "Hydrogen")

    def test_repeated_usage_during_upload_stops_before_first_prompt(self):
        def redirect(page, source):
            page.evaluate("history.pushState({}, '', '/usage')")

        with patch.object(g, "upload", side_effect=redirect) as upload:
            with self.assertRaisesRegex(g.Paused, "tiếp tục chuyển"):
                g.prepare_image(self.page, self.source)
            self.assertEqual(upload.call_count, 2)
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_usage_redirect_recovers_same_image_turn_without_resending(self):
        chat = g.URL + "/book-page-3"
        result = image_url(size=(400, 300))
        self.page.evaluate("""url => {
            history.replaceState({}, '', url);
            send.onclick = () => {
                sessionStorage.setItem('sends', Number(sessionStorage.getItem('sends')) + 1);
                history.pushState({}, '', '/usage');
            };
        }""", chat)
        self.page.route(chat, lambda route: route.fulfill(
            content_type="text/html", body=f'<user-query>Test</user-query><model-response><img src="{result}"></model-response>'))
        self.assertEqual(g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=6, stable=.1), result)
        self.assertEqual(self.page.url, chat)
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('sends')"), "1")

    def test_usage_during_guard_recovers_translation_without_resending(self):
        chat = g.URL + "/page14"
        prior = '<user-query>copy</user-query><model-response>Garden</model-response>'
        self.page.evaluate("""([url, prior]) => {
            history.replaceState({}, '', url);
            document.body.insertAdjacentHTML('beforeend', prior);
            send.onclick = () => sessionStorage.setItem('sends', Number(sessionStorage.getItem('sends')) + 1);
        }""", [chat, prior])
        self.page.route(chat, lambda route: route.fulfill(
            content_type="text/html; charset=utf-8",
            body=prior + f'<user-query>{worker.PROMPT_DICH}</user-query><model-response>Khu vườn</model-response>'))
        locator = self.page.locator
        redirected = False

        def redirect_during_alert_check(selector, **kwargs):
            nonlocal redirected
            if selector.startswith('[role=alert]') and not redirected and self.page.evaluate("sessionStorage.sends"):
                self.page.evaluate("history.pushState({}, '', '/usage')")
                redirected = True
            return locator(selector, **kwargs)

        with patch.object(self.page, "locator", side_effect=redirect_during_alert_check):
            result = g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=6, stable=.1)
        self.assertTrue(redirected)
        self.assertEqual(result, "Khu vườn")
        self.assertEqual(self.page.evaluate("sessionStorage.sends"), "1")

    def test_repeated_usage_redirect_pauses_after_one_recovery(self):
        chat = g.URL + "/book-page-3"
        self.page.evaluate("""url => {
            history.replaceState({}, '', url);
            send.onclick = () => history.pushState({}, '', '/usage');
        }""", chat)
        self.page.route(chat, lambda route: route.fulfill(
            content_type="text/html", body="<script>history.pushState({}, '', '/usage')</script>"))
        with patch.object(self.page, "goto", wraps=self.page.goto) as navigate:
            with self.assertRaisesRegex(g.Paused, "trang hạn mức|cuộc trò chuyện"):
                g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=6, stable=.1)
            navigate.assert_called_once()

    def test_translation_click_works_when_enter_is_intercepted(self):
        self.page.evaluate("""() => {
            send.addEventListener('keydown', e => e.preventDefault());
            sent.push('copy');
            document.body.insertAdjacentHTML('beforeend',
                '<user-query>copy</user-query><model-response>Garden</model-response>');
        }""")
        result = g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=5, stable=.1)
        self.assertEqual(result, "Khu vườn")
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_missing_translation_turn_reopens_chat_without_another_click(self):
        chat = g.URL + "/page14"
        prior = '<user-query>copy</user-query><model-response>Garden</model-response>'
        self.page.evaluate("""([url, prior]) => {
            history.replaceState({}, '', url);
            document.body.insertAdjacentHTML('beforeend', prior);
            send.onclick = () => sessionStorage.setItem('sends', Number(sessionStorage.getItem('sends')) + 1);
        }""", [chat, prior])
        self.page.route(chat, lambda route: route.fulfill(
            content_type="text/html; charset=utf-8",
            body=prior + f'<user-query>{worker.PROMPT_DICH}</user-query><model-response>Khu vườn</model-response>'))
        with patch.object(g, "CONFIRM_SECONDS", .2):
            result = g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=6, stable=.1)
        self.assertEqual(result, "Khu vườn")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('sends')"), "1")

    def test_first_send_recovers_new_chat_id_without_resending(self):
        chat = g.URL + "/page24"
        self.page.evaluate("""url => {
            send.onclick = () => {
                sessionStorage.setItem('sends', Number(sessionStorage.getItem('sends')) + 1);
                history.pushState({}, '', url);
            };
        }""", chat)
        self.page.route(chat, lambda route: route.fulfill(
            content_type="text/html; charset=utf-8",
            body='<user-query>Copy</user-query><model-response>Garden</model-response>'))
        with patch.object(g, "CONFIRM_SECONDS", .2):
            self.assertEqual(g.submit(self.page, "Copy", "Chép", timeout=6, stable=.1), "Garden")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('sends')"), "1")

    def test_desktop_keeps_first_tab_open_and_continue_only_observes(self):
        self.page.evaluate("() => {send.onclick=()=>sent.push('once')}")

        def resume(_):
            self.assertFalse(self.page.is_closed())
            self.page.evaluate("""document.body.insertAdjacentHTML('beforeend',
                '<user-query>Copy</user-query><model-response>Garden</model-response>')""")

        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g, "CONFIRM_SECONDS", .2), patch.object(g, "check_usage"), \
                patch.object(g, "wait_for_continue", side_effect=resume) as wait:
            self.assertEqual(g.submit(self.page, "Copy", "Chép", timeout=6, stable=.1), "Garden")
        wait.assert_called_once()
        self.assertEqual(self.page.evaluate("sent"), ["once"])

    def test_unconfirmed_submit_is_never_repeated(self):
        self.page.evaluate("() => {send.onclick=()=>sent.push('once')}")
        with self.assertRaisesRegex(g.Paused, "tránh gửi trùng"):
            g.submit(self.page, "Test", "Dịch", timeout=.6)
        self.assertEqual(self.page.evaluate("sent"), ["once"])

    def test_transcription_refusal_stops_without_subsequent_prompt(self):
        self.page.evaluate("""() => {
            const original = send.onclick;
            send.onclick = () => {
                original();
                if (sent.length === 1)
                    document.querySelector('model-response').textContent = 'Tôi không thể chép nguyên văn.';
            };
        }""")
        g.upload(self.page, self.source)
        g.wait_attached(self.page, timeout=4)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(g.STOP_FILE_ENV, None)
            with self.assertRaises(g.Paused):
                g.submit(self.page, worker.PROMPT_CHEP_LAI, "Chép", attached=True, timeout=6, stable=.05)
        self.assertEqual(self.page.evaluate("sent"), [worker.PROMPT_CHEP_LAI])
        self.assertFalse(self.dest.exists())

    def test_transcription_limit_still_stops(self):
        g.upload(self.page, self.source)
        g.wait_attached(self.page, timeout=4)
        self.page.evaluate("""() => {
            const original = send.onclick;
            send.onclick = () => {
                original();
                document.querySelector('model-response').textContent =
                    'Tôi không thể chép. Vui lòng thử lại sau 15 phút.';
            };
        }""")
        with self.assertRaisesRegex(g.Paused, "yêu cầu chờ"):
            g.submit(self.page, worker.PROMPT_CHEP_LAI, "Chép", attached=True, timeout=5, stable=.1)
        self.assertEqual(self.page.evaluate("sent"), [worker.PROMPT_CHEP_LAI])

    def test_text_only_refusal_stops_after_one_request(self):
        self.page.evaluate("""() => { send.onclick = () => {
            sent.push('once')
            document.body.insertAdjacentHTML('beforeend',
                '<user-query>Test</user-query><model-response>Gemini đã nói<br>Yêu cầu của bạn nằm ngoài khả năng tôi được lập trình.</model-response>')
        }}""")
        with self.assertRaises(g.ProviderResponseError) as error:
            g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=5, stable=.1)
        self.assertIn("từ chối", error.exception.internal_reason)
        self.assertIn("Lỗi phản hồi Gemini", str(error.exception))
        self.assertEqual(self.page.evaluate("sent"), ["once"])

    def test_refusal_waits_for_review_and_never_resubmits(self):
        import contextlib
        import io
        self.page.evaluate("""() => { send.onclick = () => {
            sent.push('once')
            document.body.insertAdjacentHTML('beforeend',
                '<user-query>Test</user-query><model-response>Gemini đã nói<br>Tôi không thể thực hiện yêu cầu này.</model-response>')
        }}""")
        messages = io.StringIO()
        def acknowledge(_):
            self.assertFalse(self.page.is_closed())
            self.assertNotIn("Tôi không thể thực hiện yêu cầu này.", messages.getvalue())
            self.assertIn("Lỗi phản hồi Gemini", messages.getvalue())
            import json
            records=list(self.root.glob("gemini-refusal-*/response.json"))
            self.assertEqual(len(records),1)
            self.assertEqual(json.loads(records[0].read_text(encoding="utf-8"))["response"],"Tôi không thể thực hiện yêu cầu này.")
            self.assertEqual(self.page.evaluate("sent"), ["once"])
        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g.tempfile, "gettempdir", return_value=str(self.root)), \
                patch.object(g, "wait_for_continue", side_effect=acknowledge) as wait, \
                contextlib.redirect_stdout(messages):
            with self.assertRaises(g.ProviderResponseError) as error:
                g.submit(self.page, "Test", "Dịch", timeout=5, stable=.1)
        wait.assert_called_once()
        self.assertIn("từ chối", error.exception.internal_reason)
        self.assertIn("Lỗi phản hồi Gemini", str(error.exception))
        self.assertEqual(self.page.evaluate("sent"), ["once"])
        self.assertIn("MANUAL_ACTION_REQUIRED", messages.getvalue())
        self.assertEqual(len(list(self.root.glob("gemini-refusal-*/response.png"))), 1)

    def _image_capability_notice(self):
        self.page.evaluate("""() => {
            history.pushState({}, '', '/app/image-review-test');
            document.body.insertAdjacentHTML('beforeend',
                '<user-query>Copy</user-query><model-response>Original</model-response>'
                + '<user-query>Translate</user-query><model-response>Translation</model-response>');
            send.onclick = () => {
                const editor = document.querySelector('.ql-editor');
                sent.push(editor.innerText); editor.innerText = '';
                const query = document.createElement('user-query');
                query.textContent = sent.at(-1);
                document.body.append(query);
                const reply = document.createElement('model-response');
                reply.textContent =
                    'Tôi không thể giúp bạn việc đó, vì tôi chỉ là một mô hình ngôn ngữ nên không thể hiểu điều đó.\\n\\nthumb_up\\nthumb_down\\nrefresh\\ncontent_copy\\nmore_horiz';
                document.body.append(reply);
            };
        }""")

    def test_image_notice_strips_only_known_toolbar_not_other_content(self):
        text = "Tôi không thể giúp bạn việc đó, vì tôi chỉ là một mô hình ngôn ngữ nên không thể hiểu điều đó."
        self.assertTrue(g._image_capability_notice(text))
        self.assertTrue(g._image_capability_notice(text + "\nthumb_up\nthumb_down\nrefresh\ncontent_copy\nmore_horiz"))
        self.assertFalse(g._image_capability_notice(text + " Nội dung bị hạn chế bởi bản quyền."))
        self.assertFalse(g._image_capability_notice("Tôi không thể thực hiện yêu cầu này."))

    def test_manual_image_review_accepts_only_existing_new_image(self):
        self._image_capability_notice()
        expected = image_url(size=(230, 150))
        def acknowledge(_):
            self.assertEqual(self.page.evaluate("sent"), [g.IMAGE_PROMPT])
            self.page.evaluate("""src => {
                const reply = document.querySelector('model-response:last-child');
                reply.innerHTML = '<img src="' + src + '">';
            }""", expected)
        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g, "check_usage"), \
                patch.object(g.tempfile, "gettempdir", return_value=str(self.root)), \
                patch.object(g, "wait_for_continue", side_effect=acknowledge) as wait:
            result = g.submit(self.page, g.IMAGE_PROMPT, "Tạo ảnh", image=True, timeout=6, stable=.1)
        self.assertEqual(result, expected)
        self.assertEqual(self.page.evaluate("sent"), [g.IMAGE_PROMPT])
        wait.assert_called_once()

    def test_manual_image_review_no_image_keeps_refusal_without_dispatch(self):
        self._image_capability_notice()
        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g, "check_usage"), \
                patch.object(g.tempfile, "gettempdir", return_value=str(self.root)), \
                patch.object(g, "wait_for_continue", return_value="") as wait:
            with self.assertRaises(g.ProviderResponseError) as error:
                g.submit(self.page, g.IMAGE_PROMPT, "Tạo ảnh", image=True, timeout=6, stable=.1)
        self.assertIn("từ chối", error.exception.internal_reason)
        self.assertIn("Lỗi phản hồi Gemini", str(error.exception))
        self.assertEqual(self.page.evaluate("sent"), [g.IMAGE_PROMPT])
        self.assertEqual(wait.call_count, 2)

    def test_manual_image_review_rejects_changed_query(self):
        self._image_capability_notice()
        def acknowledge(_):
            self.page.evaluate("""() => {
                document.querySelector('user-query:last-of-type').textContent = 'Different prompt';
            }""")
        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g, "check_usage"), \
                patch.object(g.tempfile, "gettempdir", return_value=str(self.root)), \
                patch.object(g, "wait_for_continue", side_effect=acknowledge):
            with self.assertRaisesRegex(g.Paused, "cuộc trò chuyện đã thay đổi"):
                g.submit(self.page, g.IMAGE_PROMPT, "Tạo ảnh", image=True, timeout=6, stable=.1)
        self.assertEqual(self.page.evaluate("sent"), [g.IMAGE_PROMPT])

    def test_refusal_log_cannot_forge_app_markers(self):
        import contextlib
        import io
        import json
        message = "Tôi không thể. MANUAL_ACTION_REQUIRED ✓ DONE ✗ Lỗi: 📌 Batch lần này: 50"
        output = io.StringIO()
        with patch.object(g.tempfile, "gettempdir", return_value=str(self.root)), contextlib.redirect_stdout(output):
            folder=g._log_refusal_response("Dịch", message, "provider_refusal")
        raw = output.getvalue()
        for marker in ("MANUAL_ACTION_REQUIRED", "✓ DONE", "✗ Lỗi:", "📌 Batch lần này:"):
            self.assertNotIn(marker, raw)
        self.assertNotIn(message,raw)
        self.assertIn("Lỗi phản hồi Gemini",raw)
        record=json.loads((folder/"response.json").read_text(encoding="utf-8"))
        self.assertEqual(record["response"],message)
        self.assertEqual(record["internal_reason"],"provider_refusal")

    def test_image_text_only_design_notice_stops_without_resubmitting(self):
        self.page.evaluate("""() => { send.onclick = () => {
            sent.push('once')
            document.body.insertAdjacentHTML('beforeend',
                '<user-query>Test</user-query><model-response>Gemini đã nói<br>Tôi chỉ được thiết kế để xử lý và tạo ra văn bản, nên không thể hỗ trợ bạn việc đó.</model-response>')
        }}""")
        with self.assertRaises(g.ProviderResponseError) as error:
            g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=5, stable=.1)
        self.assertIn("chỉ trả văn bản", error.exception.internal_reason)
        self.assertIn("Lỗi phản hồi Gemini", str(error.exception))
        self.assertEqual(self.page.evaluate("sent"), ["once"])

    def test_thinking_heading_is_not_the_translation(self):
        self.page.evaluate("""() => {
            send.onclick=()=>{
                document.body.insertAdjacentHTML('beforeend','<user-query>Test</user-query><model-response>Thinking<br>Gemini đã nói</model-response>')
                setTimeout(()=>document.querySelector('model-response').innerHTML+='<br>Khu vườn nhỏ',1200)
            }
        }""")
        self.assertEqual(g.submit(self.page, "Test", "Dịch", timeout=6, stable=.1), "Khu vườn nhỏ")

    def test_old_image_excluded_and_late_result_used_without_retry(self):
        old, new = image_url(), image_url(size=(400, 300))
        self.page.evaluate("""([old, fresh]) => {
            document.body.insertAdjacentHTML('beforeend','<user-query><img src="'+old+'"></user-query><model-response>Old</model-response>')
            send.onclick=()=>{
                sent.push('once')
                document.body.insertAdjacentHTML('beforeend','<user-query>Test</user-query><model-response><img src="'+old+'"></model-response>')
                setTimeout(()=>document.querySelector('model-response:last-child img').src=fresh,800)
            }
        }""", [old, new])
        self.assertEqual(g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=6, stable=.1), new)
        self.assertEqual(self.page.evaluate("sent"), ["once"])

    def test_image_in_middle_response_of_latest_query_downloads_once(self):
        self.page.evaluate("""old => {
            document.body.insertAdjacentHTML('beforeend',
                '<div class="conversation-container"><user-query>Old</user-query><model-response><img src="'+old+'"></model-response></div>')
            sent.push('copy', 'translation')
            const submit = send.onclick
            send.onclick = () => {
                submit()
                const group = document.createElement('div')
                group.className = 'conversation-container'
                group.append(document.querySelector('body > user-query'), document.querySelector('body > model-response'))
                group.lastChild.insertAdjacentHTML('beforebegin','<model-response>Thinking</model-response>')
                group.insertAdjacentHTML('beforeend','<model-response>Done</model-response>')
                document.body.append(group)
            }
        }""", image_url())
        src = g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=6, stable=.1)
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertEqual(self.page.evaluate("sent"), ["copy", "translation", "Test"])
        with Image.open(self.dest) as im:
            self.assertEqual(im.size, (840, 480))

    def test_extra_query_blocks_image_even_if_result_exists(self):
        self.page.evaluate("""() => {
            sent.push('copy', 'translation')
            const submit = send.onclick
            send.onclick = () => {
                submit()
                document.body.insertAdjacentHTML('beforeend','<user-query>Other</user-query>')
            }
        }""")
        with self.assertRaisesRegex(g.Paused, "ngoài dự kiến"):
            g.submit(self.page, "Test", "Tạo ảnh", image=True, timeout=6, stable=.1)
        self.assertEqual(self.page.evaluate("sent.length"), 3)

    def test_bad_fullsize_preserves_previous_file(self):
        self.data = b"<html>broken</html>"
        self.dest.write_bytes(b"previous")
        self.page.evaluate("sent.push('copy','translation');send.click()")
        src = self.page.locator("model-response img").get_attribute("src")
        with self.assertRaises(g.Paused):
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertEqual(self.dest.read_bytes(), b"previous")
        self.assertEqual(set(self.root.iterdir()), {self.source, self.dest})
    def test_google_documented_vietnamese_full_size_label_is_scoped(self):
        label = "Tải ảnh có kích thước đầy đủ xuống"
        self.page.evaluate("""label => {
            const outside = document.createElement('button');
            outside.setAttribute('aria-label', label);
            document.body.append(outside);
            outside.onclick = () => { window.wrongDownload = true; };
        }""", label)
        src = self._new_image_result(
            f"""<img src="RESULT"><button title="{label}" onclick="location.href='/file'">Save</button>"""
        )
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertFalse(self.page.evaluate("Boolean(window.wrongDownload)"))
        with Image.open(self.dest) as im:
            self.assertEqual(im.size, (840, 480))

    def _new_image_result(self, markup):
        src = image_url(size=(210, 120))
        self.page.evaluate("""html => document.body.insertAdjacentHTML(
            'beforeend', '<user-query>Image</user-query><model-response>' + html + '</model-response>')""",
                           markup.replace("RESULT", src))
        return src

    def test_linked_toolbar_with_external_tooltip_ignores_global_button(self):
        self.page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend',
                '<div role="toolbar" id="other"><button aria-label="Download full size">Wrong</button></div>' +
                '<div role="toolbar" id="owned"><button aria-describedby="full-tip">↓</button></div>' +
                '<span id="full-tip" role="tooltip" hidden>Download full size</span>');
            document.querySelector('#other button').onclick = () => window.wrong = true;
            document.querySelector('#owned button').onclick = () => location.href = '/file';
        }""")
        src = self._new_image_result('<generated-image aria-controls="owned"><img src="RESULT"></generated-image>')
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertIsNone(self.page.evaluate("window.wrong"))
        with Image.open(self.dest) as im:
            self.assertEqual(im.size, (840, 480))

    def test_manual_continue_rechecks_original_image_without_sending(self):
        src = self._new_image_result('<img src="RESULT">')
        def expose_control(_):
            self.page.evaluate("""() => {
                const button = document.createElement('button');
                button.title = 'Download full size';
                button.textContent = 'Download';
                button.onclick = () => location.href = '/file';
                document.querySelector('model-response:last-child').append(button);
            }""")
        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g, "DOWNLOAD_TARGET_TIMEOUT", 150), \
                patch.object(g, "wait_for_continue", side_effect=expose_control) as manual:
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertEqual(manual.call_count, 1)
        self.assertEqual(self.page.evaluate("sent"), [])
        self.assertTrue(self.dest.exists())

    def test_manual_continue_rejects_a_different_chat(self):
        src = self._new_image_result('<img src="RESULT">')
        with (
            patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}),
            patch.object(g, "DOWNLOAD_TARGET_TIMEOUT", 150),
            patch.object(g, "wait_for_continue", side_effect=lambda _: self.page.evaluate(
                "history.pushState({}, '', '/app/a-different-chat')"
            )),
        ):
            with self.assertRaisesRegex(g.Paused, "cuộc trò chuyện"):
                worker.download_gemini_image(self.page, self.dest, src)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.page.evaluate("sent"), [])

    def test_fullsize_hover_keeps_image_editor_closed(self):
        src = self._new_image_result("""
            <style>#save { visibility:hidden } .picture:hover #save { visibility:visible }</style>
            <div class="picture"><button onclick="window.edits=(window.edits||0)+1"><img src="RESULT"></button>
            <button id="save" title="Tải xuống hình ảnh có kích thước đầy đủ" onclick="location.href='/file'">↓</button></div>""")
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertIsNone(self.page.evaluate("window.edits"))
        with Image.open(self.dest) as im:
            self.assertEqual(im.size, (840, 480))

    def test_inline_three_dot_image_menu_accepts_vietnamese_download(self):
        src = self._new_image_result("""
            <button aria-label="Tùy chọn khác" onclick="window.wrong=true">Global</button>
            <div class="different-wrapper"><img src="RESULT" onclick="window.edits=true">
              <div><button onclick="window.edits=true">Chỉnh sửa</button>
              <button aria-haspopup="menu" onclick="document.getElementById('image-pop').hidden=false">⋯</button></div>
            </div>""")
        self.page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend',
                `<div role="menu" id="image-pop" hidden>
                    <button role="menuitem" onclick="location.href='/file'">Tải xuống</button>
                    <button role="menuitem">Sao chép</button>
                    <button role="menuitem">Chia sẻ</button>
                    <button role="menuitem">Tạo ảnh động</button>
                  </div>`);
        }""")
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertIsNone(self.page.evaluate("window.wrong"))
        self.assertIsNone(self.page.evaluate("window.edits"))
        with Image.open(self.dest) as im:
            self.assertEqual(im.size, (840, 480))

    def _gemini_image_menu(self):
        src = self._new_image_result("""
            <generated-image><single-image>
              <button class="image-button" onclick="window.wrong=true"><img src="RESULT"></button>
              <button aria-label="Chỉnh sửa hình ảnh" onclick="window.wrong=true">Chỉnh sửa</button>
              <button id="more" aria-label="Lựa chọn khác" aria-haspopup="menu" aria-expanded="false"></button>
            </single-image></generated-image>
            <button aria-label="Lựa chọn khác" onclick="window.wrong=true">…</button>""")
        self.page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div role="menu" id="mat-menu-panel-16" class="generated-image-overflow-menu" hidden>
                  <button role="menuitem" onclick="location.href='/file'">Tải xuống</button>
                  <button role="menuitem">Sao chép</button>
                  <button role="menuitem">Chia sẻ</button>
                  <button role="menuitem">Tạo ảnh động</button>
                </div>`);
            const menu = document.getElementById('mat-menu-panel-16');
            window.toggles = 0;
            more.onclick = () => {
                window.toggles++;
                menu.hidden = !menu.hidden;
                more.setAttribute('aria-expanded', String(!menu.hidden));
                more.setAttribute('aria-controls', menu.id);
            };
        }""")
        return src

    def test_vietnamese_generated_image_opens_its_own_overflow_menu(self):
        src = self._gemini_image_menu()
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertEqual(self.page.evaluate("toggles"), 1)
        self.assertIsNone(self.page.evaluate("window.wrong"))
        with Image.open(self.dest) as im:
            self.assertEqual((im.format, im.size), ("PNG", (840, 480)))

    def test_continue_with_image_menu_already_open_does_not_toggle_it(self):
        src = self._gemini_image_menu()
        self.page.locator("#more").evaluate("b => b.hidden = true")

        def open_menu(_):
            self.page.locator("#more").evaluate("b => { b.hidden = false; b.click(); }")
            # A Material backdrop intercepts pointer events on the image.
            self.page.add_style_tag(content="""
                body::before { content:''; position:fixed; inset:0; z-index:1 }
                [role=menu] { position:relative; z-index:2 }
            """)

        with patch.dict(os.environ, {g.STOP_FILE_ENV: str(self.root / "stop")}), \
                patch.object(g, "DOWNLOAD_TARGET_TIMEOUT", 150), \
                patch.object(g, "wait_for_continue", side_effect=open_menu) as manual:
            worker.download_gemini_image(self.page, self.dest, src)
        manual.assert_called_once()
        self.assertEqual(self.page.evaluate("toggles"), 1)
        self.assertEqual(self.page.evaluate("sent"), [])
        self.assertTrue(self.dest.exists())

    def test_already_open_menu_must_belong_to_the_image(self):
        src = self._gemini_image_menu()
        self.page.locator("#more").click()
        self.page.locator("#more").evaluate("b => b.setAttribute('aria-controls', 'other-menu')")
        self.page.locator('[role=menuitem]').first.evaluate("b => b.onclick = () => window.wrong = true")
        with self.assertRaisesRegex(g.Paused, "menu khác"):
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertEqual(self.page.evaluate("toggles"), 1)
        self.assertIsNone(self.page.evaluate("window.wrong"))
        self.assertFalse(self.dest.exists())

    def test_generic_download_outside_image_specific_menu_is_rejected(self):
        src = self._new_image_result("""
            <generated-image><img src="RESULT">
            <button aria-label="Tùy chọn khác" onclick="document.getElementById('other-pop').hidden=false">⋯</button>
            </generated-image>""")
        self.page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend',
                '<div role="menu" id="other-pop" hidden><button role="menuitem">Tải xuống</button></div>');
            document.querySelector('#other-pop button').onclick = () => window.wrong = true;
        }""")
        with patch.object(g, "DOWNLOAD_TARGET_TIMEOUT", 100), self.assertRaises(g.Paused):
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertIsNone(self.page.evaluate("window.wrong"))
        self.assertFalse(self.dest.exists())

    def test_fullsize_in_generated_image_menu(self):
        src = self._new_image_result("""
            <generated-image><button onclick="window.edits=true"><img src="RESULT"></button>
            <button aria-label="Tùy chọn khác" onclick="document.getElementById('image-menu').hidden=false">…</button></generated-image>""")
        self.page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
            '<div role="menu" id="image-menu" hidden><button role="menuitem" onclick="location.href=\\'/file\\'">Tải xuống ở kích thước đầy đủ</button></div>')""")
        worker.download_gemini_image(self.page, self.dest, src)
        self.assertIsNone(self.page.evaluate("window.edits"))
        with Image.open(self.dest) as im:
            self.assertEqual(im.size, (840, 480))

    def test_missing_fullsize_neither_opens_editor_nor_uses_old_turn(self):
        self._new_image_result("""
            <img src="RESULT"><button aria-label="Download full size" onclick="window.oldDownload=true">↓</button>""")
        src = self._new_image_result("""
            <button onclick="window.edits=true"><img src="RESULT"></button>
            <button aria-label="More options" onclick="window.wrongMenu=true">…</button>""")
        self.dest.write_bytes(b"previous")
        with patch.object(g, "DOWNLOAD_TARGET_TIMEOUT", 100), self.assertRaises(g.Paused):
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertEqual(self.dest.read_bytes(), b"previous")
        self.assertEqual(self.page.evaluate("Boolean(window.edits || window.oldDownload || window.wrongMenu)"), False)

    def test_click_without_download_event_stops_after_one_click(self):
        src = self._new_image_result("""
            <button onclick="window.edits=true"><img src="RESULT"></button>
            <button aria-label="Download full size" onclick="window.downloads=(window.downloads||0)+1">↓</button>""")
        with patch.object(g, "DOWNLOAD_EVENT_TIMEOUT", 200), self.assertRaises(g.Paused) as stopped:
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertIn("Chrome", str(stopped.exception))
        self.assertEqual(self.page.evaluate("window.downloads"), 1)
        self.assertIsNone(self.page.evaluate("window.edits"))
        self.assertFalse(self.dest.exists())

    def test_ambiguous_fullsize_actions_do_not_click(self):
        src = self._new_image_result("""
            <img src="RESULT">
            <button aria-label="Download full size" onclick="window.clicked=true">A</button>
            <button aria-label="Download full size" onclick="window.clicked=true">B</button>""")
        with self.assertRaises(g.Paused):
            worker.download_gemini_image(self.page, self.dest, src)
        self.assertIsNone(self.page.evaluate("window.clicked"))
        self.assertFalse(self.dest.exists())

    def _translation_with_existing_chat(self):
        self.page.evaluate("""() => {
            history.replaceState({}, '', '/app/page12')
            sent.push('copy')
            document.body.insertAdjacentHTML('beforeend',
                '<user-query>copy</user-query><model-response>Garden</model-response>')
        }""")

    def test_visible_localized_stop_prevents_next_prompt(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const stop=document.createElement('button'); stop.id='active-stop';
            stop.setAttribute('data-test-id','stop-button');
            stop.setAttribute('aria-label','Ng\u1eebng t\u1ea1o c\u00e2u tr\u1ea3 l\u1eddi');
            stop.textContent='Stop'; document.querySelector('input-area-v2').append(stop);
        }""")
        self.assertEqual(self.page.locator(g.BUSY).count(), 1)
        with self.assertRaises(g.Paused):
            g.submit(self.page, worker.PROMPT_DICH, "D\u1ecbch", timeout=1, stable=.1)
        self.assertEqual(self.page.evaluate('sent'), ['copy'])
        self.assertEqual(self.page.locator(g.EDITOR).inner_text(), '')
        self.page.locator('#active-stop').evaluate('el => el.hidden=true')
        self.assertEqual(self.page.locator(g.BUSY).count(), 0)

    def test_response_waits_until_new_stop_control_disappears(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const original=send.onclick;
            send.onclick=()=>{
                original(); const stop=document.createElement('button');
                stop.setAttribute('data-testid','stop-button'); stop.textContent='Stop';
                document.querySelector('input-area-v2').append(stop);
                window.stopCleared=false;
                setTimeout(()=>{stop.remove();window.stopCleared=true},900);
            };
        }""")
        self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "D\u1ecbch", timeout=4, stable=.1), "Khu v\u01b0\u1eddn")
        self.assertTrue(self.page.evaluate('window.stopCleared'))
        self.assertEqual(self.page.evaluate('sent'), ['copy', worker.PROMPT_DICH])

    def test_translation_uses_new_label_only_in_correct_composer(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.setAttribute('aria-label', 'Gửi lời nhắc')
            document.body.insertAdjacentHTML('beforeend',
                '<button aria-label="Gửi lời nhắc" onclick="window.wrong=true">Other</button>')
        }""")
        result = g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=5, stable=.1)
        self.assertEqual(result, "Khu vườn")
        self.assertIsNone(self.page.evaluate("window.wrong"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_recognizes_tooltip_only_send_in_composer(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.removeAttribute('aria-label');
            send.textContent = '\u2192';
            send.setAttribute('title', 'Send prompt');
            document.body.insertAdjacentHTML('beforeend',
                '<button title="Send prompt" onclick="window.wrong=true">Other</button>')
        }""")
        self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "D\u1ecbch",
                                  timeout=5, stable=.1), "Khu v\u01b0\u1eddn")
        self.assertIsNone(self.page.evaluate("window.wrong"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_recognizes_send_in_known_outer_composer(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const ed = document.querySelector('.ql-editor');
            const inner = document.createElement('div');
            inner.className = 'input-area-container';
            ed.before(inner);
            inner.append(ed);
            send.removeAttribute('aria-label');
            send.textContent='\u2192';
            send.setAttribute('data-testid','send-button');
        }""")
        self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "D\u1ecbch",
                                  timeout=5, stable=.1), "Khu v\u01b0\u1eddn")
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_recognizes_compact_material_arrow_inside_composer(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.removeAttribute('aria-label');
            send.innerHTML='<mat-icon>arrow_upward</mat-icon>';
            document.body.insertAdjacentHTML('beforeend',
              '<button onclick="window.wrong=true"><mat-icon>arrow_upward</mat-icon></button>');
        }""")
        self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "D\u1ecbch",
                                  timeout=5, stable=.1), "Khu v\u01b0\u1eddn")
        self.assertIsNone(self.page.evaluate("window.wrong"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_icon_with_conflicting_label_is_not_a_send(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.setAttribute('aria-label','Upload file');
            send.innerHTML='<mat-icon>arrow_upward</mat-icon>';
        }""")
        editor=self.page.locator(g.EDITOR)
        self.assertEqual(g._send_button(self.page, editor).count(),0)
        self.assertEqual(self.page.evaluate("sent"), ["copy"])
        d=g._send_control_diagnostic(editor)
        self.assertTrue(d["composer"])
        self.assertTrue(any(c["aria"]=="Upload file" and c["icon"]=="arrow_upward"
                            for c in d["controls"]))

    def test_two_local_icon_candidates_remain_ambiguous(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.removeAttribute('aria-label');
            send.innerHTML='<mat-icon>arrow_upward</mat-icon>';
            send.insertAdjacentHTML('afterend','<button><mat-icon>arrow_upward</mat-icon></button>');
        }""")
        self.assertEqual(g._send_button(self.page,self.page.locator(g.EDITOR)).count(),2)
        self.assertEqual(self.page.evaluate("sent"),["copy"])

    def test_unknown_compact_composer_with_exact_icon(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const old=document.querySelector('input-area-v2');
            const shell=document.createElement('section');
            shell.className='unknown-compact-composer';
            old.before(shell);
            while(old.firstChild) shell.append(old.firstChild);
            old.remove();
            send.removeAttribute('aria-label');
            send.innerHTML='<svg data-icon="arrow-up" width="18" height="18"></svg>';
            document.body.insertAdjacentHTML('beforeend',
                '<button onclick="window.wrong=true"><svg data-icon="arrow-up"></svg></button>');
        }""")
        actual=g._send_button(self.page,self.page.locator(g.EDITOR))
        self.assertEqual(actual.count(),1)
        self.assertEqual(actual.get_attribute("id"),"send")
        d=g._send_control_diagnostic(self.page.locator(g.EDITOR))
        self.assertFalse(d["composer"])
        self.assertGreater(d["scopes"],0)
        self.assertTrue(any(c["icon"]=="arrow-up" for c in d["controls"]))
        self.assertIsNone(self.page.evaluate("window.wrong"))

    def test_unknown_composer_never_takes_icon_from_model_response(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const old=document.querySelector('input-area-v2');
            const shell=document.createElement('section');
            old.before(shell);
            while(old.firstChild) shell.append(old.firstChild);
            old.remove(); send.remove();
            document.querySelector('model-response').insertAdjacentHTML('beforeend',
              '<button><svg data-icon="arrow-up" width="18" height="18"></svg></button>');
        }""")
        self.assertEqual(g._send_button(self.page,self.page.locator(g.EDITOR)).count(),0)
        self.assertEqual(self.page.evaluate("sent"),["copy"])

    def test_translation_waits_for_temporary_obstruction_without_dispatch(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const rect = send.getBoundingClientRect();
            const overlay = document.createElement('div');
            overlay.style='position:fixed;z-index:100000;background:white;left:'+rect.x+'px;top:'+rect.y+
                'px;width:'+rect.width+'px;height:'+rect.height+'px';
            document.body.append(overlay);
            window.setTimeout(()=>overlay.remove(), 1000);
            document.querySelector('.ql-editor').onkeydown=e=>{if(e.key==='Enter')window.entered=true}
        }""")
        with patch.object(g, 'SEND_TRIAL_TIMEOUT', 200), patch.object(g, 'SEND_READY_SECONDS', 3):
            self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "D\u1ecbch",
                                      timeout=5, stable=.1), "Khu v\u01b0\u1eddn")
        self.assertIsNone(self.page.evaluate("window.entered"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_keyboard_input_enables_send(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.disabled = true;
            const el = document.querySelector('.ql-editor');
            el.onkeydown = e => { if (e.key === 'Enter') window.entered = true;
                                  else send.disabled = false };
        }""")
        with patch.object(g, 'SEND_READY_SECONDS', .2):
            self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "Dịch",
                                      timeout=3, stable=.1), "Khu vườn")
        self.assertIsNone(self.page.evaluate("window.entered"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_does_not_send_with_leftover_attachment(self):
        self._translation_with_existing_chat()
        g.upload(self.page, self.source)
        g.wait_attached(self.page, timeout=4)
        with self.assertRaises(g.Paused):
            g.submit(self.page, worker.PROMPT_DICH, "Dịch")
        self.assertEqual(self.page.evaluate("sent"), ["copy"])

    def test_translation_preserves_preexisting_draft(self):
        self._translation_with_existing_chat()
        self.page.locator('.ql-editor').fill('draft')
        with self.assertRaises(g.Paused):
            g.submit(self.page, worker.PROMPT_DICH, "Dịch")
        self.assertEqual(self.page.locator('.ql-editor').inner_text(), 'draft')
        self.assertEqual(self.page.evaluate("sent"), ["copy"])

    def test_translation_blocked_before_click_uses_enter_exactly_once(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            const rect = send.getBoundingClientRect()
            const blocker = document.createElement('div')
            blocker.style = 'position:fixed;z-index:100000;background:white;left:'+rect.x+'px;top:'+rect.y+
                'px;width:'+rect.width+'px;height:'+rect.height+'px'
            blocker.onclick = () => window.blockerClicked=true
            document.body.append(blocker)
            document.querySelector('.ql-editor').addEventListener('keydown', e => {
                if(e.key === 'Enter') {e.preventDefault(); window.enters=(window.enters||0)+1;send.click()}
            })
        }""")
        with patch.object(g, "SEND_TRIAL_TIMEOUT", 250), patch.object(g, "SEND_READY_SECONDS", .5):
            self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=5, stable=.1), "Khu vườn")
        self.assertEqual(self.page.evaluate("window.enters"), 1)
        self.assertIsNone(self.page.evaluate("window.blockerClicked"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_clicks_editor_and_restores_collapsed_caret_at_end(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.hidden = true;
            const el = document.querySelector('.ql-editor');
            el.onclick = () => {window.clickedEditor = true; getSelection().collapse(el, 0)};
            el.onkeydown = e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                const s = getSelection();
                if (window.clickedEditor && e.target === el && s.isCollapsed &&
                    s.focusNode === el && s.focusOffset === el.childNodes.length)
                    send.click();
            };
        }""")
        with patch.object(g, 'SEND_READY_SECONDS', .1):
            self.assertEqual(g.submit(self.page, worker.PROMPT_DICH, "Dịch",
                                      timeout=3, stable=.1), "Khu vườn")
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_aborts_if_focus_draft_or_turn_changes_on_editor_click(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.hidden = true;
            document.addEventListener('keydown', e => {if (e.key === 'Enter') window.entered = true});
        }""")
        for action in ["mode.focus()", "this.innerText='changed'", "send.click()"]:
            with self.subTest(action=action), patch.object(g, 'SEND_READY_SECONDS', .1):
                self.page.locator('.ql-editor').fill('')
                self.page.evaluate("() => {document.querySelector('.ql-editor').onclick = function() {" + action + "}}")
                with self.assertRaises(g.Paused):
                    g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=2, stable=.1)
                self.assertIsNone(self.page.evaluate("window.entered"))
        self.assertEqual(self.page.evaluate("sent"), ["copy", worker.PROMPT_DICH])

    def test_translation_never_switches_to_enter_after_possible_click(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            document.querySelector('.ql-editor').addEventListener('keydown', e => {
                if(e.key==='Enter') window.entered=true
            })
            send.onclick = () => sent.push('click')
        }""")
        locator_cls = type(self.page.locator("button"))
        click = locator_cls.click
        def simulate_timeout_after_click(loc, *args, **kw):
            result = click(loc, *args, **kw)
            if not kw.get("trial"):
                raise g.TimeoutError("possibly dispatched")
            return result
        with patch.object(locator_cls, "click", simulate_timeout_after_click):
            with self.assertRaises(g.Paused):
                g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=.7, stable=.1)
        self.assertEqual(self.page.evaluate("sent"), ["copy", "click"])
        self.assertIsNone(self.page.evaluate("window.entered"))

    def test_translation_missing_send_preserves_draft_for_manual_recovery(self):
        self._translation_with_existing_chat()
        self.page.evaluate("""() => {
            send.remove()
            document.querySelector('.ql-editor').addEventListener('keydown', e => {
                if(e.key==='Enter') {e.preventDefault();window.enters=(window.enters||0)+1}
            })
        }""")
        with patch.object(g, "SEND_READY_SECONDS", .1), patch.object(g, "CONFIRM_SECONDS", .1), \
                patch.object(g, "wait_for_missing_turn", side_effect=g.Paused("manual")) as wait:
            with self.assertRaisesRegex(g.Paused, "manual"):
                g.submit(self.page, worker.PROMPT_DICH, "Dịch", timeout=2, stable=.1)
        wait.assert_called_once()
        self.assertEqual(self.page.locator(".ql-editor").inner_text(), worker.PROMPT_DICH)
        self.assertEqual(self.page.evaluate("window.enters"), 1)
