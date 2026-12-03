# TODO

Roadmap, tickets and known issues of Papyrus. Specs live in `adr/`.

## Format

- `- [ ]` pending, `- [x]` done, `- [!]` on hold for future consideration
- In `## TODO`, group items by feature under ``### <Feature> (spec: `adr/<name>.md`)``
- Track macro tasks only: features, large chunks of work and tickets, never micro tasks or notes
- Tickets planned from a spec are numbered within their feature, one vertical slice each, with the tickets they wait on and the spec section that defines done: `- [ ] 3. <what it delivers> (after 1, 2; done: <spec section>)`. Omit `after` when the ticket can start right away
- Tick an item in the same commit as the work that completes it
- Older items are unnumbered and stay as they are
- `## Future Issues` collects relevant or critical known issues, one line each

## TODO

### Architecture (spec: `adr/architecture.md`)

- [x] Scaffold core: config loader, auth, errors, request parsing, workspace, outputs, health, Dockerfile
- [x] I/O layer: URI parsing, SSRF-safe http fetch, fsspec connectors, destination upload
- [x] Markdown extraction service and `/v1/markdown` (markitdown, spec: `adr/markdown.md`)
- [x] MIME detection with magika, canonical and derived format tables, per-op allowlists, fenced code markdown (spec: `adr/mime.md`)
- [x] Optional structure-aware markdown chunking with chonkie (spec: `adr/chunking.md`)
- [!] Pipeline endpoint with a step DSL over existing services
- [!] Multiple file parts referenced from metadata via `file://<key>`
- [!] Per-service sizing, timeouts and `max_tasks` configurable in YAML
- [!] Per-service queue caps against head-of-line blocking
- [!] Metrics
- [!] Embedding-based semantic chunking strategy (chonkie `SemanticChunker`)
- [!] Review the whole `ProcessPool` failure model (`server/utils/pool.py`), it may be brittle: pebble breaks the pool or respawns in a loop when an initializer raises, so failures are carried through a shared error array, lazy `_ensure_*` setup and broken-pool replacement in `run()`

### Security (spec: `adr/architecture.md` Worker Hardening, `adr/convert.md` Security)

- [x] `utils/sandbox.py` `harden(network)` with `pyseccomp`: deny `socket` outside `AF_UNIX` and `io_uring_setup` with `EPERM`, no-op off Linux, error on Linux
- [x] `ProcessPool`: `network=False`, initialize phase before the initializer, `_task` guard, `start()` and `run()` fail on an initialize error
- [x] Sandbox tests: inet denied, `AF_UNIX` works, io_uring denied, no inherited inet descriptors, `_task` refuses after a forced failure, `network=True` allows sockets
- [x] LibreOffice registry: `BlockUntrustedRefererLinks`, Calc and Writer `Content/Update/Link` never (`DisableActiveContent` drops charts)
- [x] Layer tests: linked image control, filter only and registry only without the allowlist; chart survives the registry
- [x] Remove the LibreOffice egress limitation from `SECURITY.md` and `docs/security.mdx`

### Request Limits (spec: `adr/architecture.md` Body Limits)

- [x] `BodyLimitMiddleware` over Starlette's body limit (`max_file_size` + 1 MiB), `413` as `payload_too_large` problem+json
- [x] `read_with_limit()` for JSON bodies, `max_part_size` for `metadata`, `max_file_size` default 100 MiB
- [x] Tests: oversized multipart by `Content-Length` and chunked, oversized JSON stops early, oversized `metadata`
- [x] Remove the multipart limitation from `SECURITY.md`, `docs/security.mdx`, the chart and Future Issues

### DNS Pinning (spec: `adr/architecture.md` HTTP Fetch Policy, `adr/browser.md` Egress)

- [x] `HostPolicy.resolve` returns every validated address; `PinningProxy` tries them in order
- [x] `PinnedBackend` and `pin_transport` in `utils/net.py`; the fetcher pins, checks only scheme and name per hop, `trust_env=False`
- [x] Tests: rebinding resolver resolves once and connects to the first answer, fallback address, private redirect refused, private attribute guard, env proxy ignored
- [x] Remove the rebinding limitation from `SECURITY.md`, `docs/security.mdx` and Future Issues

### Inspect (spec: `adr/inspect.md`)

- [x] `POST /v1/inspect`: materialize and detect, return standardized source info and the type mismatch, no worker
- [ ] Structural probe: pdfium (page count, encrypted) and Pillow `verify` (size, truncation) in the render pool, zip central directory and member and ratio checks, strict UTF-8 and JSON parse; validity verdict, none for legacy office and `msg`

### Development and CI (spec: `adr/development.md`)

