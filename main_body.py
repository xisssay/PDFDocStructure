"""Partition a digital PDF's Docling export and build a tree for its numbered main body."""
import argparse
import gzip
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from object_refs import bibliography_references, resolve_references
from heading_evidence import key, match_entries, printed, printed_entries
from hierarchy import CAPTION, FURNITURE, NUMBER, ROOT, reconstruct, section_heading
from section_chunks import section_chunks, section_fragments

FRONT = {'содержание': 'contents', 'оглавление': 'contents', 'введение': 'introduction',
         'предисловие': 'preface', 'принятые основные сокращения': 'abbreviations',
         'область применения': 'scope'}
BACK = re.compile(r'^(?:библиография|библиографический список|список (?:использованных источников|литературы)|'
                  r'предметный указатель|алфавитный указатель|указатель|список источников)$', re.I)

DECIMAL_TITLE = re.compile(r'^(\d+)\.?\s+([А-ЯЁA-Z].*)$')
TOC_LEADER = re.compile(r'\s*(?:(?:\.\s*){3,}|…+)\s*(?:\d+)?\s*$')
ARTICLE_METHOD = {'методика экспериментов', 'методика эксперимента', 'условия и методика эксперимента',
                  'материалы и методы',
                  'экспериментальная часть'}
ARTICLE_RESULTS = {'результаты исследований', 'результаты исследования', 'результаты и обсуждение',
                   'результаты и их обсуждение', 'результаты'}
CLOSING = {'заключение', 'выводы', 'выводы и заключение'}

ROMAN_ORDER = 'I II III IV V VI VII VIII IX X XI XII XIII XIV XV XVI XVII XVIII XIX XX'.split()
ROMAN_HEADING = re.compile(r'^([IVXLCDM]+)\.\s+[А-ЯЁA-Z]')
NAMED_ROOT = re.compile(r'^(часть|лабораторная работа)\s+(?:№\s*)?([1-9]\d*)\b(?!\.\d)')
NUMBERED_APPENDIX = re.compile(r'^приложение\s+(?:(?:№|n)\s*)?1(?:$|\s+к\s+)', re.I)


def contents_roots(rows, names):
    """Match a complete decimal series to the contents on a different physical page."""
    contents_pages = {r['page'] for r, name in zip(rows, names)
                      if r['modality'] == 'heading' and FRONT.get(name) == 'contents'}
    if not contents_pages:
        return [], set()
    entries = defaultdict(list)
    candidates = defaultdict(list)
    for i, row in enumerate(rows):
        if row['modality'] not in ('heading', 'list_item', 'text'):
            continue
        title = ' '.join(filter(None, (row.get('list_marker'), row['text_clean'].strip())))
        if row['page'] in contents_pages:
            entries[row['page']].append(title)
        elif row['modality'] != 'text' and DECIMAL_TITLE.match(title):
            candidates[key(title)].append(i)
    confirmed = []
    for page, lines in entries.items():
        titles = []
        pending = []
        for line in lines:
            if BACK.fullmatch(line) or re.match(r'^приложение\b', line, re.I):
                break
            if NUMBER.match(line):
                if pending:
                    titles.append(' '.join(pending))
                pending = [line] if DECIMAL_TITLE.match(line) else []
            elif pending:
                pending.append(line)
            if pending and TOC_LEADER.search(line):
                titles.append(TOC_LEADER.sub('', ' '.join(pending)))
                pending = []
        if pending:
            titles.append(' '.join(pending))
        titles = [(m[1], key(title)) for title in titles if (m := DECIMAL_TITLE.match(title))]
        numbers = [str(n) for n in range(1, len(titles) + 1)]
        if len(titles) < 3 or [number for number, _ in titles] != numbers:
            continue
        hits = [candidates[title] for _, title in titles]
        if any(len(indices) != 1 for indices in hits):
            continue
        indices = [i for i, in hits]
        body_pages = {rows[i]['page'] for i in indices}
        if (indices != sorted(indices) or len(body_pages) < 2 or min(body_pages) <= page <= max(body_pages)
                or sum(rows[i]['modality'] == 'heading' for i in indices) < 3
                or any(not any(r['modality'] in ('text', 'list_item') and len(r['text_clean'].split()) >= 6
                               for r in rows[i + 1:j]) for i, j in zip(indices, indices[1:]))):
            continue
        confirmed.append((list(zip(indices, numbers)), {page}))
    return confirmed[0] if len(confirmed) == 1 else ([], set())


