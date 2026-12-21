# TODO

Roadmap and tickets of Papyrus. Specs live in `specs/`, and each lists its known issues under `## Known Issues`.

## Format

- `- [ ]` pending, `- [x]` done, `- [!]` on hold for future consideration
- In `## TODO`, group items by feature under ``### <Feature> (spec: `specs/<name>.md`)``
- Track macro tasks only: features, large chunks of work and tickets, never micro tasks or loose notes
- Tickets planned from a spec are numbered within their feature in build order, one vertical slice each, with the spec section that defines done: `- [ ] 3. <what it delivers> (done: <spec section>)`. Build them in number order
- A ticket may carry ticket notes, indented bullets under it: the build plan that stops being true once it ships (where the work lands, order, one-off steps, pointers, traps). They are advisory, never part of done, and go with the ticket when its feature is pruned
- Tick an item in the same commit as the work that completes it
- When a feature has no pending item left, delete its done items in the commit that ticks the last one, and its heading when nothing remains: the spec says what exists, git keeps the history
- Older items are unnumbered and stay unnumbered

## TODO

### Architecture (spec: `specs/architecture.md`)

- [!] Pipeline endpoint with a step DSL over existing services
- [!] Per-service sizing, timeouts and `max_tasks` configurable in YAML
- [!] Per-service queue caps against head-of-line blocking
- [!] Metrics
- [!] Embedding-based semantic chunking strategy (chonkie `SemanticChunker`)
- [!] Review the whole `ProcessPool` failure model (`server/utils/pool.py`), it may be brittle: pebble breaks the pool or respawns in a loop when an initializer raises, so failures are carried through a shared error array, lazy `_ensure_*` setup and broken-pool replacement in `run()`

### Inspect (spec: `specs/inspect.md`)

- [x] `POST /v1/inspect`: materialize and detect, return standardized source info and the type mismatch, no worker
- [ ] Structural probe: pdfium (page count, encrypted) and Pillow `verify` (size, truncation) in the render pool, zip central directory and member and ratio checks, strict UTF-8 and JSON parse; validity verdict, none for legacy office and `msg`

### Development and CI (spec: `specs/development.md`)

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

### Conversion (spec: `specs/convert.md`)

- [!] `options.pageRange` for pdf targets, `options.sheet` for csv, PDF/A

### Rendering (spec: `specs/render.md`)

- [!] Multi-page output to a destination prefix
- [!] `heic`/`avif` and `svg` input, `quality` option

### Browser (spec: `specs/browser.md`)

- [x] Extract `utils/net.py` from `io/http.py` and add the `utils/proxy.py` pinning proxy
- [x] `tini` entrypoint, Playwright headless shell and fonts in the image
- [x] Spike gate: sandbox as non-root, egress coverage, rebinding, crash and recycle behaviour
- [ ] Security: enable the Chromium sandbox by default, ship a seccomp profile allowing user namespaces
- [x] `BrowserService` and `POST /v1/screenshot`
- [x] HTML thumbnails as browser screenshots: routed document origin, scheme guard, security spike tests
- [x] HTML to PDF through Chromium for `/v1/render` and `/v1/convert` (spec: `specs/browser.md` HTML to PDF): `BrowserService.pdf()`, routing, `browser.javascript`, tests, docs, Bruno
- [!] Uploaded HTML for `/v1/screenshot`
- [x] Pin the validated IP in the httpx transport via `utils/net.py`

### OCR (spec: `specs/ocr.md`)

- [!] Quality and speed on real documents, hidden slides in the PDF export
- [!] `options.onPageError: skip`
- [!] Whole document in one call for Mistral
- [!] Image descriptions, option to drop page headers and footers
- [!] Token and cost reporting

### Forms (spec: `specs/form.md`)

- [x] 1. `POST /v1/form-fields`: route, `PdfService.form_fields` worker, `unsupported_form`, route tests (done: Form Fields, Form Reading, Errors)
  - Workers in `server/services/form.py`, wire models in `server/types/form.py`; follow `server/api/inspect.py` for a response without a Result
  - Port the reading logic of `idp/src/ai/files/forms.py` and the cases of `idp/test/ai/files/test_forms.py`
  - Boxes: compute from `/Rotate` and `/CropBox`, not the MediaBox; XFA, signed and rotated PDFs built in `test/fixtures/`
- [x] 2. `POST /v1/fill` without flattening: `values` checks, `invalid_form_values`, appearances, every Output Mode and Destination (done: Form Filling except `options.flatten`, Errors)
  - Follow `server/api/merge.py` for the Result and output
  - `pikepdf.form` treats a multi-select list as single-select: write its `/V` array directly; checkbox and radio through their own `/AS` states
