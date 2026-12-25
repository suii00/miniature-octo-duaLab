import http.client
import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import dualab  # noqa: E402

dualab.SETTINGS["tabs"] = ["projects", "papers", "theorems", "open"]


def write_paper(root: Path, slug: str, **fields) -> Path:
    folder = root / "papers" / slug
    (folder / "verify").mkdir(parents=True)
    (folder / "main.pdf").write_bytes(b"%PDF-1.5 test")
    (folder / "main.tex").write_text("\\documentclass{amsart}", encoding="utf-8")
    (folder / "verify" / "check.py").write_text("print(1)\n", encoding="utf-8")
    paper = {"title": "A paper", "abstract": "We prove $x=x$.", "status": "not-yet", "url": None,
             "author": "AI (Test model)", "date": "2026-12-03", "draft": None, "projects": [], "refs": [],
             "note": None, "files": [{"label": "PDF", "path": "main.pdf"}, {"label": "TeX", "path": "main.tex"}],
             "earlier": []}
    paper.update(fields)
    (folder / "paper.json").write_text(json.dumps(paper), encoding="utf-8")
    return folder


class PapersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = dualab.Store(self.root)
        self.store.write_page("HomePage", "## Projects\n\n- [[Games project]]")
        self.store.write_page("Games project", "Lead.\n\n## Pages\n\n- [[Games]]")
        self.store.write_page("Games", "## Open questions\n\n### Question (Sums) {#sums}\n\nWhich sum?\n\n### Question (Other)\n\nOther.")

    def tearDown(self):
        self.tmp.cleanup()

    def test_papers_are_ranked_and_grouped_by_project(self):
        write_paper(self.root, "low", title="Low", projects=["Games project"])
        write_paper(self.root, "high", title="High", status="arxiv", url="https://arxiv.org/abs/0000.00000")
        papers = self.store.papers()
        self.assertEqual([p["slug"] for p in papers], ["high", "low"])
        listing = dualab.papers_view(self.store)
        self.assertIn('<a href="/papers" aria-current="true">Papers</a>', listing)
        self.assertIn('<meta name="robots" content="noindex">', listing)
        self.assertLess(listing.index("arXiv"), listing.index("Draft"))
        self.assertIn('href="https://arxiv.org/abs/0000.00000"', listing)
        self.assertIn('class="project-link" href="/Games+project"', listing)

    def test_a_paper_page_shows_its_files_and_related_pages(self):
        write_paper(self.root, "sums", title="Sums", projects=["Games project"],
                    draft={"author": "AI (Draft model)", "date": "2026-12-02"},
                    refs=[{"page": "games", "anchor": "sums", "why": "answers the question"}],
                    earlier=[{"label": "Night draft", "author": "AI (Draft model)", "date": "2026-12-02",
                              "pdf": "main.pdf", "tex": "main.tex"}])
        status, page = dualab.paper_view(self.store, "sums")
        self.assertEqual(status, 200)
        self.assertIn("<h1>Sums</h1>", page)
        self.assertIn("AI (Test model) · 2026-12-03 · from a draft by AI (Draft model) · 2026-12-02", page)
        self.assertIn('href="/papers/sums/main.pdf"', page)
        self.assertIn('href="/Games#sums"', page)
        self.assertIn('href="/Games+project"', page)
        self.assertIn('href="/papers/sums/verify/check.py"', page)
        self.assertIn("Earlier versions", page)
        self.assertEqual(dualab.paper_view(self.store, "missing")[0], 404)

    def test_pages_list_their_papers_and_mark_the_question(self):
        write_paper(self.root, "sums", title="Sums", projects=["Games project"],
                    refs=[{"page": "Games", "anchor": "sums", "why": ""}])
        _, games = dualab.page_view(self.store, "Games", owner=False)
        self.assertIn("<summary>Papers (1)</summary>", games)
        section = re.search(r'<section class="statement" aria-labelledby="sums">.*?</section>', games, re.S)[0]
        self.assertIn('Paper: <a href="/papers/sums">Sums</a>', section)
        other = re.search(r'<section class="statement" aria-labelledby="question-other">.*?</section>', games, re.S)[0]
        self.assertNotIn("Paper:", other)
        _, project = dualab.page_view(self.store, "Games project", owner=False)
        self.assertIn("<summary>Papers (1)</summary>", project)
        self.assertIn('Paper: <a href="/papers/sums">', dualab.open_problems_view(self.store))

    def test_files_stay_inside_the_paper(self):
        folder = write_paper(self.root, "sums")
        self.assertEqual(self.store.paper_file("sums", "main.pdf"), (folder / "main.pdf").resolve())
        self.assertIsNone(self.store.paper_file("sums", "../../pages/Games.md"))
        self.assertIsNone(self.store.paper_file("sums", "paper.json"))
        self.assertIsNone(self.store.paper_file("../pages", "main.pdf"))


class PaperServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = dualab.Store(Path(self.tmp.name))
        write_paper(Path(self.tmp.name), "sums")
        self.server = dualab.http.server.ThreadingHTTPServer(("127.0.0.1", 0), dualab.make_handler(self.store, "Owner"))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request("GET", path)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res, body

    def test_routes(self):
        res, body = self.get("/papers")
        self.assertEqual(res.status, 200)
        self.assertEqual(res.getheader("X-Robots-Tag"), "noindex")
        self.assertEqual(self.get("/papers/sums")[0].status, 200)
        res, body = self.get("/papers/sums/main.pdf")
        self.assertEqual((res.status, res.getheader("Content-Type"), body), (200, "application/pdf", b"%PDF-1.5 test"))
        self.assertEqual(self.get("/papers/sums/%2e%2e/%2e%2e/approvals.json")[0].status, 404)
        self.assertEqual(self.get("/papers/missing")[0].status, 404)


if __name__ == "__main__":
    unittest.main()
