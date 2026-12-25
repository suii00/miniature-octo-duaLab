import json
import tempfile
import unittest
from pathlib import Path

import dualab

ROOT = Path(__file__).resolve().parents[1]


class LastEditedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = dualab.Store(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_editor_records_time_and_removal_forgets_it(self):
        self.store.write_page('Games', 'A game.')
        self.assertRegex(self.store.last_edited('games'), r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.store.write_page('Games', '')
        self.assertIsNone(self.store.last_edited('Games'))

    def test_stamp_only_changed_pages(self):
        self.store.write_page('Games', 'A game.')
        self.store.write_page('Topos', 'A topos.')
        kept = self.store.last_edited('Topos')
        (self.store.pages / 'Games.md').write_text('Changed outside the editor.\n', encoding='utf-8')
        self.assertEqual(self.store.stamp_edits(now='2030-01-01T00:00:00Z'), ['Games'])
        self.assertEqual(self.store.last_edited('Games'), '2030-01-01T00:00:00Z')
        self.assertEqual(self.store.last_edited('Topos'), kept)
        self.assertEqual(self.store.stamp_edits(now='2031-01-01T00:00:00Z'), [])

    def test_page_shows_last_edit_and_list_sorts(self):
        for name in ('Alpha', 'Beta', 'Gamma'):
            self.store.write_page(name, f'{name}.')
        (self.store.pages / 'Gamma.md').write_text('New.\n', encoding='utf-8')
        self.store.stamp_edits(now='2099-01-01T00:00:00Z')
        (self.store.pages / 'Alpha.md').write_text('Old.\n', encoding='utf-8')
        self.store.stamp_edits(now='2000-01-01T00:00:00Z')
        _, page = dualab.page_view(self.store, 'Gamma', owner=False)
        self.assertIn('Last edited <time datetime="2099-01-01T00:00:00Z">2099-01-01 00:00 UTC</time>', page)
        order = lambda html: sorted(('Alpha', 'Beta', 'Gamma'), key=lambda n: html.index(f'>{n}</a></td>'))
        _, home = dualab.page_view(self.store, 'HomePage', owner=False)
        self.assertEqual(order(home), ['Gamma', 'Beta', 'Alpha'])
        self.assertNotIn('Sort by', home)


class DiagramTests(unittest.TestCase):
    def test_every_tikzcd_block_is_drawn_and_no_drawing_is_unused(self):
        md_paths = list((ROOT / 'pages').glob('*.md')) + list((ROOT / 'translations' / 'en').glob('*.md'))
        wanted = {dualab.diagram_name(src, kind) for path in md_paths
                  for kind, src in dualab.page_all_diagrams(path.read_text(encoding='utf-8'))}
        drawn = {p.name for p in dualab.DIAGRAM_DIR.glob('*.svg')}
        self.assertEqual(wanted, drawn, 'run: python3 dualab.py render-diagrams')

    def test_tikzcd_block_becomes_an_image_once_drawn(self):
        src = 'A \\arrow[r] & B'
        md = '```tikzcd\n' + src + '\n```'
        with tempfile.TemporaryDirectory() as tmp:
            store = dualab.Store(Path(tmp))
            self.assertIn('<pre><code>', dualab.render_markdown(md, store))
            old, dualab.DIAGRAM_DIR = dualab.DIAGRAM_DIR, Path(tmp)
            try:
                (Path(tmp) / dualab.diagram_name(src)).write_text('<svg width="200" height="80" viewBox="0 0 100 40"/>')
                out = dualab.render_markdown(md, store)
            finally:
                dualab.DIAGRAM_DIR = old
        self.assertIn(f'<img src="/assets/diagrams/{dualab.diagram_name(src)}"', out)
        self.assertIn('style="--w:10em"', out)
        self.assertEqual([src], dualab.page_diagrams('text\n\n' + md + '\n'))


    def test_math_in_a_link_label_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = dualab.render_inline('[the $n$-ary case](#n-ary)', dualab.Store(Path(tmp)))
        self.assertEqual('<a href="#n-ary">the $n$-ary case</a>', out)


if __name__ == '__main__':
    unittest.main()
