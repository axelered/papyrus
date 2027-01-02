# Papyrus

A stateless document API: each request runs one Operation on a Source, returning or uploading the Result. Nothing is stored between requests.


## Rules

- Use these terms in code, API, specs and docs, never a word listed under _Avoid_
- One term per concept: pick the best word and list the others under _Avoid_. Never avoid a word the public API exposes
- Say what the term is in one or two sentences, without implementation details
- Only terms specific to Papyrus, never general programming concepts
- Add or change a term when a planning session settles it, in the same commit as its spec

## Requests

**Operation**:
One call to a public endpoint that reads a Source and yields a Result: markdown, Conversion, render, Thumbnail, Screenshot, Cut, Merge, Inspection, Form Reading or Form Filling. A Merge reads several Sources, a Cut yields several Results.
_Avoid_: Job, task, endpoint (the HTTP route of an Operation); `op` only in code identifiers

**Source**:
An input document of an Operation, named by a Locator. Every Operation has one, except a Merge.
_Avoid_: Input, original, file (the raw bytes only)

**Destination**:
Where an Operation uploads its Result instead of returning it in the response.
_Avoid_: Output location, target (reserved for Target Format)

**Locator**:
How a request names a Source or a Destination: a URI string, or a JSON object discriminated by `type`.
_Avoid_: URI (only the string form), path, reference

**Location**:
The storage a Locator resolves to: a multipart part, an http(s) URL or an S3 object.
_Avoid_: Storage, backend, connector

**Connector**:
A named S3 connection written by the operator in the configuration and referenced as `s3://<connector>/<bucket>/<key>`.
_Avoid_: Profile, credential, account

**Shared Link**:
A provider's share URL (Google Drive, Google Docs, Dropbox, OneDrive, GitHub) that Papyrus turns into the direct download of the file it points to.
_Avoid_: Share URL, public link

**Options**:
The per-Operation settings of a request, echoed in the response with every default applied.
_Avoid_: Config (operator settings), parameters, settings

**Output Mode**:
How the Result comes back: **file** (the bytes as the response body) or **json** (the Envelope, content inline).
_Avoid_: Response type, format

**API Key**:
The bearer secret a deployment requires on every Operation.
_Avoid_: Token, password

## Responses

**Envelope**:
The JSON response of an Operation: `source` (`sources` for a Merge), `options`, `result` (`results` for a Cut) and its Data Sections.
_Avoid_: Payload, wrapper

**Artifact**:
A file an Operation produces, described by its file facts and deliverable to a Destination.
_Avoid_: Output, asset, product

**Result**:
The primary Artifact of an Operation. Every Operation has one, except a Cut, which has one per Page Range.
_Avoid_: Output, response

**Data Section**:
Structured information about the content, returned next to the Result as a top-level key of the Envelope: Chunks, the Paged Document, Checks.
_Avoid_: Metadata, extras, results

**Problem**:
The error response of a refused or failed request: an Error Code, its HTTP status and whether it is Retryable.
_Avoid_: Error body, exception

**Error Code**:
The machine-readable reason of a Problem, such as `source_not_found` or `queue_full`.
_Avoid_: Error type, reason

**Retryable**:
Whether sending the same request again may succeed.

## Formats

**Detection**:
Identifying the format of a Source from its content, with its name and extension as hints only.
_Avoid_: Sniffing, MIME guessing

**Format Label**:
Papyrus's name for one file format (`pdf`, `docx`, `png`), or the language of a code file.
_Avoid_: Type, kind, content type (`mimeType` is the MIME type)

**Format Group**:
A family of Format Labels: `document`, `spreadsheet`, `presentation`, `email`, `archive`, `markup`, `data`, `code`, `text` or `image`.
_Avoid_: Family, category

**Legacy Format**:
An office format the Readers do not read directly (`doc`, `rtf`, `odt`, `ppt`, `odp`, `ods`), converted to its OOXML counterpart (`docx`, `pptx`, `xlsx`) before reading.
_Avoid_: Old format, binary format

## Reading

