"""Attach reconstructed section paths to Docling chunks."""
import json
import math
import re
from collections import defaultdict
from itertools import groupby, pairwise

from hierarchy import FURNITURE
from object_refs import CAPTIONS, nearby


WORD = r'[А-Яа-яЁёA-Za-z]+'
WRAPPED_WORD = re.compile(rf'({WORD})([-\u00ad])[ \t]*\n[ \t]*({WORD})')
SOFT_WRAP = re.compile(r'(?<=[А-Яа-яЁёA-Za-z])\u00ad[ \t]+(?=[А-Яа-яЁёA-Za-z])')
SINGLE_BREAK = re.compile(r'(?<!\n)[ \t]*\n[ \t]*(?![ \t]*\n)')
PROSE = {'text', 'list_item'}
EXTRACTED_HYPHEN = re.compile(r'(?<=\w)hyphenminus|hyphenminus(?=\w)')


def _coordinate(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def valid_page(page):
    return type(page) is int and page >= 1


def valid_bbox(box):
    return (isinstance(box, dict) and box.get('coord_origin') in ('TOPLEFT', 'BOTTOMLEFT')
            and all(_coordinate(box.get(k)) for k in ('l', 't', 'r', 'b')))


def clean_block(block, known_words):
    kind, text = block['type'], block['text']
    if kind == 'footnote':
        return ''
    if kind in PROSE or kind == 'caption':
        text = EXTRACTED_HYPHEN.sub('-', text)
    if kind not in PROSE:
        return text
    if kind == 'list_item':
        text = re.sub(r'^\u00ad(?=\s)', '•', text)
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    def join_wrap(match):
        left, mark, right = match.groups()
        if mark == '\u00ad':
            return left + right
        if not right.islower() or right.casefold() in {'и', 'или', 'а', 'не', 'либо', 'and', 'or'}:
            return match[0]
        joined, hyphenated = (left + right).casefold(), (left + '-' + right).casefold()
        # shortcut: hard hyphens need a spelling witness in the document until layout or dictionary evidence is available.
        if joined in known_words and hyphenated not in known_words:
            return left + right
        return left + '-' + right

    text = WRAPPED_WORD.sub(join_wrap, text)
    text = SOFT_WRAP.sub('', text).replace('\u00ad', '')
    text = re.sub(r'(?m)^[ \t]+$', '', text)
    return SINGLE_BREAK.sub(' ', text).strip()


def running_its_captions(rows):
    """Match mislabelled ITS running heads against markers on other pages."""
    markers = defaultdict(list)
    captions = []
    seen_pages = set()
    for row in rows:
        page = row.get('page')
        if not valid_page(page):
            continue
        first = page not in seen_pages
        seen_pages.add(page)
        text = ' '.join(row['text_clean'].upper().split())
        if not text.startswith('ИТС ') or not FURNITURE.fullmatch(text):
            continue
        box = row.get('bbox')
        if (not isinstance(box, dict) or not _coordinate(box.get('t'))
                or box.get('coord_origin') not in ('TOPLEFT', 'BOTTOMLEFT')):
            continue
        key = (text, box['coord_origin'])
        if row['tree_type'] == 'caption':
            captions.append((key, box, first, row))
        elif row['tree_type'] in ('page_marker', 'page_header', 'heading', 'text'):
            markers[key].append((box, first, page))
    result = set()
    for key, box, first, row in captions:
        witnesses = set()
        for other, other_first, page in markers[key]:
            if page == row['page']:
                continue
            # A landscape page changes the PDF y coordinate of the same running head.
            same_margin = (first and other_first and _coordinate(other.get('l'))
                           and _coordinate(box.get('l')) and abs(box['l'] - other['l']) <= 2)
            if abs(box['t'] - other['t']) <= 2 or same_margin:
                witnesses.add(page)
            if len(witnesses) >= 2:
                result.add(row['block_id'])
                break
    return result


def inside_table(box, grid):
    if box['coord_origin'] != grid['coord_origin']:
        return False
    lo, hi = sorted((box['t'], box['b']))
    table_lo, table_hi = sorted((grid['t'], grid['b']))
    return grid['l'] <= box['l'] < box['r'] <= grid['r'] and table_lo <= lo < hi <= table_hi


def object_text_ids(rows):
    """Exclude object text using only the blocks in this contiguous fragment."""
    objects = {'figure', 'table'}
    attached = {ref for row in rows if row['tree_type'] in objects for ref in row.get('caption_ids', ())}
    boxes = {row['block_id']: row['bbox'] for row in rows
             if valid_page(row.get('page')) and valid_bbox(row.get('bbox'))}
    for left, right in pairwise(rows):
        if right['tree_type'] in objects:
            left, right = right, left
        kind = left['tree_type']
        if (kind in objects and right['tree_type'] == 'caption'
                and CAPTIONS[kind].match(right['text_clean'])
                and left['block_id'] in boxes and right['block_id'] in boxes
                and nearby(left, right, kind)):
            attached.add(right['block_id'])
    tables = defaultdict(list)
    for row in rows:
        if row['tree_type'] == 'table' and row['block_id'] in boxes:
            tables[row['page']].append(boxes[row['block_id']])
    for row in rows:
        box = boxes.get(row['block_id'])
        if row['tree_type'] in PROSE and box and any(inside_table(box, table) for table in tables[row['page']]):
            attached.add(row['block_id'])
    return attached


def section_fragments(rows, *, review=False):
    """Build consecutive runs of content with their source blocks in reading order."""
    rows = list(rows)
    running_heads = running_its_captions(rows)
    sections = []
    fragment = None
    for row in rows:
        kind = row['tree_type']
        if not review and row['zone'] != 'main':
            fragment = None
            continue
        if kind in ('page_marker', 'page_header', 'page_footer', 'toc_entry', 'section_title_part'):
            continue
        if row['block_id'] in running_heads:
            continue
        if review and kind in ('heading', 'text') and FURNITURE.fullmatch(row['text_clean'].strip()):
            continue

        heading = row['modality'] == 'heading' if review else kind == 'heading'
        path = [] if review else json.loads(row['tree_path'])
        if (heading or fragment is None or fragment['tree_path'] != path
                or fragment['document_id'] != row.get('document_id')):
            fragment = dict(document_id=row.get('document_id'), heading_id=row['block_id'] if heading else None,
                            tree_path=path, blocks=[])
            sections.append(fragment)
        if not heading:
            fragment['blocks'].append(row)
    known_words = {word.casefold() for section in sections for row in section['blocks']
                   if row['tree_type'] in PROSE for word in re.findall(rf'{WORD}(?:-{WORD})*', row['text_clean'])}
    for section in sections:
        source_rows = section['blocks']
        attached = object_text_ids(source_rows)
        section['blocks'] = []
        section['figure_ids'] = []
        section['table_ids'] = []
        for row in source_rows:
            kind, ref = row['tree_type'], row['block_id']
            block = dict(block_id=ref, page=row.get('page'), type=kind, text=row['text_clean'])
            if kind in ('figure', 'table'):
                section[f'{kind}_ids'].append(ref)
            block['clean_text'] = '' if ref in attached or kind in ('figure', 'table') else clean_block(block, known_words)
            section['blocks'].append(block)
        included = [block for block in section['blocks'] if block['clean_text']]
        section['text_block_ids'] = [block['block_id'] for block in included]
        section['clean_text'] = '\n\n'.join(block['clean_text'] for block in included)
        section['text'] = '\n\n'.join(block['text'] for block in section['blocks'] if block['text'])
    return sections


def section_chunks(sections):
    """Export consecutive section text with provenance for every included block."""
    chunks = []
    for section in sections:
        if not section['tree_path'] or not section['clean_text']:
            continue
        blocks = [block for block in section['blocks'] if block['clean_text']]
        chunks.append(dict(tree_path=section['tree_path'], text=section['clean_text'],
                           block_ids=[block['block_id'] for block in blocks],
                           pages=list(dict.fromkeys(block['page'] for block in blocks))))
    return chunks


def chunk_variants(doc, chunker, native_chunks, blocks):
    by_id = {row['block_id']: row for row in blocks}
    paths = {ref: tuple(json.loads(row['tree_path'])) for ref, row in by_id.items()}
    titles = {ref: row.get('tree_title') or ' '.join(filter(None, (row.get('list_marker'), row['text_clean'])))
              for ref, row in by_id.items() if row['tree_type'] == 'heading'}
    serializer = chunker.serializer_provider.get_serializer(doc=doc)
    native, reconstructed = [], []

    def record(items, text, headings, source):
        return dict(source_chunk=source, text=text, headings=headings,
                    block_ids=list(dict.fromkeys(item.self_ref for item in items)),
                    pages=sorted({p for item in items for prov in item.prov
                                  if valid_page(p := getattr(prov, 'page_no', None))}))

    for source, chunk in enumerate(native_chunks):
        items = chunk.meta.doc_items
        headings = chunk.meta.headings or []
        native.append(record(items, chunk.text, headings, source))
        parts = [(path, list(group)) for path, group in groupby(items, key=lambda i: paths.get(i.self_ref))]
        for path, group in parts:
            text = chunk.text
            if len(parts) > 1:
                # Reuse Docling's item serializer for tables, formulas, and list items.
                visited = set()
                text = '\n'.join(rendered for item in group
                                 if (rendered := serializer.serialize(item=item, visited=visited).text))
                if not text.strip():
                    raise ValueError(f'Unable to serialize part of native chunk {source}')
            section = [titles[ref] for ref in path] if path is not None else headings
            reconstructed.append(dict(record(group, text, section, source), tree_path=path))
    return dict(native_chunks=native, tree_chunks=reconstructed)
