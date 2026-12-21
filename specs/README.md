# Specs

One living spec per subsystem: how it is meant to work now, edited in place, each with its Decisions, Tests and Known Issues. Start from `architecture.md`. A new, renamed or merged spec updates its row here in the same commit.

## Foundation

| Spec | Covers |
|---|---|
| `architecture.md` | The stateless service: execution model, Services and their kinds, the request contract, configuration, errors, deployment |
| `api.md` | The uniform request and response shapes of every Operation and the OpenAPI document |
| `mime.md` | Content type detection: every Source becomes a typed `Document` before any Service runs |
| `links.md` | Shared Links of drives and code hosts resolved to the file behind them |
| `development.md` | Running the server and the tests on the host and in the image, and the CI checks |
| `performance.md` | Where request latency goes, how it is measured, and how cold costs stay off the request path |

## Operations

| Spec | Covers |
|---|---|
| `markdown.md` | `POST /v1/markdown` in `text` mode: markitdown, and LiteParse for PDFs |
| `liteparse.md` | LiteParse as the PDF reader of `text` mode, and `options.pageRange` |
| `ocr.md` | `readMode: ocr`: page images read by a remote vision model (Mistral, Qwen) |
| `ocr-auto.md` | `readMode: auto`: a classifier picks `text` or `ocr` per document |
| `blocks.md` | Typed blocks with bounding boxes behind the markdown, and `options.blocks` |
| `chunking.md` | Structure-aware, token-bounded chunking of the markdown for RAG |
| `render.md` | `POST /v1/thumbnail` and `POST /v1/render`: one page rasterized |
| `convert.md` | LibreOffice conversion, internal for other Operations and public through `POST /v1/convert` |
| `browser.md` | Headless Chromium: `POST /v1/screenshot` of live web pages |
| `pdf.md` | `POST /v1/split` and `POST /v1/merge`: cutting a PDF by Page Ranges and joining several |
| `form.md` | `POST /v1/form-fields` and `POST /v1/fill`: reading and filling the Form Fields of a PDF |
| `inspect.md` | `POST /v1/inspect`: file facts and Checks of a Source, without a Result |

## Clients and Delivery

| Spec | Covers |
|---|---|
| `sdk-python.md` | The Python SDK, and the rules every SDK shares |
| `sdk-typescript.md` | The TypeScript SDK: only its differences from the Python one |
| `docs.md` | The public documentation: readers, voice, example values, page map |
| `chart.md` | The Helm chart for Kubernetes |
| `license.md` | The license and the commercial name |
