"""Partition a digital PDF's Docling export and build a tree for its numbered main body."""
import argparse
import gzip
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from heading_evidence import key, match_entries, printed
from hierarchy import NUMBER, ROOT, reconstruct, section_heading

FRONT = {'содержание': 'contents', 'оглавление': 'contents', 'введение': 'introduction',
         'предисловие': 'preface', 'принятые основные сокращения': 'abbreviations',
         'область применения': 'scope'}
BACK = re.compile(r'^(?:библиография|список (?:использованных источников|литературы)|'
                  r'предметный указатель|алфавитный указатель|указатель|список источников)$', re.I)


def partition(blocks, start=None, end=None):
    rows = sorted(blocks, key=lambda b: int(b['sequence']))
    names = [' '.join((r['text_clean'] or '').split()).casefold() for r in rows]
    positions = {r['block_id']: i for i, r in enumerate(rows)}
    if (len(positions) != len(rows) or len({r['document_id'] for r in rows}) != 1
            or len({int(r['sequence']) for r in rows}) != len(rows)):
        raise ValueError('Expected one nonempty document with unique block IDs and sequences')
    if (start is not None and start not in positions) or (end is not None and end not in positions):
        raise ValueError('Unknown boundary block ID')

    roots = []
    for i, (r, text) in enumerate(zip(rows, names)):
        if r['modality'] == 'heading' and not re.search(r'\.{3,}|…', text):
            match = ROOT.match(section_heading(text))
            if match and match[1]:
                roots.append((i, match[1]))
    styles = defaultdict(list)
    letter_roots = {}
    letter_sections = defaultdict(list)
    for i, r in enumerate(rows):
        title = ' '.join((r['text_clean'] or '').split())
        if r['modality'] != 'heading' or re.search(r'\.{3,}|…', title):
            continue
        chapter = re.match(r'^г\s*л\s*а\s*в\s*а\s+(\d+)\b', title, re.I)
        plain = re.match(r'^(\d+)\.?\s+([А-ЯЁA-Z].*)$', title)
        letter = re.match(r'^([А-ЯЁA-Z])\.\s+[А-ЯЁA-Z]', title)
        child = re.match(r'^([А-ЯЁA-Z])[-–](\d+)\.?\s+\S', title)
        if letter:
            letter_roots[letter[1]] = i
        if child and child[1] in letter_roots:
            letter_sections[letter_roots[child[1]], child[1]].append((i, int(child[2])))
        if plain:
            styles['decimal'].append((i, plain[1]))
        if chapter:
            styles['chapter'].append((i, chapter[1]))
        elif plain and plain[2].isupper():
            styles['plain'].append((i, plain[1]))
    book_roots = []
    for group in sorted((g for style, g in styles.items() if style != 'decimal'), key=lambda g: g[0][0]):
        if ([n for _, n in group[:2]] == ['1', '2']
                and (not roots or group[0][0] <= roots[0][0])):
            book_roots = roots = group
            break
    # Sentence-case titles also occur in lists. Require a complete ascending series across pages.
    decimal = styles['decimal']
    def has_body_text(begin, stop):
        return any(r['modality'] == 'text' and len((r['text_clean'] or '').split()) >= 6
                   and not re.search(r'\.{3,}|…', r['text_clean']) for r in rows[begin + 1:stop])

    if not roots and len(decimal) >= 3 and [int(n) for _, n in decimal] == list(range(1, len(decimal) + 1)):
        if (rows[decimal[0][0]]['page'] < rows[decimal[-1][0]]['page']
                and not any(r['modality'] == 'heading' and re.match(r'^приложение\b', n)
                            for r, n in zip(rows[:decimal[0][0]], names))
                and has_body_text(decimal[0][0], decimal[1][0])):
            roots = book_roots = decimal
    letter_groups = [(i, code) for (i, code), children in letter_sections.items()
                     if [n for _, n in children[:3]] == [1, 2, 3]
                     and rows[i]['page'] < rows[children[2][0]]['page']
                     and has_body_text(children[0][0], children[1][0])]
    letter_body = not roots and len(letter_groups) == 1
    if letter_body:
        roots = book_roots = letter_groups
    candidates = [i for (i, number), (_, following) in zip(roots, roots[1:])
                  if number == '1' and following == '2']
    if letter_body:
        candidates = [roots[0][0]]
    # Without another front-matter heading we cannot distinguish a tagged TOC from the body.
    if len(candidates) == 1:
        previous_front = next((FRONT[n] for n in reversed(names[:candidates[0]]) if n in FRONT), None)
        if previous_front == 'contents' and not (letter_body and not any(
                FRONT.get(names[i]) == 'contents' and rows[i]['page'] == rows[candidates[0]]['page']
                for i in range(candidates[0]))):
            candidates.clear()
    def needs_review():
        return dict(status='review', start=None, end=None), [
            dict(r, zone='unclassified', tree_type=r['modality'], tree_level='',
                 tree_parent_id='', tree_path='[]') for r in rows
        ]
    if start is None and (len(candidates) != 1 or (len(roots) < 2 and not letter_body) or roots[0][0] != candidates[0]):
        return needs_review()
    first = positions[start] if start is not None else candidates[0]

    def back_zone(i):
        if rows[i]['modality'] != 'heading':
            return None
        if BACK.fullmatch(names[i]) or (book_roots and names[i] in ('литература', 'заключение')):
            return 'reference'
        match = ROOT.match(names[i])
        if match and match[2] and not re.search(r'\.{3,}|…', names[i]):
            return 'appendix'
        return None

    last_root = max((i for i, _ in roots if i >= first), default=first)
    last = positions[end] if end is not None else next(
        (i for i in range(last_root + 1, len(rows)) if back_zone(i)), len(rows)
    )
    if book_roots and end is None and last == len(rows) and any(
        re.match(r'^приложение\s+\d+\b', n) for n in names[last_root + 1:]
    ):
        return needs_review()
    if first >= last:
        raise ValueError('Body start must precede the end')
    for i, number in book_roots:
        if first <= i < last:
            rows[i] = dict(rows[i], tree_chapter_number=number)
            if re.fullmatch(r'г\s*л\s*а\s*в\s*а\s+\d+', names[i]):
                j = i + 1
                while j < last and re.fullmatch(r'[_—–-]+', names[j]):
                    j += 1
                if (j < last and rows[j]['page'] == rows[i]['page'] and rows[j]['modality'] == 'heading'
                        and rows[j]['text_clean'].isupper() and not NUMBER.match(names[j])):
                    rows[i]['tree_title'] = 'Глава ' + number + '. ' + rows[j]['text_clean']
                    rows[j] = dict(rows[j], tree_chapter_title_part=True)
    rebuilt = {r['block_id']: r for r in reconstruct(rows[first:last], numbered_only=True)}
    zone = 'front'
    result = []
    for i, r in enumerate(rows):
        if first <= i < last:
            result.append(dict(rebuilt[r['block_id']], zone='main'))
            continue
        if i < first:
            zone = FRONT.get(names[i], zone)
        else:
            zone = back_zone(i) or (zone if zone in ('appendix', 'reference') else 'back')
        result.append(dict(r, zone=zone, tree_type=r['modality'], tree_level='',
                           tree_parent_id='', tree_path='[]'))

    def boundary(i):
        if i < len(rows):
            return {k: rows[i][k] for k in ('block_id', 'page', 'text_clean')}
        return None

    return dict(status='manual' if start is not None or end is not None else 'auto',
                start=boundary(first), end=boundary(last)), result


