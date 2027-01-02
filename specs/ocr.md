# OCR

`readMode: ocr` on `POST /v1/markdown` (`specs/markdown.md`) reads page images with a remote vision model instead of
extracting the text stored in the file. Backends: Mistral OCR and Qwen VLM on any OpenAI compatible server. First
Remote service of `specs/architecture.md`; pages come from `specs/render.md`.

## Goals

- Scanned PDFs, images and image-heavy office files become markdown of the same kind `text` mode produces, chunkable
  by `specs/chunking.md`.
- Page boundary: one page is one image and one model call, whatever the format and backend.
- A `200` means a complete document: no silent holes, no silent truncation.
- No document leaves the container unless the operator configured a backend.

## Request

| Option     | Type            | Default | Rules                                                         |
|------------|-----------------|---------|---------------------------------------------------------------|
| `readMode` | `text` \| `auto` \| `ocr` | `auto` | `ReadMode` `StrEnum` in `types/markdown.py`, combines with `chunking` |
| `ocr.backend` | str | `ocr.default` of the configuration | Name of a configured backend (Backend Choice) |

- Named after where the content comes from, not speed or quality: `text` is exact on born-digital files, a model can
  misread digits and names.
- `text` is the behavior of `specs/markdown.md`, unchanged.
- `ocr` means "OCR where the format has pages": every page is read from its image, also when the PDF has a text layer.
- `auto`, picking `text` or `ocr` per document, and the default: `specs/ocr-auto.md`.
- `pageRange` selects the pages to read; outside PDFs only `ocr` has pages (`specs/liteparse.md`, Page Range).

### Backend Choice

```json
{"options": {"readMode": "ocr", "ocr": {"backend": "accurate"}}}
```

- The operator lists the backends and the default, a request picks one by name. Never a URL, a key or a model in a
  request: the client has no SSRF guard (Architecture), and `options` is echoed in the response.
- `backend` picks who reads the pages, not whether OCR runs: `readMode` decides that, so `auto` still reads a PDF with
  good text as `text`.
- The name is checked before any work, also when the document ends up read as `text`: a typo never passes unnoticed.
- No fallback to another backend on failure: pages never go to a provider the caller did not pick.
- `options.ocr.backend` in the response is the backend that read the document, the default included; `options.ocr` is
  omitted when the effective mode is `text`.

## Formats

| Detected label                                                  | `ocr` path                                        |
|-----------------------------------------------------------------|---------------------------------------------------|
| `pdf`                                                           | one render per page                               |
| `tiff`                                                          | one render per frame                              |
| `png`, `jpeg`, `webp`, `gif`, `bmp`, `avif`                     | first frame only, an animation is not a document  |
| `docx`, `pptx` (legacy `doc`, `odt`, `rtf`, `ppt`, `odp` modernized first) | whole document to PDF (`ConvertService`), then as `pdf` |
| every other format accepted by `/v1/markdown`                   | falls back to `text`                              |
| anything else                                                   | `415 unsupported_format`                          |

- Spreadsheets fall back: LibreOffice pagination splits wide sheets and cuts cells.
- The fallback depends on the format only. A failed OCR never falls back: a scan would return an empty `200`.
- `options.readMode` in the response is the effective mode (`text` after a fallback), since `options` reports how the
  document was processed (`specs/api.md`). Not visible with `output=file`.
- Images in `text` mode stay `415`, with a `detail` that points to `readMode: ocr`.
- Legacy office files are modernized by the coordinator before routing (`ConvertService.modernize`, `specs/ocr-auto.md`),
  so `OcrService.accepts` knows only `pdf`, images, `docx` and `pptx`. todo: for `ocr` modernize can be skipped, the
  original converts straight to PDF.

## Output

| Element                   | Rule                                                                           |
|---------------------------|--------------------------------------------------------------------------------|
| Tables                    | GFM pipe tables, the only form the chunker keeps whole. Merged cells repeat their value (`qwen`; `mistral` leaves them empty) |
| Formulas                  | LaTeX, `$...$` and `$$...$$`                                                   |
| Images, figures           | Omitted, text inside them is kept. todo: descriptions                          |
| Page headers and footers  | Kept (letterheads, VAT and invoice numbers). todo: option to drop them         |
| Stamps, signatures, handwriting | Readable text only                                                       |
| Language                  | As in the document, no translation or correction                               |
| Blank page                | Empty, valid                                                                   |

