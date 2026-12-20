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

### Split and Merge (spec: `specs/pdf.md`)

- [x] 1. `POST /v1/split` by Page Ranges, returned as a zip or JSON, whole forms and bookmarks kept, with SDKs, Bruno and guide (done: Split without Destinations, What Survives, Limits and Errors)
  - First check `pikepdf` in the dev image inside a hardened pool worker (only tried on macOS); stop and report if it fails
  - `pikepdf>=10.18`: older versions do not carry bookmarks and layers. Copy with `Pdf.add_pages_from`, `pages.extend` loses the form
  - New `server/services/pdf.py`, `server/api/split.py`, `server/types/pdf.py`; `factory.py`, `errors.py` (`ResultTooLarge`); `pikepdf` imported only in the worker
  - `respond()` in `server/api/output.py` assumes one `result`: `results[]` and the zip need their own path. `SplitResponse` is not an `OpResponse`, as `InspectResponse`
  - `PageRange` in `server/utils/pages.py` is reused as is; follow `server/api/convert.py` and its tests
  - Add `pikepdf` and its new transitive packages to `specs/license.md`, the Operation and the Service to `AGENTS.md`
  - Guide: one page "Split and merge" in `docs/`, group Utilities, only the split part; `docs/errors.mdx` gets `result_too_large`
  - Do not release before ticket 2: a split can carry hidden form values until then
- [ ] 2. Partial forms flattened, reported with `formRemoved` (done: Partial Forms)
  - `server/services/pdf.py` attaches the form itself, so `PageCopyResult.partial_fields` is always empty: a field is partial when a widget under it is on no copied Page; flatten the Source, then copy again with `forms='strip'`. `strip` alone blanks the visible values
  - Fields without an appearance stream need one generated before flattening; hidden annotations must stay hidden (check the `flatten_annotations` modes)
  - No such file in `test/data`: build a PDF with a parent field whose children sit on two Pages, and look for the excluded value in the decompressed bytes
- [ ] 3. `ranges[].destination`: every split Result uploaded, with `SplitRange` in the SDKs (done: Split, Destinations and all or nothing)
  - `op_context` in `server/api/request.py` resolves one Destination: resolve all of them in the parse stage, closed with the op
  - Guide: the agent workflow, markdown with Page Markers, then split to storage; add split to `docs/storage.mdx` where Destinations are explained
- [ ] 4. `POST /v1/merge` in every Output Mode, with several uploads and `MergeSource` in the SDKs, Bruno and guide (done: Merge)
  - `op_context`, `parse_body` and `openapi_body` assume one `source`; `_MAX_FILE_PARTS` becomes 50 for merge only
  - The partial form handling of ticket 2 applies to each Source with a `pageRange`
  - A worker error must keep its Error Code when the position of the Source is added to `detail`
  - The SDK wire modules send one upload today: `sdk/python/papyrus_sdk/wire.py`, `sdk/typescript/src/wire.ts`

### Conversion (spec: `specs/convert.md`)

- [ ] Three `test/services/test_convert.py` tests fail with LibreOffice 26.8.3 in the dev image: a truncated `.doc` converts, the unguarded control no longer fetches linked images, the SVG image test passes unexpectedly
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
