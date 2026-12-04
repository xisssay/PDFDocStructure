import json
import unittest

from section_query import query


class SectionQueryTest(unittest.TestCase):
    def test_subtree_in_reading_order_with_continuation_after_child(self):
        def row(ref, path, kind):
            return dict(block_id=ref, tree_path=json.dumps(path), tree_type=kind, modality=kind,
                        zone='main', text_clean=ref, page=2)

        rows = [row('2', ['2'], 'heading'), row('intro', ['2'], 'text'),
                row('2.1', ['2', '2.1'], 'heading'), row('one', ['2', '2.1'], 'list_item'),
                row('cont', ['2'], 'text'), row('3', ['3'], 'heading')]
        doc = dict(blocks=rows, boundaries=dict(status='auto'))
        for mode, node, refs in [('outline', '2', ['2', '2.1']),
                                 ('text', '2', ['2', 'intro', '2.1', 'one', 'cont']),
                                 ('paragraphs', '2.1', ['one'])]:
            self.assertEqual([r['block_id'] for r in query(doc, node, mode)], refs)
        doc['sections'] = [dict(heading_id='2', clean_text='старый экспорт')]
        own = query(doc, '2', 'own')
        self.assertEqual((own['clean_text'], own['text_block_ids']), ('intro', ['intro']))
        self.assertEqual((own['figure_ids'], own['table_ids']), ([], []))
        with self.assertRaises(ValueError):
            query(doc, 'missing', 'outline')
        doc['boundaries']['status'] = 'review'
        with self.assertRaises(ValueError):
            query(doc, '2', 'outline')