def article_roots(rows, names, pdf):
    headings = [(i, name) for i, name in enumerate(names) if rows[i]['modality'] == 'heading']
    introduction = [i for i, name in headings if name == 'введение']
    method = [i for i, name in headings if name in ARTICLE_METHOD]
    results = [i for i, name in headings if name in ARTICLE_RESULTS]
    closing = [i for i, name in headings if name in CLOSING]
    references = [i for i, name in headings if BACK.fullmatch(name) or name == 'литература']
    parts = (introduction, method, results, closing, references)
    if all(len(part) == 1 for part in parts):
        order = [part[0] for part in parts]
        if order == sorted(order) and all(
            any(r['modality'] == 'text' and len(r['text_clean'].split()) >= 6 for r in rows[i + 1:j])
            for i, j in zip(order, order[1:])
        ):
            return [(method[0], '1'), (results[0], '2')]
    if (pdf is None or len(introduction) != 1 or len(references) != 1
            or any(FRONT.get(name) == 'contents' for _, name in headings)):
        return []
    begin, stop = introduction[0], references[0]
    possible = [(i, name) for i, name in headings if begin < i < stop
                and name[:1].isalpha() and name not in FRONT
                and not FURNITURE.fullmatch(name) and not CAPTION.match(name)]
    if not possible:
        return []
    from font_tree import bold_headings

    confirmed = bold_headings(pdf, [rows[i] for i, _ in possible])
    sections = [(i, name) for i, name in possible if rows[i]['block_id'] in confirmed]
    if len(sections) < 2 or not re.fullmatch(r'(?:заключение|выводы)(?:\s+.+)?', sections[-1][1]):
        return []
    if len(sections) == 2 and sections[-1][1] not in CLOSING:
        return []
    points = [i for i, _ in sections] + [stop]
    if len(sections) == 2:
        points.insert(0, begin)
    if any(not any(r['modality'] in ('text', 'list_item') and len(r['text_clean'].split()) >= 6
                   for r in rows[i + 1:j]) for i, j in zip(points, points[1:])):
        return []
    return [(i, str(n)) for n, (i, _) in enumerate(sections, 1)]


