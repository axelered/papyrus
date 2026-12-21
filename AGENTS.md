# Papyrus

A stateless document API by Axelered: each request reads one Source (several for merge) and runs one Operation on it (markdown, convert, render, thumbnail, screenshot, split, merge, form-fields, fill, inspect), returning or uploading the Result. Vocabulary: `GLOSSARY.md`, use its terms in code, API, specs and docs. Specs: `specs/`, start from its index `specs/README.md`; each holds its Decisions and Known Issues. Roadmap and tickets: `TODO.md`, read its header before adding, ticking or editing items; track macro tasks only and ask when unsure.

## Commands

- Install: `uv sync --group dev`, then once `uv run python -m scripts.prefetch` (chunking grammars and tokenizers into `.assets/`, never downloaded at runtime)
- Server: `dekit up`, or `PAPYRUS_AUTH_DISABLED=true PAPYRUS_CONFIG=config.yml uv run fastapi dev --entrypoint server.main:app --reload`
- Lint: `uv run ruff format && uv run ruff check --fix`
- Test on the host: `uv run pytest test/path/test_file.py::test_name`. It deselects `full` (needs LibreOffice, only in the dev image) and `live` (calls a paid OCR backend): a green host run has not run the `full` tests. `-m full` runs a `full` test file on the host when it needs no LibreOffice
- Full suite: `dekit start docker/test --wait` (`pytest -m "not live"` in the dev image, rebuilt first when needed), then `dekit screen docker/test` for the counts; without `--wait` dekit returns at once with status 0 before the tests run
- SDKs: `dekit start sdk/python --wait` and `dekit start sdk/typescript --wait` (against `sdk/server`); after a TypeScript change, `bun run check` in `sdk/typescript`
- OpenAPI: `uv run python scripts/openapi.py openapi.json`

## Code Map

- `server/main.py` ASGI entrypoint; `factory.py` builds the app and the Services from `config.py`; `errors.py` the catalog of Error Codes; `auth.py` the API Key
- `server/api/` one route module per Operation; `request.py` (`op_context`: Admission, Deadline, Workspace, Locators) and `output.py` (Envelope, Output Modes) shared by all (`specs/api.md`)
- `server/types/` wire models per Operation on `ApiModel` (`specs/api.md`)
- `server/services/` the Services on `base.py`: detect, markdown, chunking, convert (LibreOfficeKit in `lok.py`), render, pdf, browser, ocr (`specs/architecture.md` Services)
- `server/io/` Locators and Locations, HTTP fetch, Shared Links, the Workspace (`specs/architecture.md` Locations, `specs/links.md`)
- `server/blocks/` the Block model, readers to Blocks and the serializer (`specs/blocks.md`)
- `server/ocr/` OCR Adapters and Classifiers (`specs/ocr.md`, `specs/ocr-auto.md`)
- `server/utils/` process pools, sandbox, egress (`net.py`, `proxy.py`), problems, timing
- `test/` mirrors `server/`; sample documents in `test/data/`, shared fixtures in `test/fixtures/`
- `sdk/python/`, `sdk/typescript/` the SDKs, each its own project (`specs/sdk-python.md`, `specs/sdk-typescript.md`)
- `bruno/` the API collection, `docs/` the public guides (shipped whole in the docs bundle: nothing internal), `chart/` the Helm chart, `scripts/` prefetch, OpenAPI export and benchmarks

## Code Rules

- Python 3.12, Ruff: single quotes, 4 spaces, 120 columns. Docstrings start with a one-line summary without leading or trailing spaces or a final period; longer ones add paragraphs after a blank line
- Wire models extend `ApiModel`: camelCase on the wire, aliases only on input. Optional fields are omitted, never `null`
- Every error is a `ProblemError` class in `errors.py` with a fixed `status`, `code` and `retryable`. A route lists only its own errors; the shared ones come from the `4XX` and `5XX` ranges
- Operation routes run inside `op_context` and keep the business logic (routing, fallbacks, error choices); Services expose capabilities, never routing decisions
- Data moves between components as file paths in the Workspace, never as in-memory bytes
- Heavy libraries (markitdown, pypdfium2, pikepdf, Pillow, LibreOffice) are imported only inside worker functions, so the API process and the pool workers stay light
- Services extend `services/base.py` `Service` and are built only in `factory.py`
- Test an Operation at its route through the `client` fixture, with real Services; test a module at its own interface when the behaviour is its own (a Service, the fetch policy, a pool, the Markdown parser). Fake only at the boundaries, with the existing fixtures: OCR (`FakeAdapter`, `test/fixtures/ocr.py`), HTTP (mock transport and DNS resolver, `test/fixtures/http.py`), S3 (a moto server, `test/fixtures/storage.py`)
- An API change updates, in the same change: the route and its tests, both SDKs, the Bruno collection (exhaustive examples with human-readable descriptions, `https://axelered.com` in examples when relevant) and the guide in `docs/`
- A configuration change is reflected in `config.example.yml`, documented for an operator who uses it as a template
