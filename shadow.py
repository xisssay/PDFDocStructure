"""Read-only section proposals on copies of Docling blocks."""
import argparse
import gzip
import json
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import fitz

from heading_evidence import key
from hierarchy import CAPTION, FURNITURE
from main_body import build_tree
from section_chunks import section_fragments

KINDS = {'heading', 'text', 'list_item'}
CODE = re.compile(r'^(?:(?:глава|раздел|часть)\s+)?(\d+(?:\.\d+)*)\.?(?=\s|$)', re.I)


def title(row):
    return row.get('tree_title') or ' '.join(filter(None, (row.get('list_marker'), row['text_clean'])))


def identity(text, page):
    return page, code(text), key(text)


def code(text):
    match = CODE.match(' '.join(text.split()))
    return match[1] if match else None


def bookmarks(pdf):
    stack = []
    result = []
    for level, text, page, dest in pdf.get_toc(simple=False):
        while stack and result[stack[-1]]['level'] >= level:
            stack.pop()
        point = dest.get('to')
        action = pdf.xref_get_key(dest['xref'], 'A/S')[1] if dest.get('xref') else None
        internal = dest.get('kind') == fitz.LINK_GOTO or action == '/GoTo'
        result.append(dict(level=level, title=' '.join(text.split()), page=page,
                           parent=stack[-1] if stack and result[stack[-1]]['level'] == level-1 else None,
                           y=point.y if point is not None and internal else None,
                           internal=internal, view=dest.get('view')))
        stack.append(len(result)-1)
    return result


def match(rows, marks):
    candidates = defaultdict(list)
    for row in rows:
        value = title(row)
        if (row['modality'] in KINDS and row.get('zone') not in {'contents','front','back','reference'}
                and not CAPTION.match(value) and 3 <= len(key(value)) and len(value.split()) <= 38
                and not re.search(r'\.{3,}|…', value)):
            candidates[identity(value,row['page'])].append(row)
    counts = Counter(identity(b['title'],b['page']) for b in marks if b['internal'])
    matches = {}
    first = min((r['page'] for r in rows), default=1)
    last = max((r['page'] for r in rows), default=0)
    diagnostics = Counter()
    for i,b in enumerate(marks):
        ident = identity(b['title'],b['page'])
        found = candidates[ident]
        if not b['internal'] or b['page'] < 1:
            diagnostics['not_internal'] += 1
        elif not first <= b['page'] <= last:
            diagnostics['outside_block_span'] += 1
        elif counts[ident] != 1:
            diagnostics['duplicate_bookmark'] += 1
        elif len(found) != 1:
            diagnostics['missing_or_ambiguous_block'] += 1
        else:
            matches[i] = found[0]
            diagnostics['matched'] += 1
    return matches, diagnostics


def pdf_box(row, pdf):
    box = row.get('bbox')
    if not box or not 1 <= row['page'] <= len(pdf):
        return None
    page = pdf[row['page']-1]
    if page.rotation:
        return None
    top, bottom = sorted((box['t'], box['b']))
    if box['coord_origin'] == 'BOTTOMLEFT':
        top,bottom = page.rect.height-bottom,page.rect.height-top
    return fitz.Rect(box['l'],top,box['r'],bottom)


def typography(row, pdf):
    box = pdf_box(row, pdf)
    if not box:
        return None
    box += (-2,-2,2,2)
    page = pdf[row['page']-1]
    spans = [span for block in page.get_text('dict', clip=box, flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)['blocks']
             for line in block.get('lines',()) for span in line['spans'] if span['text'].strip()]
    if not spans or key(' '.join(span['text'] for span in spans)) != key(title(row)):
        return None
    return dict(bold=all(span['flags'] & fitz.TEXT_FONT_BOLD for span in spans),
                pt=max(round(span['size'],1) for span in spans))


def existing(rows):
    return {r['block_id']:dict(r, proposal_parent=r['tree_parent_id'])
            for r in rows if r['zone']=='main' and r['tree_type']=='heading'}