def restore_from_contents(rows, entries):
    main = [r for r in rows if r['zone'] == 'main']
    headings = {r['block_id']: r for r in main if r['tree_type'] == 'heading'}
    offset, matched = match_entries(entries, headings.values(), printed=True)
    if offset is None:
        return rows, []

    existing = set()
    for r in headings.values():
        number = NUMBER.match((r['text_clean'] or '').strip())
        if number:
            existing.add((r['tree_parent_id'], number[1]))

    # shortcut: recover only dotted subsections with an existing parent, revisit missing whole branches separately.
    targets = defaultdict(list)
    by_number = defaultdict(list)
    for i, entry in enumerate(entries):
        parent = matched.get(entry.parent)
        number = NUMBER.match(entry.title)
        if i in matched or parent is None or not entry.page or not number or '.' not in number[1]:
            continue
        parent_text = section_heading(' '.join(headings[parent]['text_clean'].split()))
        parent_number = ROOT.match(parent_text) or NUMBER.match(parent_text)
        if (parent_number and number[1].rpartition('.')[0] == parent_number[1]
                and (parent, number[1]) not in existing):
            page, title = entry.page + offset, key(entry.title)
            targets[page, number[1], title].append(parent)
            by_number[number[1]].append((page, title, parent))

    matches = defaultdict(list)
    boundaries = {}
    for row in main:
        title = (row['text_clean'] or '').strip()
        number = NUMBER.match(title)
        if not number or number[1] not in by_number:
            continue
        page, code, title_key = row['page'], number[1], key(title)
        identity = page, code, title_key
        if identity in targets:
            matches[identity].append(row)
        if row['tree_type'] == row['modality'] == 'text':
            path = json.loads(row['tree_path'])
            parents = {parent for expected_page, expected_title, parent in by_number[code]
                       if (page == expected_page or title_key == expected_title) and parent in path}
            if len(parents) == 1:
                boundaries[row['document_id'], row['block_id']] = parents.pop(), code

    plausible = Counter(boundaries.values())
    recovered = set()
    for identity, found in matches.items():
        if len(found) != 1 or len(targets[identity]) != 1:
            continue
        row, = found
        boundary = boundaries.get((row['document_id'], row['block_id']))
        if boundary and plausible[boundary] == 1 and boundary[0] == targets[identity][0]:
            recovered.add(row['block_id'])
    if not recovered:
        return rows, []

    # An unresolved sibling can end a recovered branch without becoming a tree node.
    overrides = {(r['document_id'], r['block_id']) for r in main if r['block_id'] in recovered}
    stop_before = {block: boundary for block, boundary in boundaries.items() if block not in overrides}
    updated = {r['block_id']: r for r in reconstruct(main, numbered_only=True, heading_overrides=overrides,
                                                     stop_before=stop_before)}
    return [updated.get(r['block_id'], r) for r in rows], [r['block_id'] for r in main if r['block_id'] in recovered]