def partition(blocks, start=None, end=None, *, pdf=None):
    rows = sorted(blocks, key=lambda b: int(b['sequence']))
    names = [' '.join((r['text_clean'] or '').split()).casefold().rstrip(':').rstrip() for r in rows]
    positions = {r['block_id']: i for i, r in enumerate(rows)}
    if (len(positions) != len(rows) or len({r['document_id'] for r in rows}) != 1
            or len({int(r['sequence']) for r in rows}) != len(rows)):
        raise ValueError('Expected one nonempty document with unique block IDs and sequences')
    if (start is not None and start not in positions) or (end is not None and end not in positions):
        raise ValueError('Unknown boundary block ID')

    def needs_review(reason=None):
        bounds = dict(status='review', start=None, end=None)
        if reason:
            bounds['reason'] = reason
        return bounds, [
            dict(r, zone='unclassified', tree_type=r['modality'], tree_level='',
                 tree_parent_id='', tree_path='[]') for r in rows
        ]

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
        plain = DECIMAL_TITLE.match(title)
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

    def has_first_subsection(i, j, chapter):
        for k in range(i + 1, j):
            row = rows[k]
            if row['modality'] != 'heading':
                continue
            if BACK.fullmatch(names[k]) or names[k] == 'литература' or names[k].startswith('приложение'):
                break
            number = NUMBER.match(row['text_clean'].strip())
            if number and number[1] == chapter + '.1' and has_body_text(k, j):
                return True
        return False

    series = [int(n) for _, n in decimal]
    if not roots and series == list(range(1, len(decimal) + 1)) and (
        len(decimal) >= 3 or (len(decimal) == 2 and not any(FRONT.get(n) == 'contents' for n in names)
                              and all(has_first_subsection(i, j, n) for (i, n), (j, _) in
                                      zip(decimal, decimal[1:] + [(len(rows), '')])))
    ):
        if (rows[decimal[0][0]]['page'] < rows[decimal[-1][0]]['page']
                and not any(r['modality'] == 'heading' and re.match(r'^приложение\b', n)
                            for r, n in zip(rows[:decimal[0][0]], names))
                and has_body_text(decimal[0][0], decimal[1][0])):
            roots = book_roots = decimal
    roman_end = None
    if not roots:
        appendix = next((i for i, name in enumerate(names) if NUMBERED_APPENDIX.match(name)
                         and rows[i]['modality'] in ('text', 'heading')), None)
        if appendix is not None:
            roman = [(i, match[1]) for i, r in enumerate(rows[:appendix])
                     if r['modality'] in ('heading', 'text')
                     and not re.search(r'\.{3,}|…', r['text_clean'])
                     and (match := ROMAN_HEADING.match(r['text_clean'].strip()))]
            # shortcut: use a consecutive I–XX series with tagged anchors and an explicit Appendix 1.
            if (len(roman) >= 3 and [number for _, number in roman] == ROMAN_ORDER[:len(roman)]
                    and all(rows[i]['modality'] == 'heading' for i, _ in roman[:3])
                    and rows[roman[0][0]]['page'] < rows[roman[-1][0]]['page']
                    and all(has_body_text(i, j) for (i, _), (j, _) in zip(roman, roman[1:] + [(appendix, '')]))):
                roots = book_roots = [(i, str(number)) for number, (i, _) in enumerate(roman, 1)]
                roman_end = appendix
    letter_groups = [(i, code) for (i, code), children in letter_sections.items()
                     if [n for _, n in children[:3]] == [1, 2, 3]
                     and rows[i]['page'] < rows[children[2][0]]['page']
                     and has_body_text(children[0][0], children[1][0])]
    letter_body = not roots and len(letter_groups) == 1
    if letter_body:
        roots = book_roots = letter_groups
    toc_heading_pages = {r['page'] for r, name in zip(rows, names)
                         if r['modality'] == 'heading' and FRONT.get(name) == 'contents'}
    named = [(i, *match.groups()) for i, (row, name) in enumerate(zip(rows, names))
             if row['modality'] == 'heading' and row['page'] not in toc_heading_pages
             and not re.search(r'\.{3,}|…', name) and (match := NAMED_ROOT.match(name))]
    named_style = None
    if named:
        labels = {label for _, label, _ in named}
        named_roots = [(i, number) for i, _, number in named]
        if (len(labels) == 1 and len(named_roots) >= 2
                and [int(n) for _, n in named_roots] == list(range(1, len(named_roots) + 1))
                and all(rows[i]['page'] < rows[j]['page'] and has_body_text(i, j)
                        for (i, _), (j, _) in zip(named_roots, named_roots[1:]))
                and has_body_text(named_roots[-1][0], len(rows))):
            named_style = next(iter(labels))
            chapters = styles['chapter'] or decimal
            book_roots = []
            if named_style == 'часть':
                previous_end = 0
                for (i, _), (j, _) in zip(named_roots, named_roots[1:] + [(len(rows), '')]):
                    group = [(k, int(n)) for k, n in chapters
                             if i < k < j and rows[k]['page'] not in toc_heading_pages]
                    if (not group or group[0][1] not in {1, previous_end + 1}
                            or any(right != left + 1 for (_, left), (_, right) in zip(group, group[1:]))):
                        return needs_review('ambiguous_named_roots')
                    previous_end = group[-1][1]
                    book_roots.extend((k, str(n)) for k, n in group)
            roots = named_roots
        elif start is None:
            return needs_review('ambiguous_named_roots')
    candidates = [i for (i, number), (_, following) in zip(roots, roots[1:])
                  if number == '1' and following == '2']
    if letter_body:
        candidates = [roots[0][0]]
    # Without another front-matter heading we cannot distinguish a tagged TOC from the body.
    if len(candidates) == 1:
        previous_front = next((FRONT[n] for n in reversed(names[:candidates[0]]) if n in FRONT), None)
        if previous_front == 'contents' and named_style is None and not (letter_body and not any(
                FRONT.get(names[i]) == 'contents' and rows[i]['page'] == rows[candidates[0]]['page']
                for i in range(candidates[0]))):
            candidates.clear()
    toc_pages = toc_heading_pages if named_style else set()
    if start is None and (len(candidates) != 1 or candidates[0] != roots[0][0]):
        confirmed_roots, toc_pages = contents_roots(rows, names)
        if not confirmed_roots and not roots:
            confirmed_roots = article_roots(rows, names, pdf)
        if confirmed_roots:
            roots = book_roots = confirmed_roots
            candidates = [roots[0][0]]
    if start is None and (len(candidates) != 1 or (len(roots) < 2 and not letter_body) or roots[0][0] != candidates[0]):
        return needs_review()
    first = positions[start] if start is not None else candidates[0]
    numbered_front = numbered_appendix = None
    if toc_pages and not named_style:
        if start is None and re.fullmatch(r'1\.?\s+введение', names[first]):
            numbered_front = first
            first = roots[1][0]
        if re.fullmatch(r'\d+\.?\s+приложения', names[roots[-1][0]]):
            numbered_appendix = roots[-1][0]
            roots = book_roots = roots[:-1]

    def back_zone(i, *, trailing=False):
        if i in (roman_end, numbered_appendix):
            return 'appendix'
        if rows[i]['page'] in toc_pages:
            return 'contents'
        if rows[i]['modality'] != 'heading':
            return None
        if trailing and FRONT.get(names[i]) == 'contents':
            return 'contents'
        if names[i] == 'информационные данные':
            return 'back'
        if (BACK.fullmatch(names[i]) or (book_roots and names[i] == 'литература')
                or (named_style == 'лабораторная работа' and key(names[i]) == 'литература')):
            return 'reference'
        match = ROOT.match(names[i])
        if match and match[2] and not re.search(r'\.{3,}|…', names[i]):
            return 'appendix'
        return None

    if book_roots and len(roots) >= 2 and not named_style:
        # Publisher notes can contain numbered items which Docling marked as chapters.
        notes = next((i for i in range(roots[1][0] + 1, len(rows))
                      if rows[i]['modality'] == 'heading' and names[i] == 'информационные данные'), None)
        if notes is not None:
            roots = book_roots = [(i, n) for i, n in roots if i < notes]
    last_root = max((i for i, _ in roots + book_roots if i >= first), default=first)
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
    closing = [i for i in range(last_root + 1, last)
               if rows[i]['modality'] == 'heading' and names[i] in CLOSING]
    if len(closing) == 1:
        i, = closing
        rows[i] = dict(rows[i], tree_closing_heading=True)
    if roman_end is not None and pdf is not None:
        from font_tree import bold_headings

        candidates = [
            r for r, text in zip(rows[first:last], names[first:last])
            if r['modality'] == 'heading' and not r.get('tree_chapter_number')
            and text[:1].isalpha() and text not in FRONT and not BACK.fullmatch(text)
            and not CAPTION.match(text) and not FURNITURE.fullmatch(text)
        ]
        confirmed = bold_headings(pdf, candidates, centered=True)
        for i in range(first, last):
            if rows[i]['block_id'] in confirmed:
                rows[i] = dict(rows[i], tree_roman_subheading=True)
    if toc_pages and pdf is not None and not named_style:
        from font_tree import bold_headings

        root_spans = [(i, n) for i, n in book_roots if first <= i < last]
        numbered_items = [r for (i, n), (j, _) in zip(root_spans, root_spans[1:] + [(last, '')])
                          for r in rows[i + 1:j] if r['modality'] == 'list_item'
                          and re.fullmatch(rf'{n}\.[1-9]\d*\.?', r.get('list_marker', ''))]
        confirmed = bold_headings(pdf, numbered_items)
        for i in range(first, last):
            if rows[i]['block_id'] in confirmed:
                rows[i] = dict(rows[i], tree_numbered_subheading=True)
    local_references = set()
    if named_style:
        for i, _ in roots:
            if first <= i < last:
                rows[i] = dict(rows[i], tree_named_root=True)
    if named_style == 'лабораторная работа':
        lab_candidates = []
        root_spans = [(i, n) for i, n in roots if first <= i < last]
        for (i, _), (j, _) in zip(root_spans, root_spans[1:] + [(last, '')]):
            reference = next((k for k in range(i + 1, j) if back_zone(k) == 'reference'), j)
            if not has_body_text(i, reference):
                return needs_review('ambiguous_named_roots')
            local_references.update(range(reference, j))
            lab_candidates.append([k for k in range(i + 1, reference)
                                   if rows[k]['modality'] == 'heading' and names[k][:1].isalpha()
                                   and not NUMBER.match(names[k]) and not CAPTION.match(names[k])
                                   and not re.match(r'^задача\s+\d+\b', names[k])])
        if pdf is not None:
            from font_tree import bold_headings

            confirmed = bold_headings(pdf, [rows[i] for group in lab_candidates for i in group])
            for group in lab_candidates:
                verified = [i for i in group if rows[i]['block_id'] in confirmed]
                uppercase = {i for i in verified if rows[i]['text_clean'].isupper()}
                nested = len(uppercase) >= 2 and verified[0] in uppercase
                for i in verified:
                    level = 2 if nested and i not in uppercase else 1
                    rows[i] = dict(rows[i], tree_lab_subheading=level)
    body = [rows[i] for i in range(first, last) if i not in local_references]
    rebuilt = {r['block_id']: r for r in reconstruct(body, numbered_only=True)}
    zone = 'front'
    result = []
    for i, r in enumerate(rows):
        if first <= i < last and i not in local_references:
            result.append(dict(rebuilt[r['block_id']], zone='main'))
            continue
        if i in local_references:
            zone = 'reference'
        elif r['page'] in toc_pages:
            zone = 'contents'
        elif i < first:
            if zone == 'contents' and toc_pages:
                zone = 'front'
            zone = 'introduction' if i == numbered_front else FRONT.get(names[i], zone)
        else:
            zone = back_zone(i, trailing=zone == 'reference') or (
                zone if zone in ('appendix', 'reference', 'contents') else 'back')
        result.append(dict(r, zone=zone, tree_type=r['modality'], tree_level='',
                           tree_parent_id='', tree_path='[]'))

    def boundary(i):
        if i < len(rows):
            row = rows[i]
            return dict(block_id=row['block_id'], page=row['page'],
                        text_clean=' '.join(filter(None, (row.get('list_marker'), row['text_clean']))))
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
    sibling_positions = {}
    for r in headings.values():
        number = NUMBER.match((r['text_clean'] or '').strip())
        if number:
            existing.add((r['tree_parent_id'], number[1]))
            sibling_positions[r['tree_parent_id'], number[1]] = int(r['sequence'])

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
        marker = row.get('list_marker', '').strip()
        list_title = (row['tree_type'] == row['modality'] == 'list_item' and len(title.split()) <= 20
                      and title and title[-1] not in '.;:!?' and not CAPTION.match(title)
                      and re.fullmatch(r'\d+(?:\.\d+)+\.?', marker))
        if list_title:
            title = marker + ' ' + title
        number = NUMBER.match(title)
        if not number or number[1] not in by_number:
            continue
        page, code, title_key = row['page'], number[1], key(title)
        identity = page, code, title_key
        if identity in targets:
            matches[identity].append(row)
        if list_title and identity in targets:
            prefix, _, part = code.rpartition('.')
            parent, = targets[identity] if len(targets[identity]) == 1 else ('',)
            prev = sibling_positions.get((parent, f'{prefix}.{int(part) - 1}'))
            following = sibling_positions.get((parent, f'{prefix}.{int(part) + 1}'))
            if (headings.get(parent, {}).get('tree_chapter_number') and prev is not None
                    and following is not None and prev < int(row['sequence']) < following
                    and parent in json.loads(row['tree_path'])):
                boundaries[row['document_id'], row['block_id']] = parent, code
        elif row['tree_type'] == row['modality'] == 'text':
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
    prepared = [dict(r, tree_numbered_subheading=True, tree_title=r['list_marker'].strip() + ' ' + r['text_clean'])
                if r['block_id'] in recovered and r['modality'] == 'list_item' else r for r in main]
    updated = {r['block_id']: r for r in reconstruct(prepared, numbered_only=True, heading_overrides=overrides,
                                                     stop_before=stop_before)}
    return [updated.get(r['block_id'], r) for r in rows], [r['block_id'] for r in main if r['block_id'] in recovered]


