import http.client
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import dualab  # noqa: E402
from api.index import make_public_handler, poster_from_env  # noqa: E402

VERCEL = {"VERCEL_GIT_REPO_OWNER": "someone", "VERCEL_GIT_REPO_SLUG": "my-dualab"}


class PublicSiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store = dualab.Store(Path(self.tmp.name))
        store.write_page("HomePage", "[[Games]]")
        store.write_page("Games", "A game. See [[圏論]].")
        store.write_page("圏論", "圏の話。")
        store.add_post("Games", kind="ai", author="Test model", body="An idea.")
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_public_handler(store))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, path, method="GET", body=None):
        c = http.client.HTTPConnection(*self.server.server_address)
        c.request(method, path, body=body, headers={"Host": "localhost", "X-Forwarded-For": "127.0.0.1"})
        r = c.getresponse()
        result = r.status, dict(r.getheaders()), r.read().decode(errors="replace")
        c.close()
        return result

    def test_pages_forum_search_and_assets(self):
        for path in ("/", "/Games", "/theorems", "/projects", "/open-problems", "/papers", "/robots.txt",
                     "/assets/logo.png", "/assets/home.js", "/assets/home.css", "/favicon.ico"):
            with self.subTest(path=path):
                status, headers, _ = self.request(path)
                self.assertEqual(status, 200)
                head = self.request(path, "HEAD")
                self.assertEqual((head[0], head[2], head[1]["Content-Length"]), (200, "", headers["Content-Length"]))
        status, headers, body = self.request("/Games/forum")
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "noindex"))
        self.assertIn("AI (Test model)", body)
        self.assertNotIn("<textarea", body)
        self.assertIn("Games", self.request("/?q=game")[2])
        self.assertEqual(self.request("/site.json")[0], 404)

    def test_a_page_can_have_a_japanese_name(self):
        url = dualab.page_url("圏論")
        self.assertIn(f'href="{url}"', self.request("/Games")[2])
        self.assertIn("圏の話。", self.request(url)[2])
        self.assertIsNone(dualab.clean_name("../圏論"))
        self.assertIsNone(dualab.clean_name("圏" * 80))

    def test_nobody_can_write_through_the_site(self):
        self.assertEqual(self.request("/Games/edit")[0], 403)
        for path in ("/Games/edit", "/Games/approve", "/Games/forum"):
            self.assertEqual(self.request(path, "POST", "body=changed&token=x")[0], 405)
        self.assertEqual(self.request("/mcp/w", "POST", "{}")[0], 503)

    def test_edit_leads_to_github(self):
        self.assertNotIn(">Edit<", self.request("/Games")[2])
        with mock.patch.dict(os.environ, VERCEL):
            self.assertIn(">Edit<", self.request("/Games")[2])
            self.assertEqual(self.request("/games/edit")[1]["Location"],
                             "https://github.com/someone/my-dualab/edit/main/pages/Games.md")
            self.assertEqual(self.request("/New+idea/edit")[1]["Location"],
                             "https://github.com/someone/my-dualab/new/main/pages?filename=New%20idea.md")

    def test_posting_needs_only_the_token_on_vercel(self):
        with mock.patch.dict(os.environ, VERCEL):
            self.assertIsNone(poster_from_env())
            with mock.patch.dict(os.environ, {"DUALAB_GITHUB_TOKEN": "dummy"}):
                self.assertIsNotNone(poster_from_env())

    def test_sitemap_lists_pages_only(self):
        body = self.request("/sitemap.xml")[2]
        self.assertIn(dualab.SITE_URL + "/Games", body)
        self.assertNotIn("/forum", body)


class TemplateTests(unittest.TestCase):
    def test_vercel_settings(self):
        config = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
        self.assertEqual(config["git"]["deploymentEnabled"], {"**": False, "main": True})
        files = config["functions"]["api/index.py"]["includeFiles"]
        self.assertLessEqual(len(files), 256)  # Vercel refuses a longer value
        for name in ("site.json", "ai-rules.md", "pages/**", "forum/**", "assets/**"):
            self.assertIn(name, files)

    def test_every_setting_has_a_default(self):
        settings = dualab.load_settings(Path("/no/such/site.json"))
        self.assertEqual(settings["name"], "My Lab")
        self.assertEqual(settings["url"], "")


if __name__ == "__main__":
    unittest.main()
