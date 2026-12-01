"""Audit Docling headings against PDF tags, bookmarks and the printed contents."""
import argparse
import gzip
import json
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from hierarchy import FURNITURE, NUMBER, ROOT, section_heading

LEADER = re.compile(r'^(.*?)\s*(?:\.{3,}|…+)\s*(\d+|[IVXLCDM]+)\s*$', re.I)


@dataclass
class Entry:
    title: str
    page: int | None
    level: int
    parent: int | None = None
    root: bool = False


def key(text):
    return re.sub(r'[\W_]', '', section_heading(' '.join(text.split())).casefold().replace('ё', 'е'))


def by_level(entries):
    stack = []
    for i, e in enumerate(entries):
        while stack and entries[stack[-1]].level >= e.level:
            stack.pop()
        e.root = e.level == 1
        e.parent = stack[-1] if stack and entries[stack[-1]].level + 1 == e.level else None
        stack.append(i)
    return entries


def tags(path):
    import pdfplumber
    import pikepdf

    with pikepdf.open(path) as pdf:
        root = pdf.Root.get('/StructTreeRoot')
        if root is None:
            return []
        page_by_ref = {p.obj.objgen: i for i, p in enumerate(pdf.pages, 1)}
        roles = root.get('/RoleMap', {})
        visited, items = set(), []
        stack = [(root, None, None)]
        while stack:
            node, page, current = stack.pop()
            if isinstance(node, pikepdf.Array):
                stack.extend((child, page, current) for child in reversed(list(node)))
            elif isinstance(node, pikepdf.Dictionary):
                if node.is_indirect:
                    if node.objgen in visited:
                        continue
                    visited.add(node.objgen)
                ref = node.get('/Pg')
                if isinstance(ref, pikepdf.Dictionary):
                    page = page_by_ref.get(ref.objgen)
                kind = str(node.get('/S', ''))
                match = re.fullmatch(r'/H([1-9]\d*)', str(roles.get(kind, kind)) if kind else '')
                if match:
                    current = []
                    items.append((int(match[1]), current))
                if '/K' in node:
                    stack.append((node['/K'], page, current))
                elif current is not None and page and '/MCID' in node and '/Stm' not in node:
                    current.append((page, int(node['/MCID'])))
            elif current is not None and page and isinstance(node, int):
                current.append((page, node))

    needed = defaultdict(set)
    for _, refs in items:
        for page, mcid in refs:
            needed[page].add(mcid)
    chars = defaultdict(list)
    with pdfplumber.open(path) as pdf:
        for number, ids in needed.items():
            page = pdf.pages[number - 1]
            for char in page.chars:
                if char['mcid'] in ids:
                    chars[number, char['mcid']].append(char['text'])
            page.close()
    entries = []
    for level, refs in items:
        pages = {p for p, _ in refs}
        title = ' '.join(''.join(chars[r]) for r in dict.fromkeys(refs))
        entries.append(Entry(title, next(iter(pages)) if len(pages) == 1 else None, level))
    return by_level(entries)


def printed_entries(text):
    # shortcut: dotted leaders and decimal section numbers, expand when other layouts enter the corpus.
    entries = []
    pending = []
    parents = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or FURNITURE.fullmatch(line) or line.casefold() in ('оглавление', 'содержание'):
            continue
        match = LEADER.fullmatch(line)
        if not match:
            if ROOT.match(line) or NUMBER.match(line):
                pending = [line]
            elif pending:
                pending.append(line)
            continue
        first, page = match.groups()
        if ROOT.match(first) or NUMBER.match(first):
            pending = []
        title = ' '.join([*pending, first]).strip()
        pending = []
        root = ROOT.match(title)
        number = NUMBER.match(title)
        code = root[1] if root and root[1] else number[1] if number else ''
        if not code or not code[0].isdigit():
            continue
        parent_code, _, _ = code.rpartition('.')
        if not parent_code:
            parents.clear()
        entries.append(Entry(title, int(page) if page.isdecimal() else None, code.count('.') + 1,
                             parents.get(parent_code), not parent_code))
        parents[code] = len(entries) - 1
    return entries


