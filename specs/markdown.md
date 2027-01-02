# Markdown Extraction

`POST /v1/markdown` extracts markdown from a document with markitdown, PDFs with LiteParse (`readMode: text`, the default; `specs/liteparse.md`) or by reading
page images with a vision model (`readMode: ocr`, `specs/ocr.md`). This document covers `text`. Follows the request, output, error and
service conventions of `specs/architecture.md`.

## Contract

- Request: the common `OpRequest` fields plus `options.readMode` (`text` | `ocr`, see `specs/ocr.md`),
  `options.ocr.backend` (optional, `specs/ocr.md`, Backend Choice),
  `options.chunking` (optional, see `specs/chunking.md`) and `options.blocks`, `options.images` (`specs/blocks.md`).
- Every reader builds the document as blocks; the markdown is serialized from them (`specs/blocks.md`).
- `output` defaults to `json`. Responses follow `specs/api.md`: `source.title` is the extracted title, `result` is
  `<source stem>.md` (`text/markdown; charset=utf-8`, `utf-8` content), `chunks` is a data section.
- Without data sections the op file is the markdown; with chunking or blocks it is the JSON document (`<stem>.json`),
  for `output=file` and `destination` alike.

```shell
curl -H "Authorization: Bearer $KEY" -F file=@report.docx http://localhost:8000/v1/markdown
curl -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"source": "s3://prod/docs/report.pdf", "destination": "s3://prod/md/report.md"}' \
  http://localhost:8000/v1/markdown
```

## Service

- `MarkdownService` (pool kind), worker `convert_to_markdown(source, out) -> title`; `out` (`Outputs`) holds the
  markdown, chunks and document targets. markitdown's markdown goes through the block parser and is serialized back.
- One `MarkItDown(enable_plugins=False)` per worker process, created on first task.
- Markdown is written with `\n` newlines regardless of platform.
- Sizing heuristics: `processes = workers.processes`, timeout 120s, `max_tasks` 100.
- Formats: markitdown built-ins plus the `docx,pptx,xlsx,xls,outlook` extras. PDFs go to LiteParse (`read_pdf`, same
  pool, one parser per worker): page markers, `source.pageCount`, OCR off (`specs/liteparse.md`, PDF Reader).
- Allowlist (format labels from `specs/mime.md`): `pdf`, `docx`, `pptx`, `xlsx`, `xls`, `outlook`, `html`, `csv`,
  `tsv`, `markdown`, `txt`, `json`, `jsonl`, `xml`, `rss`, `atom`, `ipynb`, `epub`, `zip`, plus every derived text
  format (`MARKDOWN_FORMATS` and `accepts` in `api/markdown.py`).
- `doc`, `rtf`, `odt` (to `docx`), `ppt`, `odp` (to `pptx`) and `ods` (to `xlsx`) are converted with LibreOffice
  first (`CONVERSIONS`, `specs/convert.md`).
  The source is detected and its extension normalized before the worker runs, so markitdown always receives a
  correct extension.
- todo: parse `eml` with the stdlib `email` package (headers, text body, attachment names); raw text until then.

### Code

- Derived formats with group `code` skip markitdown: a second worker function (`fence_code`, same pool) decodes the
  file and wraps it in one fenced block tagged with the label (```` ```python ````). Decoding tries strict UTF-8
  (BOM aware) first and uses `charset_normalizer` only otherwise, since short single-byte texts are ambiguous
  between code pages. Line endings are normalized to `\n`. The file is one `CodeBlock` (`specs/blocks.md`), serialized with this fence.
- The fence length is `max(3, longest backtick run in the content + 1)` so embedded fences cannot break out.
- Rationale: markitdown passes code through as raw text, where `#` comments become markdown headings and corrupt
  heading-based chunking.
- Explicit formats grouped as code (`ipynb`) still go through markitdown.
- `source.title` is omitted for code.

## Errors

| Case                                                  | Code                        |
|-------------------------------------------------------|-----------------------------|
| Detected format not in the allowlist (before worker)  | `415 unsupported_format`, for images `detail` points to `readMode: ocr` |
| No converter accepts the file                         | `415 unsupported_format`    |
| Converter accepted but failed (corrupt, mislabeled)   | `415 unsupported_format`    |
| Unexpected worker error or crash                      | `500 processing_failed`     |
| Exceeds 120s                                          | `504 processing_timeout`    |

## Out of Scope

- markitdown plugins, LLM image descriptions, audio transcription, Azure Document Intelligence.
- Scanned PDFs give empty pages in `text` mode; `readMode: ocr` reads them (`specs/ocr.md`).
