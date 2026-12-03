"""Локальный стенд для просмотра PDF и результата восстановления структуры."""
import argparse
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
import tkinter as tk
from collections import defaultdict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import fitz

from object_refs import MENTION, bibliography_references, mention_kind, mention_number, resolve_references
from hierarchy import FURNITURE, NAMED, NUMBER, ROOT as SECTION_ROOT
from main_body import BACK, build_tree
from section_chunks import section_fragments

ROOT = Path(__file__).resolve().parent


def review_outline(rows):
    headings = [r for r in rows if r['modality'] == 'heading' and not FURNITURE.fullmatch(r['text_clean'].strip())]
    cover = [r for r in headings if r['page'] == 1]
    contents = next((r for r in headings if r['text_clean'].strip().casefold()
                     in ('оглавление', 'содержание')), None)
    group_cover = (len(cover) > 1 and contents and contents['page'] == 2
                   and not any(NUMBER.match(r['text_clean'].strip())
                               or SECTION_ROOT.match(r['text_clean'].strip()) for r in cover))
    nodes = [['viewer:cover', '', 'Титульный лист', 1]] if group_cover else []
    stack = []
    appendix = ''
    for r in headings:
        key, title, page = r['block_id'], r['text_clean'].strip(), r['page']
        name = title.casefold()
        section = SECTION_ROOT.match(title)
        number = NUMBER.match(title)
        parent = ''
        if group_cover and page == 1:
            parent = 'viewer:cover'
        elif section or name in NAMED or BACK.fullmatch(name):
            stack.clear()
            appendix = key if section and section[2] else ''
            if section:
                stack.append((section[1] or section[2].upper(), key))
        elif number:
            code = number[1]
            while stack and not code.startswith(stack[-1][0] + '.'):
                stack.pop()
            parent = stack[-1][1] if stack else appendix
            stack.append((code, key))
        else:
            parent = appendix
        nodes.append([key, parent, title, page])
    return nodes


def ocr_mode(doc):
    damaged = readable = 0
    scan = False
    for page in doc:
        text = page.get_text()
        useful = sum(ch.isalnum() for ch in text)
        invalid = sum(ch == '\ufffd' or (not ch.isprintable() and ch not in '\r\n\t') for ch in text)
        letters = sum(len(word) for word in re.findall(r'[^\W\d_]{2,}', text)) if invalid >= 20 else 0
        if invalid >= 20 and invalid >= letters:
            damaged += 1
        elif useful >= 20:
            readable += 1
        elif len(text.strip()) < 20 and page.get_image_info():
            # A blank bitmap page is not evidence of scanned text.
            sample = page.get_pixmap(matrix=fitz.Matrix(.3, .3), colorspace=fitz.csGRAY, alpha=False)
            pixels = sample.samples
            scan |= bool(pixels and max(pixels) - min(pixels) >= 35)
    # shortcut: preserve readable native pages; mixed damage needs per-page OCR.
    if damaged >= min(2, len(doc)) and not readable:
        return 'full'
    return 'auto' if scan else None


def analyze(pdf, folder):
    with fitz.open(pdf) as doc:
        if not doc.is_pdf or doc.needs_pass or not len(doc):
            raise ValueError('Нужен PDF с доступными страницами без пароля.')
        mode = ocr_mode(doc)
        ocr = mode is not None
    args = [sys.executable, str(ROOT / 'experiment.py'), str(pdf),
            str(folder), '--models', str(ROOT / 'models')]
    if ocr:
        args.append('--ocr')
    if mode == 'full':
        args.append('--force-ocr')
    subprocess.run(args, env=dict(os.environ, HF_HUB_OFFLINE='1'), check=True)
    with gzip.open(folder / (pdf.stem + '_1-end.json.gz'), 'rt', encoding='utf-8') as f:
        raw = json.load(f)['blocks']
    if raw:
        bounds, rows, _ = build_tree(raw, None if ocr else pdf)
    else:
        bounds, rows = {'status': 'review'}, []
    review = bounds['status'] == 'review'
    if review:
        nodes = review_outline(rows)
    else:
        nodes = [[r['block_id'], r['tree_parent_id'], r.get('tree_title') or r['text_clean'], r['page']]
                 for r in rows if r['zone'] == 'main' and r['tree_type'] == 'heading']
    sections = {s['heading_id']: s['blocks'] for s in section_fragments(rows, review=review)
                if s['heading_id'] is not None}
    linked_pages = defaultdict(dict)
    references = {
        'figure': resolve_references(rows, 'figure'),
        'table': resolve_references(rows, 'table'),
        'bibliography': bibliography_references(rows, pdf),
    }
    for kind, links in references.items():
        for link in links:
            if link['status'] == 'resolved':
                token = kind + ':' + link['number']
                linked_pages[link['source_block_id']][token] = link['target_page']
    for blocks in sections.values():
        for block in blocks:
            if block['block_id'] in linked_pages:
                block['reference_pages'] = linked_pages[block['block_id']]
    outline = dict(review=review, ocr=ocr, nodes=nodes, sections=sections)
    if bounds['status'] == 'partial':
        outline.update(partial=True, review_ranges=bounds['review_ranges'])
    (folder / 'outline.json').write_text(json.dumps(outline))


