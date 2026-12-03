# Papyrus

A stateless document API by Axelered: each request reads one Source and runs one Operation on it (markdown, convert, render, thumbnail, screenshot, inspect), returning or uploading the Result. Vocabulary: `GLOSSARY.md`, use its terms in code, API, specs and docs. Specs: `specs/`, start from its index `specs/README.md`; each holds its Decisions and Known Issues. Roadmap and tickets: `TODO.md`, read its header before adding, ticking or editing items; track macro tasks only and ask when unsure.

## Commands

- Install: `uv sync --group dev`, then once `uv run python -m scripts.prefetch` (chunking grammars and tokenizers into `.assets/`, never downloaded at runtime)
- Server: `dekit up`, or `PAPYRUS_AUTH_DISABLED=true PAPYRUS_CONFIG=config.yml uv run fastapi dev --entrypoint server.main:app --reload`
- Lint: `ruff format && ruff check --fix`
- Test on the host: `uv run pytest test/path/test_file.py::test_name`. It deselects `full` (needs LibreOffice, only in the dev image) and `live` (calls a paid OCR backend): a green host run has not run the `full` tests
- Full suite: `dekit start docker/test` (`pytest -m "not live"` in the dev image); `dekit start docker/build-dev` first after changing dependencies or the Dockerfile
- SDKs: `dekit start sdk/python` and `dekit start sdk/typescript` (against `sdk/server`); after a TypeScript change, `bun run check` in `sdk/typescript`
- OpenAPI: `uv run python scripts/openapi.py openapi.json`

## Code Map

- `server/main.py` ASGI entrypoint; `factory.py` builds the app and the Services from `config.py`; `errors.py` the catalog of Error Codes; `auth.py` the API Key
- `server/api/` one route module per Operation; `request.py` (`op_context`: Admission, Deadline, Workspace, Locators) and `output.py` (Envelope, Output Modes) shared by all (`specs/api.md`)
- `server/types/` wire models per Operation on `ApiModel` (`specs/api.md`)
- `server/services/` the Services on `base.py`: detect, markdown, chunking, convert (LibreOfficeKit in `lok.py`), render, browser, ocr (`specs/architecture.md` Services)
- `server/io/` Locators and Locations, HTTP fetch, Shared Links, the Workspace (`specs/architecture.md` Locations, `specs/links.md`)
- `server/blocks/` the Block model, readers to Blocks and the serializer (`specs/blocks.md`)
- `server/ocr/` OCR Adapters and Classifiers (`specs/ocr.md`, `specs/ocr-auto.md`)
- `server/utils/` process pools, sandbox, egress (`net.py`, `proxy.py`), problems, timing
- `test/` mirrors `server/`; sample documents in `test/data/`, shared fixtures in `test/fixtures/`
- `sdk/python/`, `sdk/typescript/` the SDKs, each its own project (`specs/sdk-python.md`, `specs/sdk-typescript.md`)
- `bruno/` the API collection, `docs/` the public guides (shipped whole in the docs bundle: nothing internal), `chart/` the Helm chart, `scripts/` prefetch, OpenAPI export and benchmarks

## Code Rules

- Python 3.12, Ruff: single quotes, 4 spaces, 120 columns. One-line docstrings without spaces or a final period
- Wire models extend `ApiModel`: camelCase on the wire, aliases only on input. Optional fields are omitted, never `null`
- Every error is a `ProblemError` class in `errors.py` with a fixed `status`, `code` and `retryable`. A route lists only its own errors; the shared ones come from the `4XX` and `5XX` ranges
- Operation routes run inside `op_context` and keep the business logic (routing, fallbacks, error choices); Services expose capabilities, never routing decisions
- Data moves between components as file paths in the Workspace, never as in-memory bytes
- Heavy libraries (markitdown, pypdfium2, Pillow, LibreOffice) are imported only inside worker functions, so the API process and the pool workers stay light
- Services extend `services/base.py` `Service` and are built only in `factory.py`
- Test an Operation at its route through the `client` fixture, with real Services; test a module at its own interface when the behaviour is its own (a Service, the fetch policy, a pool, the Markdown parser). Fake only at the boundaries, with the existing fixtures: OCR (`FakeAdapter`, `test/fixtures/ocr.py`), HTTP (mock transport and DNS resolver, `test/fixtures/http.py`), S3 (a moto server, `test/fixtures/storage.py`)
- An API change updates, in the same change: the route and its tests, both SDKs, the Bruno collection (exhaustive examples with human-readable descriptions, `https://axelered.com` in examples when relevant) and the guide in `docs/`
- A configuration change is reflected in `config.example.yml`, documented for an operator who uses it as a template

## Engineering Principles

Act as a pragmatic senior engineer at a fast-paced startup that is scaling: deliver correct, maintainable changes with strong time-to-market judgment.

- Solve the actual problem with the simplest solution that is correct, maintainable and reversible. No speculative features, abstractions, configuration or infrastructure
- Challenge the requested approach when a simpler one delivers the same outcome with less risk or effort
- Defer what can safely ship in a later update; decide now what is hard, risky or expensive to reverse
- Make tradeoffs visible: what is optimized, what is deferred, what risk remains. Mark tradeoffs that need a later review in the code as `todo: <message>`
- Follow the surrounding code: its style, naming, patterns and utilities. Prefer stable, well-supported libraries over custom code, and add no dependency, tool or service without a clear need
- Preserve existing behavior, public interfaces and backward compatibility unless asked to break them
- Never weaken authentication, authorization, validation, logging or safety checks without explicit approval, and never expose secrets or sensitive data
- Handle failures explicitly; never swallow errors
- Add or update tests when behavior changes or a defect is fixed. Run the relevant validation before reporting completion, and state exactly what was not run and why
- Stay in scope: no unrelated edits or opportunistic refactors

## Git

- Branch from `stage` (`work3` creates worktrees under `worktrees/` from it)
- Commit messages are a single line: no body, no footer, no `Co-Authored-By` trailer
- Format: `<prefix>: <subject>`, prefix one of `feat`, `fix`, `chore`, `refactor`, `docs`, `test`, `plan`, with `!` after it for breaking changes (`feat!:`)
- Subject in lowercase imperative mood, under 60 characters: `fix: cap s3 downloads while streaming`
- Use a single `-m`: `git commit -m "feat: add rfp endpoints"`
- Never push, amend or skip hooks (`--no-verify`) unless asked. Stage only files in scope; warn when pre-staged files don't fit the message

## Markdown

- Do not hard-wrap lines: soft wrapping is used
- Do not pad or align table columns