- `source.pageCount` is set, and `source.width`/`height` for images; `source.title` is omitted.
- Heading levels are decided page by page, so `chunks[].headings` is less reliable than in `text` mode.

### Page Markers

- Each page starts with a marker, also in single-page documents; pages are joined by a blank line. The block
  serializer writes them (`specs/blocks.md`, Serializer).
- Presentations: `<!-- Slide number: N -->`, as markitdown writes it, so `chunks[].slide` works in both modes.
- Others: `<!-- Page number: N -->`, from 1; sets `chunks[].page`, the page the chunk starts on. PDFs read in `text`
  mode carry the same markers (`specs/liteparse.md`).
- With `pageRange`, N is the page's number in the document (pages 3 to 5 are marked 3, 4, 5).
- A page marker is not a section boundary (paragraphs continue across pages), a slide marker is. A table across two
  pages stays two tables.
- Markers emitted by the model are stripped by the service, whatever the adapter.
- LibreOffice may leave hidden slides out of the PDF: N then counts exported slides. todo: confirm.

## Architecture

```
server/ocr/
  base.py       OcrAdapter: read(image: Path, images: bool) -> PageBlock, aclose(), name, dpi, max_pixels; OcrError hierarchy
  qwen.py       openai SDK, prompt, parameters, cleaning
  mistral.py    mistralai SDK, parameters, cleaning
  classify/     auto mode classifiers, run in the markdown pool (specs/ocr-auto.md)
server/services/ocr.py   OcrService(render, convert, markdown): configured, accepts, read(document, workspace, target, chunking, chunks_target, pages, document_target, images)
```

- **Layering:** `server/ocr/` imports stdlib and third-party only, like `utils/`; only `services/ocr.py` (adapters),
  `services/markdown.py` (classifiers, in its worker) and the wiring import it.
- **Adapter:** wraps one model family: one call, no policy. `type` names the family, not the protocol, because prompt,
  cleaning, resolution and token limits are model biased. A new model is a new adapter. It maps SDK exceptions to
  `OcrTransient`, `OcrThrottled(retry_after)`, `OcrTimeout`, `OcrTruncated`, `OcrRejected` and knows no
  `ProblemError`. `OcrThrottled` is not `server.errors.OcrRateLimited`, the `503` it maps to.
- **Adapter cleaning:** only what its model adds (table below). `dpi` and `max_pixels` default to the Qwen values,
  which Mistral accepts; an adapter overrides them when its model needs other ones.
- **Service:** owns the whole OCR read of a document: conversion to PDF, page renders, slots, retries, error
  mapping, the document serialization and the final chunk call. Adapters return a `PageBlock` (`specs/blocks.md`, OCR
  Adapters); the service normalizes every block: markers emitted by the model are stripped (they would corrupt
  `chunks[].page`), `\r\n` becomes `\n`, content is trimmed. Depends on `RenderService`, `ConvertService` and `MarkdownService`
  (chunking) per `specs/architecture.md`, Services; the coordinator only routes. Identical for every adapter. SDK retries are disabled
  (`max_retries=0`, no `retry_config`), otherwise they multiply with ours and hold the slot while waiting.
- **Backends:** `OcrService` keeps one config, adapter and slot semaphore per name; the render cap is shared by all.
- **Imports:** only the SDKs of the configured types, in the API process, so deployments without OCR pay nothing.
- The client does not use the SSRF guard: the URL comes from the operator, often on a private network.
- New dependencies: `openai`, `mistralai`, `httpx2` (the HTTP client of both SDKs), `tenacity`.
- SDK exceptions are never chained or logged: their messages carry the upstream body, and may quote the document.
- `mistralai` ships tracing that stays off unless `MISTRAL_SDK_TELEMETRY` is set; it must stay unset, spans hold
  content.

### Adapters