class Viewer:
    def __init__(self, root):
        self.root = root
        self.doc = self.process = self.temp = None
        self.page = 0
        self.render_timer = None
        self.pages = {}
        self.sections = {}
        self.review = False
        root.title('Дерево PDF')
        root.geometry('1120x760')
        root.minsize(650, 420)
        bar = ttk.Frame(root, padding=12)
        bar.pack(fill='x')
        self.open_button = ttk.Button(bar, text='Открыть PDF…', command=self.choose)
        self.open_button.pack(side='left')
        self.name = ttk.Label(bar, text='Выберите документ', padding=(16, 0))
        self.name.pack(side='left')
        self.loading = tk.Frame(root, bg='#17365a', padx=16, pady=12)
        self.stage = tk.Label(self.loading, bg='#17365a', fg='white',
                              font=('TkDefaultFont', 13, 'bold'), anchor='w')
        self.stage.pack(fill='x')
        self.progress = ttk.Progressbar(self.loading, mode='indeterminate')
        self.progress.pack(fill='x', pady=(7, 0))
        panes = ttk.Panedwindow(root, orient='horizontal')
        self.panes = panes
        panes.pack(fill='both', expand=True)
        left = ttk.Frame(panes, padding=8, width=360)
        right = ttk.Frame(panes, padding=8)
        panes.add(left, weight=1)
        panes.add(right, weight=2)
        self.heading = ttk.Label(left, text='Дерево разделов', font=('TkDefaultFont', 12, 'bold'))
        self.heading.pack(anchor='w', pady=(0, 8))
        self.tree = ttk.Treeview(left, columns=('page',), selectmode='browse')
        self.tree.heading('#0', text='Заголовок', anchor='w')
        self.tree.heading('page', text='Стр.')
        self.tree.column('#0', width=320, minwidth=170)
        self.tree.column('page', width=45, stretch=False, anchor='e')
        scroll = ttk.Scrollbar(left, orient='vertical', command=self.tree.yview)
        scroll.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.select_node)
        self.tabs = ttk.Notebook(right)
        self.tabs.pack(fill='both', expand=True)
        self.tabs.enable_traversal()
        pdf_view = ttk.Frame(self.tabs, padding=(0, 8, 0, 0))
        text_view = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(pdf_view, text='Оригинал PDF')
        self.tabs.add(text_view, text='Текст раздела')
        self.section_label = ttk.Label(text_view)
        self.section_label.pack(fill='x', pady=(0, 6))
        self.reference_controls = ttk.Frame(text_view)
        self.reference_picker = ttk.Combobox(self.reference_controls, state='readonly')
        self.reference_picker.pack(side='left', fill='x', expand=True)
        self.reference_picker.bind('<Return>', self.jump_to_picked_reference)
        ttk.Button(self.reference_controls, text='Открыть ссылку',
                   command=self.jump_to_picked_reference).pack(side='left', padx=(6, 0))
        self.section_text = tk.Text(text_view, wrap='word', width=1, height=1, padx=10, pady=10,
                                    state='disabled')
        text_scroll = ttk.Scrollbar(text_view, orient='vertical', command=self.section_text.yview)
        text_scroll.pack(side='right', fill='y')
        self.section_text.configure(yscrollcommand=text_scroll.set)
        self.section_text.pack(fill='both', expand=True)
        self.show_section()
        nav = ttk.Frame(pdf_view)
        nav.pack(fill='x', pady=(0, 8))
        self.prev = ttk.Button(nav, text='← Назад', command=lambda: self.show(self.page - 1))
        self.prev.pack(side='left')
        self.counter = ttk.Label(nav, text='Оригинал PDF', anchor='center')
        self.counter.pack(side='left', expand=True)
        self.next = ttk.Button(nav, text='Вперёд →', command=lambda: self.show(self.page + 1))
        self.next.pack(side='right')
        self.canvas = tk.Canvas(pdf_view, background='#e2e8f0', highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', self.resize)
        self.status = ttk.Label(root, text='Откройте PDF, чтобы построить дерево.', padding=10,
                                wraplength=800)
        self.status.pack(fill='x')
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.show(0)

    def resize(self, event):
        if self.render_timer:
            self.root.after_cancel(self.render_timer)
        self.render_timer = self.root.after(100, self.render)

    def render(self):
        self.render_timer = None
        if self.doc is None:
            return
        page = self.doc[self.page]
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        scale = max(0.01, min((w - 12) / page.rect.width, (h - 12) / page.rect.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
        self.photo = tk.PhotoImage(data=pix.tobytes('ppm'), format='PPM')
        self.canvas.delete('all')
        self.canvas.create_image(w / 2, h / 2, image=self.photo)

    def show(self, index):
        count = len(self.doc) if self.doc is not None else 0
        self.page = max(0, min(index, count - 1))
        self.prev.configure(state='normal' if self.page > 0 else 'disabled')
        self.next.configure(state='normal' if self.page + 1 < count else 'disabled')
        if count:
            self.counter.configure(text=f'Страница {self.page + 1} из {count}')
            self.render()

    def select_node(self, event):
        selected = self.tree.selection()
        if selected:
            self.show(self.pages[selected[0]] - 1)
            self.status.configure(text=self.tree.item(selected[0], 'text'))
            self.show_section(selected[0])

    def show_section(self, key=None):
        blocks = self.sections.get(key)
        label = 'Предварительное дерево' if self.review else 'Текст между заголовками'
        if blocks:
            first, last = blocks[0]['page'], blocks[-1]['page']
            pages = str(first) if first == last else f'{first}–{last}'
            label += f' · Страницы PDF {pages}'
        placeholders = {'table': '[Таблица в оригинале]', 'figure': '[Рисунок в оригинале]',
                        'formula': '[Формула в оригинале]'}
        self.section_label.configure(text=label)
        view = self.section_text
        view.configure(state='normal')
        view.delete('1.0', 'end')
        for tag in view.tag_names():
            if tag.startswith('reference:'):
                view.tag_delete(tag)
        self.reference_options = {}
        for block in blocks or ():
            text = (block['clean_text'] or placeholders.get(block['type'], '')).strip()
            if not text:
                continue
            if view.index('end-1c') != '1.0':
                view.insert('end', '\n\n')
            cursor = 0
            for match in MENTION.finditer(text):
                number = mention_number(match)
                kind = mention_kind(match)
                page = block.get('reference_pages', {}).get(kind + ':' + number)
                if page is None or match['range']:
                    continue
                tag = f'reference:{page}'
                view.tag_configure(tag, foreground='#1b5194', underline=True)
                view.tag_bind(tag, '<Button-1>', lambda event, p=page: self.jump_to_reference(p))
                view.insert('end', text[cursor:match.start()])
                view.insert('end', match[0], tag)
                cursor = match.end()
                object_label = {'figure': 'Рисунок', 'table': 'Таблица', 'bibliography': 'Источник'}[kind]
                self.reference_options[f'{object_label} {number} · стр. {page}'] = page
            view.insert('end', text[cursor:])
        if view.index('end-1c') == '1.0':
            if key is None:
                text = 'Выберите раздел в дереве.'
            elif blocks is None:
                text = 'Выберите вложенный заголовок.'
            else:
                text = 'После заголовка нет собственного текста.'
            view.insert('end', text)
        view.configure(state='disabled')
        if self.reference_options:
            self.reference_picker.configure(values=list(self.reference_options))
            self.reference_picker.current(0)
            self.reference_controls.pack(before=view, fill='x', pady=(0, 6))
        else:
            self.reference_controls.pack_forget()

    def jump_to_picked_reference(self, event=None):
        self.jump_to_reference(self.reference_options[self.reference_picker.get()])

    def jump_to_reference(self, page):
        self.tabs.select(0)
        self.show(page - 1)

    def choose(self):
        path = filedialog.askopenfilename(filetypes=[('Документы PDF', '*.pdf *.PDF'), ('Все файлы', '*')])
        if path:
            self.open(Path(path))

    def open(self, pdf):
        try:
            doc = fitz.open(pdf)
            if not doc.is_pdf or doc.needs_pass or not len(doc):
                doc.close()
                raise ValueError('Нужен PDF с доступными страницами без пароля.')
        except Exception as exc:
            messagebox.showerror('Не удалось открыть PDF', str(exc))
            return
        if self.doc is not None:
            self.doc.close()
        self.doc = doc
        self.tree.delete(*self.tree.get_children())
        self.pages.clear()
        self.sections.clear()
        self.review = False
        self.show_section()
        self.tabs.select(0)
        self.name.configure(text=pdf.name)
        self.heading.configure(text='Дерево разделов')
        self.status.configure(text='Во время обработки можно листать оригинал.')
        self.show(0)
        self.temp = tempfile.TemporaryDirectory()
        folder = Path(self.temp.name)
        with (folder / 'run.log').open('w') as output:
            self.process = subprocess.Popen([sys.executable, __file__, '--analyze', str(folder), str(pdf.resolve())],
                                            stdout=output, stderr=subprocess.STDOUT, start_new_session=os.name != 'nt',
                                            env=dict(os.environ, PYTHONIOENCODING='utf-8'))
        self.blocks_file = folder / (pdf.resolve().stem + '_1-end.json.gz')
        self.stage.configure(text='Читаем PDF и извлекаем блоки…')
        self.loading.pack(before=self.panes, fill='x')
        self.progress.start(15)
        self.open_button.configure(state='disabled')
        self.root.after(400, self.poll)

    def poll(self):
        if self.process.poll() is None:
            if self.blocks_file.exists():
                self.stage.configure(text='Строим дерево разделов…')
            self.root.after(400, self.poll)
            return
        self.progress.stop()
        self.loading.pack_forget()
        folder = Path(self.temp.name)
        try:
            if self.process.returncode:
                raise RuntimeError((folder / 'run.log').read_text(encoding='utf-8', errors='replace')[-2200:])
            data = json.loads((folder / 'outline.json').read_text())
            self.sections = data['sections']
            self.review = data['review']
            self.show_section()
            for key, parent, title, page in data['nodes']:
                self.tree.insert(parent, 'end', iid=key, text=title, values=(page,), open=False)
                self.pages[key] = page
            if data['review']:
                self.heading.configure(text='Предварительное дерево')
                msg = 'Границы требуют проверки. Раскройте ветку стрелкой слева.'
            elif data.get('partial'):
                self.heading.configure(text='Частично восстановленное дерево')
                ranges = data['review_ranges']
                pages = ', '.join(str(r['start_page']) if r['start_page'] == r['end_page']
                                  else f"{r['start_page']}–{r['end_page']}" for r in ranges)
                msg = f'Неразобранные блоки требуют проверки на страницах PDF {pages}.'
            else:
                msg = 'Дерево построено. Выберите раздел, чтобы открыть его страницу.'
            mode = 'Tesseract rus+eng' if data['ocr'] else 'Текст PDF'
            self.status.configure(text=f'{mode} · Узлов: {len(self.pages)}. {msg}')
        except Exception as exc:
            self.status.configure(text='Обработка завершилась ошибкой. Можно открыть другой PDF.')
            messagebox.showerror('Ошибка обработки', str(exc))
        finally:
            self.process = None
            self.temp.cleanup()
            self.temp = None
            self.open_button.configure(state='normal')

    def close(self):
        if self.process and self.process.poll() is None:
            if os.name == 'nt':
                result = subprocess.run(['taskkill', '/PID', str(self.process.pid), '/T', '/F'],
                                        capture_output=True)
                if result.returncode and self.process.poll() is None:
                    messagebox.showerror('Ошибка закрытия', 'Не удалось остановить обработку PDF.')
                    return
            else:
                import signal
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self.process.wait()
        if self.temp:
            self.temp.cleanup()
        if self.doc is not None:
            self.doc.close()
        self.root.destroy()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', type=Path, nargs='?')
    parser.add_argument('--analyze', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.analyze:
        analyze(args.pdf, args.analyze)
    else:
        window = tk.Tk()
        viewer = Viewer(window)
        if args.pdf:
            window.after_idle(lambda: viewer.open(args.pdf))
        window.mainloop()
