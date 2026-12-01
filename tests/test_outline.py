import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from gui import review_outline
from main_body import build_tree


class OutlineTest(unittest.TestCase):
    def test_subsections_belong_to_their_chapter(self):
        titles = ['Раздел 1 Наблюдения', '1.1 Выбор площадки',
                  'Раздел 2 Измерения', '2.1 Температура воздуха']
        rows = [dict(document_id='example', block_id=str(i), page=i // 2 + 1,
                     sequence=i, modality='heading', text_clean=t) for i, t in enumerate(titles)]
        bounds, blocks, _ = build_tree(rows)
        self.assertEqual(bounds['status'], 'auto')
        self.assertEqual([r['tree_parent_id'] for r in blocks], ['', '0', '', '2'])
        self.assertEqual([n[1] for n in review_outline(rows)], ['', '0', '', '2'])

    def test_roman_sections_keep_plain_text_heading_and_stop_at_appendix(self):
        titles = [('heading', 'I. Общие положения'),
                  ('text', 'Первый абзац основной части с несколькими словами.'),
                  ('heading', 'II. Основные понятия'),
                  ('text', 'Второй абзац основной части с несколькими словами.'),
                  ('heading', 'III. Требования'),
                  ('text', 'Третий абзац основной части с несколькими словами.'),
                  ('text', 'IV. Заключительные положения'),
                  ('text', 'Четвёртый абзац основной части с несколькими словами.'),
                  ('text', 'Приложение N 1 к настоящим правилам'),
                  ('heading', 'I. Обозначения')]
        rows = [dict(document_id='example', block_id=str(i), page=i // 2 + 1,
                     sequence=i, modality=kind, text_clean=title)
                for i, (kind, title) in enumerate(titles)]
        bounds, blocks, _ = build_tree(rows)
        self.assertEqual(bounds['status'], 'auto')
        self.assertEqual(bounds['end']['block_id'], '8')
        self.assertEqual(blocks[6]['modality'], 'text')
        self.assertEqual(blocks[6]['tree_type'], 'heading')
        self.assertEqual(blocks[7]['tree_parent_id'], '6')
        self.assertEqual([r['zone'] for r in blocks[8:]], ['appendix', 'appendix'])
        rows[6]['text_clean'] = 'V. Заключительные положения'
        self.assertEqual(build_tree(rows)[0]['status'], 'review')


    def test_roman_subheadings_require_bold_centered_text(self):
        import fitz

        with TemporaryDirectory() as directory:
            pdf = Path(directory) / 'sample.pdf'
            rows = []
            with fitz.open() as document:
                for number in ('I', 'II', 'III'):
                    page = document.new_page()

                    def add(text, y, kind, font='hebo', centered=True):
                        width = fitz.get_text_length(text, fontname=font)
                        x = (page.rect.width - width) / 2 + 14 if centered else 40
                        page.insert_text((x, y), text, fontname=font)
                        ref = str(len(rows))
                        rows.append(dict(document_id='example', block_id=ref, page=page.number + 1,
                                         sequence=len(rows), modality=kind, text_clean=text,
                                         bbox=dict(l=x, r=x + width, t=y - 13, b=y + 4,
                                                   coord_origin='TOPLEFT')))
                        return ref

                    add(number + '. Main section', 55, 'heading')
                    add('This is the opening paragraph with enough words.', 80, 'text', 'helv')
                    if number == 'III':
                        rubric = add('Process controls', 110, 'heading')
                        ordinary = add('Regular text', 140, 'heading', 'helv')
                        left = add('Left aligned', 170, 'heading', centered=False)
                        caption = add('Table caption', 200, 'caption')
                        body = add('The body still belongs to the confirmed rubric.', 230, 'text', 'helv')
                        for y in range(285, 365, 16):
                            page_length_text = 'This long line establishes the center of the asymmetric text area in this document.'
                            add(page_length_text, y, 'text', 'helv')
                        appendix = add('Appendix N 1', 375, 'heading')
                document.save(pdf)
            rows[int(appendix)]['text_clean'] = 'Приложение N 1'
            _, result, _ = build_tree(rows, pdf)
        indexed = {row['block_id']: row for row in result}
        self.assertEqual(indexed[rubric]['tree_level'], 2)
        self.assertEqual(indexed[body]['tree_parent_id'], rubric)
        for ref in (ordinary, left, caption):
            self.assertNotEqual(indexed[ref]['tree_type'], 'heading')


    def test_parts_keep_numbered_chapters_and_report_a_gap(self):
        titles = [('heading', 'Часть 1. Теория'), ('heading', '1. Основные положения'),
                  ('heading', '1.1 Первый подраздел'),
                  ('text', 'Первый содержательный абзац с достаточным количеством слов.'),
                  ('heading', 'Часть 2. Практика'), ('heading', '1. Устройство'),
                  ('text', 'Второй содержательный абзац с достаточным количеством слов.'),
                  ('heading', 'Библиография')]
        rows = [dict(document_id='example', block_id=str(i), page=i // 2 + 1,
                     sequence=i, modality=kind, text_clean=title)
                for i, (kind, title) in enumerate(titles)]
        bounds, blocks, _ = build_tree(rows)
        self.assertEqual(bounds['status'], 'auto')
        self.assertEqual(bounds['start']['block_id'], '0')
        self.assertEqual(bounds['end']['block_id'], '7')
        self.assertEqual(blocks[3]['tree_path'], '["0", "1", "2"]')
        self.assertEqual(blocks[6]['tree_path'], '["4", "5"]')
        rows[4]['text_clean'] = 'Часть 3. Практика'
        bounds, _, _ = build_tree(rows, Path('unused.pdf'))
        self.assertEqual(bounds['status'], 'review')
        self.assertEqual(bounds['reason'], 'ambiguous_named_roots')

    def test_lab_references_do_not_leak_into_later_work(self):
        titles = [('heading', 'Лабораторная работа № 1. Наблюдения'),
                  ('heading', 'Принцип действия'),
                  ('text', 'Первый содержательный абзац лабораторной работы с пояснениями.'),
                  ('heading', 'Литература'), ('text', 'Источник для первой работы.'),
                  ('heading', 'Лабораторная работа № 2. Измерения'),
                  ('text', 'Второй содержательный абзац лабораторной работы с пояснениями.'),
                  ('heading', 'Л И Т Е Р А Т У Р А')]
        rows = [dict(document_id='example', block_id=str(i), page=i // 2 + 1,
                     sequence=i, modality=kind, text_clean=title)
                for i, (kind, title) in enumerate(titles)]
        with patch('font_tree.bold_headings', return_value={'1'}):
            bounds, blocks, _ = build_tree(rows, Path('unused.pdf'))
        self.assertEqual(bounds['status'], 'auto')
        self.assertEqual(bounds['end']['block_id'], '7')
        self.assertEqual(blocks[2]['tree_path'], '["0", "1"]')
        self.assertEqual([r['zone'] for r in blocks[3:7]], ['reference', 'reference', 'main', 'main'])
        self.assertEqual(blocks[6]['tree_path'], '["5"]')
