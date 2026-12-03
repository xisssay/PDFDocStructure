import unittest
from types import SimpleNamespace

from gui import ocr_mode
from heading_evidence import printed_entries
from main_body import build_tree, restore_from_contents
from section_chunks import section_fragments


def rows(*items):
    return [dict(document_id='d', block_id=str(i), sequence=i, page=page,
                 modality=role, text_clean=text, zone='unclassified')
            for i, (page, role, text) in enumerate(items)]


class StructureRecoveryTest(unittest.TestCase):
    def test_list_item_needs_exact_contents_and_adjacent_numbered_siblings(self):
        blocks = rows((2, 'heading', 'Глава 1. Материалы'), (2, 'heading', '1.1 Первый метод'),
                      (3, 'list_item', 'Второй метод'), (4, 'heading', '1.3 Третий метод'))
        for row, parent, path in zip(blocks, ('', '0', '1', '0'), ('[]', '["0"]', '["0","1"]', '["0"]')):
            row.update(zone='main', tree_type=row['modality'], tree_parent_id=parent, tree_path=path)
        blocks[0]['tree_chapter_number'] = '1'
        blocks[2]['list_marker'] = '1.2.'
        entries = printed_entries('Глава 1. Материалы .... 2\n1.1 Первый метод .... 2\n'
                                  '1.2 Второй метод .... 3\n1.3 Третий метод .... 4')
        restored, ids = restore_from_contents(blocks, entries)
        self.assertEqual(ids, ['2'])
        self.assertEqual((restored[2]['tree_parent_id'], restored[2]['tree_title']), ('0', '1.2. Второй метод'))
        for changes in ({'text_clean': 'Другой пункт списка'}, {'list_marker': '2.'},
                        {'modality': 'caption'}, {'page': 4}):
            modified = [*blocks[:2], dict(blocks[2], **changes), blocks[3]]
            self.assertEqual(restore_from_contents(modified, entries)[1], [])
        self.assertEqual(restore_from_contents(blocks[:3], entries)[1], [])

    def test_partial_keeps_confirmed_content_and_quarantines_gap(self):
        body = 'Развёрнутый текст внутри этого подраздела учебного материала.'
        blocks = rows((1, 'heading', 'Оглавление'), (1, 'text', '1. Стирол .... 2'),
                      (1, 'text', '2. Винилацетат .... 4'), (1, 'text', '4. Водород .... 6'),
                      (2, 'heading', '1. Стирол'), (2, 'heading', '1.1 Свойства'),
                      (2, 'text', body), (2, 'heading', 'Пример 1'), (3, 'heading', '1.2 Очистка'),
                      (3, 'text', body), (4, 'heading', '2. Винилацетат'), (5, 'heading', '3.1 Без корня'),
                      (6, 'heading', '4. Водород'))
        bounds, restored, _ = build_tree(blocks)
        self.assertEqual(bounds['status'], 'partial')
        self.assertEqual(bounds['review_ranges'][0]['start_page'], 4)
        self.assertEqual(restored[11]['zone'], 'unclassified')
        self.assertEqual(restored[5]['tree_parent_id'], '4')
        self.assertEqual(restored[7]['tree_type'], 'unresolved_heading')
        fragment = next(s for s in section_fragments(restored) if s['heading_id'] == '5')
        self.assertEqual([r['block_id'] for r in fragment['blocks']], ['6', '7'])

    def test_word_level_index_can_confirm_undotted_roots(self):
        body = 'Развёрнутый текст внутри этого подраздела учебного материала.'
        blocks = rows((1, 'document_index', ''), (1, 'text', 'Содержание'),
                      (1, 'text', '1'), (1, 'text', 'Первая'), (1, 'text', 'глава'),
                      (1, 'text', '2'), (1, 'text', 'Вторая'), (1, 'text', 'глава'),
                      (2, 'heading', '1 Первая глава'), (2, 'heading', '1.1 Свойства'),
                      (2, 'text', body), (3, 'heading', '1.2 Методы'), (3, 'text', body),
                      (4, 'heading', '2 Вторая глава'))
        bounds, restored, _ = build_tree(blocks)
        self.assertEqual(bounds['status'], 'partial')
        self.assertEqual(restored[9]['tree_parent_id'], '8')
        self.assertEqual(restored[4]['zone'], 'contents')

    def test_corrupt_text_requires_repeated_damage_in_a_mixed_document(self):
        def page(text):
            return SimpleNamespace(get_text=lambda: text, get_image_info=lambda: [])

        bad = page('Ж' * 3 + '\x03' * 50)
        good = page('Обычный читаемый текст страницы с данными.')
        empty = page('\n')
        self.assertEqual(ocr_mode([bad, bad, empty]), 'full')
        self.assertIsNone(ocr_mode([good, *([bad] * 12), empty]))
        self.assertIsNone(ocr_mode([good, empty]))
