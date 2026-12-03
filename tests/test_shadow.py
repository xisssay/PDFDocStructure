import json
import unittest
from unittest.mock import patch

import fitz
from shadow import boundaries, combine, front_ids, match, run_shadow, stream
from section_chunks import section_fragments


def row(id, seq, text, page=1, kind='heading', zone='unclassified', parent='', path=()):
    return dict(block_id=id,document_id='test',sequence=seq,text_clean=text,page=page,modality=kind,
                tree_type=kind,zone=zone,tree_parent_id=parent,tree_level=len(path),tree_path=json.dumps(path))


def styles(r):
    return dict(bold=True,pt=12)


def box(r):
    return fitz.Rect(20,20+14*r['sequence'],110,31+14*r['sequence'])


class ShadowTest(unittest.TestCase):
    def test_preface_excludes_confirmed_run_but_not_real_introduction(self):
        rows = [row('pre',0,'Предисловие'),row('dev',1,'2 Информация о разработчиках'),
                row('root',2,'Раздел 2 Введение в физику',2),
                row('child',3,'2.1 Основы',2),row('nested',4,'2.1.1 Первое правило',2)]
        front = front_ids(rows,styles,{})
        self.assertEqual(front,{'pre','dev'})
        nodes,pending,_ = stream(rows,{},front,styles)
        boundaries(nodes,pending)
        self.assertEqual(nodes['child']['proposal_parent'],'root')
        self.assertEqual(nodes['child']['own_end'],'nested')
        self.assertIsNone(nodes['child']['branch_end'])
        self.assertEqual(front_ids(rows[:2],styles,{}),set())
        self.assertEqual(front_ids([dict(r,page=1) for r in rows],styles,{}),set())
        nodes,pending,decisions = stream(rows,{'nested':('root',0)},front,styles)
        self.assertNotIn('nested',nodes)
        self.assertTrue(any(d['reason']=='conflict' for d in decisions if d['result']=='review'))

    def test_composite_requires_adjacent_aligned_bold_lines(self):
        a,b = row('a',0,'ГЛАВА 4'),row('b',1,'РАСЧЁТ ПАРАМЕТРОВ')
        rows,aliases = combine([a,b],styles,box)
        self.assertEqual(aliases,{'b':'a'})
        self.assertEqual(rows[0]['source_ids'],['a','b'])
        for changed in (dict(b,page=2),dict(b,sequence=2),dict(b,text_clean='4.1 Независимый заголовок'),
                        dict(b,text_clean='Рисунок 1 Схема'),dict(b,modality='list_item')):
            self.assertEqual(combine([a,changed],styles,box)[1],{})
        self.assertEqual(combine([a,b],styles,lambda r:box(r)+(150,0,150,0) if r is b else box(r))[1],{})
        self.assertEqual(combine([a,b],lambda r:dict(bold=False,pt=12),box)[1],{})

    def test_boundary_can_be_absent_and_bookmark_never_sets_it(self):
        rows = [row('root',0,'Глава 1 Расчёты'),row('s',1,'1.1 Методы'),
                row('equation',2,'(1.10)',kind='text'),row('fig',3,'Рисунок 1 Схема'),
                row('orphan',4,'1.1.4.2 Нет родителя'),row('end',5,'1.2 Результаты')]
        marks = {'equation':('s',0),'fig':('s',1)}
        nodes,pending,_ = stream(rows,marks,set(),styles)
        self.assertEqual(set(nodes),{'root','s','end'})
        boundaries(nodes,pending)
        self.assertIsNone(nodes['s']['own_end'])
        nodes,pending,_ = stream([r for r in rows if r['block_id']!='orphan'],marks,set(),styles)
        boundaries(nodes,pending)
        self.assertEqual(nodes['s']['own_end'],'end')
        for mark in (dict(title='1.1 Методы',page=2,internal=True),
                     dict(title='1.1 Похожие методы',page=1,internal=True)):
            self.assertEqual(match(rows,[mark])[0],{})

    def test_real_copy_rejects_change_to_existing_text(self):
        rows = [row('root',0,'Глава 1 Расчёты',zone='main',path=('root',)),
                row('s',1,'1.1 Методы',zone='main',parent='root',path=('root','s')),
                row('new',2,'1.1.1 Кандидат',kind='text',zone='main',parent='s',path=('root','s')),
                row('body',3,'Этот абзац принадлежал прежнему подразделу.',kind='text',zone='main',
                    parent='s',path=('root','s')),
                row('end',4,'1.2 Результаты',zone='main',parent='root',path=('root','end'))]
        with fitz.open() as doc, patch('shadow.typography',side_effect=lambda r,p:styles(r)):
            doc.new_page()
            result = run_shadow({'status':'auto'},rows,doc)
        self.assertTrue(result['blocked'])
        self.assertNotEqual(result['prospective'],rows)
        self.assertEqual(result['rows'],rows)
        self.assertEqual(result['fragments'],section_fragments(rows))


if __name__ == '__main__':
    unittest.main()