ROOT_LABEL = re.compile(r'^(?:глава|раздел|часть)\s+\d+\.?$',re.I)
ROOT_TITLE = re.compile(r'^(?:глава|раздел|часть)\s+(\d+)\.?\s+\S',re.I)
RULE_CHILD = re.compile(r'^[А-ЯЁA-Z]{2,8}\s+(\d+)[-–](\d+)\.?\s+\S')
EQUATION = re.compile(r'^\(?\s*[\d.]+\s*\)?$')
NONBODY = {'contents','front','preface','reference','appendix','back'}


def lexical(row):
    value = title(row).strip()
    return (bool(value) and row['modality'] in {'heading','text','list_item'}
            and not (CAPTION.match(value) or FURNITURE.fullmatch(value) or EQUATION.fullmatch(value)
                     or re.search(r'\.{3,}|…',value)))


def combine(rows, styles, box):
    aliases = {}
    joined = []
    previous = None
    for row in rows:
        if previous and previous['sequence'] + 1 == row['sequence'] and previous['page'] == row['page']:
            prefix, suffix = title(previous), title(row)
            label = ROOT_LABEL.fullmatch(prefix) and previous['modality'] == row['modality'] == 'heading'
            wrapped = code(prefix) and '.' in code(prefix) and prefix.isupper() and suffix.isupper()
            compatible = (label or wrapped) and not code(suffix) and lexical(row) and row['modality'] != 'list_item'
            if compatible and row['zone'] == previous['zone'] and len(suffix.split()) <= 20:
                a,b = box(previous),box(row)
                s,t = styles(previous),styles(row)
                if (a and b and s and t and s['bold'] and t['bold'] and abs(s['pt']-t['pt']) <= 2
                        and abs(a.x0-b.x0) <= max(2,s['pt']*.75)
                        and 0 <= b.y0-a.y1 <= max(a.height,b.height)*1.8
                        and min(a.x1,b.x1)-max(a.x0,b.x0) >= min(a.width,b.width)*.75):
                    refs = [previous['block_id'],row['block_id']]
                    joined[-1] = dict(previous,tree_title=prefix.rstrip()+' '+suffix.strip(),source_ids=refs)
                    aliases[row['block_id']] = previous['block_id']
                    joined.append(dict(row,shadow_continuation=True))
                    previous = None
                    continue
        joined.append(row)
        previous = row
    return joined,aliases


def front_ids(rows, styles, linked):
    prefaces = [r for r in rows if r['modality']=='heading' and title(r).strip().casefold() in
                {'предисловие','preface'}]
    anchors = [r for r in rows if ROOT_TITLE.match(title(r)) and lexical(r)
               and (r['modality']=='heading' or (r['block_id'] in linked and styles(r) and styles(r)['bold']))]
    if len(prefaces) != 1 or not anchors:
        return set()
    begin = prefaces[0]['sequence']
    end = anchors[0]['sequence']
    if end <= begin or anchors[0]['page'] <= prefaces[0]['page']:
        return set()
    return {r['block_id'] for r in rows if begin <= r['sequence'] < end
            and r['zone'] in ('unclassified','front','preface')}


def from_marks(marks, matched, rows, aliases):
    by_ref = {r['block_id']:r for r in rows}
    linked = {}
    for i,row in matched.items():
        mark = marks[i]
        ref = aliases.get(row['block_id'],row['block_id'])
        parent = matched.get(mark['parent'])
        prev = linked.get(ref)
        parent_ref = aliases.get(parent['block_id'],parent['block_id']) if parent else None
        if prev and prev[0] != parent_ref and parent_ref != ref:
            linked[ref] = (None,'conflict')
        elif not prev or parent_ref != ref:
            linked[ref] = (parent_ref if parent_ref in by_ref else None,i)
    return linked