- [ ] 3. `options.flatten`, both SDKs, Bruno, the guide in `docs/` and the OpenAPI export (done: Form Filling, Decisions, Tests)
  - Bruno and guide examples on `job_application.pdf`, every kind of Form Field
  - After a TypeScript change, `bun run check` in `sdk/typescript`

### OCR Auto (spec: `specs/ocr-auto.md`)

- [!] Per page routing for mixed documents

### LiteParse (spec: `specs/liteparse.md`)

- [!] Add LiteParse and its bundled pdfium to `specs/license.md` once `feat/license` is merged

### Blocks (spec: `specs/blocks.md`)

- [!] Qwen grounding: layout prompt with bboxes, benchmarked against the markdown prompt
- [!] Dots adapter (dots.ocr layout model)
- [!] Chunk to block links (`chunks[].blocks`)

### Request Identity (spec: `specs/architecture.md`, `specs/browser.md`)

- [!] Per-request `options.locale` overriding `http.locale`

### Performance (spec: `specs/performance.md`)

- [x] `Server-Timing` stages behind `PAPYRUS_TIMING` and the `scripts/bench.py` cold/hot pool benchmark
- [x] Pool workers import their module without building the app or importing FastAPI
- [x] Warm services at startup behind `workers.warmup`: `Service` base, `utils/pool.py` with initializer, `AsyncExitStack` lifespan
- [ ] Website thumbnails: drop the httpx pre-fetch and route only the document navigation through Python

### API Contract (spec: `specs/api.md`)

- [x] camelCase `ApiModel` base, `{source, options, result}` envelope with shared `FileInfo`, resolved options echo, light `destination` responses
- [x] Op file rule: JSON document as file and destination output when data sections are present (chunking)
- [x] OpenAPI: named components, `Problem` with generated `code` enum, per-route errors, multipart encoding, spec validator test, `scripts/openapi.py`
- [x] Bruno docs to camelCase and the new shapes
- [ ] Tag `v0.3.0` and announce the breaking change in the release notes
- [!] Metadata for `output=file` responses, opt-in data URI content
- [ ] `sha256` in `FileInfo`, filled for `source` and `result` by every operation
- [x] Error codes aligned with idp: `retryable` on every problem, `422 unreadable_file` split from `unsupported_format`, `422 file_too_complex` for local pool timeouts; SDKs, docs, Bruno

### Python SDK (spec: `specs/sdk-python.md`)

- [!] Publish to PyPI before the next tag, the guide is already in `docs/`: version stamp, wheel check on 3.11, Trusted Publishing
- [!] Add `hatchling` to the SBOM of `specs/license.md` once `feat/license` is merged
- [!] `destination` uploads are covered only by `MockTransport`: the clean server has no `memory://` storage, find a real destination for the integration tests (e.g. a `file://` volume mounted in `sdk/server`)

### TypeScript SDK (spec: `specs/sdk-typescript.md`)

- [!] Publish to npm before the next tag, the guide is already in `docs/`: `axelered` organization, version stamp, Trusted Publishing
- [!] Expose `Retry-After` to browsers in `server/utils/cors.py`
- [!] Add `zod` and the development tools to `specs/license.md` once `feat/license` is merged

### Shared Links (spec: `specs/links.md`)

- [!] Live provider tests in CI against public fixture files
- [!] Op-dependent export format for Google native docs (PDF for render)
- [!] OAuth resolvers over provider APIs

### Helm Chart (spec: `specs/chart.md`)

- [x] Chart in `chart/`: ConfigMap, Secret with generated key, Deployment, Service, Ingress, PDB, opt-in NetworkPolicy
- [ ] Move stage to `chart/values.stage.nogit.yml` and delete `chart/deploy.nogit.yml`
- [!] `helm lint` and `helm template` in the check job
- [!] Package and push the chart to `oci://ghcr.io/axelered/charts` on release
- [!] `docs/kubernetes.mdx` guide

### Documentation (spec: `specs/docs.md`)

- [x] Docs spec: readers, language, structure; `/document` command and `axelered-docs` skill
- [x] Guides: introduction, Docker quickstart, guides, concepts and deploy pages
- [x] Bruno: collection overview, endpoint docs, examples and `seq` order for every public endpoint
- [x] Complete `Field(description=…)` and route summaries in FastAPI for the API reference
- [x] Docs bundle in the check workflow, attached to the GitHub release
- [ ] Onboarding on `axelered/docs`: GitHub App, secrets, `products.yml` entry, release dispatch
- [!] Slim the README once the docs site covers its content
