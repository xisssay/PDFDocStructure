"""Reconstruct section ancestry from exported blocks. Run: python hierarchy.py in.csv out.csv"""
import argparse
import csv
import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

FIELDS = ['tree_type', 'tree_parent_id', 'tree_level', 'tree_path']
NUMBER = re.compile(r'^((?:[А-ЯЁA-Z]|\d+)(?:\.\d+)+|\d+)\.?\s+(?=\S)')
ROOT = re.compile(r'^(?:раздел|глава)\s+(\d+)\b|^приложение\s+([а-яёa-z])\b', re.I)
NAMED = {'введение', 'предисловие', 'область применения', 'содержание', 'оглавление',
         'заключение', 'библиография', 'принятые основные сокращения'}
FURNITURE = re.compile(r'^(?:ИТС(?:\s+НДТ)?\s+(?:\d+\s*[-–—]\s*\d+|\d{4})|\d+)$', re.I)
CAPTION = re.compile(
    r'^(?:(?:окончание|продолжение)\s+таблицы|т\s*а\s*б\s*л\s*и\s*ц\s*а|рисунок|рис\.)\s+[А-ЯA-Z\d]',
    re.I,
)
LIST_NUMBER = re.compile(r'(\d+)\.')
SECTION_FURNITURE = re.compile(
    r'^ИТС(?:\s+НДТ)?\s+\d+\s*[-–—]\s*\d{4}\s+(?=раздел\s+\d+\b(?!\.\d))',
    re.I,
)


def section_heading(text):
    return SECTION_FURNITURE.sub('', text, count=1)


def numbered_sections_in_lists(records):
    list_sizes = Counter(r.get('parent_ref') for r in records if r['modality'] == 'list_item')
    sections = {}
    child_number = ''
    child_page = None
    for row in reversed(records):
        text = ' '.join((row['text_clean'] or '').split())
        if row['modality'] == 'heading':
            number = NUMBER.match(text)
            child_number = number[1] if number else ''
            child_page = row.get('page')
        elif row['modality'] == 'list_item':
            marker = LIST_NUMBER.fullmatch((row.get('list_marker') or '').strip())
            group = row.get('parent_ref')
            # Require a following subsection to distinguish isolated titles from numbered requirements.
            if (marker and group and list_sizes[group] == 1 and child_number == marker[1] + '.1'
                    and child_page and row.get('page') == child_page and text and len(text.split()) <= 14
                    and text[-1] not in '.;:!?'):
                sections[row['block_id']] = marker[1]
                child_number = ''
    return sections