def filtered_overlay(rows, marks, front, aliases, matched):
    visible = {r['block_id']:r for r in rows if r['block_id'] not in front and not r.get('shadow_continuation')}
    linked = from_marks(marks,matched,rows,aliases)
    result = {}
    for ref,(parent,source) in linked.items():
        if ref not in visible or source=='conflict':
            continue
        if parent not in visible:
            parent = None
        if parent and visible[parent]['sequence']>=visible[ref]['sequence']:
            parent = None
        if not parent and marks[source]['level']!=1:
            continue
        result[ref] = dict(visible[ref],proposal_parent=parent or '')
        if parent and parent not in result:
            result[parent] = dict(visible[parent],proposal_parent=None)
    return result


def stream(rows, linked, front, styles):
    accepted = {}
    pending = []
    decisions = []
    stack = []
    for row in rows:
        ref = row['block_id']
        if row.get('shadow_continuation') or ref in front or row['zone'] in NONBODY or not lexical(row):
            continue
        text = title(row)
        number = code(text)
        labelled = ROOT_TITLE.match(text)
        special = RULE_CHILD.match(text)
        bookmark, source = linked.get(ref,(None,None))
        raw_heading = row['modality']=='heading'
        style = styles(row) if not raw_heading and (number or special or bookmark or labelled) else None
        strong_text = style and style['bold'] and len(text.split()) <= (38 if labelled else 24)
        upper_numbered = bool(number and '.' in number and text.isupper() and len(text.split())<=24)
        bookmarked_heading = bool(upper_numbered and style and bookmark and source!='conflict')
        candidates = []
        if labelled and (raw_heading or (strong_text and source is not None)):
            candidates.append(('', 'structural_label'))
        elif number and '.' in number or special:
            expected = special[1] if special else number.rpartition('.')[0]
            aims = [n for n in stack if n['code']==expected]
            if len(aims)==1 and (raw_heading or strong_text or bookmarked_heading):
                candidates.append((aims[0]['block_id'],'active_numbered_parent'))
        if (bookmark in {n['block_id'] for n in stack} and (raw_heading or strong_text or bookmarked_heading)
                and row['modality'] != 'list_item'):
            candidates.append((bookmark,'bookmark_with_layout'))
        parents = {a for a,_ in candidates}
        if len(parents)!=1:
            if (len(parents)>1 or (raw_heading and (number or source is not None or special))
                    or (strong_text and number and '.' in number) or upper_numbered):
                pending.append(row)
                decisions.append(dict(block=ref,page=row['page'],title=text,
                                      options=candidates,result='review',reason='conflict' if parents else 'parent_or_role_unconfirmed'))
            continue
        parent, = parents
        if not parent and not labelled:
            continue
        if parent:
            stack = stack[:next(i for i,n in enumerate(stack) if n['block_id']==parent)+1]
        else:
            stack = []
        value = dict(row,proposal_parent=parent,code=number or (special[1]+'.'+special[2] if special else None),
                     path=[n['block_id'] for n in stack]+[ref],evidence=[b for _,b in candidates])
        accepted[ref] = value
        decisions.append(dict(block=ref,page=row['page'],title=text,options=candidates,result='accepted',
                              source_ids=row.get('source_ids',[ref])))
        stack.append(value)
    return accepted,pending,decisions


def boundaries(nodes, pending):
    ordered = sorted(nodes.values(),key=lambda n:n['sequence'])
    for i,node in enumerate(ordered):
        following = ordered[i+1:]
        own = following[0] if following else None
        branch = next((r for r in following if node['block_id'] not in r['path']),None)
        for key,candidate in [('own_end',own),('branch_end',branch)]:
            blocked = candidate and any(node['sequence']<r['sequence']<candidate['sequence'] for r in pending)
            node[key] = candidate['block_id'] if candidate and not blocked else None


