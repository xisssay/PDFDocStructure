"""Resolve numbered references to figures, tables and bibliography entries in one document."""
import re
import subprocess
from collections import Counter, defaultdict
from itertools import pairwise

from heading_evidence import key

NUMBER = r'(?:[А-ЯЁA-Z]\.\s*)?\d+(?:\.\d+)*'
CAPTIONS = {
    'figure': re.compile(rf'^\s*(?:рисунок|рис\.)\s*({NUMBER})(?![\w]|\.\d)', re.I),
    'table': re.compile(rf'^\s*(?:таблица|табл\.)\s*({NUMBER})(?![\w]|\.\d)', re.I),
}
MENTION = re.compile(
    rf'\b(?:(?P<figure>рисунок|рисунк(?:а|у|е|ом|и|ов|ам|ами|ах)|рис\.)'
    rf'|(?P<table>таблиц(?:а|ы|е|у|ей|ам|ами|ах)?|табл\.))\s*'
    rf'(?P<number>{NUMBER})(?![\w]|\.\d)(?P<range>\s*[-–—]\s*{NUMBER})?'
    r'|\[\s*(?P<citation>[1-9]\d*)\s*\]', re.I
)


def mention_kind(match):
    if match['citation']:
        return 'bibliography'
    return 'figure' if match['figure'] else 'table'


def mention_number(match):
    return match['citation'] or number_key(match['number'])


def number_key(value):
    return ''.join(value.upper().split())


def nearby(target, caption, kind):
    if target['page'] != caption['page'] or not target.get('bbox') or not caption.get('bbox'):
        return False
    a, b = target['bbox'], caption['bbox']
    horizontal = min(a['r'], b['r']) - max(a['l'], b['l'])
    a0, a1 = sorted((a['b'], a['t']))
    b0, b1 = sorted((b['b'], b['t']))
    gap = max(b0 - a1, a0 - b1)
    # shortcut: use nearby blocks for older exports until Docling caption IDs are available.
    if kind == 'table':
        # The opening table caption is above the grid in the older exports.
        gap = b0 - a1 if a.get('coord_origin') == 'BOTTOMLEFT' else a0 - b1
    return a.get('coord_origin') == b.get('coord_origin') and horizontal > 0 and -3 <= gap <= 80


def resolve_references(rows, target_kind):
    """Return one record per explicit mention, including candidates for review."""
    captions = {}
    targets = {}
    for row in rows:
        kind = row['tree_type']
        if kind == 'caption':
            match = CAPTIONS[target_kind].match(row['text_clean'])
            if match:
                captions[row['block_id']] = number_key(match[1])
        elif kind == target_kind:
            targets[row['block_id']] = row

    by_caption = defaultdict(list)
    for target_id, target in targets.items():
        for caption_id in target.get('caption_ids', ()):
            if caption_id in captions:
                by_caption[caption_id].append(target_id)

    visible = (r for r in rows if r['tree_type'] not in {'page_marker', 'page_header', 'page_footer'})
    adjacent = defaultdict(list)
    for left, right in pairwise(visible):
        if right['block_id'] in targets:
            left, right = right, left
        if left['block_id'] in targets and right['block_id'] in captions and nearby(left, right, target_kind):
            adjacent[right['block_id']].append(left['block_id'])

    candidates = {cid: by_caption.get(cid) or adjacent[cid] for cid in captions}
    uses = Counter(fid for fids in candidates.values() for fid in fids)
    by_number = defaultdict(list)
    for caption_id, number in captions.items():
        by_number[number].append(caption_id)

    links = []
    for row in rows:
        if row['tree_type'] not in {'text', 'list_item'} or row['zone'] not in {'main', 'unclassified'}:
            continue
        for match in MENTION.finditer(row['text_clean']):
            if mention_kind(match) != target_kind:
                continue
            number = mention_number(match)
            caption_ids = by_number[number]
            link = dict(source_block_id=row['block_id'], source_page=row['page'],
                        text=match[0], number=number, status='review')
            if match['range']:
                link['reason'] = 'number_range'
            elif len(caption_ids) != 1:
                link['reason'] = 'duplicate_caption_number' if caption_ids else 'caption_missing'
            else:
                caption_id, = caption_ids
                fids = candidates[caption_id]
                link['caption_id'] = caption_id
                if len(fids) == 1 and uses[fids[0]] == 1:
                    link.update(status='resolved', target_block_id=fids[0], target_page=targets[fids[0]]['page'])
                else:
                    link['reason'] = f'ambiguous_{target_kind}' if fids else f'{target_kind}_missing'
            links.append(link)
    return links


ENTRY = re.compile(r'^\s*(?:\[([1-9]\d*)\]|([1-9]\d*)[.)])\s+(\S.*)')
LIST_MARKER = re.compile(r'(?:\[([1-9]\d*)\]|([1-9]\d*)[.)])')


def bibliography_references(rows, pdf=None):
    """Match bracketed citations to numbered entries in the bibliography zone."""
    entries = defaultdict(list)
    by_page = defaultdict(list)
    for row in rows:
        if row['zone'] != 'reference' or row['modality'] not in {'text', 'list_item'}:
            continue
        direct = ENTRY.match(row['text_clean'])
        marker = LIST_MARKER.fullmatch(row.get('list_marker') or '')
        if direct or marker:
            match = direct or marker
            entries[match[1] or match[2]].append(row)
        else:
            by_page[row['page']].append(row)

    if by_page and pdf is not None:
        first, last = min(by_page), max(by_page)
        layout = subprocess.check_output(['pdftotext', '-layout', '-f', str(first), '-l',
                                          str(last), str(pdf), '-'], encoding='utf-8')
        for page, text in enumerate(layout.split('\f'), first):
            printed = defaultdict(list)
            for match in filter(None, map(ENTRY.match, text.splitlines())):
                prefix = key(match[3])
                if len(prefix) >= 12:
                    printed[match[1] or match[2]].append(prefix)
            unnumbered = [(row, key(row['text_clean'])) for row in by_page.get(page, ())]
            candidates = {}
            for number, prefixes in printed.items():
                candidates[number] = [row for row, title in unnumbered
                                      if any(title.startswith(prefix) for prefix in prefixes)]
            uses = Counter(row['block_id'] for matched in candidates.values() for row in matched)
            for number, matched in candidates.items():
                if len(matched) == 1 and uses[matched[0]['block_id']] == 1 and len(printed[number]) == 1:
                    entries[number].append(matched[0])

    links = []
    for row in rows:
        if row['zone'] not in {'main', 'appendix', 'introduction', 'scope', 'preface', 'unclassified'}:
            continue
        if row['tree_type'] not in {'text', 'list_item', 'caption'}:
            continue
        for match in MENTION.finditer(row['text_clean']):
            number = match['citation']
            if number is None:
                continue
            targets = entries[number]
            link = dict(source_block_id=row['block_id'], source_page=row['page'],
                        text=match[0], number=number, status='review')
            if len(targets) == 1:
                target, = targets
                link.update(status='resolved', target_block_id=target['block_id'], target_page=target['page'])
            else:
                link['reason'] = 'duplicate_entry_number' if targets else 'entry_unverified'
            links.append(link)
    return links
