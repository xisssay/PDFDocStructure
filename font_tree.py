"""Rebuild sections whose titles are confirmed by a printed table of contents."""
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from statistics import median

from heading_evidence import key
from section_chunks import valid_bbox


def contents_titles(pdf, pages):
    layout = subprocess.check_output(['pdftotext', '-layout', str(pdf), '-'], encoding='utf-8').split('\f')
    titles, used = set(), set()
    for first in sorted(pages):
        for n in range(first, len(layout) + 1):
            lines = layout[n - 1].splitlines()
            leader = r'(?:\s{2,}|(?:[.…]\s*){2,})(\d+)\s*$'
            if n != first and sum(bool(re.search(leader, line.strip())) for line in lines) < 2:
                break
            used.add(n)
            previous = ''
            for line in lines:
                line = line.strip()
                if not line:
                    previous = ''
                    continue
                m = re.search(leader, line)
                title = line[:m.start()] if m else line
                titles.add(key(title))
                if previous:
                    titles.add(key(previous + ' ' + title))
                previous = '' if m else title
    return titles, used


def heading_styles(pdf, candidates):
    raw = subprocess.check_output(['pdftohtml', '-xml', '-i', '-zoom', '1', '-stdout', str(pdf)])
    fonts, styles = {}, {}
    by_page = defaultdict(list)
    for row in candidates:
        by_page[row['page']].append(row)
    try:
        document = ET.fromstring(raw)
    except ET.ParseError:
        return styles
    for page in document.findall('page'):
        for spec in page.findall('fontspec'):
            fonts[spec.get('id')] = float(spec.get('size')), 'bold' in spec.get('family').lower()
        for row in by_page[int(page.get('number'))]:
            box = row.get('bbox')
            if not valid_bbox(box):
                continue
            y1, y2 = sorted((box['t'], box['b']))
            if box['coord_origin'] == 'BOTTOMLEFT':
                y1, y2 = float(page.get('height')) - y2, float(page.get('height')) - y1
            text, weights = [], Counter()
            for span in page.findall('text'):
                x = float(span.get('left')) + float(span.get('width')) / 2
                y = float(span.get('top')) + float(span.get('height')) / 2
                if box['l'] - 2 <= x <= box['r'] + 2 and y1 - 2 <= y <= y2 + 2:
                    value = ''.join(span.itertext())
                    text.append(value)
                    weights[fonts[span.get('font')]] += len(value.strip())
            if weights and key(''.join(text)) == key(row['text_clean']):
                styles[row['block_id']] = weights.most_common(1)[0][0]
    return styles


def bold_headings(pdf, candidates, *, centered=False):
    """Confirm Docling heading candidates against the PDF text and geometry."""
    if not candidates:
        return set()
    import fitz

    confirmed = set()
    centers = {}
    with fitz.open(pdf) as document:
        for row in candidates:
            box = row.get('bbox')
            if not box or not 1 <= row['page'] <= len(document):
                continue
            page = document[row['page'] - 1]
            if page.rotation:
                continue
            left, right = box['l'], box['r']
            middle = (left + right) / 2
            if centered and abs(middle - page.rect.width / 2) > 3:
                if row['page'] not in centers:
                    # Use long lines to find the center of the text area on asymmetric pages.
                    long_lines = [(line['bbox'][0] + line['bbox'][2]) / 2
                                  for block in page.get_text('dict')['blocks']
                                  for line in block.get('lines', ())
                                  if line['bbox'][2] - line['bbox'][0] >= page.rect.width * .63]
                    centers[row['page']] = median(long_lines) if len(long_lines) >= 5 else page.rect.width / 2
                if abs(middle - centers[row['page']]) > 3:
                    continue
            top, bottom = sorted((box['t'], box['b']))
            if box['coord_origin'] == 'BOTTOMLEFT':
                top, bottom = page.rect.height - bottom, page.rect.height - top
            clip = fitz.Rect(left - 2, top - 2, right + 2, bottom + 2)
            spans = [span for block in page.get_text('dict', clip=clip)['blocks']
                     for line in block.get('lines', ()) for span in line['spans'] if span['text'].strip()]
            title = ' '.join(filter(None, (row.get('list_marker'), row['text_clean'])))
            if (spans and all(span['flags'] & fitz.TEXT_FONT_BOLD for span in spans)
                    and key(' '.join(span['text'] for span in spans)) == key(title)):
                confirmed.add(row['block_id'])
    return confirmed


def font_sections(pdf, rows, front, back, start, end):
    toc = {r['page'] for r in rows if key(r['text_clean'] or '') in ('оглавление', 'содержание')
           and r['modality'] == 'heading'}
    if not toc:
        return None
    titles, toc = contents_titles(pdf, toc)
    candidates = [r for r in rows if r['modality'] == 'heading' and r['page'] not in toc
                  and key(r['text_clean']) in titles and not re.match(r'^\d+(?:[.\s]|$)', r['text_clean'].strip())
                  and r['text_clean'].strip().casefold() not in front
                  and not back.fullmatch(r['text_clean'].strip())]
    counts = Counter(key(r['text_clean']) for r in candidates)
    candidates = [r for r in candidates if counts[key(r['text_clean'])] == 1]
    if len(candidates) < 3:
        return None
    styles = heading_styles(pdf, candidates)
    frequencies = Counter(styles.values())
    # shortcut: require two observable ranks until single-style hierarchies have independent evidence.
    if len(frequencies) < 2 or max(frequencies.values()) < 2:
        return None
    ids = {r['block_id']: i for i, r in enumerate(rows)}
    first = ids[start] if start else min((ids[ref] for ref in styles), default=len(rows))
    if not start and styles[rows[first]['block_id']] != max(styles.values()):
        return None
    last = ids[end] if end else next((i for i in range(first + 1, len(rows))
                                      if rows[i]['page'] in toc or (rows[i]['modality'] == 'heading'
                                      and back.fullmatch(rows[i]['text_clean'].strip()))), len(rows))
    styles = {ref: style for ref, style in styles.items() if first <= ids[ref] < last}
    if len(styles) < 3 or len({rows[ids[ref]]['page'] for ref in styles}) < 2:
        return None
    return first, last, styles, toc


def apply_styles(rows, styles):
    stack = []
    for row in rows:
        if row['zone'] != 'main':
            continue
        ref = row['block_id']
        if ref in styles:
            while stack and styles[stack[-1]] <= styles[ref]:
                stack.pop()
            row.update(tree_type='heading', tree_parent_id=stack[-1] if stack else '', tree_level=len(stack) + 1)
            stack.append(ref)
        else:
            row.update(tree_parent_id=stack[-1] if stack else '', tree_level='')
            if row['tree_type'] == 'heading':
                row['tree_type'] = 'unresolved_heading'
        row['tree_path'] = json.dumps(stack)