def copy_tree(rows,nodes,base,front,aliases,stop):
    """Actually materialize proposals in a copy so fragment regressions are measurable."""
    output = []
    active = None
    for row in rows:
        ref = row['block_id']
        if ref in nodes:
            if ref in base:
                active = None
                output.append(row)
                continue
            active = nodes[ref]
            output.append(dict(row,tree_title=title(active),tree_type='heading',zone='main',
                               tree_parent_id=active['proposal_parent'],tree_level=len(active['path']),
                               tree_path=json.dumps(active['path']),source_ids=active.get('source_ids',[ref])))
            continue
        if ref in aliases and aliases[ref] in nodes and aliases[ref] not in base:
            output.append(dict(row,tree_type='section_title_part',zone='main'))
            continue
        if ref in front or row['zone'] in NONBODY or (base and row['zone']!='main'):
            active = None
        if not active:
            output.append(row)
            continue
        if ref in stop and not base:
            active = None
            output.append(row)
        else:
            kind = 'unresolved_heading' if row['tree_type']=='heading' else row['tree_type']
            output.append(dict(row,zone='main',tree_type=kind,tree_parent_id=active['block_id'],
                               tree_path=json.dumps(active['path'])))
    return output


def run_shadow(bounds,rows,pdf=None,ocr=False):
    old_base = existing(rows)
    original = {r['block_id']:r for r in rows}

    @lru_cache(maxsize=None)
    def style_for(ref):
        return typography(original[ref],pdf) if pdf is not None and not ocr else None

    def style(row):
        return style_for(row['block_id'])

    marks = bookmarks(pdf) if pdf is not None else []
    matched,_ = match(rows,marks)
    linked = from_marks(marks,matched,rows,{})
    front = front_ids(rows,style,linked)
    joined,aliases = combine(rows,style,lambda r:pdf_box(r,pdf) if pdf is not None else None)
    if pdf is not None and not old_base:
        zoned = filtered_overlay(rows,marks,front,{},matched)
        composite = filtered_overlay(joined,marks,front,aliases,matched)
    else:
        zoned = composite = old_base
    linked = from_marks(marks,matched,joined,aliases)
    proposed,pending,decisions = stream(joined,linked,front,style)
    boundaries(proposed,pending)
    base = {k:dict(v,path=json.loads(v['tree_path'])) for k,v in old_base.items()}
    trial = dict(base)
    for ref,node in proposed.items():
        parent = node['proposal_parent']
        if ref in base:
            if title(base[ref]) != title(node) or base[ref]['proposal_parent'] != parent:
                decisions.append(dict(block=ref,result='held',reason='existing_title_or_parent',title=title(node)))
            continue
        if parent and parent not in trial:
            continue
        if base and (not parent or node['zone'] != 'main'
                     or trial[parent]['path'] != node['path'][:-1]):
            continue
        trial[ref] = node
    stop = {r['block_id'] for r in pending}
    prospective = copy_tree(rows,trial,base,front,aliases,stop) if trial else rows
    old_fragments = section_fragments(rows,review=bounds['status']=='review')
    new_fragments = section_fragments(prospective,review=bounds['status']=='review' and not trial)
    # Test the applied candidate on a copy. Keep existing contracts if its own text would change.
    blocked = bool((base and new_fragments != old_fragments) or (not base and pdf is None and trial))
    if blocked:
        for ref in trial.keys()-base.keys():
            decisions.append(dict(block=ref,result='held',reason='existing_fragments_changed' if base else 'no_original_to_confirm_review'))
    final = base if blocked else trial
    if base:
        boundaries(final, [])
    return dict(base=base,zoned=zoned,composite=composite,stream=final,trial=trial,
                rows=rows if blocked else prospective, prospective=prospective,
                fragments=old_fragments if blocked else new_fragments, front=sorted(front), aliases=aliases,
                decisions=decisions,blocked=blocked)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('pdf',type=Path)
    cli.add_argument('blocks',type=Path)
    cli.add_argument('output',type=Path)
    args = cli.parse_args()
    with gzip.open(args.blocks,'rt') as f:
        data = json.load(f)
    if not data.get('blocks'):
        cli.error('The Docling export must contain at least one block.')
    if args.output.exists():
        cli.error('Choose a new output file.')
    bounds,rows,_ = build_tree(data['blocks'],None if data['ocr'] else args.pdf)
    with fitz.open(args.pdf) as pdf:
        result = run_shadow(bounds,rows,pdf,data['ocr'])
    result['baseline_bounds'] = bounds
    with args.output.open('x',encoding='utf-8') as f:
        json.dump(result,f,ensure_ascii=False,indent=2)
        f.write('\n')
