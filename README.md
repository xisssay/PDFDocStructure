# PDFDocStructure

Локальный просмотрщик структуры PDF на базе **Docling**. Когда вы открываете файл, Docling разбирает страницы на заголовки, абзацы, таблицы и другие блоки. Затем наш модуль определяет, к какой главе и какому подразделу относится каждый блок. Обработка выполняется на процессоре. [Разбор PDF через Docling](experiment.py) · [Восстановление дерева](main_body.py)

Слева в окне — дерево разделов, справа — оригинал. Нажмите на заголовок, чтобы открыть его страницу.

![Выбран подраздел «Температура воздуха». Справа открыта вторая страница учебного примера.](docs/viewer.png)

## Windows 10 и 11 (x64)

1. Скачайте проект через **Code → Download ZIP** и распакуйте в обычную папку.
2. Установите 64-разрядный Python 3.12 с компонентами Tcl/Tk и Python Launcher. Установите также Poppler, а для сканов — Tesseract. В PowerShell можно использовать команды ниже. При установке Tesseract выберите русский язык в дополнительных языковых данных.

```powershell
winget install -e --id Python.Python.3.12
winget install -e --id oschwartz10612.Poppler
winget install -e --id UB-Mannheim.TesseractOCR --interactive
```

3. Вновь откройте PowerShell в распакованной папке. Проверьте `pdftotext -v`, `pdftohtml -v` и `tesseract --list-langs`. Для сканов в списке должны быть `rus` и `eng`. Если команда не найдена, добавьте папку с её EXE в пользовательский `Path` (обычно `Library\bin` у Poppler и `C:\Program Files\Tesseract-OCR` у Tesseract), затем откройте новое окно PowerShell. [Пакет Poppler](https://github.com/microsoft/winget-pkgs/tree/master/manifests/o/oschwartz10612/Poppler) · [Пакет Tesseract](https://github.com/microsoft/winget-pkgs/tree/master/manifests/u/UB-Mannheim/TesseractOCR)
4. Один раз подготовьте окружение и скачайте веса:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\docling-tools.exe models download layout -o models
```

5. Откройте **start-windows.cmd** двойным щелчком. На этот файл также можно перетащить один PDF. Для команд экспорта ниже используйте `.\.venv\Scripts\python.exe` вместо `python`.

## Установка на Linux

Нужны Python, Tk для графического окна, утилиты Poppler и Tesseract с русским и английским языками. Для Ubuntu или Debian:

```bash
sudo apt install python3-venv python3-tk poppler-utils tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng
git clone https://github.com/xisssay/PDFDocStructure.git
cd PDFDocStructure
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
docling-tools models download layout -o models
```

Интернет нужен для установки и первой загрузки весов. При обработке документа стенд использует каталог `models/` и работает локально.

## Открыть документ

```bash
python gui.py
```

1. Нажмите **Открыть PDF…** и выберите файл. Оригинал можно листать, пока строится дерево.
2. Когда панель загрузки исчезнет, раскройте главу стрелкой слева.
3. Выберите подраздел и сравните его название со страницей справа.

Можно сразу передать путь: `python gui.py "/путь/к/файлу.pdf"`.

## Как строится дерево

Docling разбивает страницы на абзацы, заголовки и другие блоки. Правила определяют границы основной части и связывают подразделы по нумерации. Для цифровых PDF программа также использует печатное оглавление и оформление текста. Если на странице есть изображение и почти нет извлекаемого текста, стенд включает Tesseract для документа.

Пометка **«Предварительное дерево»** означает, что программе не удалось уверенно определить границы основной части. В этом режиме заголовки сгруппированы для просмотра, а спорные связи можно сверить с оригиналом.

## Сохранить результат в файл

Стенд удаляет временные данные после просмотра. Для экспорта дерева цифрового PDF с текстовым слоем выполните:

```bash
python experiment.py document.pdf out --models models
python main_body.py out/document_1-end.json.gz out/tree.json.gz --pdf document.pdf
```

В `out/tree.json.gz` лежит сжатый JSON. Для каждого блока указаны страница (`page`), родитель (`tree_parent_id`) и цепочка разделов (`tree_path`). Границы основной части и статус проверки находятся в `boundaries`.

## Проверка установки

```bash
python -m unittest discover -v
```

Для визуального просмотра нужен графический сеанс Windows или Linux. В терминале без графического сеанса доступен экспорт. PDF с паролем нужно предварительно разблокировать.