def reconstruct(rows, *, numbered_only=False, heading_overrides=(), stop_before=None):
    groups = defaultdict(list)
    ids = set()
    for row in rows:
        key = row['document_id'], row['block_id']
        if not all(key) or key in ids:
            raise ValueError(f'Empty or duplicate block key {key}')
        ids.add(key)
        groups[key[0]].append(row)
    for records in groups.values():
        records.sort(key=lambda r: int(r['sequence']))
        book = numbered_only and any(r.get('tree_chapter_number') for r in records)
        named_tree = numbered_only and any(r.get('tree_named_root') for r in records)
        recovered = {} if named_tree else numbered_sections_in_lists(records)
        stack = []  # (printed number or section name, block id)
        previous = None
        for r in records:
            seq = int(r['sequence'])
            if previous == seq:
                raise ValueError(f"Duplicate sequence {seq} in {r['document_id']}")
            previous = seq
            text = ' '.join((r['text_clean'] or '').split())
            name = text.casefold()
            block = r['document_id'], r['block_id']
            boundary = stop_before.get(block) if stop_before else None
            if boundary:
                parent, number = boundary
                for i, (_, ref) in enumerate(stack[:-1]):
                    if ref == parent:
                        active_number, active_ref = stack[i + 1]
                        if active_number != number and (r['document_id'], active_ref) in heading_overrides:
                            del stack[i + 1:]
                        break
            kind = r['modality']
            numbered_subheading = book and r.get('tree_numbered_subheading')
            if block in heading_overrides or (book and r.get('tree_chapter_number')) or numbered_subheading:
                kind = 'heading'
            key = None
            restored_number = recovered.get(r['block_id'])
            if kind in ('heading', 'text', 'list_item'):
                if FURNITURE.fullmatch(text):
                    kind = 'page_marker'
                elif CAPTION.match(text):
                    kind = 'caption'
                elif re.search(r'\.{3,}\s*(?:\d+|[IVXL]+)$', text):
                    kind = 'toc_entry'
                elif not numbered_only and name in NAMED:
                    stack.clear()
                    key = name
                elif restored_number and all(active != restored_number for active, _ in stack):
                    stack.clear()
                    key = restored_number
                elif kind == 'heading':
                    root = ROOT.match(section_heading(text) if numbered_only else text)
                    number = NUMBER.match(r['list_marker'] + ' ' + text if numbered_subheading else text)
                    if book and stack and len(stack[0][0]) == 1 and stack[0][0].isalpha():
                        prefix, sep, tail = text.replace('–', '-').partition('-')
                        if sep and prefix == stack[0][0]:
                            number = NUMBER.match(prefix + '.' + tail)
                    if book and not number:
                        number = re.match(r'^(\d+(?:\.\d+)+)(?=[А-ЯЁA-Z])', text)
                    questions = re.fullmatch(r'вопросы и задания к разделу (\d+)', name) if book else None
                    if named_tree and r.get('tree_named_root'):
                        stack.clear()
                        key = ''
                    elif book and r.get('tree_chapter_number'):
                        del stack[1 if named_tree and stack and stack[0][0] == '' else 0:]
                        key = r['tree_chapter_number']
                    elif named_tree and stack and r.get('tree_lab_subheading'):
                        del stack[r['tree_lab_subheading']:]
                        key = name
                    elif numbered_only and r.get('tree_closing_heading'):
                        stack.clear()
                        key = name
                    elif book and stack and r.get('tree_roman_subheading'):
                        del stack[1:]
                        key = name
                    elif book and r.get('tree_chapter_title_part'):
                        kind = 'section_title_part'
                    elif questions and stack and stack[0][0] == questions[1]:
                        del stack[1:]
                        kind = 'unresolved_heading'
                    elif root and (not book or root[2]):
                        stack.clear()
                        key = (root[1] or root[2]).upper()
                    elif numbered_only and (not number or '.' not in number[1]):
                        kind = 'unresolved_heading'
                    elif number:
                        key = number[1].upper()
                        while stack and not key.startswith(stack[-1][0] + '.'):
                            if named_tree and len(stack) == 1 and stack[0][0] == '':
                                break
                            if key.isdigit() and stack[-1][0] == 'предисловие':
                                break
                            stack.pop()
                    elif re.match(r'^[IVXLCDM]+\.\s+', text):
                        stack.clear()
                        key = text.split('.')[0]
                    elif stack and len(stack[0][0]) == 1 and stack[0][0].isalpha() and len(stack) == 1:
                        kind = 'section_title_part'
                    elif stack and stack[0][0] in ('оглавление', 'содержание'):
                        kind = 'text'
                    else:
                        level = max(1, int(r.get('heading_level') or 1))
                        del stack[level-1:]
                        key = name
            parent = stack[-1][1] if stack else ''
            if key is not None:
                kind = 'heading'
                stack.append((key, r['block_id']))
            yield {**r, 'tree_type': kind, 'tree_parent_id': parent,
                   'tree_level': len(stack) if kind == 'heading' else '',
                   'tree_path': json.dumps([item[1] for item in stack])}


def convert(source, target):
    if source.resolve() == target.resolve() or (target.exists() and source.samefile(target)):
        raise ValueError('Input and output must differ')
    csv.field_size_limit(sys.maxsize)
    with source.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        required = {'document_id', 'sequence', 'block_id', 'modality', 'text_clean'}
        if required.difference(fields) or set(FIELDS).intersection(fields):
            raise ValueError('Missing input fields or conflicting output columns')
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=target.parent,
                                         delete=False) as out:
            tmp = Path(out.name)
            try:
                writer = csv.DictWriter(out, fields + FIELDS)
                writer.writeheader()
                writer.writerows(reconstruct(reader))
                out.close()
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    args = parser.parse_args()
    convert(args.source, args.target)
