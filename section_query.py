"""Read a chapter outline, its text, or its paragraphs from a main_body export."""
import argparse
import gzip
import json

from section_chunks import PROSE, section_fragments


def query(document, heading_id, mode):
    if document['boundaries']['status'] == 'review':
        raise ValueError('Границы основной части требуют проверки.')
    rows = document['blocks']
    headings = {r['block_id']: r for r in rows if r['tree_type'] == 'heading' and r['zone'] == 'main'}
    if heading_id not in headings:
        raise ValueError(f'Заголовок основной части не найден: {heading_id}')
    if mode not in ('outline', 'text', 'paragraphs', 'own'):
        raise ValueError(f'Неизвестный вид запроса: {mode}')
    sections = document.get('sections')
    if sections is None or any('text_block_ids' not in s for s in sections):
        sections = section_fragments(rows)
    if mode == 'own':
        section = next((s for s in sections if s['heading_id'] == heading_id), None)
        if section is None:
            raise ValueError(f'Текст раздела не найден: {heading_id}')
        return {key: section[key] for key in ('document_id', 'heading_id', 'tree_path',
                                             'clean_text', 'text_block_ids', 'figure_ids', 'table_ids')}
    result = []
    for section in sections:
        path = section['tree_path']
        if heading_id not in path:
            continue
        ref = section['heading_id']
        if ref and mode != 'paragraphs':
            row = headings[ref]
            title = row.get('tree_title') or ' '.join(filter(None, (row.get('list_marker'), row['text_clean'])))
            result.append(dict(type='heading', text=title, block_id=ref, page=row['page'], tree_path=path))
        if mode == 'outline':
            continue
        for block in section['blocks']:
            if block['clean_text'] and (mode == 'text' or block['type'] in PROSE):
                result.append(dict(type=block['type'], text=block['clean_text'], block_id=block['block_id'],
                                   page=block['page'], tree_path=path))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tree')
    parser.add_argument('heading_id', help='block_id of the heading in this export')
    parser.add_argument('mode', choices=['outline', 'text', 'paragraphs', 'own'])
    args = parser.parse_args()
    with gzip.open(args.tree, 'rt', encoding='utf-8') as stream:
        document = json.load(stream)
    try:
        records = query(document, args.heading_id, args.mode)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(records, ensure_ascii=False, indent=2))