|              | `qwen`                                                    | `mistral`                              |
|--------------|-----------------------------------------------------------|----------------------------------------|
| Call         | `chat.completions`, image data URL plus prompt            | `ocr.process`, image data URL          |
| Parameters   | `temperature: 0`, `max_tokens: 8192`, `extra_body` from config | `include_image_base64: false`, `include_blocks: false` |
| Cleaning     | `<think>` block, fence wrapping the whole answer          | References to images of the response   |
| Truncation   | `finish_reason: length`                                   | No signal, cannot be detected          |

- Own Qwen prompt: the built-in `qwenvl markdown` emits coordinates and LaTeX tables.
- The openai SDK falls back to `OPENAI_API_KEY` from the environment: always pass a key (a placeholder when none is
  configured) so a foreign key never reaches `url`.
- A null answer (reasoning only, gateway errors sent as `200`) is a transient failure, never a blank page.
- `extra_body` exists because OpenAI compatible servers differ, e.g. vLLM turns Qwen reasoning off with
  `chat_template_kwargs: {enable_thinking: false}`; left on, reasoning eats `max_tokens`.

### Rendering

- `RenderService.page` as is, one page per task: `RenderSpec(dpi=200, fit=contain, format=jpeg)` plus a new
  `max_pixels` in `plan()`. `dpi` and `max_pixels` come from the adapter.
- `max_pixels` 4,718,592 (`4608 * 32 * 32`, Qwen3-VL cookbook maximum for markdown) is about 4,600 image tokens; with
  8,192 output tokens a page fits a 16k context. A4 at 200 dpi is 3.9 MP and is not reduced.
- The PDF is reopened for each page. Measured on the host (warm cache, pool round trip excluded): 0.3 to 3.5 ms
  against 15 to 124 ms of render and encode; 83 ms with 500,000 extra objects, 658 ms with a broken xref on top.
  todo: render pages in batches if `Server-Timing` shows it matters.

### Scheduling

```
ocr not configured? 422                          coordinator, after detect
render page 1 -> page count > max_pages? 413     before any model call
                                                 with pageRange: the first selected page, past the end 422,
                                                 max_pages counts the selected pages
each page:  OCR slot { render slot { render }, model call } -> delete the JPEG
join by page number, write the .md, chunk in the markdown pool
```

- Each page takes an OCR slot of its backend (`asyncio.Semaphore(concurrency)`), renders inside it, then calls the adapter.
  Rendering inside the slot bounds the OCR renders in flight per container; outside it, 64 requests would queue
  hundreds of tasks in the FIFO render pool and starve `/v1/thumbnail`.
- A private render semaphore of `max(1, processes // 2)` (`Topology.ocr_renders`) wraps every OCR render, page 1
  included, so slow PDFs cannot take the whole shared pool (except with `processes: 1`). Order is always OCR slot,
  then render slot. Both are internal to `OcrService`: no callback, no semaphore exposed to the coordinator.
- A request keeps at most `concurrency` pages queued: the semaphore is FIFO, and a long document must not put every
  other request behind all its pages.
- The slot is released while waiting for a retry; the JPEG is kept, so the page is not rendered again.
- The page loop lives in `OcrService.read`, in a `TaskGroup`: the first final error cancels the other
  pages, and the group is unwrapped to its `ProblemError`. Cancelled calls may still be billed upstream.
- Chunking runs in the markdown pool through a new worker function that takes the assembled markdown.

### Retries

- Transient failures, `429` and timeouts: 3 attempts in total, exponential backoff with jitter, `Retry-After` honored
  up to 30s; a longer one fails at once.
- Rejections and truncation are not retried: at temperature 0 a truncated page (usually a repetition loop) repeats.
- 120s per model call (`asyncio.timeout`); `limits.deadline` stays the ceiling and usually ends a hanging backend.

## Configuration

```yaml
ocr:                                    # absent: OCR is disabled
  default: fast                         # required, a name in backends
  backends:
    fast:
      type: qwen                        # qwen | mistral
      model: Qwen/Qwen3-VL-8B-Instruct  # required for qwen, mistral defaults to mistral-ocr-latest
      url: http://vllm:8000/v1          # required for qwen, optional for mistral
      api_key: ${QWEN_API_KEY}          # optional for qwen, required for mistral
      concurrency: 8                    # pages in flight per container
      max_pages: 100                    # longest document, raise together with limits.deadline
      extra_body: {}                    # qwen only, merged verbatim into the request
    accurate:
      type: mistral
      api_key: ${MISTRAL_API_KEY}
```

