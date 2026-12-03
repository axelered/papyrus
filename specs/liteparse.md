# LiteParse

LiteParse (`liteparse`, Apache-2.0) replaces markitdown as the `text` mode reader of PDFs in `POST /v1/markdown`, and `options.pageRange` selects the pages to read in every mode where the reader has pages. markitdown keeps every other format (`specs/markdown.md`). OCR stays with `specs/ocr.md` and `specs/ocr-local.md`. Status: PDF reader and page range implemented. Benchmark: `test/benchmarks/liteparse/` (its README maps the script); outputs stay in `.nogit/`.

## Why

- markitdown reads PDFs with pdfminer: flat text, no headings, tables guessed from layout (61 on a one-page invoice), undecoded glyphs, no pages.
- `text` mode has no page markers, so `chunks[].page` exists only in `ocr` mode, and a page range cannot be served.
- LiteParse reads the PDF text layer with pdfium and returns per-page markdown with headings and tables, about 14× faster at half the memory (Evidence).

## Scope

- PDF only. LiteParse reads Office and OpenDocument files by converting them to PDF with a LibreOffice subprocess and guessing structure from layout; markitdown reads their XML (exact headings, tables, slides) and keeps them. LiteParse has no reader for `html`, `csv`, `json`, `xml`, `epub`, `zip`, `outlook`, `ipynb` and the other text formats.
- Born-digital PDFs only: OCR is off. Scans go through `readMode: ocr` or `auto` as today; LiteParse never falls back to Tesseract.
- No scoring against reference markdown before the switch: the measured gap is large and the switch is a routing change in the worker. The output diff on `test/data` and the updated test assertions are the review.

## PDF Reader

- `MarkdownService` worker: PDFs go to LiteParse, every other format to markitdown, code to `fence_code` as today. One `LiteParse` per worker process, created on first task, in process (Rust bindings), no LiteParse pool; the pool timeout (120 s) applies.
- Options, code constants with no configuration:

| Option | Value | Why |
|---|---|---|
| `output_format` | `markdown` | Per-page markdown in `pages[].markdown` |
| `ocr_enabled` | `False` | Scans belong to `ocr` mode |
| `keep_headers_footers` | `True` | `specs/ocr.md` keeps them (letterheads, VAT and invoice numbers); LiteParse strips them by default |
| `extract_links` | default (`True`) | Links as `[text](url)`, as markitdown |
| `target_pages` | the normalized `pageRange`, when set | Only the selected pages are parsed |
| `quiet` | `True` | No progress output in the worker |
| `extract_blocks` | `True` | Layout blocks with boxes, rendered by `server/blocks/liteparse.py` (`specs/blocks.md`) |
| `extract_images` | `options.images: embed` | Bytes of the figure blocks |

- Screenshots and word boxes are off. Images only with `images: embed`; block boxes are in `document` (`specs/blocks.md`).
- Output: each page starts with `<!-- Page number: N -->` (`specs/ocr.md`, Page Markers), `N` the page's number in the document; pages are joined by a blank line. `chunks[].page` follows from the markers as in `ocr` mode. The page markdown is serialized from the layout blocks, not taken from `pages[].markdown`; it equals LiteParse's own but for image references (`![]()`) and rules.
- `source.title` stays omitted for PDFs: markitdown sets none either.
- Errors: LiteParse `ParseError` (corrupt, encrypted, mislabeled) is `415 unsupported_format`, as markitdown failures; anything else is `500 processing_failed`.
- Dependencies: add `liteparse`; drop the `pdf` extra of markitdown (pdfminer, its only PDF backend). The wheel bundles its own pdfium next to `pypdfium2`. 2.21.3 ships `manylinux_2_28` wheels for amd64 and arm64.
- todo: add LiteParse and its bundled pdfium to `specs/license.md` once `feat/license` is merged.

## Page Range

### Contract

- `options.pageRange`: optional string of comma separated items `N` or `N-M`, pages from 1 (`"1-5,8,10-12"`), the print dialog syntax and LiteParse's `target_pages`. No open end (`10-`) for now; adding it later is not breaking.
- Parsed into sorted, merged spans (`PageRange`, `server/utils/pages.py`), never expanded: only the document's pages are listed. Pages go up to `MAX_PAGE` (100000): far above real documents, below LiteParse's 32-bit page numbers (a larger one fails its parse, which would read as a corrupt PDF), and it bounds the digits converted. Digits are ASCII only, the string is at most 1000 characters. An empty item, `0`, a reversed range, a page past `MAX_PAGE` or another character is `422 validation_error`. The normalized string (`8, 1-3` is `1-3,8`) is echoed in the resolved `options`.
- Pages are read and output in document order; page markers keep the document numbers (pages 3 to 5 are marked 3, 4, 5).
- A page past the end is `422 page_out_of_range` (`PageOutOfRange`, as `/v1/render`). No silent clipping. `ocr` checks it after rendering the first selected page, before any model call; `text` checks it in the worker against LiteParse's `total_pages`, which ignores pages past the end, instead of opening the PDF twice.
- Images have one page: only `1` is in range.
- `source.pageCount` stays the page count of the whole document.
- `ocr.max_pages` counts the selected pages: a long document is read in slices. This replaces the on-hold `options.pages` of `specs/ocr.md`.

