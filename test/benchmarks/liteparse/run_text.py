# /// script
# requires-python = ">=3.12"
# dependencies = ["liteparse>=2.21.3", "markitdown[pdf]>=0.1.9", "pypdfium2>=4.30"]
# ///
import argparse
import json
import re
import resource
import sys
import time
from collections import Counter
from pathlib import Path

DATA = Path('.nogit/benchmarks/liteparse')
PDFS = Path('test/data')


def _peak_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 2**20 if sys.platform == 'darwin' else peak / 2**10


def words(text: str) -> Counter:
    tokens = (re.sub(r'^\W+|\W+$', '', token) for token in text.replace('\u2019', "'").split())
    return Counter(token for token in tokens if token)


def plain(markdown: str) -> str:
    """Prose of a markdown document: table rows removed, heading and emphasis marks stripped"""
    lines = [line for line in markdown.splitlines() if not line.lstrip().startswith('|')]
    return re.sub(r'[*_`]+', '', '\n'.join(re.sub(r'^#+\s*', '', line) for line in lines))


def pipe_tables(markdown: str) -> list[list[list[str]]]:
    """GFM pipe tables as rows of cells, separator rows dropped"""
    tables, current = [], []
    for line in [*markdown.splitlines(), '']:
        if line.lstrip().startswith('|'):
            if not re.fullmatch(r'\s*\|[\s:\-|]*\|\s*', line):
                current.append([cell.strip().replace('\\|', '|') for cell in line.strip().strip('|').split('|')])
        elif current:
            tables.append(current)
            current = []
    return tables


def cell_text(table: list[list[str]]) -> str:
    return ' '.join(cell for row in table for cell in row)


def _markitdown():
    from markitdown import MarkItDown

    converter = MarkItDown(enable_plugins=False)
    return lambda path: converter.convert(str(path)).markdown


def _liteparse():
    from liteparse import LiteParse

    # headers and footers kept, as markitdown and specs/ocr.md keep them
    parser = LiteParse(ocr_enabled=False, output_format='markdown', keep_headers_footers=True, quiet=True)
    return lambda path: parser.parse(path).text


ENGINES = {'markitdown': _markitdown, 'liteparse': _liteparse}


def _pages(path: Path) -> list[str]:
    """Text layer of each page, read by pdfium"""
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    try:
        return [page.get_textpage().get_text_bounded() for page in document]
    finally:
        document.close()


def run(engine: str, pdfs: list[Path], out: Path) -> None:
    convert = ENGINES[engine]()
    out.mkdir(parents=True, exist_ok=True)
    convert(pdfs[0])  # warm-up: imports and lazy loads stay out of the timings
    stats = {}
    for pdf in pdfs:
        began = time.perf_counter()
        markdown = convert(pdf)
        seconds = time.perf_counter() - began
        (out / f'{pdf.stem}.md').write_text(markdown)
        stats[pdf.stem] = {'pdf': str(pdf), 'pages': len(_pages(pdf)), 'seconds': seconds}
    pages = sum(s['pages'] for s in stats.values())
    seconds = sum(s['seconds'] for s in stats.values())
    (out / 'stats.json').write_text(json.dumps({'peak_mb': _peak_mb(), 'documents': stats}, indent=1))
    print(f'{out}: {len(pdfs)} documents, {pages} pages, {seconds / pages:.3f} s per page, peak {_peak_mb():.0f} MB')


def _structure(markdown: str) -> tuple[int, int, int]:
    """Headings, pipe tables and their cells of a markdown document"""
    headings = sum(1 for line in markdown.splitlines() if line.startswith('#'))
    tables = pipe_tables(markdown)
    return headings, len(tables), sum(len(row) for table in tables for row in table)


def score(folders: list[Path]) -> None:
    """Words against the pdfium text layer (lost and extra text), structure counts, speed and memory"""
    runs = {folder.name: json.loads((folder / 'stats.json').read_text()) for folder in folders}
    header = f'{"engine":<12} {"P":>6} {"R":>6} {"F1":>6} {"#":>5} {"tables":>6} {"cells":>6}'
    print(f'{header} {"s/page":>7} {"peak MB":>8}')
    for folder in folders:
        stats = runs[folder.name]
        hit = found = truth = headings = tables = cells = 0
        for stem, document in stats['documents'].items():
            markdown = (folder / f'{stem}.md').read_text()
            found_tables = pipe_tables(markdown)
            reference = words('\n'.join(_pages(Path(document['pdf']))))
            output = words(plain(markdown) + ' ' + ' '.join(cell_text(table) for table in found_tables))
            if reference:  # pages without a text layer are scans, out of scope for text mode
                hit, found, truth = (
                    hit + sum((reference & output).values()),
                    found + sum(output.values()),
                    truth + sum(reference.values()),
                )
            counts = _structure(markdown)
            headings, tables, cells = headings + counts[0], tables + counts[1], cells + counts[2]
        precision, recall = hit / max(found, 1), hit / max(truth, 1)
        f1 = 2 * precision * recall / max(precision + recall, 1e-9)
        pages = sum(d['pages'] for d in stats['documents'].values())
        seconds = sum(d['seconds'] for d in stats['documents'].values()) / max(pages, 1)
        print(
            f'{folder.name:<12} {precision:6.3f} {recall:6.3f} {f1:6.3f} {headings:5} {tables:6} {cells:6}'
            f' {seconds:7.3f} {stats["peak_mb"]:8.0f}'
        )
    print('\nper document: headings / tables / cells')
    stems = Counter(stem for stats in runs.values() for stem in stats['documents'])
    for stem in sorted(stems):
        values = []
        for folder in folders:
            path = folder / f'{stem}.md'
            values.append('/'.join(map(str, _structure(path.read_text()))) if path.exists() else '-')
        print(f'  {stem:<28} ' + '  '.join(f'{value:>12}' for value in values))


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Text mode on born-digital PDFs, no OCR: markitdown (the current reader) against LiteParse. '
        'Run each engine in its own process, so the peak RSS is its own, then score the output folders. '
        'Run from the repository root with: uv run <this script>'
    )
    commands = parser.add_subparsers(dest='command', required=True)
    for engine in ENGINES:
        command = commands.add_parser(engine, help=f'convert the PDFs with {engine}, one markdown file each')
        command.add_argument('pdfs', nargs='*', type=Path, help=f'PDF files or folders, default {PDFS}')
        command.add_argument('--out', type=Path, help=f'default {DATA}/{engine}')
    command = commands.add_parser(
        'score', help='words against the pdfium text layer, headings, tables, speed and memory per engine'
    )
    command.add_argument('folders', nargs='+', type=Path, help='output folders of the engine runs')
    args = parser.parse_args()

    if args.command == 'score':
        score(args.folders)
        return
    pdfs = sorted(pdf for path in args.pdfs or [PDFS] for pdf in (path.glob('*.pdf') if path.is_dir() else [path]))
    run(args.command, pdfs, args.out or DATA / args.command)


if __name__ == '__main__':
    main()