- Discriminated union on `type`, `api_key` is a `SecretStr`. Names follow the rule of
  connector names; two backends may share a `type`.
- `default` is required also with one backend, so adding a second never changes which one is used. A `default` missing
  from `backends` fails at startup.
- Where a document may be sent stays the operator's decision: requests choose only among the listed backends. Any API
  Key can choose any of them, so two data perimeters are still two deployments.
- Breaking: replaces the single `ocr` section (`ocr.type`), announced in the release notes.
- `concurrency` is per container: replicas multiply it. No rate limit: a stateless replica counts only its own
  calls, so quotas and scheduling belong to the calling system, which follows `503 ocr_rate_limited`.
- `warm()` builds every client and never calls a backend: an OCR outage must not stop startup or affect `/ready`.
- Startup log: the default, then name, `type`, `model`, `concurrency`, `max_pages` of each backend only.

## Errors

| Case                                                              | Code                                    |
|-------------------------------------------------------------------|-----------------------------------------|
| `readMode: ocr` without a configured backend, for every format    | `422 ocr_not_configured`                |
| `ocr.backend` names no configured backend, in every `readMode`    | `422 unknown_ocr_backend`, `422 ocr_not_configured` when there is no `ocr` section |
| More pages than `max_pages` of the backend, selected pages with `pageRange`  | `413 too_many_pages` (`TooManyPages(SourceTooLarge)`), page count in `detail` |
| A selected page past the end                                      | `422 page_out_of_range`                 |
| Source image trips the bomb guard                                 | `413 image_too_large`                   |
| Corrupt or encrypted PDF, PDF without pages                       | `415 unsupported_format`                |
| Backend fails after retries, rejects the request or answers garbage | `502 ocr_failed`                      |
| Output truncated                                                  | `502 ocr_failed`, page in `detail` (`qwen` only) |
| Still rate limited after retries                                  | `503 ocr_rate_limited` with `Retry-After`: the provider's value, 30 s when it gives none |
| Page times out after retries                                      | `504 processing_timeout`                |

- All or nothing: one failed page fails the request. todo: `options.onPageError: skip`, returning the other pages.
- `detail` has the page number and the upstream status, never the upstream body or URL.

## Security

- `mistral` sends page images to a third party: stated in `config.example.yml` and `docs/security.mdx`.
- Page text can steer the model (prompt injection). The output is text only and must be treated as untrusted.
- Document content, model answers and keys are never logged.
- Hostile PDFs: the page side is clamped (4096 px, `max_pixels`), a render is killed at 60s, the deadline and the
  render slots bound the rest. Worker memory is not limited: an image inside a PDF can expand to gigabytes, as in
  `/v1/render` today (`specs/architecture.md`, Known Issues).

## Tests

- Adapters: real SDKs over a fake httpx transport; model cleaning, truncation, error mapping, no SDK retry, no
  environment key.
- Configuration: `default` missing or not in `backends` fails.
- Service: fake adapter; slots per backend, render cap, attempts, slot released while waiting, cancellation, model markers
  stripped.
- API: real `OcrService` over a fake adapter; default and named backend, unknown name also with `text`, no fallback to
  another backend, echo of the backend used; fallback and effective mode, page limit before any call, page order, markers, chunks with
  `page`, `output=file`, destination, first frame only.
- `live` mark against real backends, deselected by default and in CI (`specs/development.md`).

## Known Issues

- `503 ocr_rate_limited` always answers `Retry-After: 30`, also when the provider asked for longer (`TODO.md`, OCR).
- `mistral` answers `200` with no finish reason, so a page cut off (dense pages past about 500 lines) or read as
  empty cannot be told from a good one. todo: confidence scores in the request as a signal.
- `max_pages` assumes about 10 s per page; speed, repetition loops and quality on scans, dense tables, receipts
  and handwriting are unmeasured (`TODO.md`, OCR).

## Out of Scope

- todo: whole document in one call for Mistral, to save requests on long PDFs.
- todo: token and cost reporting, with metrics.
- Layout blocks and bounding boxes, other backends (`dots`), local inference.
- Caller keys in requests (`TODO.md`, OCR).
