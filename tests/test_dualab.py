import datetime
import http.client
import io
import re
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dualab  # noqa: E402

dualab.SHOW_APPROVALS = True
dualab.SETTINGS["tabs"] = ["projects", "papers", "theorems", "open"]


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = dualab.Store(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_links_are_blue_or_red(self):
        self.store.write_page("topos", "A page.")
        out = dualab.render_markdown("See [[topos]] and [[sheaf|sheaves]].", self.store)
        self.assertIn('<a href="/topos">topos</a>', out)
        self.assertIn('<a href="/sheaf" class="new">sheaves</a>', out)

    def test_links_ignore_case_and_use_plus_for_spaces(self):
        self.store.write_page("Monoidal category", "A page.")
        out = dualab.render_markdown("[[monoidal category]]", self.store)
        self.assertIn('<a href="/monoidal+category">monoidal category</a>', out)

    def test_raw_html_is_escaped(self):
        out = dualab.render_markdown('<script>alert(1)</script> [x](javascript:alert(1))', self.store)
        self.assertNotIn("<script>", out)
        self.assertNotIn('href="javascript', out)

    def test_math_is_left_for_katex(self):
        out = dualab.render_markdown("Let $a_1 * b_2 < c$ hold.", self.store)
        self.assertIn("$a_1 * b_2 &lt; c$", out)
        self.assertNotIn("<em>", out)

    def test_new_page_starts_with_nlab_sections(self):
        page = dualab.edit_view(self.store, "topos", token="t")
        # Pages are written in Japanese (2026-12-09); opening section is 導入 (2026-12-20).
        for section in ("## 導入", "## 定義", "## 例", "## 未解決問題", "## 問い", "## 参考文献"):
            self.assertIn(section, page)
        self.assertNotIn("## 導入", dualab.edit_view(self.store, "HomePage", token="t"))

    def test_setting_notation_blocks_and_block_end_return_to_prose(self):
        md_a = ("## 定義\n### 設定 {#setting}\n圏 $\\mathbf C$ を固定する．\n\n"
                "### 記法 {#notation}\n像を $(x,y)$ と書く．\n\n"
                "### 命題 {#claim}\n[設定](#setting)のもとで成り立つ．\n\n### 証明\n従う．\n\n---\n\n"
                "直観的には，これは両立性を表す地の文である．\n")
        claims_a, claims_b = {}, {}
        out = dualab.render_page(md_a, self.store, name="Game", claims=claims_a)
        self.assertIn('id="setting" class="statement-title">設定 1.1', out)
        self.assertIn('id="notation" class="statement-title">記法 1.2', out)
        self.assertIn('id="claim" class="statement-title">命題 1.3', out)
        self.assertIn('<a href="#setting">設定 1.1</a>のもとで', out)
        self.assertNotIn("<!--block-end-->", out)
        # Prose after --- sits outside section.statement and does not affect claim digest.
        self.assertIn('</section>\n<p>直観的には，これは両立性を表す地の文である．</p>', out)
        md_b = md_a.replace("両立性を表す地の文である．", "積の保存を表す別の地の文である．")
        dualab.render_page(md_b, self.store, name="Game", claims=claims_b)
        self.assertEqual(claims_a["claim"], claims_b["claim"])

    def test_defined_terms_highlighting(self):
        md = (
            "## 定義 {#definition}\n\n"
            "### 定義（partisan game） {#partisan-games}\n\n"
            "**partisan game** とは次の組をいう．\n\n"
            "- データ：集合 $X$．\n"
        )
        out = dualab.render_page(md, self.store, name="PGames")
        self.assertIn('<dfn class="defined-term">partisan game</dfn>', out)
        self.assertNotIn('<dfn class="defined-term">データ</dfn>', out)

    def test_japanese_blocks_are_numbered_and_keep_english_anchors(self):
        md = ("## 性質\n### 定理（Sums） \n和は可換である．\n\n### 証明\n明らか．\n\n"
              "### 例外の扱い\n地の文．\n\n## 問い\n### 問い {#meaning}\n意味は？\n\n## 関連概念\n")
        out = dualab.render_page(md, self.store, name="Game")
        self.assertIn('id="theorem-sums" class="statement-title">定理 1.1（Sums）', out)
        self.assertIn('class="statement-title proof">証明', out)
        self.assertIn('id="例外の扱い">例外の扱い', out)  # not an Example block
        self.assertIn('id="meaning" class="statement-title">問い 2.1', out)
        self.assertIn('☆', out)
        self.assertNotIn('参考文献', out)  # an empty section stays hidden
        self.assertNotIn("References", out)

    def test_reference_follows_a_block_whose_kind_changed(self):
        md = "## 定義\n### 記法（和） {#setting}\n和を $+$ と書く．\n\n### 命題 {#sum}\n[設定 3.2](#setting) のもとで成り立つ．\n"
        self.assertIn('<a href="#setting">記法 1.1</a>', dualab.render_page(md, self.store, name="Game"))

    def test_page_language(self):
        self.assertEqual(dualab.page_lang("## Idea\nA thing.\n\n## References\n- [ライツアウト](x)"), "en")
        self.assertEqual(dualab.page_lang("## アイデア\nある概念．"), "ja")

    def test_translation_records_its_source(self):
        self.store.write_page("Game", "## アイデア\nゲームの圏．")
        self.assertEqual(dualab.translation_status(self.store), [("Game", "missing")])
        source = dualab.file_digest(self.store.pages / "Game.md")
        (self.root / "translations" / "en").mkdir(parents=True)
        (self.root / "translations" / "en" / "Game.md").write_text(
            f"translated-from: {source}\n\n## Idea\nThe category of games.", encoding="utf-8")
        self.assertEqual(self.store.translation("game"), ("## Idea\nThe category of games.", True))
        self.assertEqual(dualab.translation_status(self.store), [])
        self.store.write_page("Game", "## アイデア\nゲームの圏を調べる．")
        self.assertFalse(self.store.translation("Game")[1])
        self.assertEqual(dualab.translation_status(self.store), [("Game", "outdated")])

    def test_empty_sections_are_hidden(self):
        md = "## Idea\nA thing.\n\n## Definition\n\n\n## Open problems\n### Easy\n\n### Hard\nIs it?\n\n## References\n"
        out = dualab.render_markdown(md, self.store)
        self.assertIn("<h2>Idea</h2>", out)
        self.assertIn("<h2>Open problems</h2>\n<h3>Hard</h3>", out)
        for hidden in ("Definition", "Easy", "References"):
            self.assertNotIn(hidden, out)

    def test_page_and_forum_navigation_keeps_the_same_subject(self):
        name = "game value"
        views = {
            "page": dualab.page_view(self.store, name, owner=True)[1],
            "forum": dualab.forum_view(self.store, name, owner=True, token="t"),
            "edit": dualab.edit_view(self.store, name, token="t"),
        }
        for view, page in views.items():
            with self.subTest(view=view):
                self.assertIn(f'<body data-view="{view}">', page)
                self.assertIn('<nav class="page-tabs" aria-label="Page views">', page)
                # The page's own views sit under its title, not in the site-wide bar.
                self.assertLess(page.index("<h1>"), page.index('class="page-tabs"'))
                self.assertIn('<a href="/" aria-current="true">Pages</a>', page)
                for suffix in ("", "forum", "edit"):
                    active = ' aria-current="page"' if (suffix or "page") == view else ''
                    self.assertIn(f'<a href="{dualab.page_url(name, suffix)}"{active}>', page)
                self.assertEqual(len(re.findall(r'<a [^>]*aria-current="page"', page)), 1)
        public_page = dualab.page_view(self.store, name, owner=False)[1]
        self.assertNotIn('href="/game+value/edit"', public_page)

    def test_page_contents_and_final_sections(self):
        md = "## References\nA source.\n\n## Idea\nAn idea.\n\n### Example\nAn example.\n\n## Related concepts\n[[sheaf]]"
        out = dualab.render_page(md, self.store)
        content = out.split("</nav>", 1)[1]
        self.assertLess(content.index('id="idea"'), content.index('id="related-concepts"'))
        self.assertLess(content.index('id="related-concepts"'), content.index('id="references"'))
        for slug in ("idea", "example", "related-concepts", "references"):
            self.assertIn(f'href="#{slug}"', out)
        self.assertIn('href="/sheaf"', out)
        self.assertIn("A source.", out)
        self.assertIn('<section class="page-section" aria-labelledby="idea">', out)
        self.assertEqual(out.count('<section '), out.count('</section>'))

    def test_page_contents_has_unique_anchors_and_hides_empty_endings(self):
        out = dualab.render_page("## Idea\nOne.\n\n## Idea\nTwo.", self.store)
        self.assertIn('id="idea-2"', out)
        self.assertIn('href="#idea-2"', out)
        self.assertNotIn('id="related-concepts"', out)
        self.assertNotIn('id="references"', out)
        self.assertNotIn('aria-label="Contents"', dualab.forum_view(self.store, "topos", False, "t"))

    def test_search_finds_titles_and_page_text_but_not_forum_posts(self):
        self.store.write_page("Coalgebra", "A structure.")
        self.store.write_page("Game", "A coalgebra example.")
        self.store.add_post("Unpublished", kind="ai", author="Test", body="coalgebra")
        self.assertEqual(self.store.search("COALGEBRA"), ["Coalgebra", "Game"])
        self.assertEqual(self.store.search("missing"), [])
        page = dualab.page_view(self.store, dualab.HOME, True, query='"><script>')[1]
        self.assertIn('aria-label="Search pages"', page)
        self.assertIn('value="&quot;&gt;&lt;script&gt;"', page)
        self.assertIn('No pages found.', page)

    def test_explicit_statement_ids_survive_reordering(self):
        statement = "### Theorem {#important-result}\nA result.\n\n### Proof {#its-proof}\nA proof."
        first = dualab.render_page("## Results\n" + statement, self.store)
        moved = dualab.render_page("## Background\nText.\n\n## Results\n" + statement, self.store)
        self.assertIn('Theorem 1.1', first)
        self.assertIn('Theorem 2.1', moved)
        for out in (first, moved):
            self.assertIn('id="important-result"', out)
            self.assertIn('href="#important-result"', out)
            self.assertIn('class="statement-title proof">Proof', out)
            self.assertNotIn('Proof 1.', out)
            self.assertNotIn('Proof 2.', out)
            self.assertEqual(out.count('<section '), out.count('</section>'))

    def test_statement_types_share_numbering_and_reset_per_section(self):
        out = dualab.render_page("## First\n### Definition\nD.\n### Proposition\nP.\n### Lemma\nL.\n## Second\n### Theorem\nT.", self.store)
        for title in ('Definition 1.1', 'Proposition 1.2', 'Lemma 1.3', 'Theorem 2.1'):
            self.assertIn(title, out)
        self.assertIn('<details class="contents" open>', out)
        contents = out.split('</nav>', 1)[0]
        self.assertIn('1. First', contents)
        self.assertIn('2. Second', contents)
        self.assertNotIn('Definition 1.1', contents)
        self.assertNotIn('Theorem 2.1', contents)

    def test_fold_closes_a_chain_of_lemmas_until_the_next_subsection(self):
        md = ("## Results\n### Theorem {#main}\nUses the [lemma](#aux).\n### Proof\nBy the lemma.\n"
              "### Proving the theorem {.fold}\nThe lemmas.\n### Lemma {#aux}\nAux.\n### Proof\nShort.\n"
              "### Afterwards\nVisible.\n### Example {#ex}\nAn example.")
        out = dualab.render_page(md, self.store)
        start = out.index('<details class="fold">')
        end = out.index('</details>', start)
        fold = out[start:end]
        self.assertIn('<summary><h3 id="proving-the-theorem" class="fold-title">Proving the theorem', fold)
        self.assertIn('id="aux"', fold)
        self.assertIn('Lemma 1.2', fold)
        self.assertNotIn('Visible.', fold)
        self.assertNotIn('An example.', fold)
        self.assertNotIn('<details class="fold" open', out)
        self.assertNotIn('{.fold}', out)
        self.assertNotIn('By the lemma.', fold)

    def test_fold_keeps_approval_digests(self):
        plain = "## Results\n### Chain\nText.\n### Lemma {#aux}\nAux.\n### Proof\nShort."
        folded = plain.replace("### Chain", "### Chain {.fold}")
        a, b = {}, {}
        dualab.render_page(plain, self.store, claims=a)
        dualab.render_page(folded, self.store, claims=b)
        self.assertEqual(a, b)

    def test_style_has_no_control_characters(self):
        # A CSS escape such as "\\25B8" in a Python string became a control character.
        self.assertFalse([c for c in dualab.STYLE if ord(c) < 32 and c not in "\n\t"])

    def test_heading_ids_may_start_with_a_digit(self):
        out = dualab.render_page("## R\n### Definition (10-adic numbers) {#10-adic-numbers}\nText.", self.store)
        self.assertIn('id="10-adic-numbers"', out)
        self.assertNotIn("{#10-adic-numbers}", out)

    def test_fold_with_id(self):
        out = dualab.render_page("## R\n### Chain {#chain .fold}\nText.", self.store)
        self.assertIn('<details class="fold"><summary><h3 id="chain" class="fold-title">Chain', out)

    def test_proof_is_visible_without_hiding_next_statement(self):
        out = dualab.render_page("## Results\n### Theorem\nA result.\n### Proof {#proof}\nProof text.\n### Proposition\nNext result.", self.store)
        start = out.index('<section class="statement proof"')
        end = out.index('</section>', start)
        proof = out[start:end]
        self.assertNotIn('<summary>', proof)
        self.assertIn('<h3 id="proof"', proof)
        self.assertNotIn('<details class="statement proof"', out)
        self.assertIn('Proof text.', proof)
        self.assertNotIn('Next result.', proof)
        self.assertIn('Proposition 1.2', out[end:])
        self.assertIn('href="#proof"', out)

    def test_approval_survives_numbering_but_not_claim_or_proof_changes(self):
        md = '## Results\n### Proposition {#result}\nA result.\n### Proof\nA proof.'
        self.store.write_page('Test', md)
        claims = {}
        dualab.render_page(md, self.store, claims=claims)
        digest = claims['result']
        self.store.toggle_approval('Test', 'result', digest)
        reopened = dualab.Store(self.root)
        self.assertEqual(reopened.approved_claims('test')['result'], digest)
        moved = '## Background\nText.\n' + md
        moved_claims = {}
        dualab.render_page(moved, self.store, claims=moved_claims)
        self.assertEqual(moved_claims['result'], digest)
        for changed in (md.replace('A result.', 'Another result.'), md.replace('A proof.', 'Another proof.')):
            self.store.write_page('Test', changed)
            page = dualab.page_view(self.store, 'Test', True, token='test')[1]
            self.assertIn('aria-pressed="false"', page)
            with self.assertRaises(ValueError):
                self.store.toggle_approval('Test', 'result', digest)
        self.store.write_page('Test', md)
        self.store.toggle_approval('Test', 'result', digest)
        self.assertNotIn('result', self.store.approved_claims('Test'))

    def test_approval_survives_new_link_targets_and_later_headings(self):
        md = ('## Results\n### Proposition {#result}\nEvery [[Quotient topos|quotient]] is fine.\n'
              '### Proof\nBy [[Prequotient]].\n## References\n- A paper.')
        self.store.write_page('Test', md)
        claims = {}
        dualab.render_page(md, self.store, claims=claims)
        self.store.toggle_approval('Test', 'result', claims['result'])
        self.store.write_page('Quotient topos', 'A page.')
        self.store.write_page('Prequotient', 'A page.')
        later = md.replace('## References', '### Remark\nMore.\n## Examples\nAn example.\n## References')
        self.store.write_page('Test', later)
        page = dualab.page_view(self.store, 'Test', True, token='test')[1]
        self.assertIn('<a href="/Quotient+topos">quotient</a>', page)
        self.assertRegex(page, r'class="approval"[^>]*aria-pressed="true"[^>]*>★')
        changed = later.replace('is fine.', 'is very fine.')
        self.store.write_page('Test', changed)
        page = dualab.page_view(self.store, 'Test', True, token='test')[1]
        self.assertIn('aria-pressed="false"', page)

    def test_digest_ignores_headings_inside_code(self):
        md = '## Results\n### Proposition {#result}\nA result.\n```\n### Proof\n```\n### Proof\nA proof.'
        claims = {}
        dualab.render_page(md, self.store, claims=claims)
        claims2 = {}
        dualab.render_page(md.replace('A proof.', 'B proof.'), self.store, claims=claims2)
        self.assertNotEqual(claims['result'], claims2['result'])


    def test_internal_external_and_unsafe_links(self):
        out = dualab.render_inline('[Local](#game) [Home](/) [Source](https://example.org/) [Unsafe](//evil.example/)', self.store)
        self.assertIn('<a href="#game">Local</a>', out)
        self.assertIn('<a href="/">Home</a>', out)
        self.assertIn('<a href="https://example.org/" class="external"', out)
        self.assertNotIn('href="//evil.example', out)

    def test_forum_link_is_an_icon(self):
        out = dualab.render_inline('Proved. [forum](/Dual+topos/forum) [forum](/Dual+topos/forum#p3)', self.store)
        self.assertEqual(out.count('class="forum-link"'), 2)
        self.assertIn('href="/Dual+topos/forum#p3"', out)
        self.assertIn('aria-label="Forum"', out)
        self.assertNotIn('>forum<', out)
        # Other words and other targets stay ordinary links.
        out = dualab.render_inline('[the forum](/Dual+topos/forum) [forum](https://example.org/forum)', self.store)
        self.assertNotIn('forum-link', out)

    def test_ai_post_needs_model_name(self):
        with self.assertRaises(ValueError):
            self.store.add_post("topos", kind="ai", author="  ", body="Hello.")

    def test_ai_post_shows_model_and_date(self):
        when = datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.timezone.utc)
        self.store.add_post("topos", kind="ai", author="Claude Opus 5.5", body="Hello.", now=when)
        page = dualab.forum_view(self.store, "topos", owner=False, token="t")
        self.assertIn("AI (Claude Opus 5.5) · 2026-11-01", page)
        self.assertIn('<meta name="robots" content="noindex">', page)

    def test_forum_threads_group_posts_and_keep_trash_last(self):
        for body, thread in [("Old.", ""), ("A.", "Shapes"), ("B.", "Cup products"), ("C.", "shapes")]:
            self.store.add_post("topos", kind="ai", author="M", body=body, thread=thread)
        self.store.set_thread("topos", [0], "trash")
        posts = self.store.posts("topos")
        self.assertEqual([p.get("thread", "") for p in posts], ["Trash", "Shapes", "Cup products", "shapes"])
        self.assertEqual([p["body"] for p in posts], ["Old.", "A.", "B.", "C."])
        groups = dualab.forum_threads(posts)
        self.assertEqual([(t, [i for i, _ in ps]) for t, ps in groups],
                         [("Shapes", [1, 3]), ("Cup products", [2]), ("Trash", [0])])
        page = dualab.forum_view(self.store, "topos", owner=False, token="t")
        self.assertLess(page.index("Shapes"), page.index("Cup products"))
        self.assertLess(page.index("Cup products"), page.index('class="thread trash"'))
        self.assertIn('id="p0"', page)
        self.store.set_thread("topos", [0], "")
        self.assertNotIn("thread", self.store.posts("topos")[0])
        with self.assertRaises(ValueError):
            self.store.set_thread("topos", [9], "Shapes")

    def test_forum_without_threads_looks_as_before(self):
        self.store.add_post("topos", kind="ai", author="M", body="Hello.")
        page = dualab.forum_view(self.store, "topos", owner=False, token="t")
        self.assertNotIn("<details", page)
        self.assertNotIn("thread", self.store.posts("topos")[0])

    def test_thread_command_moves_posts(self):
        self.store.add_post("topos", kind="ai", author="M", body="Hello.")
        with redirect_stdout(io.StringIO()):
            dualab.main(["--data", str(self.root), "thread", "topos", "--to", "Trash", "0"])
        self.assertEqual(self.store.posts("topos")[0]["thread"], "Trash")

    def test_post_command_writes_only_the_forum(self):
        stdin = sys.stdin
        try:
            sys.stdin = io.StringIO("Hello from the AI side.")
            with redirect_stdout(io.StringIO()):
                dualab.main(["--data", str(self.root), "post", "topos", "--model", "Claude Opus 5.5"])
        finally:
            sys.stdin = stdin
        self.assertFalse((self.root / "pages").exists())
        self.assertEqual(self.store.posts("topos")[0]["author"], "Claude Opus 5.5")

    def test_post_command_refuses_missing_model(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                open("/dev/null", "w") as devnull:
            stderr, sys.stderr = sys.stderr, devnull
            try:
                dualab.main(["--data", str(self.root), "post", "topos"])
            finally:
                sys.stderr = stderr


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = dualab.Store(Path(self.tmp.name))
        handler = dualab.make_handler(self.store, "Ryuya Hora")
        self.server = dualab.http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=body, headers=headers)
        res = conn.getresponse()
        text = res.read().decode("utf-8")
        conn.close()
        return res, text

    def token(self, path):
        _, text = self.request("GET", path)
        return re.search(r'name="token" value="([^"]+)"', text).group(1)

    def test_open_problems_and_questions_are_collected(self):
        self.store.write_page('Game', '## Open problems\n### Problem (Sums) {#sums}\nClassify [sums](#sum).\n\n'
                              '## Open questions\n### Question {#meaning}\nWhat does it mean?')
        self.store.write_page('Other', '## Idea\nNo open items.')
        _, page = self.request('GET', '/Game')
        self.assertIn('Problem 1.1', page)
        self.assertIn('Question 2.1', page)
        res, text = self.request('GET', dualab.OPEN_PATH)
        self.assertEqual(res.status, 200)
        problems, questions = text.split('<h2>Open questions</h2>')
        self.assertIn('href="/Game#sums"', problems)
        self.assertIn('Classify <a href="/Game#sum">sums</a>.', problems)
        self.assertIn('href="/Game#meaning"', questions)
        self.assertNotIn('Other', text.split('<main>')[1])
        self.assertIn(f'href="{dualab.OPEN_PATH}"', page)
        self.assertIn(f'<a href="{dualab.OPEN_PATH}" aria-current="true">Open problems</a>', text)
        self.assertNotIn('class="page-tabs"', text)

    def test_fact_is_numbered_without_approval(self):
        md = '## Results\n### Fact (Known) {#known}\nA cited fact.\n### Proposition {#new}\nA result.'
        claims = {}
        out = dualab.render_page(md, self.store, name='Test', token='test-token', claims=claims)
        self.assertIn('Fact 1.1 (Known)', out)
        self.assertIn('Proposition 1.2', out)
        self.assertNotIn('known', claims)
        self.assertIn('new', claims)
        fact = out.split('<section class="statement" aria-labelledby="known">')[1].split('</section>')[0]
        self.assertNotIn('class="approval"', fact)

    def test_theorem_collection_links_to_sources_and_updates_live(self):
        self.store.write_page('First', '## Results\n### Theorem (Main) {#main}\nSee [detail](#detail).\n'
                              '### Proof\nHidden proof.\n### Fact {#known}\nNot a theorem.')
        self.store.write_page('Second', '## Results\n### Proposition\nNot a theorem.')
        claims = {}
        dualab.render_page(self.store.read_page('First'), self.store, claims=claims)
        self.store.toggle_approval('First', 'main', claims['main'])
        res, text = self.request('GET', dualab.THEOREMS_PATH)
        self.assertEqual(res.status, 200)
        self.assertIn('href="/First#main"', text)
        self.assertIn('href="/First#detail"', text)
        self.assertIn('Approved by owner', text)
        self.assertNotIn('Hidden proof.', text)
        self.assertNotIn('Not a theorem.', text)
        self.assertNotIn('<form id="approve-', text)
        self.assertIn('<a href="/theorems" aria-current="true">Theorems</a>', text)
        self.store.write_page('First', '## Results\n### Proposition\nNo longer a theorem.')
        self.assertIn('No theorems yet.', self.request('GET', dualab.THEOREMS_PATH)[1])

    def test_empty_home_page(self):
        res, text = self.request("GET", "/")
        self.assertEqual(res.status, 404)
        self.assertIn("This page has not been written yet.", text)
        self.assertIn('href="/HomePage/forum"', text)

    def test_site_search_is_available_from_pages_and_forums(self):
        self.store.write_page('Game', 'A game.')
        for path in ('/Game', '/Game/forum', '/Game/edit'):
            res, text = self.request('GET', path)
            self.assertEqual(res.status, 200)
            self.assertIn('role="search" aria-label="Site search" method="get" action="/"', text)
            self.assertIn('name="q" aria-label="Search all pages"', text)
        self.store.write_page(dualab.HOME, 'Home.')
        res, text = self.request('GET', '/?q=Game')
        self.assertEqual(res.status, 200)
        self.assertIn('<li><a href="/Game">Game</a></li>', text)

    def test_only_owner_can_toggle_current_statement_approval(self):
        self.store.write_page('Test', '## Results\n### Proposition {#result}\nA result.')
        _, page = self.request('GET', '/Test')
        self.assertIn('aria-pressed="false"', page)
        self.assertIn('>☆</button>', page)
        digest = re.search(r'name="digest" value="([a-f0-9]+)"', page)[1]
        token = self.token('/Test')
        form = f'token={token}&anchor=result&digest={digest}'
        self.assertEqual(self.request('POST', '/Test/approve', form, host='evil.example')[0].status, 403)
        self.assertEqual(self.request('POST', '/Test/approve', form.replace(token, 'wrong'))[0].status, 403)
        self.assertFalse(self.store.approvals.exists())
        response, _ = self.request('POST', '/Test/approve', form)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.getheader('Location'), '/Test#result')
        _, approved = self.request('GET', '/Test')
        self.assertIn('aria-pressed="true"', approved)
        self.assertIn('>★</button>', approved)
        public = dualab.page_view(self.store, 'Test', False)[1]
        self.assertIn('>★</span>', public)
        self.assertNotIn('/Test/approve', public)
        self.assertEqual(self.request('POST', '/Test/approve', form.replace(digest, 'stale'))[0].status, 409)

    def test_owner_writes_a_page_and_it_is_indexable(self):
        token = self.token("/topos/edit")
        res, _ = self.request("POST", "/topos/edit", f"token={token}&body=Hello+%5B%5Bsheaf%5D%5D")
        self.assertEqual(res.status, 303)
        res, text = self.request("GET", "/topos")
        self.assertEqual(res.status, 200)
        self.assertIsNone(res.getheader("X-Robots-Tag"))
        self.assertNotIn("noindex", text)
        self.assertIn('class="new">sheaf</a>', text)

    def test_saving_the_untouched_template_makes_no_page(self):
        token = self.token("/topos/edit")
        body = dualab.urllib.parse.quote_plus(dualab.TEMPLATE)
        self.request("POST", "/topos/edit", f"token={token}&body={body}")
        self.assertIsNone(self.store.read_page("topos"))

    def test_forum_is_not_indexed_and_shows_the_owner(self):
        token = self.token("/topos/forum")
        self.request("POST", "/topos/forum", f"token={token}&body=A+note.")
        res, text = self.request("GET", "/topos/forum")
        self.assertEqual(res.getheader("X-Robots-Tag"), "noindex")
        self.assertIn("Ryuya Hora · ", text)

    def test_other_sites_cannot_write(self):
        token = self.token("/topos/edit")
        res, _ = self.request("POST", "/topos/edit", f"token={token}&body=x", host="evil.example")
        self.assertEqual(res.status, 403)
        res, _ = self.request("POST", "/topos/edit", "token=wrong&body=x")
        self.assertEqual(res.status, 403)
        self.assertIsNone(self.store.read_page("topos"))

    def test_english_translation_page(self):
        self.store.write_page("Game", "## アイデア\n[[Nim]]を見よ．")
        self.store.write_page("Nim", "## アイデア\n石取り．")
        res, _ = self.request("GET", "/en/Game")
        self.assertEqual(res.status, 404)
        en = Path(self.tmp.name) / "translations" / "en"
        en.mkdir(parents=True)
        digest = lambda name: dualab.file_digest(self.store.pages / f"{name}.md")
        (en / "Game.md").write_text(f"translated-from: {digest('Game')}\n\n## Idea\nSee [[Nim]].", encoding="utf-8")
        (en / "Nim.md").write_text(f"translated-from: {digest('Nim')}\n\n## Idea\nTake stones.", encoding="utf-8")
        res, page = self.request("GET", "/Game")
        self.assertIn('<html lang="ja">', page)
        self.assertIn('hreflang="en" href="/en/Game"', page)
        self.assertIn('<a href="/en/Game" lang="en" hreflang="en">English</a>', page)
        res, page = self.request("GET", "/en/game")
        self.assertEqual(res.status, 303)
        self.assertEqual(res.getheader("Location"), "/en/Game")
        res, page = self.request("GET", "/en/Game")
        self.assertEqual(res.status, 200)
        self.assertIn('<html lang="en">', page)
        self.assertIn('<a href="/Game" lang="ja" hreflang="ja">日本語</a>', page)
        self.assertIn('Translated from the <a href="/Game" lang="ja" hreflang="ja">Japanese page</a>.', page)
        self.assertIn('<a href="/en/Nim">Nim</a>', page)
        self.assertNotIn("translated-from", page)
        self.store.write_page("Game", "## アイデア\n変更．")
        _, page = self.request("GET", "/en/Game")
        self.assertIn("which has changed since.", page)


if __name__ == "__main__":
    unittest.main()
