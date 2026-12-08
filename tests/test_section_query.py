import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from section_query import block_coordinates, query


def location(page, left, origin='BOTTOMLEFT'):
    return dict(page=page, bbox=dict(l=left, t=42.5, r=75.5, b=14), coord_origin=origin)


def saved_location(page, left, origin='BOTTOMLEFT'):
    fragment = location(page, left, origin)
    return dict(page=fragment['page'], bbox=dict(fragment['bbox'], coord_origin=fragment['coord_origin']))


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

    def test_coordinates_are_opt_in_and_follow_each_modes_scope(self):
        def row(ref, path, kind, **metadata):
            return dict(dict(block_id=ref, tree_path=json.dumps(path), tree_type=kind, modality=kind,
                             document_id='d', zone='main', text_clean=ref if kind in ('text', 'heading') else '',
                             page=1), **metadata)

        fragments = [saved_location(2, 20), saved_location(3, 5, 'TOPLEFT'), saved_location(3, 15, 'TOPLEFT')]
        rows = [row('a', ['a'], 'heading', **saved_location(1, 10)),
                row('missing', ['a'], 'text'),
                row('figure', ['a'], 'figure', **fragments[0], provenance=fragments),
                row('body', ['a'], 'text', **saved_location(4, 25)),
                row('a.1', ['a', 'a.1'], 'heading'),
                row('table', ['a', 'a.1'], 'table', **saved_location(4, 45, 'TOPLEFT')),
                row('other', ['other'], 'heading'),
                row('outside', ['other'], 'text', **saved_location(5, 35))]
        doc = dict(blocks=rows, boundaries=dict(status='auto'))

        own = query(doc, 'a', 'own', with_coordinates=True)
        coordinates = own.pop('coordinates')
        self.assertEqual(list(coordinates), ['missing', 'body', 'figure'])
        self.assertEqual(coordinates, {'missing': [], 'body': [location(4, 25)],
                                       'figure': [location(2, 20), location(3, 5, 'TOPLEFT'),
                                                  location(3, 15, 'TOPLEFT')]})
        self.assertEqual(own.pop('heading_coordinates'), [location(1, 10)])
        self.assertEqual(own, query(doc, 'a', 'own'))
        self.assertEqual(query(doc, 'a.1', 'own', with_coordinates=True)['coordinates'],
                         {'table': [location(4, 45, 'TOPLEFT')]})

        for mode, expected in [('text', ['a', 'missing', 'figure', 'body', 'a.1', 'table']),
                               ('outline', ['a', 'a.1']), ('paragraphs', ['missing', 'body'])]:
            with self.subTest(mode=mode):
                result = query(doc, 'a', mode, with_coordinates=True)
                self.assertEqual([r['block_id'] for r in result], expected)
                without_coordinates = [{k: v for k, v in r.items() if k != 'coordinates'}
                                       for r in result if r['type'] not in ('figure', 'table')]
                self.assertEqual(without_coordinates, query(doc, 'a', mode))
                if mode == 'text':
                    self.assertEqual(result[2]['coordinates'], coordinates['figure'])
                    self.assertEqual(result[-1]['coordinates'], [location(4, 45, 'TOPLEFT')])

    @unittest.skipUnless(find_spec('docling'), 'Docling extraction requires optional dependencies')
    def test_extraction_preserves_all_docling_locations(self):
        from docling_core.types.doc import BoundingBox, DocItemLabel, DoclingDocument, ProvenanceItem

        from experiment import extract

        doc = DoclingDocument(name='fixture')
        item = doc.add_text(label=DocItemLabel.TEXT, text='Two fragments')
        item.prov = [ProvenanceItem(page_no=page, bbox=BoundingBox(l=left, t=14, r=75.5, b=42.5),
                                    charspan=(start, end))
                     for page, left, start, end in [(2, 20, 0, 3), (3, 30, 4, 13)]]
        row, = extract(doc, 'fixture', native_chunks=[])
        self.assertEqual(row['page'], 2)
        self.assertEqual(row['bbox'], row['provenance'][0]['bbox'])
        self.assertEqual([loc['page'] for loc in row['provenance']], [2, 3])
        self.assertEqual([loc['bbox']['l'] for loc in row['provenance']], [20, 30])

    def test_partial_geometry_keeps_only_complete_source_locations(self):
        first = saved_location(1, 0)
        last = saved_location(5, 12, 'TOPLEFT')
        incomplete = [None, {}, {'bbox': first['bbox']}, {'page': 3}, {'page': False, 'bbox': first['bbox']},
                      {'page': 4, 'bbox': [0, 1, 2, 3]}, {'page': 4, 'bbox': dict(l=0, t=1, r=2, b=3)}]
        for value in (float('nan'), float('inf'), '12', False, None):
            incomplete.append({'page': 4, 'bbox': dict(first['bbox'], b=value)})
        self.assertEqual(block_coordinates({'provenance': incomplete}), [])
        self.assertEqual(block_coordinates(dict(first, provenance=[*incomplete, last, last])),
                         [location(1, 0), location(5, 12, 'TOPLEFT'), location(5, 12, 'TOPLEFT')])
        self.assertEqual(block_coordinates({'page': 4, 'provenance': [{'bbox': first['bbox']}]}), [])

    def test_legacy_tree_with_missing_page_and_malformed_bbox(self):
        def row(ref, kind, **metadata):
            return dict(block_id=ref, tree_path='["h"]', zone='main', tree_type=kind, modality=kind,
                        text_clean=ref, **metadata)
        doc = dict(boundaries=dict(status='auto'), blocks=[
            row('h', 'heading', bbox=saved_location(1, 1)['bbox']),
            row('intro', 'text', page=1, bbox=['broken']),
            row('t', 'table', page=1, bbox=saved_location(1, None)['bbox'])])
        own = query(doc, 'h', 'own', with_coordinates=True)
        self.assertEqual(own['heading_coordinates'], [])
        self.assertEqual(own['coordinates'], {'intro': [], 't': []})
        self.assertIsNone(query(doc, 'h', 'outline', with_coordinates=True)[0]['page'])

    @unittest.skipUnless(find_spec('docling'), 'Docling extraction requires optional dependencies')
    def test_multipart_object_through_tree_and_section_cli(self):
        from docling_core.types.doc import BoundingBox, DoclingDocument, ProvenanceItem

        from experiment import extract

        def part(page, left, origin='BOTTOMLEFT'):
            return ProvenanceItem(page_no=page, bbox=BoundingBox(l=left, t=42.5, r=75.5, b=14,
                                                                 coord_origin=origin), charspan=(0, 0))
        doc = DoclingDocument(name='fixture')
        heading = doc.add_heading(text='Раздел 1. Первый', prov=part(1, 0))
        picture = doc.add_picture()
        # A damaged entry has a page but no recoverable rectangle.
        picture.prov = [ProvenanceItem.model_construct(page_no=1, charspan=(0, 0)),
                        part(1, 10), part(2, 11, 'TOPLEFT'), part(2, 14, 'TOPLEFT')]
        unplaced = doc.add_picture()
        end = doc.add_heading(text='Раздел 2. Второй', prov=part(3, 0))
        rows = extract(doc, 'fixture', native_chunks=[])
        self.assertNotIn(unplaced.self_ref, [r['block_id'] for r in rows])
        scripts = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            blocks, tree = (Path(tmp) / name for name in ('blocks.gz', 'tree.gz'))
            with gzip.open(blocks, 'wt', encoding='utf-8') as stream:
                json.dump(dict(docling='fixture', core='fixture', blocks=rows), stream)
            subprocess.run([sys.executable, scripts / 'main_body.py', blocks, tree, '--start', heading.self_ref,
                            '--end', end.self_ref], check=True, cwd=tmp)
            blocks.unlink()
            own = json.loads(subprocess.check_output([sys.executable, scripts / 'section_query.py', tree,
                                                      heading.self_ref, 'own', '--with-coordinates'], cwd=tmp))
        self.assertEqual(own['figure_ids'], [picture.self_ref])
        self.assertEqual(own['coordinates'][picture.self_ref],
                         [location(1, 10), location(2, 11, 'TOPLEFT'), location(2, 14, 'TOPLEFT')])