def partial_tree(rows):
    """Keep independently supported chapter spans after global boundary detection fails."""
    index_pages = {r['page'] for r in rows if r['modality'] == 'document_index'}
    toc_pages = {r['page'] for r in rows if (r['modality'] == 'heading' or r['page'] in index_pages)
                 and FRONT.get(r['text_clean'].strip().casefold()) == 'contents'}
    if not toc_pages:
        return None
    by_page = defaultdict(list)
    for row in rows:
        by_page[row['page']].append(row['text_clean'].strip())
    for page in sorted(by_page):
        lines = by_page[page]
        leaders = sum(bool(TOC_LEADER.search(line)) for line in lines)
        if page - 1 in toc_pages and (page in index_pages or (leaders >= 3 and leaders * 2 > len(lines))):
            toc_pages.add(page)
    toc_titles = set()
    for page in sorted(toc_pages):
        pending = ''
        for line in by_page[page]:
            if NUMBER.match(line) or NAMED_ROOT.match(line.casefold()):
                pending = line
            elif pending:
                pending += ' ' + line
            if TOC_LEADER.search(line):
                toc_titles.add(key(TOC_LEADER.sub('', pending).strip()))
                pending = ''
    # An OCR index may expose one word per block instead of complete entries.
    index_text = [' '.join(re.findall(r'[^\W_]+', ' '.join(by_page[p]).casefold()))
                  for p in index_pages & toc_pages]
    roots = defaultdict(list)
    for i, row in enumerate(rows):
        title = row['text_clean'].strip()
        if row['modality'] != 'heading' or row['page'] <= max(toc_pages):
            continue
        named = NAMED_ROOT.match(title.casefold())
        plain = re.match(r'^([1-9]\d*)\.?\s+\S', title)
        if not (named or plain):
            continue
        tokens = ' '.join(re.findall(r'[^\W_]+', title.casefold()))
        if key(title) not in toc_titles and not any(f' {tokens} ' in f' {page} ' for page in index_text):
            continue
        if named and named[1] == 'часть':
            roots['part'].append((i, int(named[2])))
        elif plain:
            roots['chapter'].append((i, int(plain[1])))
    confirmed = {}
    for style, series in roots.items():
        numbers = [n for _, n in series]
        if numbers[:2] != [1, 2] or numbers != sorted(set(numbers)):
            continue
        for (i, n), (j, following) in zip(series, series[1:]):
            if following != n + 1 or rows[i]['page'] >= rows[j]['page']:
                continue
            children = [m[1] for r in rows[i + 1:j] if r['modality'] == 'heading'
                        and (m := NUMBER.match(r['text_clean'].strip())) and m[1].count('.') == 1]
            if children[:2] != [f'{n}.1', f'{n}.2'] or any(not code.startswith(f'{n}.') for code in children):
                continue
            if sum(r['modality'] == 'text' and len(r['text_clean'].split()) >= 6 for r in rows[i:j]) < 2:
                continue
            flag = {'tree_named_root': True} if style == 'part' else {'tree_chapter_number': str(n)}
            confirmed.update((r['block_id'], dict(r, zone='main'))
                             for r in reconstruct([dict(rows[i], **flag), *rows[i + 1:j]], numbered_only=True))
    if not confirmed:
        return None

    result = [confirmed.get(r['block_id'], dict(r, zone='contents' if r['page'] in toc_pages else 'unclassified'))
              for r in rows]
    ranges = []
    for row in result:
        if row['zone'] != 'unclassified':
            continue
        seq = int(row['sequence'])
        if not ranges or seq != ranges[-1]['end_sequence'] + 1:
            ranges.append(dict(start_sequence=seq, start_page=row['page']))
        ranges[-1].update(end_sequence=seq, end_page=row['page'])
    return dict(status='partial', start=None, end=None, review_ranges=ranges), result, []


