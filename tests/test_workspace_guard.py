import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop.runtime import make_default_settings, apply_form_settings, write_launch_snapshot
from test_profile_identity_portal_offline import ROOT, ROOT_MENU, SUBMENU, PortalTests as _Portal
from profile_identity import live_workspace
from worker_control import WorkerStopRequested
import run_chatgpt_batch as standard
import run_chatgpt_batch_books34 as books
import workspace_guard as guard


ACCOUNT = dict(id="one", name="Personal", profile_dir="test", verified_profile_dir="test",
               verified_email="sample@example.invalid", verified_workspace="Business",
               verified_workspace_type="Business", expected_workspace="Business")
CFG = dict(chatgpt_accounts=[ACCOUNT], active_chatgpt_account_id="one")


class Settings(unittest.TestCase):
    def test_legacy_snapshot_and_profile_change(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            settings = make_default_settings(path)
            settings["service"] = "chatgpt"
            row = settings["chatgpt_accounts"][0]
            self.assertNotIn("expected_workspace", row)
            payload = dict(workspace_account_id=row["id"], expected_workspace="Business")
            updated = apply_form_settings(settings, payload, path)
            snap = json.loads(write_launch_snapshot(updated, path).read_text(encoding="utf8"))
            self.assertEqual(snap["chatgpt_accounts"][0]["expected_workspace"], "Business")
            self.assertNotIn("verified_workspace", snap["chatgpt_accounts"][0])
            for invalid in (dict(workspace_account_id="other"), dict(expected_workspace="Team"), dict(service="gemini")):
                with self.assertRaises(ValueError):
                    apply_form_settings(settings, {**payload, **invalid}, path)
            for worker in (standard, books):
                self.assertEqual(worker.normalize_chatgpt_accounts([ACCOUNT])[0], ACCOUNT)

    def test_manual_declaration_is_profile_bound_and_not_verification(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            settings = make_default_settings(path)
            row = settings["chatgpt_accounts"][0]
            payload = dict(workspace_account_id=row["id"], expected_workspace="Business",
                           identity_mode="manual", declared_email="Sample@Example.invalid")
            updated = apply_form_settings(settings, payload, path)
            account = updated["chatgpt_accounts"][0]
            self.assertEqual(account["declared_email"], "sample@example.invalid")
            self.assertEqual(account["declared_profile_dir"], row["profile_dir"])
            self.assertEqual(account["declared_workspace"], "Business")
            self.assertNotIn("verified_email", account)
            self.assertTrue(guard.pinned(updated))
            self.assertEqual(standard.normalize_chatgpt_accounts([account])[0], account)
            self.assertEqual(books.normalize_chatgpt_accounts([account])[0], account)
            snapshot = json.loads(write_launch_snapshot(updated, path).read_text(encoding="utf8"))
            self.assertEqual(snapshot["chatgpt_accounts"][0], account)
            for wrong in (dict(workspace_account_id="other"),
                          dict(declared_email="not-an-email"), dict(expected_workspace=""),
                          dict(service="gemini"), dict(identity_mode="unknown")):
                with self.assertRaises(ValueError):
                    apply_form_settings(settings, {**payload, **wrong}, path)
            changed = apply_form_settings(updated, {**payload, "profile_dir": str(path / "other")}, path)
            self.assertNotIn("declared_email", changed["chatgpt_accounts"][0])
            self.assertNotIn("identity_mode", changed["chatgpt_accounts"][0])
            auto = apply_form_settings(updated, {**payload, "identity_mode": "auto", "declared_email": ""}, path)
            self.assertNotIn("declared_email", auto["chatgpt_accounts"][0])
            self.assertTrue(guard.pinned(auto))

    def test_manual_login_keeps_auth_and_security_without_forging_identity(self):
        from profile_identity import inspect_login
        account = dict(id="one", profile_dir="test", expected_workspace="Business",
                       declared_workspace="Business", declared_profile_dir="test",
                       declared_email="sample@example.invalid", identity_mode="manual")
        page = Mock()
        wait = Mock()
        emit = Mock()
        with patch("profile_identity._chatgpt_login_identity") as menu, \
                patch("response_reader.stop_on_unusual_activity") as security:
            ready = Mock(return_value=True)
            self.assertIs(inspect_login(page, "chatgpt", wait, ready, emit, "one", "test",
                                        accounts=[account]), page)
            menu.assert_not_called()
            emit.assert_not_called()
            ready.assert_called_once_with(page, service="chatgpt", timeout=90)
            security.assert_called_once_with(page)
            self.assertIsNone(inspect_login(page, "chatgpt", wait, Mock(return_value=False), emit,
                                            "one", "test", accounts=[account]))
            security.side_effect = WorkerStopRequested("security")
            with self.assertRaises(WorkerStopRequested):
                inspect_login(page, "chatgpt", wait, ready, emit, "one", "test", accounts=[account])
            self.assertIsNone(inspect_login(page, "chatgpt", wait, ready, emit, "one", "test",
                                            accounts=[dict(account, declared_profile_dir="wrong")]))
            menu.assert_not_called()
            emit.assert_not_called()

    def test_unset_no_menu(self):
        page = Mock()
        guard.check(page, {}, "", Mock(), Mock())
        self.assertFalse(page.mock_calls)

    def test_batch_uses_signed_in_profile_without_menu_in_both_workers(self):
        unverified = dict(id="one", profile_dir="test", expected_workspace="Business")
        for worker in (standard, books):
            for account in (unverified, ACCOUNT):
                with self.subTest(worker=worker.__name__, verified=bool(account.get("verified_email"))):
                    self._check_batch(worker, account)

    def _check_batch(self, worker, account):
        cfg = dict(CFG, chatgpt_accounts=[account])
        page = Mock(url="https://chatgpt.com/")
        wait = Mock(side_effect=WorkerStopRequested)
        click = Mock(return_value=True)
        with patch.multiple(worker,
                **({"prepare_send_button":Mock()} if worker is books else {}),
                SERVICE="chatgpt", CFG=cfg, PROFILE_DIR="test", wait_for_continue=wait,
                stop_on_unusual_activity=Mock(), sleep=Mock(), wait_if_cloudflare=Mock(),
                wait_prompt_ready=Mock(return_value=True), safe_click_prompt=Mock(),
                clear_prompt_box=Mock(), fill_prompt_box=Mock(), click_send_button=click,
                verify_prompt_sent=Mock(return_value=True),
                get_prompt_text=Mock(return_value="draft")), patch.object(guard, "check") as check, \
                patch.object(worker.composer, "upload") as upload:
            worker.upload_image(page, "a.jpg", service="chatgpt")
            worker.send_prompt(page,"draft",max_send_attempts=1)
            upload.assert_called_once_with(page, "a.jpg", diagnostic_directory=worker.DOWNLOAD_FOLDER)
            click.assert_called_once_with(page)
            check.assert_not_called()
            wait.assert_not_called()


class WorkspaceDOM(unittest.TestCase):
    setUpClass = classmethod(_Portal.setUpClass.__func__)
    tearDownClass = classmethod(_Portal.tearDownClass.__func__)
    setUp = _Portal.setUp

    def test_selected_only(self):
        self.page.goto("https://chatgpt.com/")
        for menu, expected in [
            (SUBMENU,"Personal"),
            (SUBMENU.replace("Personal account","Business"),"Business"),
            (SUBMENU.replace("Personal account","Acme Business"),""),
            (SUBMENU.replace('checked="false"', 'checked="true"'),""),
            (SUBMENU.replace('checked="true"', 'checked="false"'),""),
            (SUBMENU.replace('checked="true"', 'checked="true" aria-selected="false"'),""),
            (SUBMENU.replace('Personal account','<span data-testid="plan-badge">Business</span>'),""),
        ]:
            self.page.set_content(ROOT+ROOT_MENU+menu)
            self.assertEqual(live_workspace(self.page)[2], expected)
        self.page.set_content(ROOT.replace("account-menu","other")+ROOT_MENU.replace('labelledby="profile"','labelledby="other"')+SUBMENU)
        self.assertEqual(live_workspace(self.page), ("","",""))

    def test_continue_rechecks_no_switch_or_duplicate(self):
        self.page.goto("https://chatgpt.com/")
        self.page.set_content(ROOT+ROOT_MENU+SUBMENU+"""<script>
          window.clicks=0; document.onclick=()=>clicks++;
          document.onkeydown=e=>{if(e.key==='Escape')document.querySelector('button').setAttribute('aria-expanded','false')};
        </script>""")
        def manual(_):
            self.page.locator('[aria-checked=true]').evaluate("el=>el.innerText='Business'")
        wait = Mock(side_effect=manual)
        guard.check(self.page, CFG, "test", wait, Mock(), draft=lambda:"same", expected_text="same")
        wait.assert_called_once()
        self.assertEqual(self.page.evaluate("clicks"),0)

    def test_security_stop_is_preserved(self):
        wait = Mock()
        with self.assertRaisesRegex(WorkerStopRequested, "security"):
            guard.check(self.page, CFG, "test", wait, Mock(side_effect=WorkerStopRequested("security")))
        wait.assert_not_called()

    def test_profile_unknown_or_stale(self):
        self.page.set_content(ROOT+ROOT_MENU+SUBMENU.replace("Personal account","Business"))
        for changes in ({"verified_email":""}, {"verified_profile_dir":"other"}):
            wait = Mock(side_effect=WorkerStopRequested)
            cfg = dict(CFG, chatgpt_accounts=[dict(ACCOUNT, **changes)])
            with self.assertRaises(WorkerStopRequested):
                guard.check(self.page, cfg, "test", wait, Mock())
            wait.assert_called_once()

    def test_session_change_during_hold(self):
        self.page.goto("https://chatgpt.com/")
        self.page.set_content(ROOT+ROOT_MENU+SUBMENU)
        def changed(_):
            self.page.evaluate("history.pushState({}, '', '/c/other')")
            self.page.locator('[aria-checked=true]').evaluate("el=>el.innerText='Business'")
        wait = Mock(side_effect=[None, WorkerStopRequested])
        def resume(msg):
            wait(msg)
            changed(msg)
        with self.assertRaises(WorkerStopRequested):
            guard.check(self.page, CFG, "test", resume, Mock())
        self.assertEqual(wait.call_count, 2)

    def test_wrong_email_never_passes(self):
        self.page.goto("https://chatgpt.com/")
        self.page.set_content(ROOT+ROOT_MENU.replace("sample@", "another@")+SUBMENU.replace("Personal account","Business"))
        wait = Mock(side_effect=WorkerStopRequested)
        with self.assertRaises(WorkerStopRequested):
            guard.check(self.page, CFG, "test", wait, Mock())
        wait.assert_called_once()


del _Portal

