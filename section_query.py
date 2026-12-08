"""Read a section or its subtree from a main_body export."""
import argparse
import gzip
import json

from section_chunks import PROSE, section_fragments, valid_bbox, valid_page


def _rectangle(fragment):
    if not isinstance(fragment, dict):
        return None
    page, bbox = fragment.get('page'), fragment.get('bbox')
    if valid_page(page) and valid_bbox(bbox):
        return dict(page=page, bbox={k: bbox[k] for k in ('l', 't', 'r', 'b')},
                    coord_origin=bbox['coord_origin'])
    return None


def block_coordinates(row):
    parts = row.get('provenance')
    if not isinstance(parts, list) or not parts:
        parts = [row]
    rectangles = [_rectangle(part) for part in parts]
    if rectangles[0] is None:
        # Older readers use the separately saved first location.
        first = _rectangle(row)
        if first is not None and first not in rectangles:
            rectangles[0] = first
    return [rect for rect in rectangles if rect is not None]


def query(document, heading_id, mode, *, with_coordinates=False):
    if document['boundaries']['status'] == 'review':
        raise ValueError('Границы основной части требуют проверки.')
    rows = document['blocks']
    headings = {r['block_id']: r for r in rows if r['tree_type'] == 'heading' and r['zone'] == 'main'}
    if heading_id not in headings:
        raise ValueError(f'Заголовок основной части не найден: {heading_id}')
    if mode not in ('outline', 'text', 'paragraphs', 'own'):
        raise ValueError(f'Неизвестный вид запроса: {mode}')
    if with_coordinates:
        by_id = {row['block_id']: row for row in rows}

        def locate(ref):
            return block_coordinates(by_id.get(ref, {}))

    sections = document.get('sections')
    if sections is None or any('text_block_ids' not in s for s in sections):
        sections = section_fragments(rows)
    if mode == 'own':
        section = next((s for s in sections if s['heading_id'] == heading_id), None)
        if section is None:
            raise ValueError(f'Текст раздела не найден: {heading_id}')
        output = {key: section[key] for key in ('document_id', 'heading_id', 'tree_path',
                                               'clean_text', 'text_block_ids', 'figure_ids', 'table_ids')}
        if with_coordinates:
            output['coordinates'] = {ref: locate(ref) for field in ('text_block_ids', 'figure_ids', 'table_ids')
                                     for ref in output[field]}
            output['heading_coordinates'] = locate(heading_id)
        return output
    result = []
    for section in sections:
        path = section['tree_path']
        if heading_id not in path:
            continue
        ref = section['heading_id']
        if ref and mode != 'paragraphs':
            row = headings[ref]
            title = row.get('tree_title') or ' '.join(filter(None, (row.get('list_marker'), row['text_clean'])))
            result.append(dict(type='heading', text=title, block_id=ref, page=row.get('page'), tree_path=path))
        if mode == 'outline':
            continue
        for block in section['blocks']:
            included = block['clean_text'] and (mode == 'text' or block['type'] in PROSE)
            object_record = with_coordinates and mode == 'text' and block['type'] in ('figure', 'table')
            if included or object_record:
                result.append(dict(type=block['type'], text=block['clean_text'], block_id=block['block_id'],
                                   page=block.get('page'), tree_path=path))
    if with_coordinates:
        for record in result:
            record['coordinates'] = locate(record['block_id'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tree')
    parser.add_argument('heading_id', help='block_id of the heading in this export')
    parser.add_argument('mode', choices=['outline', 'text', 'paragraphs', 'own'])
    parser.add_argument('--with-coordinates', action='store_true', help='include saved PDF block coordinates')
    args = parser.parse_args()
    with gzip.open(args.tree, 'rt', encoding='utf-8') as stream:
        document = json.load(stream)
    try:
        records = query(document, args.heading_id, args.mode, with_coordinates=args.with_coordinates)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(records, ensure_ascii=False, indent=2))