- [x] `dev` Docker stage, dekit tasks for dev/prod containers and tests, `full` test mark
- [x] GitHub Actions check job building the image and running the full suite inside it
- [x] Publish the image to GHCR on `v*` tags
- [x] Versioning: semver stamps `server/version.py`, watermark build arg, both returned by `GET /`
- [x] GitHub release with the semver changelog after the image push
- [x] Split the pipeline: `ci.yml` and `release.yml` over the reusable `_server`, `_sdk_python`, `_sdk_typescript` and the `sdk-server` action; delete `check.yml`
- [x] Dispatch release: checks, `semver@v3` tag, parallel idempotent GHCR, PyPI and npm publishes, GitHub release with install lines, `dry-run`, `stamp` action
- [ ] First release: a `dry-run` dispatch on `main`, then a real one; check `aliases: ''` pushes no alias tags
- [ ] Bootstrap: PyPI pending publisher, npm `axelered` organization and first manual publish, `pypi` and `npm` environments
- [!] Enable `push` to `main` and `pull_request` in `ci.yml` (dispatch only for now) and protect `main` with the three checks
- [ ] Review and simplify the Dockerfile stage layout

### Conversion (spec: `adr/convert.md`)

- [x] LibreOfficeKit conversion engine in a pebble pool, spike gate passed
- [x] Wire `ConvertService` into the service registry and route legacy formats (doc, ppt, rtf, odt, ods, odp) to markdown
- [x] `POST /v1/convert`: `ConvertFormat` targets, family matrix, request and response models, API tests
- [x] `full` tests per target in the image, HTML to `docx`/`odt` and `csv` input spike
- [x] SDKs, Bruno, `docs/convert.mdx`, `docs/formats.mdx` matrix
- [!] `options.pageRange` for pdf targets, `options.sheet` for csv, PDF/A

### Rendering (spec: `adr/render.md`)

- [x] Image labels and `image` group in the format table, `image_too_large` and `page_out_of_range` errors
- [x] `RenderService` (pypdfium2 + Pillow) with `/v1/thumbnail` and `/v1/render`
- [x] Office and HTML to single-page pdf via `PageRange`, spike for out of range and HTML pagination
- [!] Multi-page output to a destination prefix
- [!] `heic`/`avif` and `svg` input, `quality` option

### Browser (spec: `adr/browser.md`)

- [x] Extract `utils/net.py` from `io/http.py` and add the `utils/proxy.py` pinning proxy
- [x] `tini` entrypoint, Playwright headless shell and fonts in the image
- [x] Spike gate: sandbox as non-root, egress coverage, rebinding, crash and recycle behaviour
- [ ] Security: enable the Chromium sandbox by default, ship a seccomp profile allowing user namespaces
- [x] `BrowserService` and `POST /v1/screenshot`
- [x] HTML thumbnails as browser screenshots: routed document origin, scheme guard, security spike tests
- [x] HTML to PDF through Chromium for `/v1/render` and `/v1/convert` (spec: `adr/browser.md` HTML to PDF): `BrowserService.pdf()`, routing, `browser.javascript`, tests, docs, Bruno
- [!] Uploaded HTML for `/v1/screenshot`
- [x] Pin the validated IP in the httpx transport via `utils/net.py`

### OCR (spec: `adr/ocr.md`)

- [x] Adapters in `server/ocr/` (qwen, mistral) with prompts, cleaning and error types, `live` test mark
- [x] Validate `mistral` against the real API: tables, truncation, limits
- [!] Quality and speed on real documents, hidden slides in the PDF export
- [x] `ocr` config section, `OcrService` with slots, render cap and retries, new error codes
- [x] `RenderSpec.max_pixels`, `options.readMode` in `/v1/markdown`: formats, fallback, page limit, page markers
- [x] `chunks[].page` from page markers
- [x] Docs, README, chart `extraEgress` note
- [!] `options.onPageError: skip`
- [!] Whole document in one call for Mistral
- [!] Image descriptions, option to drop page headers and footers
- [!] Token and cost reporting

### OCR Auto (spec: `adr/ocr-auto.md`)

- [x] PDF and DOCX classifiers in `server/ocr/`, evaluated with `.nogit/detect.py`
- [x] Restructure `/v1/markdown`: inline routing, `ConvertService.modernize`, readers own their formats, `OcrService` owns the page pipeline
- [x] `readMode: auto` as default: routing, classifier worker, page limit fallback, tests
- [x] SDKs, Bruno, docs and `config.example.yml` for `auto`
- [!] Per page routing for mixed documents

### LiteParse (spec: `adr/liteparse.md`)