**Read Mode**:
How the markdown Operation reads a Source: **text** (the file's own text layer), **ocr** (page images through a vision model) or **auto** (a Classifier chooses per document).
_Avoid_: Parse mode, engine, strategy

**Reader**:
What turns one format into Blocks: LiteParse for PDFs, MarkItDown for the other text formats, or an OCR Adapter.
_Avoid_: Parser, extractor, engine

**OCR Adapter**:
A Reader that sends page images to one vision model provider (Mistral, Qwen).
_Avoid_: OCR engine, OCR provider

**OCR Backend**:
A named choice of OCR Adapter and model, set up by the operator, that a request can pick. Backend alone where OCR is clear.
_Avoid_: OCR engine, OCR provider, OCR connector

**Classifier**:
The check that decides, under the auto Read Mode, whether a document needs OCR.
_Avoid_: Detector (reserved for Detection), heuristic

**Page**:
A positional slice of a document. Formats without pages are one Page.
_Avoid_: Sheet, slide (a Page of those formats), frame

**Page Range**:
The selection of Pages an Operation takes from a Source, such as `1-3,7`, numbered from 1.
_Avoid_: Pages, page selection

**Page Marker**:
The line in the markdown Result that opens each Page.
_Avoid_: Page break, separator

**Paged Document**:
The structured content of a Source: an ordered list of Pages, each an ordered list of Blocks.
_Avoid_: AST, tree, document model

**Block**:
The smallest unit of content on a Page: **text**, **header**, **table**, **code** or **image**.
_Avoid_: Element, node, chunk

**Header**:
A Block holding one Heading.
_Avoid_: Title, page header (text repeated on every page is a text Block)

**Heading**:
A Markdown heading line of the Result; Chunks list the Headings they sit under.
_Avoid_: Header (the Block), title, section

**Bounding Box**:
The rectangle a Block occupies on its Page, as fractions of the Page's width and height.
_Avoid_: Coordinates, pixel box

**Chunk**:
A slice of the markdown Result sized for an embedding model, cut along Headings: **text**, **table** or **code**.
_Avoid_: Segment, passage, split, block

## Producing

**Conversion**:
Turning a Source into another format of its Format Group, or into PDF, keeping its layout.
_Avoid_: Export, transcoding, render

**Target Format**:
The format a Conversion produces.
_Avoid_: Output format, destination format

**Render**:
Producing an image or a PDF of one Page of a Source.
_Avoid_: Rasterize, print, convert

**Thumbnail**:
A small image of the first Page of a Source, fitted into a box: **contain** (whole Page visible) or **cover** (box filled, Page cropped).
_Avoid_: Preview, icon

**Screenshot**:
An image of a web page navigated in the browser, not downloaded as a file.
_Avoid_: Capture, snapshot

**Cut**:
Cutting one PDF Source into one Result per Page Range.
_Avoid_: Split, extract, burst, part (a multipart part)

**Merge**:
Joining Pages of several PDF Sources, in request order, into one Result.
_Avoid_: Combine, concatenate

**Inspection**:
Reading a Source's file facts and Checks without producing an Artifact.
_Avoid_: Probe, validation, analysis

**Form Field**:
A fillable field of a PDF form, named by its full name: the names of its parents and its own, joined by dots.
_Avoid_: Input, widget (one place a Form Field shows on a Page)

**Form Reading**:
Listing the Form Fields of a PDF Source, with their values, choices and boxes, without producing an Artifact.
_Avoid_: Form detection (Detection is about formats), form extraction

**Form Filling**:
Writing values into the Form Fields of a PDF Source, optionally flattening them into Page content.
_Avoid_: Form completion, autofill

**Check**:
A pass or fail answer about a Source in an Inspection, such as whether its extension matches its content.
_Avoid_: Test, rule, validation

## Execution

**Coordinator**:
The request handler that runs one Operation: it materializes the Source, calls Services and builds the response, holding no CPU work itself.
_Avoid_: Controller, orchestrator, pipeline

**Service**:
A capability with its own backend that Coordinators call: markdown, render, convert, browser, OCR or detect.
_Avoid_: Engine, worker (one process of a Service's pool)

**Workspace**:
The temporary directory a request works in, deleted when the request ends.
_Avoid_: Temp dir, scratch, sandbox

**Admission**:
The per-container cap on requests in flight; a request over it is refused with `queue_full`.
_Avoid_: Rate limit, throttle, queue

**Deadline**:
The time budget of one request, from Admission to response.
_Avoid_: Timeout (one Service call), TTL
