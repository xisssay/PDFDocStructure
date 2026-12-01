import unittest
from unittest.mock import patch

from object_refs import bibliography_references, resolve_references


def block(ref, kind, page, text='', **fields):
    return dict(block_id=ref, tree_type=kind, zone='main', page=page, text_clean=text, **fields)


class FigureReferencesTest(unittest.TestCase):
    def test_links_explicit_and_older_figure_captions(self):
        rows = [block('p', 'text', 1, 'См. рисунок 2.1, рис. 2.2 и рисунки 3–4.'),
                block('f1', 'figure', 2, bbox=dict(l=20, r=120, b=100, t=200)),
                block('c1', 'caption', 2, 'Рисунок 2.1 – Вид сверху',
                      bbox=dict(l=10, r=140, b=80, t=90)),
                block('c2', 'caption', 3, 'Рисунок 2.2 – Вид снизу'),
                block('f2', 'figure', 4, caption_ids=['c2'])]
        first, second, interval = resolve_references(rows, 'figure')
        self.assertEqual((first['source_page'], first['target_page'], first['target_block_id']), (1, 2, 'f1'))
        self.assertEqual((second['caption_id'], second['target_block_id']), ('c2', 'f2'))
        self.assertEqual((interval['status'], interval['reason']), ('review', 'number_range'))

    def test_duplicate_numbers_and_missing_figure_remain_for_review(self):
        rows = [block('p', 'text', 1, 'См. рис. 7, рисунок 8, рисунок 9.'),
                block('f', 'figure', 2, caption_ids=['c1']),
                block('c1', 'caption', 2, 'Рисунок 7'),
                block('c2', 'caption', 3, 'Рисунок 7'),
                block('c3', 'caption', 4, 'Рисунок 8')]
        links = resolve_references(rows, 'figure')
        self.assertEqual([link['reason'] for link in links],
                         ['duplicate_caption_number', 'figure_missing', 'caption_missing'])
        self.assertTrue(all('target_block_id' not in link for link in links))

    def test_table_link_uses_opening_caption_and_keeps_number_separate_from_figure(self):
        rows = [block('p', 'text', 1, 'См. таблицу 2.4 и рисунок 2.4.'),
                block('t', 'table', 2, bbox=dict(l=20, r=120, b=100, t=200, coord_origin='BOTTOMLEFT')),
                block('c', 'caption', 2, 'Таблица 2.4 — Данные',
                      bbox=dict(l=20, r=120, b=210, t=220, coord_origin='BOTTOMLEFT')),
                block('ct', 'caption', 3, 'Продолжение таблицы 2.4'),
                block('continued', 'table', 3, caption_ids=['ct']),
                block('cf', 'caption', 4, 'Рис. 2.4 — Схема'),
                block('f', 'figure', 4, caption_ids=['cf'])]
        table, = resolve_references(rows, 'table')
        figure, = resolve_references(rows, 'figure')
        self.assertEqual((table['target_block_id'], table['target_page']), ('t', 2))
        self.assertEqual((figure['target_block_id'], figure['target_page']), ('f', 4))
        rows.pop(2)
        table, = resolve_references(rows, 'table')
        self.assertEqual((table['status'], table['reason']), ('review', 'caption_missing'))

    def test_bibliography_uses_printed_numbers_without_guessing_from_order(self):
        rows = [block('p', 'text', 1, 'Источники [7], [8], [12], [13], [14].', modality='text'),
                dict(block('a', 'text', 4, '[7] Первое исследование', modality='text'), zone='reference'),
                dict(block('b', 'list_item', 4, 'Методы контроля качества', modality='list_item'),
                     zone='reference'),
                dict(block('c', 'list_item', 5, 'Следующий документ', modality='list_item'),
                     zone='reference'),
                dict(block('d', 'list_item', 5, 'Ещё один документ', modality='list_item',
                           list_marker='8.'), zone='reference')]
        printed = '12. Методы контроля качества\n\f[13] Другой документ'
        with patch('object_refs.subprocess.check_output', return_value=printed):
            links = bibliography_references(rows, 'example.pdf')
        self.assertEqual([(link['number'], link.get('target_block_id')) for link in links],
                         [('7', 'a'), ('8', 'd'), ('12', 'b'), ('13', None), ('14', None)])
        self.assertEqual(bibliography_references(rows)[2]['status'], 'review')

    def test_duplicate_bibliography_numbers_remain_for_review(self):
        paragraphs = [block('p', 'text', 1, 'Методы в [3].')]
        for ref, title in [('a', 'Первый источник'), ('b', 'Второй источник')]:
            paragraphs.append(dict(block(ref, 'text', 4, '[3] ' + title, modality='text'),
                                   zone='reference'))
        link, = bibliography_references(paragraphs)
        self.assertEqual(link['reason'], 'duplicate_entry_number')
        self.assertNotIn('target_page', link)