- [x] Benchmark markitdown against LiteParse without OCR on born-digital PDFs (`test/benchmarks/liteparse/`)
- [x] Spec: LiteParse for PDFs in `text` mode, markitdown for the rest, `options.pageRange`
- [x] PDF reader: LiteParse in the markdown worker, page markers, drop the markitdown `pdf` extra, Linux wheels and image build
- [x] `options.pageRange` in `/v1/markdown`: parser, format and mode rules, selected pages in `auto` classification and OCR, `max_pages` on the selection (replaces the on-hold `options.pages` of OCR)
- [x] SDKs, Bruno, docs, `adr/markdown.md` and `adr/ocr.md` for the PDF reader and `pageRange`
- [!] Add LiteParse and its bundled pdfium to `adr/license.md` once `feat/license` is merged

### Blocks (spec: `adr/blocks.md`)

- [x] `server/blocks/`: block model with `CodeBlock`, bbox, markdown parser on markdown-it tokens, serializer with offsets and deterministic ids
- [x] Readers to blocks: LiteParse `extract_blocks` renderer, markitdown and `fence_code` through the parser, markdown serialized from blocks in the worker
- [x] OCR adapters return `PageBlock`: Mistral native blocks and images, Qwen through the parser; `OcrService` serializes the document
- [x] `options.blocks` and `options.images` in `/v1/markdown`, `document` data section, OpenAPI components
- [x] SDKs, Bruno, docs, `adr/markdown.md`, `adr/ocr.md`, `adr/liteparse.md`
- [!] Qwen grounding: layout prompt with bboxes, benchmarked against the markdown prompt
- [!] Dots adapter (dots.ocr layout model)
- [!] Chunk to block links (`chunks[].blocks`)

### Request Identity (spec: `adr/architecture.md`, `adr/browser.md`)

- [x] `User-Agent: Papyrus/<version>` in `HttpFetcher`
- [x] `http.locale` (default `en-US`): `Accept-Language` in the fetcher, `locale` in the browser context, `config.example.yml` and docs
- [!] Per-request `options.locale` overriding `http.locale`

### Locations (spec: `adr/architecture.md` Locations, `adr/api.md`)

- [x] `Location` and `Resolver` in `server/io/` (part, http, s3 over connectors), `op_context` resolves source and destination, display uris; remove `Transfer`, `Connectors` and `uri.py`
- [x] Typed `s3` connectors and the `locations` flags in config, `config.example.yml`, breaking config change in the next release notes
- [x] JSON locators: `s3` by connector or inline (anonymous without keys), `s3presigned` get and put, `location_forbidden`; tests with moto
- [x] SDKs, Bruno examples on `/v1/markdown`, storage locations in `docs/uris.mdx`, `docs/storage.mdx`, `docs/errors.mdx` and `docs/security.mdx`

### Performance (spec: `adr/performance.md`)

- [x] `Server-Timing` stages behind `PAPYRUS_TIMING` and the `scripts/bench.py` cold/hot pool benchmark
- [x] Pool workers import their module without building the app or importing FastAPI
- [x] Warm services at startup behind `workers.warmup`: `Service` base, `utils/pool.py` with initializer, `AsyncExitStack` lifespan
- [ ] Website thumbnails: drop the httpx pre-fetch and route only the document navigation through Python

### API Contract (spec: `adr/api.md`)

- [x] camelCase `ApiModel` base, `{source, options, result}` envelope with shared `FileInfo`, resolved options echo, light `destination` responses
- [x] Op file rule: JSON document as file and destination output when data sections are present (chunking)
- [x] OpenAPI: named components, `Problem` with generated `code` enum, per-route errors, multipart encoding, spec validator test, `scripts/openapi.py`
- [x] Bruno docs to camelCase and the new shapes
- [ ] Tag `v0.3.0` and announce the breaking change in the release notes
- [!] Metadata for `output=file` responses, opt-in data URI content
- [ ] `sha256` in `FileInfo`, filled for `source` and `result` by every operation
- [x] Error codes aligned with idp: `retryable` on every problem, `422 unreadable_file` split from `unsupported_format`, `422 file_too_complex` for local pool timeouts; SDKs, docs, Bruno

### Python SDK (spec: `adr/sdk-python.md`)

- [x] Spec: handwritten `papyrus-sdk` in `sdk/python/`, sync and async clients
- [x] `sdk/python/` package: typed models and enums, errors, `Papyrus` and `AsyncPapyrus`, retries, `health` and `ready`
- [x] `sdk/python/test/`: schema, parity, integration and client tests; mounts in dekit and `check.yml`
- [x] `sdk/python/README.md`, `LICENSE` and `NOTICE`
- [!] Publish to PyPI before the next tag, the guide is already in `docs/`: version stamp, wheel check on 3.11, Trusted Publishing
- [x] `docs/python.mdx` guide
- [!] Add `hatchling` to the SBOM of `adr/license.md` once `feat/license` is merged
- [x] Move the project to `sdk/python/` and its tests from `test/sdk/` to `sdk/python/test/`
- [x] OCR: `read_mode`, `chunks[].page`
- [x] Test independently against `sdk/server` (spec: `adr/sdk-python.md` Tests): own uv project, schema from `/openapi.json`, dekit smoke run
- [x] Run the Python SDK tests in `_sdk_python.yml`: 3.11 and 3.14, wheel check
- [!] `destination` uploads are covered only by `MockTransport`: the clean server has no `memory://` storage, find a real destination for the integration tests (e.g. a `file://` volume mounted in `sdk/server`)

