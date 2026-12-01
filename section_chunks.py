"""Attach reconstructed section paths to Docling chunks."""
import json
from itertools import groupby


def chunk_variants(doc, chunker, native_chunks, blocks):
    by_id = {row['block_id']: row for row in blocks}
    paths = {ref: tuple(json.loads(row['tree_path'])) for ref, row in by_id.items()}
    titles = {ref: ' '.join(filter(None, (row.get('list_marker'), row.get('tree_title') or row['text_clean'])))
              for ref, row in by_id.items() if row['tree_type'] == 'heading'}
    serializer = chunker.serializer_provider.get_serializer(doc=doc)
    native, reconstructed = [], []

    def record(items, text, headings, source):
        return dict(source_chunk=source, text=text, headings=headings,
                    block_ids=list(dict.fromkeys(item.self_ref for item in items)),
                    pages=sorted({prov.page_no for item in items for prov in item.prov}))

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
