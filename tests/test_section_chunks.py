import json
import unittest
from types import SimpleNamespace as NS

from section_chunks import chunk_variants, section_chunks, section_fragments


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

    def test_section_text_stops_at_child_and_keeps_blocks_across_pages(self):
        def row(ref, path, kind, page, zone='main'):
            return dict(block_id=ref, tree_path=json.dumps(path), tree_type=kind,
                        modality=kind, page=page, text_clean=ref, zone=zone)

        rows = [row('2', ['2'], 'heading', 2),
                row('intro', ['2'], 'text', 2),
                row('2.1', ['2', '2.1'], 'heading', 2),
                row('first', ['2', '2.1'], 'text', 2),
                row('footer', ['2', '2.1'], 'page_marker', 2),
                row('continued', ['2', '2.1'], 'text', 3),
                row('caption', ['2', '2.1'], 'caption', 3),
                row('table', ['2', '2.1'], 'table', 3),
                row('ambiguous', ['2'], 'text', 3),
                row('3', ['3'], 'heading', 4),
                row('3.1', ['3', '3.1'], 'heading', 4),
                row('back', [], 'text', 4, 'reference')]
        chapter, child, ambiguous, empty, sub = section_fragments(rows)
        chunks = section_chunks([chapter, child, ambiguous, empty, sub])
        self.assertEqual(chunks, [
            dict(tree_path=['2'], text='intro', block_ids=['intro'], pages=[2]),
            dict(tree_path=['2', '2.1'], text=child['clean_text'],
                 block_ids=['first', 'continued', 'caption', 'table'], pages=[2, 3]),
            dict(tree_path=['2'], text='ambiguous', block_ids=['ambiguous'], pages=[3]),
        ])
        self.assertEqual(section_chunks(section_fragments(rows, review=True)), [])
        self.assertEqual(chapter['text'], 'intro')
        self.assertEqual(child['text'], 'first\n\ncontinued\n\ncaption\n\ntable')
        self.assertEqual([b['page'] for b in child['blocks']], [2, 3, 3, 3])
        self.assertIsNone(ambiguous['heading_id'])
        self.assertEqual(ambiguous['tree_path'], ['2'])
        self.assertEqual((empty['heading_id'], empty['blocks'], sub['blocks']), ('3', [], []))
        self.assertEqual(section_fragments(rows, review=True)[-1]['text'], 'back')

    def test_repeated_its_caption_at_page_margin(self):
        def row(ref, page, kind, text, top):
            return dict(block_id=ref, page=page, tree_path='[]', zone='main', tree_type=kind,
                        modality=kind, text_clean=text, bbox=dict(t=top, l=70, coord_origin='BOTTOMLEFT'))

        code = 'ИТС 44-2024'
        rows = [row('h1', 1, 'text', code, 804), row('h2', 2, 'text', code, 804),
                row('landscape', 3, 'caption', code, 557), row('body', 3, 'text', 'Абзац', 480),
                row('real_caption', 3, 'caption', code, 400), row('number', 3, 'caption', '44', 804)]
        for review in (False, True):
            blocks = [b['block_id'] for s in section_fragments(rows, review=review) for b in s['blocks']]
            self.assertNotIn('landscape', blocks)
            self.assertIn('real_caption', blocks)
            self.assertIn('number', blocks)
        sections = section_fragments(rows[1:])
        self.assertIn('landscape', [b['block_id'] for s in sections for b in s['blocks']])

    def test_encoded_hyphen_keeps_raw_text(self):
        rows = [dict(block_id='line', tree_path='["section"]', zone='main', tree_type='text',
                     modality='text', page=1, text_clean='Метод РунгеhyphenminusКутта')]
        section, = section_fragments(rows)
        self.assertEqual(section['text'], 'Метод РунгеhyphenminusКутта')
        self.assertEqual(section['clean_text'], 'Метод Рунге-Кутта')

    def test_clean_text_preserves_source_and_meaningful_hyphens(self):
        def row(ref, kind, text):
            return dict(block_id=ref, tree_path='["a"]', tree_type=kind,
                        modality=kind, page=2, text_clean=text, zone='main')

        original = ('Темпера-\nтура\nводы. Физико-\nхимический анализ.\n  \n'
                    'Одно-\nи двухступенчатый про\u00adцесс. Приме\u00ad\nнение.')
        rows = [row('a', 'heading', 'Измерения'),
                row('first', 'text', original),
                row('second', 'text', 'Температура определена.'),
                row('list', 'list_item', '\u00ad контроль'),
                row('note', 'footnote', 'Примечание к наблюдению'),
                row('header', 'page_header', 'ИТС 3-2025'),
                row('caption', 'caption', 'Таблица 1')]
        section, = section_fragments(rows)
        self.assertIn(original, section['text'])
        self.assertIn('Примечание к наблюдению', section['text'])
        self.assertEqual(section['clean_text'], (
            'Температура воды. Физико-химический анализ.\n\n'
            'Одно- и двухступенчатый процесс. Применение.\n\n'
            'Температура определена.\n\n• контроль\n\nТаблица 1'))
        chunk, = section_chunks([section])
        self.assertEqual(chunk['text'], section['clean_text'])
        self.assertEqual(chunk['block_ids'], ['first', 'second', 'list', 'caption'])
        self.assertEqual(section['blocks'][-2]['type'], 'footnote')
