import json
import re
import tempfile
import unittest
from pathlib import Path

import dualab


class HomeGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = dualab.Store(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()


    def test_graph_uses_real_links_and_canonical_names(self):
        self.store.write_page('HomePage', '[[Games]]')
        self.store.write_page('Games', '[[fingames]] [Finite games](/FinGames#idea) [[missing]] `[[code]]` $[[math]]$')
        self.store.write_page('FinGames', '[[Games]] [[FinGames]] [Outside](https://example.org/Other)')
        graph = dualab.concept_graph(self.store)
        self.assertEqual(graph['initial'], 'Games')
        self.assertEqual({n['id'] for n in graph['nodes']}, {'Games', 'FinGames', 'missing'})
        self.assertEqual({tuple(e) for e in graph['edges']}, {('FinGames', 'Games'), ('Games', 'missing')})
        missing = next(n for n in graph['nodes'] if n['id'] == 'missing')
        self.assertFalse(missing['page'])
        self.assertFalse(missing['proposal'])

    def test_projects_come_from_the_home_page_and_their_pages_sections(self):
        self.store.write_page('HomePage', '## Projects\n\n- [[Games project]]\n- [[Missing project]]\n\n## Other\n\n- [[Games]]')
        self.store.write_page('Games project', 'Lead.\n\n## Pages\n\n- [[games]]\n- [[Unwritten]]\n- [[Games]]\n\n## Related concepts\n\n- [[FinGames]]')
        self.store.write_page('Games', 'A game.')
        self.store.write_page('FinGames', 'Finite.')
        self.assertEqual(dualab.projects(self.store), [('Games project', ['Games'])])
        graph = dualab.concept_graph(self.store)
        self.assertEqual(graph['projects'], [{'id': 'Games project', 'label': 'Games project', 'pages': ['Games']}])
        self.assertTrue(next(n for n in graph['nodes'] if n['id'] == 'Games project')['project'])
        self.assertFalse(next(n for n in graph['nodes'] if n['id'] == 'Games')['project'])
        listing = dualab.projects_view(self.store)
        self.assertIn('<a href="/projects" aria-current="true">Projects</a>', listing)
        self.assertIn('class="project-icon"', listing)
        self.assertIn('Pages in no project', listing)
        self.assertIn('href="/FinGames"', listing.split('Pages in no project')[1])
        _, member = dualab.page_view(self.store, 'Games', owner=False)
        self.assertIn('Project: <a class="project-link" href="/Games+project">', member)
        _, project = dualab.page_view(self.store, 'Games project', owner=False)
        self.assertIn('<h1><svg class="project-icon"', project)

    def test_forum_proposals_never_create_graph_edges(self):
        self.store.write_page('Games', 'A game.')
        self.store.add_post('HomePage', kind='ai', author='Test', body='[[Old proposal]]')
        self.store.add_post('HomePage', kind='ai', author='Test', body='[[New proposal]] [[games]]')
        self.store.add_post('HomePage', kind='human', author='Owner', body='A comment without a list.')
        graph = dualab.concept_graph(self.store)
        self.assertEqual({n['id'] for n in graph['nodes']}, {'Games', 'New proposal'})
        self.assertTrue(next(n for n in graph['nodes'] if n['id'] == 'New proposal')['proposal'])
        self.assertEqual(graph['edges'], [])

    def test_home_keeps_owner_text_and_has_no_new_write_action(self):
        self.store.write_page('HomePage', 'An introduction. [[Games]]')
        self.store.write_page('Games', 'A page.')
        before = {p.relative_to(self.store.pages): p.read_bytes() for p in self.store.pages.glob('*')}
        status, page = dualab.page_view(self.store, 'HomePage', owner=False)
        self.assertEqual(status, 200)
        self.assertIn('An introduction.', page)
        self.assertNotIn('neighborhood-view', page)
        self.assertIn('src="/assets/logo.png"', page)
        self.assertIn('src="/assets/home.js"', page)
        self.assertEqual(page.count('type="search"'), 1)
        self.assertIn('id="concept-picker"', page)
        self.assertIn('id="zoom-in"', page)
        self.assertNotIn('/HomePage/edit', page)
        payload = re.search(r'<script id="concept-graph-data" type="application/json">(.*?)</script>', page, re.S)[1]
        self.assertEqual(json.loads(payload)['initial'], 'Games')
        self.assertEqual(before, {p.relative_to(self.store.pages): p.read_bytes() for p in self.store.pages.glob('*')})

    def test_search_and_articles_keep_their_existing_layout(self):
        self.store.write_page('HomePage', 'Home.')
        self.store.write_page('Games', 'Searchable phrase.')
        for name, query in [('HomePage', 'searchable'), ('Games', '')]:
            status, page = dualab.page_view(self.store, name, False, query=query)
            self.assertEqual(status, 200)
            self.assertNotIn('src="/assets/home.js"', page)
            self.assertIn('src="/assets/logo.png"', page)
        self.assertIn('Search results', dualab.page_view(self.store, 'HomePage', False, query='searchable')[1])

    def test_empty_graph_and_unsafe_links(self):
        self.store.write_page('HomePage', '[Unsafe](//evil.example/Games) [Edit](/Games/edit) [Broken](http://[)')
        graph = dualab.concept_graph(self.store)
        self.assertEqual(graph, {'nodes': [], 'edges': [], 'projects': [], 'initial': None})
        self.assertIn('No concepts have been added yet.', dualab.page_view(self.store, 'HomePage', False)[1])


if __name__ == '__main__':
    unittest.main()
