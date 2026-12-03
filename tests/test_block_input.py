import unittest
from unittest.mock import patch

from heading_evidence import printed_entries
from main_body import build_tree
from section_chunks import section_fragments


def blocks(lines):
    return [dict(document_id='d', sequence=i, block_id=str(i), page=page, modality=role, text_clean=text)
            for i, (page, role, text) in enumerate(lines)]


class BlockInputTest(unittest.TestCase):
    def test_two_roots_without_contents_need_matching_subsections(self):
        rows = blocks([(1, 'heading', '1. Первый раздел'), (1, 'heading', '1.1 Цели'),
                       (1, 'text', 'Этот абзац относится к целям первого раздела.'),
                       (2, 'heading', '2. Второй раздел'), (2, 'heading', '2.1 Методы'),
                       (2, 'text', 'Этот абзац относится к методам второго раздела.')])
        bounds, tree, _ = build_tree(rows)
        self.assertEqual(bounds['status'], 'auto')
        self.assertEqual([tree[i]['tree_parent_id'] for i in [1, 2, 4, 5]], ['0', '1', '3', '4'])
        rows[4]['modality'] = 'text'
        self.assertEqual(build_tree(rows)[0]['status'], 'review')

    def test_block_contents_and_partial_contents_fallback(self):
        lines = ['Раздел 1 Материалы .... 2', '1.1 Методы .... 2',
                 '1.1.1 Контроль .... 3', 'Раздел 2 Выводы .... 4']
        rows = blocks([(1, 'heading', 'Содержание'), *[(1, 'text', line) for line in lines],
                       (2, 'heading', 'Введение'), (2, 'heading', 'Раздел 1 Материалы'),
                       (2, 'heading', '1.1 Методы'), (3, 'text', '1.1.1 Контроль'),
                       (3, 'text', 'Проверили состав.'), (4, 'heading', 'Раздел 2 Выводы')])
        with patch('main_body.printed', side_effect=AssertionError('unexpected PDF access')):
            blocks_only = build_tree(rows)
            self.assertEqual(build_tree(rows, pdf='unused.pdf'), blocks_only)
        bounds, tree, recovered = blocks_only
        self.assertEqual((bounds['status'], recovered, tree[8]['tree_parent_id']), ('auto', ['8'], '7'))
        self.assertEqual(next(s for s in section_fragments(tree) if s['heading_id'] == '8')['clean_text'],
                         'Проверили состав.')
        rows[3]['text_clean'] = ''
        self.assertEqual(build_tree(rows)[2], [])
        with patch('main_body.printed', return_value=printed_entries('\n'.join(lines))) as read:
            self.assertEqual(build_tree(rows, pdf='source.pdf')[2], ['8'])
            read.assert_called_once_with('source.pdf', {1})
