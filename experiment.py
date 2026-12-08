"""Trace PDF -> Docling items -> native chunks and reconstructed paths in a PDF."""
import argparse
import gzip
import json
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, TesseractCliOcrOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.transforms.chunker.hierarchical_chunker import HierarchicalChunker
from docling_core.types.doc import ContentLayer, DocItemLabel, ListItem, PictureItem, TableItem
from docling_core.types.doc.document import DEFAULT_CONTENT_LAYERS
from hierarchy import reconstruct
from section_chunks import chunk_variants, valid_bbox, valid_page

def extract(doc, name, include_tables=False, native_chunks=None):
    chunks = defaultdict(list)
    for chunk in HierarchicalChunker().chunk(doc) if native_chunks is None else native_chunks:
        for item in chunk.meta.doc_items:
            chunks[item.self_ref].append(chunk.meta.headings or [])
    rows = []
    layers = DEFAULT_CONTENT_LAYERS | {ContentLayer.FURNITURE}
    items = [item for item, _ in doc.iterate_items(included_content_layers=layers)
             if getattr(item, 'prov', None)]
    introductions = [item for item in items if getattr(item, 'text', '').strip().casefold() == 'введение']
    pages_seen = set()
    for item in items:
        locations = []
        for part in item.prov:
            page = getattr(part, 'page_no', None)
            if not valid_page(page):
                continue
            box = getattr(part, 'bbox', None)
            bbox = box.model_dump(mode='json') if box is not None else None
            locations.append(dict(page=page, bbox=bbox if valid_bbox(bbox) else None))
        if not locations:
            continue
        page, bbox = locations[0]['page'], locations[0]['bbox']
        if item.content_layer == ContentLayer.FURNITURE:
            # A repeated header is furniture even when it matches a section title.
            if (item.label != DocItemLabel.PAGE_HEADER or page in pages_seen
                    or len(introductions) != 1 or item.self_ref != introductions[0].self_ref):
                continue
            if bbox is None or page not in doc.pages:
                continue
            width = doc.pages[page].size.width
            if abs((bbox['l'] + bbox['r']) / 2 - width / 2) > width * 0.1:
                continue
        pages_seen.add(page)
        label = item.label.value
        modality = {'section_header': 'heading', 'picture': 'figure'}.get(label, label)
        if item.content_layer == ContentLayer.FURNITURE:
            modality = 'text'
        rows.append(dict(document_id=name, sequence=len(rows), block_id=item.self_ref,
                         page=page, bbox=bbox,
                         modality=modality, heading_level=getattr(item, 'level', None),
                         text_clean=getattr(item, 'text', ''), parent_ref=item.parent.cref if item.parent else '',
                         chunk_headings=chunks[item.self_ref]))
        if len(locations) > 1:
            rows[-1]['provenance'] = locations
        if isinstance(item, (PictureItem, TableItem)) and item.captions:
            rows[-1]['caption_ids'] = [ref.cref for ref in item.captions]
        if isinstance(item, ListItem) and item.enumerated and item.marker:
            rows[-1]['list_marker'] = item.marker
        if include_tables and label == 'table':
            rows[-1]['table_data'] = item.data.model_dump(mode='json')
    return list(reconstruct(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='PDF file')
    parser.add_argument('output', type=Path)
    parser.add_argument('--models', type=Path)
    parser.add_argument('--hierarchy', action='store_true')
    parser.add_argument('--pages', type=int, nargs=2, metavar=('FIRST', 'LAST'))
    parser.add_argument('--ocr', action='store_true', help='Enable local Tesseract (rus+eng)')
    parser.add_argument('--force-ocr', action='store_true', help='Replace the native text layer with OCR')
    parser.add_argument('--tables', action='store_true', help='Run TableFormer and save its cells')
    parser.add_argument('--chunks', action='store_true', help='Export native and reconstructed section chunks')
    args = parser.parse_args()
    if args.force_ocr and not args.ocr:
        parser.error('--force-ocr requires --ocr')
    if not args.source.is_file():
        parser.error('Choose an existing PDF')
    if args.pages and not 1 <= args.pages[0] <= args.pages[1]:
        parser.error('Expected 1 <= FIRST <= LAST')
    pdf = args.source
    start, end = args.pages or (1, None)
    options = PdfPipelineOptions(do_ocr=args.ocr, do_table_structure=args.tables, artifacts_path=args.models)
    if args.ocr:
        options.ocr_options = TesseractCliOcrOptions(lang=['rus', 'eng'], force_full_page_ocr=args.force_ocr)
    options.accelerator_options.device = 'cpu'
    options.accelerator_options.num_threads = 4
    options.heading_hierarchy_options.enabled = args.hierarchy
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    args.output.mkdir(parents=True, exist_ok=True)
    name = f'{pdf.stem}_{start}-{end or "end"}'
    output = args.output / (name + '.json.gz')
    kw = {'page_range': (start, end)} if end else {}
    result = converter.convert(pdf, **kw)
    if result.status.value != 'success':
        raise RuntimeError(f'{name}: {result.status}: {result.errors}')
    chunker = HierarchicalChunker() if args.chunks else None
    native = list(chunker.chunk(result.document)) if chunker else None
    rows = extract(result.document, name, args.tables, native)
    variants = chunk_variants(result.document, chunker, native, rows) if chunker else {}
    with NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        with gzip.open(pending, 'wt', encoding='utf-8') as f:
            json.dump(dict(docling=version('docling'), core=version('docling-core'),
                           native_hierarchy=args.hierarchy, ocr=args.ocr, blocks=rows,
                           **variants), f, ensure_ascii=False)
        pending.replace(output)
    finally:
        pending.unlink(missing_ok=True)
    print(name, len(rows), flush=True)


if __name__ == '__main__':
    main()
