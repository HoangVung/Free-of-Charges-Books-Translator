"""Replay sanitized upload events on a synthetic page. No external traffic."""
import json
import os
import unittest

from playwright.sync_api import Error, sync_playwright
from upload_stream_observer import WATCH


class TerminalEventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        try:
            cls.browser = pw.chromium.launch(executable_path=os.getenv("BATCH_TEST_BROWSER"))
        except Error as exc:
            if os.getenv("BATCH_TEST_BROWSER"):
                raise
            raise unittest.SkipTest(str(exc))
        cls.addClassCleanup(cls.browser.close)

    def replay(self, events):
        page = self.browser.new_page(service_workers="block")
        self.addCleanup(page.close)
        page.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body="<title>Offline</title>"))
        page.goto("https://fixture.invalid/")
        page.evaluate("""lines => {
            window.state = {count:1};
            window.fetch = () => Promise.resolve(new Response(new ReadableStream({
                start(controller) {
                    const bytes=new TextEncoder().encode(lines);
                    controller.enqueue(bytes.slice(0,19));
                    controller.enqueue(bytes.slice(19));
                    controller.close();
                }
            })));
        }""", "".join("data: "+json.dumps(e)+"\n\n" for e in events))
        page.evaluate("() => (" + WATCH.replace("https://chatgpt.com","https://fixture.invalid") + ")(window.state)")
        page.evaluate("""async () => {
            const r=await fetch('/backend-api/files/process_upload_stream',{method:'POST'});
            await r.text();
        }""")
        page.wait_for_function("window.state.summary('file-test').ended", timeout=3000)
        return page.evaluate("window.state.summary('file-test')")

    @staticmethod
    def event(name, file_id="file-test"):
        return dict(event="file.processing."+name, file_id=file_id, message="not logged")

    def test_completed(self):
        result=self.replay([self.event(x) for x in ("started","file_ready","completed")])
        self.assertTrue(result["terminal"] and result["linked"] and not result["rejected"])
        self.assertNotIn("not logged",str(result))
        self.assertNotIn("file-test",str(result))

    def test_file_ready_without_completion(self):
        self.assertFalse(self.replay([self.event("started"), self.event("file_ready")])["terminal"])

    def test_wrong_id(self):
        self.assertFalse(self.replay([self.event("started"),self.event("completed","file-other")])["linked"])

    def test_rejection(self):
        self.assertTrue(self.replay([self.event("completed"),self.event("failed")])["rejected"])