def build_tree(raw, pdf=None, start=None, end=None):
    bounds, rows = partition(raw, start, end)
    if pdf is None:
        return bounds, rows, []
    if bounds['status'] == 'review' or (start and not any(
            r.get('tree_chapter_number') or ROOT.match(section_heading(r['text_clean']))
            for r in rows if r['zone'] == 'main' and r['tree_type'] == 'heading')):
        from font_tree import apply_styles, font_sections

        detected = font_sections(pdf, rows, FRONT, BACK, start, end)
        if detected:
            first, last, styles, toc = detected
            bounds, rows = partition(rows, rows[first]['block_id'], rows[last]['block_id'] if last < len(rows) else None)
            if not start and not end:
                bounds['status'] = 'auto'
            bounds['method'] = 'contents_and_font'
            for r in rows:
                if r['page'] in toc and r['zone'] != 'main':
                    r['zone'] = 'contents'
            apply_styles(rows, styles)
            return bounds, rows, list(styles)
    pages = {r['page'] for r in rows if r['zone'] == 'contents'}
    rows, recovered = restore_from_contents(rows, printed(pdf, pages))
    return bounds, rows, recovered


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--start', help='First main-body block ID, inclusive')
    parser.add_argument('--end', help='First excluded block ID')
    parser.add_argument('--pdf', type=Path, help='Original digital PDF for heading recovery from its printed contents')
    args = parser.parse_args()
    if args.pdf is not None and not args.pdf.is_file():
        parser.error('The original PDF file is required for --pdf')
    inputs = [args.source] if args.pdf is None else [args.source, args.pdf]
    if any(p.resolve() == args.target.resolve() or (args.target.exists() and p.samefile(args.target)) for p in inputs):
        parser.error('Use a separate output file')
    with gzip.open(args.source, 'rt', encoding='utf-8') as f:
        document = json.load(f)
    if document.get('ocr'):
        parser.error('Run Docling with OCR disabled')
    boundaries, blocks, recovered = build_tree(document['blocks'], args.pdf, args.start, args.end)
    # The section tree is now scoped to the main body. Export only the fields this stage owns.
    output = dict(docling=document['docling'], core=document['core'], ocr=False,
                  boundaries=boundaries, blocks=blocks)
    if args.pdf is not None:
        output['recovered_headings'] = recovered
    with NamedTemporaryFile(dir=args.target.parent, delete=False) as f:
        pending = Path(f.name)
    try:
        with gzip.open(pending, 'wt', encoding='utf-8') as f:
            json.dump(output, f, ensure_ascii=False)
        pending.replace(args.target)
    finally:
        pending.unlink(missing_ok=True)