### TypeScript SDK (spec: `adr/sdk-typescript.md`)

- [x] Spec: handwritten `@axelered/papyrus` in `sdk/typescript/`, on web standard APIs
- [x] `sdk/typescript/` package: schemas and types, errors, `Papyrus`, retries, `health` and `ready`
- [x] Schema, client, model, integration and package tests on Node and Bun, dekit task
- [x] `sdk/typescript/README.md`, `LICENSE` and `NOTICE`
- [x] `docs/typescript.mdx` guide
- [x] OCR: `readMode`, `chunks[].page`, error codes
- [!] Publish to npm before the next tag, the guide is already in `docs/`: `axelered` organization, version stamp, Trusted Publishing
- [x] Tests segmented per runtime (`test:node`, `test:bun`), package check as fixtures in `test/package/`, no Docker or shell script
- [x] Run the TypeScript tests in `_sdk_typescript.yml`: Node 22, Node 24, Bun, package check on Node 22.12
- [!] Expose `Retry-After` to browsers in `server/utils/cors.py`
- [!] Add `zod` and the development tools to `adr/license.md` once `feat/license` is merged

### Shared Links (spec: `adr/links.md`)

- [x] `SafeClient` in `utils/net.py`: hop loop out of `HttpFetcher`, per-hop `intercept`, drop `Authorization` cross-origin
- [x] `LinkResolver` protocol and providers in `io/links.py`: google-drive, google-docs, dropbox, onedrive, github
- [x] `HttpFetcher` resolvers, `Fetched.link`, `Content-Disposition` filenames, `http.shared_links` in `config.example.yml`
- [x] `403` for a matched link returning HTML, `422` for folder links, `fetch.link` in the response
- [x] Bruno examples for Drive and Google Docs sources and the private link error
- [!] Live provider tests in CI against public fixture files
- [!] Op-dependent export format for Google native docs (PDF for render)
- [!] OAuth resolvers over provider APIs

### Helm Chart (spec: `adr/chart.md`)

- [x] Chart in `chart/`: ConfigMap, Secret with generated key, Deployment, Service, Ingress, PDB, opt-in NetworkPolicy
- [ ] Move stage to `chart/values.stage.nogit.yml` and delete `chart/deploy.nogit.yml`
- [!] `helm lint` and `helm template` in the check job
- [!] Package and push the chart to `oci://ghcr.io/axelered/charts` on release
- [!] `docs/kubernetes.mdx` guide

### Documentation (spec: `adr/docs.md`)

- [x] Docs spec: readers, language, structure; `/document` command and `axelered-docs` skill
- [x] Guides: introduction, Docker quickstart, guides, concepts and deploy pages
- [x] Bruno: collection overview, endpoint docs, examples and `seq` order for every public endpoint
- [x] Complete `Field(description=…)` and route summaries in FastAPI for the API reference
- [x] Docs bundle in the check workflow, attached to the GitHub release
- [ ] Onboarding on `axelered/docs`: GitHub App, secrets, `products.yml` entry, release dispatch
- [!] Slim the README once the docs site covers its content

## Future Issues

- Chromium runs without its sandbox by default (Docker seccomp blocks user namespaces): a renderer exploit runs as the API user with access to secrets and workspaces
- Pool workers have no memory limit: an image inside a hostile PDF can expand to gigabytes in pdfium, outside Pillow's bomb guard, and the OOM kill can take the API process
- `/v1/convert` shares the convert pool with legacy markdown, renders and OCR: large public conversions delay them
- HTML renders and HTML to PDF share the browser slots (`workers.processes // 2`) with screenshots and thumbnails: a burst of slow pages, up to 30s each, queues the others
- LibreOffice adds about 630 MB to the image and about 330 MB RAM per convert worker, 1 GB+ spikes on large files
- The docs site drops Bruno error examples: `json` bodies map to `application/json`, errors are `application/problem+json`, and statuses covered only by the `4XX` and `5XX` ranges are skipped as not in the contract (axelered/docs `scripts/bruno.ts`)
- Chunking: a heading directly followed by a table becomes a heading-only chunk, and `overlap` skips the table to the next prose chunk
- `images: embed` holds every image of the document in memory several times in the API process (worker JSON read back, response model, file output); cap the total or stream it if large documents need it