### Formats

Pages exist only where the reader has them:

| Format | `text` | `ocr` | `auto` |
|---|---|---|---|
| PDF | Yes (LiteParse) | Yes | Yes, in the mode it resolves to |
| Images, presentations | `422` | Yes | Yes (`auto` reads them with OCR) |
| DOCX and the documents modernized to it (`doc`, `odt`, `rtf`) | `422` | Yes, LibreOffice pagination | `422` |
| Spreadsheets and formats without pages (`xlsx`, `html`, `csv`, `json`, …) | `422` | `422` | `422` |

- The error is `422 page_range_unsupported` (`PageRangeUnsupported`): the file is readable, only the option does not apply, so not `415 unsupported_format`; it is found after detection, so not `validation_error`. `detail` names the fix when there is one: "pageRange on docx needs readMode ocr".
- `auto` rejects DOCX instead of forcing OCR: its mode depends on the content, so the same request would succeed or fail by content, and forcing OCR silently moves the document to a possibly billed remote model. `readMode: ocr` is the explicit opt-in.
- The check runs before any worker: after detection and `modernize`, on the format for `text` and `auto` and on the resolved mode for `ocr`.
- An `ocr` request falling back to `text` (a format without pages) with `pageRange` set is `422`, not a fallback; so is `auto` falling back to `text` on a long presentation (`413 too_many_pages` is kept).

### Auto Classification

- `classify_pdf(path, pages=None)` loops over the selected pages only (`server/ocr/classify/pdf.py`): a scanned appendix does not decide how a born-digital chapter is read, and fewer pages are opened.
- The selection passes through `needs_ocr`, `classify_document` and `MarkdownService.needs_ocr(document, pages)`. DOCX never gets a selection (`422` above).

### OCR

- `OcrService` renders the first selected page first (it tells the page count), then reads only the selected pages; the `max_pages` check uses the selection, `page_out_of_range` the document page count.

## Surface

- Request model and OpenAPI: `pageRange` in the markdown options, `page_out_of_range` and `page_range_unsupported` in the route errors.
- Python SDK (`page_range`) and TypeScript SDK (`pageRange`).
- Bruno: the uploaded PDF example with page markers, `pageRange` on a PDF in `text` mode, `page_out_of_range`, and `page_range_unsupported` on a CSV. Responses are real ones from a server without OCR, so the DOCX case is described, not shown.
- Docs: markdown and OCR guides; `specs/markdown.md` (PDF reader), `specs/ocr.md` (`options.pages` replaced, page markers in `text` mode).

## Tests

- Unit: the `pageRange` parser (valid, normalized, invalid items), `classify_pdf` with a selection.
- API (`full`): a PDF in `text` mode with markers and `chunks[].page`; `pageRange` in `text` and `ocr` mode with document page numbers in the markers; out of range `422`; DOCX in `text` and `auto` `422`; `max_pages` counting the selection; `auto` deciding on the selected pages only.
- Existing PDF assertions of `test/api/test_markdown*.py` move to LiteParse output.

## Evidence

markitdown against LiteParse 2.21 without OCR (`ocr_enabled=False`, headers and footers kept) on the 9 `test/data` PDFs, 84 pages (`run_text.py`). No reference markdown exists for them: words are scored against the pdfium text layer, structure is counted, not scored. Apple Silicon, warm process, one document at a time.

| Engine | Word P | Word R | Word F1 | Headings | Tables | Cells | Time per page | Peak memory |
|---|---|---|---|---|---|---|---|---|
| markitdown 0.1 | 0.886 | 0.945 | 0.915 | 0 | 195 | 4689 | 57 ms | 185 MB |
| LiteParse 2.21 | 0.994 | 0.991 | 0.993 | 199 | 60 | 4554 | 4 ms | 87 MB |

- LiteParse reads pdfium's text layer itself, so the word scores favour it: they show what markitdown loses, not the exact gap. markitdown's losses are real: undecoded glyphs (`$153(cid:15)960(cid:17)(cid:21)8` on the bank statement) and text dropped from some pages.
- markitdown writes no headings; LiteParse writes 199.
- markitdown over-detects tables: 61 on the one-page tax invoice (a scan with an OCR text layer), mostly empty grids built from layout fragments. LiteParse finds fewer and cleaner ones, though it also keeps some noise (a bank statement header with scrambled codes as rows).

## Out of Scope

- LiteParse for non-PDF formats, its OCR backends and its table model.
- Open ended ranges, page ranges on formats without pages, per page routing in `auto` (`specs/ocr-auto.md`).
- Word boxes in the API (block boxes are in `specs/blocks.md`).
