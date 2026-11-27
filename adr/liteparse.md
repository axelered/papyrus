# LiteParse

Evaluation of LiteParse (`liteparse`, Apache-2.0) as the `text` mode reader of `POST /v1/markdown` for PDFs, in place of markitdown (`adr/markdown.md`), and of the page range selection it would enable. OCR is out of scope: scans and images stay with `readMode: ocr` (`adr/ocr.md`, `adr/ocr-local.md`). Status: measured, not decided. Benchmark: `test/benchmarks/liteparse/` (its README maps the script); outputs stay in `.nogit/`.

## Why

- markitdown reads the PDF text layer with pdfminer: flat text, no headings, tables guessed from layout, no notion of pages.
- `text` mode has no page markers, so `chunks[].page` exists only in `ocr` mode.
- A page range (`pageRange`) cannot be served by markitdown at all.

## Measurements

markitdown against LiteParse 2.21 without OCR (`ocr_enabled=False`, headers and footers kept as `adr/ocr.md` keeps them) on the 9 `test/data` PDFs, 84 pages (`run_text.py`). No reference markdown exists for them: words are scored against the pdfium text layer, structure is counted, not scored. Apple Silicon, warm process, one document at a time.

| Engine | Word P | Word R | Word F1 | Headings | Tables | Cells | Time per page | Peak memory |
|---|---|---|---|---|---|---|---|---|
| markitdown 0.1 | 0.886 | 0.945 | 0.915 | 0 | 195 | 4689 | 57 ms | 185 MB |
| LiteParse 2.21 | 0.994 | 0.991 | 0.993 | 199 | 60 | 4554 | 4 ms | 87 MB |

- LiteParse reads pdfium's text layer itself, so the word scores favour it: they show what markitdown loses, not the exact gap. markitdown's losses are real: undecoded glyphs (`$153(cid:15)960(cid:17)(cid:21)8` on the bank statement) and text dropped from some pages.
- markitdown writes no headings; LiteParse writes 199.
- markitdown over-detects tables: 61 on the one-page tax invoice (a scan with an OCR text layer), mostly empty grids built from layout fragments. LiteParse finds fewer and cleaner ones, though it also keeps some noise (a bank statement header with scrambled codes as rows).
- LiteParse is about 14× faster at half the memory.
- todo: reference markdown for a few `test/data` PDFs, to score tables and reading order before deciding.

## LiteParse API

From the 2.21.3 package:

- `LiteParse(ocr_enabled=False, output_format='markdown', keep_headers_footers=True, target_pages='1-5,10')`, then `parse(path)`.
- In process (Rust bindings, bundled pdfium), no subprocess; an optional pool with `parse_timeout` exists.
- Result: `pages[]` with `page_num`, `page_label` (the PDF's `/PageLabels`), per-page `markdown`; `total_pages` is the document count before page selection.
- Defaults to watch: headers and footers are stripped (`keep_headers_footers=False`), OCR is on (`ocr_enabled=True`).
- Non-PDF input (DOCX, XLSX, images) is converted to PDF by LiteParse when system tools are installed; Papyrus would use its own `ConvertService` instead.

## Page Range

`options.pageRange` on `POST /v1/markdown` (and the on-hold `options.pages` of `adr/ocr.md`, to merge into one option).

| Format | Supported | How |
|---|---|---|
| PDF, `text` mode | Yes | LiteParse `target_pages`, out of range checked against `total_pages` |
| PDF and images, `ocr` mode | Yes | Render only the selected pages |
| PPTX, ODP | Yes | Slides are stable pages: convert to PDF, then read |
| DOCX, ODT, DOC | With caveats | Convert to PDF, then read: pages follow LibreOffice's layout, not Word's, structure comes from layout instead of the document XML, and every request pays the conversion |
| XLSX, CSV, HTML, text | No | No meaningful pages: `422` |

- Proposal: PDF and slides in both modes first, `422` for the rest; DOCX through PDF when someone asks for it, documented as LibreOffice pagination. Rejecting first can be lifted later without a breaking change; a DOCX range that disagrees with Word cannot be taken back.
- With LiteParse, `text` mode also gets page markers and `chunks[].page` for PDFs.

## Open Questions

- Replace markitdown for PDFs only: DOCX, PPTX and XLSX keep markitdown, which reads their XML structure directly.
- License and SBOM: LiteParse ships a native library and pdfium; add them to `adr/license.md` with the decision.
- Image size and memory of the wheel in the Linux image (the macOS wheel is 20 MB plus 7 MB pdfium).