def build_tree(raw, pdf=None, start=None, end=None):
    bounds, rows = partition(raw, start, end, pdf=pdf)
    if bounds.get('reason') == 'ambiguous_named_roots':
        return partial_tree(rows) or (bounds, rows, [])
    if pdf is not None and (bounds['status'] == 'review' or (start and not any(
            r.get('tree_chapter_number') or ROOT.match(section_heading(r['text_clean']))
            for r in rows if r['zone'] == 'main' and r['tree_type'] == 'heading'))):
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
    if bounds['status'] == 'review':
        return partial_tree(rows) or (bounds, rows, [])
    contents = [r for r in rows if r['zone'] == 'contents']
    if not contents:
        return bounds, rows, []
    lines = (' '.join(filter(None, (r.get('list_marker'), r['text_clean']))) for r in contents)
    rebuilt, recovered = restore_from_contents(rows, printed_entries('\n'.join(lines)))
    if pdf is not None and any(
        r['zone'] == 'main' and r['tree_type'] == r['modality'] == 'text'
        and (number := NUMBER.match(r['text_clean'].strip())) and '.' in number[1] for r in rebuilt
    ):
        # A partial Docling contents can omit a misclassified subsection.
        enriched, from_pdf = restore_from_contents(rows, printed(pdf, {r['page'] for r in contents}))
        if from_pdf:
            return bounds, enriched, from_pdf
    return bounds, rebuilt, recovered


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
    sections = section_fragments(blocks, review=boundaries['status'] == 'review')
    output = dict(docling=document['docling'], core=document['core'], ocr=False,
                  boundaries=boundaries, blocks=blocks,
                  sections=sections, section_chunks=section_chunks(sections),
                  figure_references=resolve_references(blocks, 'figure'),
                  table_references=resolve_references(blocks, 'table'),
                  bibliography_references=bibliography_references(blocks, args.pdf))
    if recovered or args.pdf is not None:
        output['recovered_headings'] = recovered
    with NamedTemporaryFile(dir=args.target.parent, delete=False) as f:
        pending = Path(f.name)
    try:
        with gzip.open(pending, 'wt', encoding='utf-8') as f:
            json.dump(output, f, ensure_ascii=False)
        pending.replace(args.target)
    finally:
        pending.unlink(missing_ok=True)