def printed(path, pages):
    if not pages:
        return []
    text = subprocess.check_output(['pdftotext', '-layout', '-f', str(min(pages)), '-l', str(max(pages)),
                                    str(path), '-'], text=True, encoding='utf-8')
    return printed_entries('\n'.join(page for i, page in enumerate(text.split('\f'), min(pages)) if i in pages))


def match_entries(entries, candidates, *, printed=False):
    by_title = defaultdict(list)
    for b in candidates:
        by_title[key(b['text_clean'])].append(b)
    titles = [key(e.title) for e in entries]
    offset = 0
    if printed:
        # shortcut: one offset per document, use page labels when pagination changes within the body.
        offsets = Counter()
        occurrences = Counter(titles)
        for e, title in zip(entries, titles):
            matches = by_title[title]
            if e.page and title and occurrences[title] == 1 and len(matches) == 1:
                offsets[matches[0]['page'] - e.page] += 1
        best = offsets.most_common(1)
        if not best or best[0][1] < max(3, sum(offsets.values()) * .8):
            return None, {}
        offset = best[0][0]
    matched = {}
    occurrences = Counter(zip(titles, (e.page for e in entries)))
    for i, (e, title) in enumerate(zip(entries, titles)):
        if not title or not e.page or e.page < 0 or occurrences[title, e.page] != 1:
            continue
        matches = [b for b in by_title[title] if b['page'] == e.page + offset]
        if len(matches) == 1:
            matched[i] = matches[0]['block_id']
    return offset, matched


def compare(rows, sources):
    candidates = [b for b in rows if b['zone'] == 'main'
                  and b['tree_type'] in ('heading', 'unresolved_heading')]
    evidence = defaultdict(list)
    metrics, unmatched = {}, {}
    for name, entries in sources.items():
        offset, matched = match_entries(entries, candidates, printed=name == 'printed')
        metrics[name] = dict(entries=len(entries), matched=len(matched), page_offset=offset)
        unmatched[name] = [dict(title=e.title, source_page=e.page, level=e.level)
                           for i, e in enumerate(entries) if i not in matched]
        for i, ref in matched.items():
            e = entries[i]
            parent = '' if e.root else matched.get(e.parent)
            evidence[ref].append(dict(source=name, title=e.title, source_page=e.page, level=e.level,
                                      parent=parent))
    results = []
    for b in candidates:
        items = evidence[b['block_id']]
        parents = {e['parent'] for e in items if e['parent'] is not None}
        status = 'unverified'
        reason = ''
        if parents:
            if b['tree_type'] == 'unresolved_heading':
                status, reason = 'review', 'heading_candidate'
            elif parents != {b['tree_parent_id']}:
                status, reason = 'review', 'parent_conflict'
            else:
                status = 'confirmed'
        results.append(dict(block_id=b['block_id'], page=b['page'], title=b['text_clean'],
                            tree_type=b['tree_type'], tree_parent=b['tree_parent_id'],
                            status=status, reason=reason, evidence=items))
    return dict(sources=metrics, headings=results, unmatched=unmatched)


def audit(path, rows):
    import fitz

    with fitz.open(path) as pdf:
        bookmarks = by_level([Entry(title, page, level) for level, title, page in pdf.get_toc()])
    toc_pages = {r['page'] for r in rows if r['zone'] == 'contents'}
    return compare(rows, dict(tags=tags(path), bookmarks=bookmarks, printed=printed(path, toc_pages)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', type=Path)
    parser.add_argument('body_export', type=Path, help='Gzip JSON produced by main_body.py')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    with gzip.open(args.body_export, 'rt', encoding='utf-8') as source:
        rows = json.load(source)['blocks']
    if args.output.exists() and any(args.output.samefile(p) for p in (args.pdf, args.body_export)):
        parser.error('Use a separate output file')
    result = audit(args.pdf, rows)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
