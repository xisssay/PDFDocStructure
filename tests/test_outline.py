import unittest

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
