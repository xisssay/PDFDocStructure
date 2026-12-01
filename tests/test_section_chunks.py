import unittest
from types import SimpleNamespace as NS

from section_chunks import chunk_variants


class SectionChunksTest(unittest.TestCase):
    def test_splits_in_order_with_provenance_and_reuses_native_text(self):
        def item(ref, page, text):
            return NS(self_ref=ref, prov=[NS(page_no=page)], text=text)

        def chunk(*items):
            return NS(text='Native formatting', meta=NS(doc_items=items, headings=['Original heading']))

        serializer = NS(serialize=lambda *, item, visited: NS(text=item.text))
        provider = NS(get_serializer=lambda *, doc: serializer)
        rows = [
            dict(block_id='a', tree_type='heading', tree_path='["a"]', text_clean='Section A'),
            dict(block_id='b', tree_type='heading', tree_path='["b"]', text_clean='Section B', list_marker='2.'),
            dict(block_id='first', tree_type='text', tree_path='["a"]', text_clean='First'),
            dict(block_id='second', tree_type='text', tree_path='["b"]', text_clean='Second'),
        ]
        first, second = item('first', 2, 'First'), item('second', 3, 'Second')
        result = chunk_variants(None, NS(serializer_provider=provider), [chunk(first, second), chunk(second)], rows)
        a, b, c = result['tree_chunks']
        self.assertEqual((a['text'], a['headings'], a['block_ids'], a['pages']),
                         ('First', ['Section A'], ['first'], [2]))
        self.assertEqual((b['text'], b['headings'], b['block_ids'], b['pages']),
                         ('Second', ['2. Section B'], ['second'], [3]))
        self.assertEqual(c['text'], 'Native formatting')
        self.assertEqual(len(result['native_chunks']), 2)
