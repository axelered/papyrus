# Papyrus Architecture

Stateless document processing HTTP service. One request processes one document through one or more internal services
and returns the result as a file or JSON, or writes it to a configured destination.

## Goals

- Stateless, horizontally scalable: replicas share nothing; scaling = more containers.
- Bounded resource usage per container: admission limit + bounded process pools, explicit backpressure.
- One uniform request contract across all operations and transports.
- Services isolated behind async interfaces so each backend (process pool, daemon, sidecar, remote API) is
  interchangeable and testable on its own.

## Stack

| Concern              | Choice                                                         |
|----------------------|----------------------------------------------------------------|
| HTTP                 | FastAPI, single uvicorn process per container (no `--workers`) |
| Models / config      | Pydantic v2 models from YAML (pyyaml), pydantic-settings for env |
| Process pools        | `pebble.ProcessPool` (per-task timeout kills the worker)       |
| Worker hardening     | `pyseccomp` over the image `libseccomp.so.2`                   |
| Remote sources       | httpx (SSRF-guarded), share link resolvers, see `specs/links.md` |
| Storage              | s3fs for `s3` locations, httpx for `s3presigned`, see Locations |
| Markdown extraction  | markitdown with `pdf,docx,pptx,xlsx,xls,outlook` extras        |
| Rendering            | pypdfium2 + Pillow (PyMuPDF rejected: AGPL)                    |
| Browser              | Playwright + chrome-headless-shell, see `specs/browser.md`       |
| OCR                  | `openai` and `mistralai` SDKs, `tenacity`, see `specs/ocr.md`    |
| Errors               | RFC 9457 `application/problem+json`                            |
| Packaging            | Docker, `python:3.14-slim`, uv multi-stage, non-root           |

## Execution Model

- Synchronous request/response. No job ids, no polling, no shared store.
- **Admission:** a global non-blocking counter of size `workers.max_queue` caps in-flight requests per container.
  When it is exhausted, respond `503 queue_full` with `Retry-After`.
- **Coordinator:** the request coroutine itself. It materializes the source into a workspace, awaits one or more
  services, and builds the output. It holds no CPU work.
- **Deadline:** the whole coordinator runs under `asyncio.timeout(limits.deadline)`; on expiry `504 deadline_exceeded`.
- **Cancellation:** the deadline cancels the coordinator; services propagate the cancel to their backend (pebble
  future cancel terminates the running worker). The pool helper hands pebble at most `processes` tasks, the rest wait in asyncio, so cancelling a queued task costs no worker (pebble kills the worker of any dispatched task it finds cancelled). todo: uvicorn does not cancel handlers on client disconnect; watch
  `request.is_disconnected()` and cancel the coordinator if abandoned requests waste capacity.
- todo: one global admission limit allows head-of-line blocking (a markdown flood starves thumbnails within a
  container); add per-service queue caps if metrics show a need.

### Data Plane

- Every request gets a **workspace**: a temp directory under `limits.tmp_dir`, deleted when the request finishes. For
  file responses a `FileResponse` subclass deletes it after streaming, also when the client disconnects mid-stream
  (a `BackgroundTask` would be skipped in that case).
- All data moves between components as **file paths** in the workspace, never as in-memory bytes. Original filenames
  are preserved as detection hints.
- After `materialize`, coordinators call `detect` to get a typed `Document` (content-based type, normalized extension)
  and route on it; see `specs/mime.md`.
- Backends without filesystem access (remote sidecars, external APIs) receive streamed file content.
- `limits.max_file_size` (default 100 MiB) is enforced on upload copy (`413 payload_too_large`) and on every
  location `get` (`413 source_too_large`).

## Services

A service is a class with async methods over paths, e.g. `await render.page(path, target, spec) -> Raster`. It owns its
backend and hides its kind from coordinators. Services compose in coordinators
(e.g. `await convert.convert(p, pdf, ConvertFormat.PDF)` then `await render.page(pdf, ...)`).

- **Dependencies:** a service may depend on lower-level services (constructor injection in `factory.py`), or call
  their worker functions inside its own pool to reuse logic without a cross-pool hop (the markdown worker calls the
  `server/ocr` classifiers). Services owning a backend depend on nothing; today only `OcrService` composes
  (render, convert, markdown for chunking). No cycles.
- **Coordinators keep the business logic:** routing, fallbacks and error choices stay readable in the route.
  Services expose capabilities (`accepts`, `read`, `needs_ocr`, `modernize`), never routing decisions through return
  values or side effects.

| Kind      | Backend                                 | Capacity control                     | Examples                |
|-----------|-----------------------------------------|--------------------------------------|-------------------------|
| Pool      | `pebble.ProcessPool`, top-level worker fn | `processes`, `timeout`, `max_tasks`  | markdown, render, convert |
| Daemon    | N supervised long-lived processes       | async queue of instances or semaphore | browser (one Chromium, context per request) |
| Remote    | TCP / HTTP client                       | `asyncio.Semaphore(concurrency)`     | ocr (`specs/ocr.md`)      |
| Inline    | In-process, `asyncio.to_thread`         | admission only (ms-scale, GIL-free)  | detect (magika)         |

Rules:

- **Warm start:** with `workers.warmup` (default on) every backend starts at boot and a failure fails startup;
  off, a backend is created on the first call (`specs/performance.md`, Warm services).
- **Registry:** services extend `services/base.py` `Service` (`warm()`, `aclose()`, async context manager), are
  constructed in the FastAPI lifespan, exposed via a dependency, and closed on shutdown through an `AsyncExitStack`.
- **Heavy imports** (markitdown, pypdfium2, Pillow) happen only inside worker functions so the API process stays light.
  OCR SDKs load in the API process, only the one of the configured backend.
- **Pool helper** (`utils/pool.py`): wraps `pool.schedule(fn, args, timeout)` with `asyncio.wrap_future`, gated by an `asyncio.Semaphore(processes)`, raises
  `PoolTimeout` and `PoolFailed` (worker crash), and cancels the future on `CancelledError`; `services/base.py`
  `pool_errors()` maps them to `422 file_too_complex` (local work on the file, it fails again unchanged) and `500 processing_failed`. See Worker Hardening for the
  worker lifecycle.
- **Worker errors:** worker functions translate library exceptions into `ProblemError` subclasses (raised
  `from None`) so the parent never unpickles library exception types; anything else surfaces as `processing_failed`.
- **Worker arguments and results** are the wire models from `server/types/` (pydantic models pickle), never a parallel
  dataclass mirror. Internal values that are not wire models (`RenderSpec`, `Raster`, `Capture`) are frozen
  dataclasses next to their service; the coordinator builds the wire result from them.
- **Registry** (`factory.py`): a `Services` dataclass built from `workers` config that enters, warms and closes
  every service.
- **Sizing:** YAML sets only `workers.processes` (default and `auto`: `utils/cpu.py` `available_cpus()`, the process CPU affinity capped by the cgroup v2 `cpu.max` quota, rounded down; an oversubscribed pool turns contention into `file_too_complex`). Per-service sizes are derived by
  heuristics in code: markdown = render = `processes`, convert = `max(1, processes // 2)` (LibreOffice RAM).
  todo: make per-service sizes, timeouts and `max_tasks` configurable in YAML.
- **Daemon services** own their instance supervision: health checks, restart on crash, restart of the leased instance
  after a timeout before it is returned to the queue.

### Worker Hardening

Pool workers parse hostile documents, so every worker restricts itself before it loads any library. The restriction
is built into `ProcessPool`, services never opt in.

`ProcessPool(name, processes, timeout, max_tasks=0, initializer=None, network=False)`. A worker has three phases:

| Phase        | Runs                                                | On failure                                         |
|--------------|-----------------------------------------------------|----------------------------------------------------|
| initialize   | always, first: `sandbox.harden(network)`            | required: initializer skipped, error recorded, `start()` raises `PoolFailed`, `run()` raises `PoolFailed` and replaces the pool |
| initializer  | the service warmup, with `workers.warmup`           | best effort: fatal in `start()`, logged in recycled workers, tasks fall back to their lazy `_ensure_*` setup |
| task         | `_task(fn, *args)` scheduled by `run()`             | refuses to run `fn` (`SandboxError`, raised as `PoolFailed`) when the worker is not hardened |

- pebble cannot fail a worker cleanly: a raising initializer exits the worker, which either breaks the pool ("All
  workers expired") or respawns in a loop while other tasks run. The pebble initializer therefore never raises,
  failures travel through the shared error array, and `_task` closes the window before the parent notices.
- `utils/sandbox.py` `harden(network)`: idempotent, `hardened()` reports the state. With `network=False` (default)
  it loads a seccomp filter, default allow:

  | Syscall          | Condition            | Action        |
  |------------------|----------------------|---------------|
  | `socket`         | `domain != AF_UNIX`  | `ERRNO(EPERM)` |
  | `io_uring_setup` | always               | `ERRNO(EPERM)` |

  - Allowlist on the domain, so any family other than `AF_UNIX` (inet, raw, packet, netlink) is denied; pebble and
    multiprocessing need only pipes and `AF_UNIX`.
  - `EPERM`, not kill: library code reaching for the network fails softly and the task still completes.
  - `connect`, `sendto` are not filtered: no inet socket can exist. This holds because Python 3.14 workers start
    from `forkserver` and inherit none of the API's descriptors; a test asserts no inet socket in `/proc/self/fd`.
  - io_uring creates sockets (`IORING_OP_SOCKET`) past the `socket` rule; denied even where the runtime allows it.
  - libseccomp sets `NO_NEW_PRIVS` on load, which also blocks privilege gains through setuid binaries.
  - `CTL_TSYNC`: the filter covers every thread of the worker, also threads a library started before it.
- On non-Linux hosts (development) `harden()` is a no-op logged at debug. On Linux every failure (no
  `libseccomp.so.2`, no kernel support, `seccomp()` denied by the runtime) is an error, never a silent skip.
- `network=True` skips the filter for a pool that needs the network; initialize and the `_task` check still run.
  All current pools (markdown, render, convert) keep the default: OCR calls run in the API process and tokenizers
  and grammars are prefetched at build (`scripts/prefetch.py`), so a missing asset fails instead of downloading.
- No config switch to turn the filter off.
- The Chromium daemon is not a pool and is out of scope (`specs/browser.md`, Sandbox).
- todo: `limit_memory()` (`RLIMIT_AS` per pool) in the same initialize phase.

## Request Contract

One Pydantic request model per operation, sharing common fields. Keys are camelCase and responses follow the
envelope of `specs/api.md`:

```json
{
  "source": "s3://prod/my-bucket/docs/a.pdf",
  "destination": "s3://prod/my-bucket/thumbs/a.png",
  "output": "file",
  "options": { "width": 256, "height": 256 }
}
```

| Field         | Rules                                                                              |
|---------------|------------------------------------------------------------------------------------|
| `source`      | Required locator (see Locations). Defaults to `file://file` in multipart when a `file` part is present |
| `destination` | Optional locator of a writable location. When set, the result is written there and a JSON receipt is returned |
| `output`      | `file` or `json`; per-op default (thumbnail=render=`file`, markdown=`json`) |
| `options`     | Op-specific typed model                                                             |

### Transports

`api/request.py` yields the same model for both transports; the generic body parsing (`Content-Type` dispatch,
caps, size-limited upload copy) lives in `utils/body.py`:

- `application/json`: the body is the model. `file://` sources are rejected (`422`).
- `multipart/form-data`: the `metadata` field holds the model as a JSON string; file parts are referenced as
  `file://<part-name>`. A missing referenced part or malformed metadata gives `422 validation_error`.
- Multipart accepts only `metadata` plus file parts (at most 8, unique names); any other form field is rejected so
  options misplaced outside `metadata` never get silently ignored.
- Anything other than JSON or multipart gives `415 unsupported_media_type`.
- Model errors use the wrapped validation shape; `loc` is relative to the request model (no `body` prefix).
- Both forms are documented in OpenAPI via `openapi_extra` (`$ref` components, see `specs/api.md`).
- todo: multiple file parts referenced from metadata by `file://<key>` (the URI scheme already supports it).

### Body Limits

Neither Starlette nor FastAPI bounds a body by default: `request.form()` spools every file part to the system temp dir
and `request.body()` holds the whole body in memory before any route check. The limits stop the stream instead:

| Limit              | Value                         | Enforced by                                          | Error                   |
|--------------------|-------------------------------|------------------------------------------------------|-------------------------|
| Request body       | `max_file_size` + 1 MiB       | `BodyLimitMiddleware` in `utils/body.py`             | `413 payload_too_large` |
| JSON body          | 1 MiB (`MAX_JSON_BODY`)       | `read_with_limit()` in `utils/body.py`               | `413 payload_too_large` |
| `metadata` field   | 1 MiB (`MAX_JSON_BODY`)       | Starlette `max_part_size`                            | `400 bad_request`       |
| Each file part     | `max_file_size`               | `save_upload` copy into the workspace                | `413 payload_too_large` |
| File parts         | 8                             | Starlette `max_files`                                | `400 bad_request`       |

- The request body limit is the one bounding disk and memory. The 1 MiB covers `metadata` and multipart framing. It
  is derived, not configured; all file parts share it.
- `BodyLimitMiddleware` (innermost, reads the limit per request like the CORS and timing middlewares, since the config
  loads in the lifespan) refuses a larger `Content-Length` with the problem response before routing, then delegates
  to Starlette `RequestBodyLimitMiddleware`, which counts streamed bytes so chunked bodies and a lying
  `Content-Length` stop at the limit too. Starlette raises `HTTPException(413)` inside the route, where the problem
  handlers render it (`413` maps to `payload_too_large` in `_HTTP_CODES`).
- FastAPI 0.165 `max_body_size` is not used: it is fixed when the app is built, before the config loads, and
  Starlette answers a too large `Content-Length` in plain text, replacing any response the app sends.
- `read_with_limit(request, limit) -> bytes` reads `request.stream()` and raises `PayloadTooLarge` as soon as the
  total passes `limit`: a JSON body never holds more than 1 MiB plus one chunk, whatever the body limit allows.
- Multipart text fields are built in memory by the parser, never spooled, so `metadata` needs no streamed read:
  `request.form(max_part_size=MAX_JSON_BODY)` ties its cap to the JSON one. Its `400` differs from the JSON `413`,
  a `413` would need our own multipart parser.
- An upload is written twice on disk (Starlette spool in the system temp dir, then the workspace copy in `tmp_dir`,
  both `/tmp` in the image): temp sizing counts `2 × max_file_size` per request in flight. The single write would need our own multipart parser, not worth it yet.
- After a streamed `413` uvicorn reads and discards the rest of the body (measured: RSS flat over a 2 GiB chunked
  upload), so only bandwidth is spent. A reverse proxy body limit is optional defense in depth that saves it.
- todo: the body limit becomes `max_files × max_file_size + 1 MiB` (or a config key) with multiple file parts.

### Locations

`source` and `destination` are **locators**: a URI string or a JSON object discriminated by `type`. Every locator
resolves to one `Location`, an implementation per storage type, so new storage is a new class.

| Locator                                                        | Location              | Source | Destination | Enabled by                  |
|----------------------------------------------------------------|-----------------------|--------|-------------|-----------------------------|
| `file://<part>`                                                | `PartLocation`        | yes    | no          | always (multipart only)     |
| `http(s)://…`                                                  | `HttpLocation`        | yes    | no          | `http.enabled`              |
| `s3://<connector>/<bucket>/<key>`                              | `S3Location`          | yes    | yes         | `locations.connector_uris`  |
| `{type: s3, connector, bucket, key}`                           | `S3Location`          | yes    | yes         | `locations.objects`         |
| `{type: s3, bucket, key, endpoint?, region?, accessKeyId?, secretAccessKey?, sessionToken?}` | `S3Location` | yes | yes | `locations.objects` |
| `{type: s3presigned, url}`                                     | `S3PresignedLocation` | yes    | yes         | `locations.objects`         |

Any other string: `422 unsupported_uri`. Unknown connector: `422 unknown_connector`. A locator disabled by a
`locations` flag, or used in a direction its location does not support: `403 location_forbidden`.

**Trust model.** Only `http(s)` locators are untrusted and go through the HTTP Fetch Policy. Storage locators are
trusted: connectors are written by the operator, and JSON locators are built by internal services, never forwarded
from end users. They reach any endpoint, private ones included, with no host checks.

- `locations.objects` (default `false`) enables every JSON locator; inline connections and presigned URLs widen the
  trusted surface, so they are opt-in.
- `locations.connector_uris` (default `true`, backward compatibility) enables `s3://` strings. Set `false` (with
  `objects: true`) for the hardened setup: a string can then only be `file://` or `http(s)://`, so an app that
  forwards user strings can never reach storage, whatever its own validation does.

**Wire models** (`types/storage.py`, also used by `config.py`):

- `S3Connection`: flat `endpoint?` (default AWS), `region?`, `access_key_id?`, `secret_access_key?`,
  `session_token?`. The key pair is set together or not at all; `session_token` requires it. The same class is a
  connector in YAML (validated by name, snake_case) and an inline connection in JSON (by alias, camelCase).
- `S3Locator(S3Connection)`: `type: s3`, `connector?`, `bucket`, `key`. `connector` excludes every connection field
  (`422 validation_error`): credentials always come from exactly one place. todo: connector plus request
  credentials overrides, if a case appears.
- `S3PresignedLocator`: `type: s3presigned`, `url` (http or https).
- `Locator = str | S3Locator | S3PresignedLocator`, the objects discriminated by `type`.

**Credentials.** A connector without keys uses the container's ambient credentials (IAM role, IRSA, env): the
operator chose them. An inline connection without keys is anonymous (`anon=True`, public buckets), so a request can
never use the container's own identity.

**Resolution** (`io/resolver.py`):

- `Resolver.resolve(locator, parts, direction) -> Location` parses strings into locators (literal split
  `s3://<connector>/<bucket>/<key>`, no `urlsplit`, no percent-decoding, so keys containing `?`, `#` or `%`
  round-trip; `bucket` and `key` required), then applies flags, direction and connector lookup.
- `op_context` resolves `op.source` and `op.destination` in the parse stage, so a bad locator never wastes work. A
  write that fails (permissions, missing bucket) is only known after it. Locations are closed on op exit.
- Navigated sources (`SourceRequest.navigated`, `/v1/screenshot`) are pages the browser opens, never materialized:
  `Resolver.page(url)` accepts only http(s) URLs and the browser egress policy checks the host.

**Location** (`io/locations.py`):

```python
class Location(Protocol):
    display: str                                        # logs, problem details, resolve-time errors
    async def get(self, workspace: Workspace) -> Materialized: ...   # Materialized(path, uri, fetched?)
    async def put(self, path: Path, mime_type: str) -> Delivered: ...  # Delivered(uri, size)
    async def aclose(self) -> None: ...
```

- `put` takes the result MIME, sent as `Content-Type` by every writable location.
- Each location reports its own facts: `Materialized.uri` and `Delivered.uri` become `FileInfo.uri`, and only
  `HttpLocation` sets `fetched` (`source.fetch`). `api/output.py` maps them to the API models and never reads the
  request locator.
- `display` never carries secrets:

| Locator                                  | `display`                                                       |
|------------------------------------------|-----------------------------------------------------------------|
| strings                                  | unchanged                                                       |
| `{type: s3, connector}`                  | `s3://<connector>/<bucket>/<key>`, same as the string form      |
| `{type: s3}` inline                      | path-style URL `<endpoint>/<bucket>/<key>`, AWS: `https://s3.<region>.amazonaws.com/<bucket>/<key>` |
| `{type: s3presigned}`                    | the URL without query and fragment                              |

**`S3Location`** (s3fs):

- Mapping: `endpoint` -> `endpoint_url`, `region` -> `client_kwargs.region_name`, keys -> `key`, `secret`, `token`;
  no keys -> ambient (connector) or `anon=True` (inline).
- Connector filesystems are created lazily and cached per connector; a connector object shares its connector's.
  Inline ones use `skip_instance_cache=True` (the fsspec instance cache would keep them and reuse one caller's client
  for another) and close with the op: s3fs closes sync clients only on garbage collection, so `aclose` exits the
  client its finalizer would.
- `get`: `info` (exists, is a file, size) then `get_file`, size checked again on disk. `put`: `put_file`, a single
  `put_object` under 100 MiB, multipart above (s3fs, 50 MiB parts).
- fsspec calls use the sync API in `asyncio.to_thread`. todo: switch to the native async API of s3fs if thread usage
  becomes a bottleneck.
- Tests run s3fs against moto's `ThreadedMotoServer` (dev dependencies `moto[s3]`, `flask`, `flask-cors`, not the
  `server` extra, which pulls every AWS service): the in-process `mock_aws` does not patch aiobotocore.
- `S3Connector` validates by name only (`validate_by_alias=False`), so YAML takes snake_case keys whatever the
  loader passes.

**`S3PresignedLocation`** (httpx, a plain client created in the lifespan and passed to the resolver, no host guard):

- Redirects are never followed; a 3xx is a failure. Timeout `http.timeout`. No retries: the caller retries the op.
  Like s3fs, the client honours the environment proxy and CA bundle (the guarded fetcher ignores them).
- `get`: streamed into the workspace with `max_file_size` enforced while reading (`save_body`, shared with the
  fetcher); `404`/`410` -> `source_not_found`, other non-2xx -> `source_fetch_failed`.
- Messages and logs name the display form only: status errors, transport errors (raised without the httpx cause,
  whose request carries the URL) and storage error bodies never reach a problem detail.
- `put`: the file streamed with an explicit `Content-Length` (S3 rejects chunked bodies) and `Content-Type` = the
  result MIME, which callers must sign or leave unsigned. Non-2xx or transport error -> `502 destination_failed` with
  the status, never the storage error body. One request, so at most 5 GB; larger outputs need an `s3` location.

### HTTP Fetch Policy

- `http.enabled: false` rejects every http(s) source with `403 source_forbidden`.
- Resolve the host and reject it if any address is not public (`ipaddress.is_global`, multicast excluded, IPv4-mapped
  IPv6 unwrapped): loopback, private, CGNAT, link-local/metadata, ULA, unless `http.allow_private`.
- The resolve-and-validate check lives in `utils/net.py`, shared with the browser egress proxy (`specs/browser.md`).
- The address is pinned on connect, so DNS rebinding cannot swap it between check and connect: `utils/net.py`
  `PinnedBackend` is an httpcore network backend whose `connect_tcp(host, port)` calls `HostPolicy.resolve` and
  connects to the validated addresses, one lookup per connection serving both the check and the connect.
  - httpcore starts TLS after `connect_tcp` with `server_hostname` = the URL host, so `Host`, SNI, certificate checks,
    keep-alive pooling (keyed by hostname) and redirects are unchanged. A reused connection was validated when opened.
  - Every validated address is tried in order within the connect timeout (`http.timeout`), the last error is raised
    if all fail; `connect_unix_socket` is refused.
  - `pin_transport(transport, policy)` sets the backend on `AsyncHTTPTransport._pool._network_backend`: httpx 0.28
    has no public option, a test fails if the private attribute changes. Rejected alternatives: rewriting the URL to
    the IP (pool keyed by IP reuses a TLS connection across hostnames), routing through `PinningProxy` (extra copy
    of every download).
  - Per hop, `SafeClient` before the request validates only the scheme and the `allowed_hosts` name; the DNS check
    happens on connect. `HostForbidden` from the backend maps to `403 source_forbidden`, `HostUnresolvable` to
    `502 source_fetch_failed`.
  - Tests run the real pinned transport over a fake socket layer (`HttpFetcher(network=...)`, httpcore
    `AsyncMockStream`); a `transport` override skips the pinning and covers only HTTP behaviour.
- `trust_env=False`: the fetcher ignores `HTTP(S)_PROXY`, `SSL_CERT_FILE` and `.netrc`. A proxy would make
  `connect_tcp` validate the proxy instead of the target, and `.netrc` credentials must never reach user URLs. The
  browser never used env proxies either. todo: an explicit `http.proxy` (target name checked, the proxy resolves).
- The file name comes from `Content-Disposition`, else the decoded URL basename; when it has no extension, one is
  guessed from `Content-Type`.
- If `http.allowed_hosts` is non-empty, only those hosts are allowed.
- Re-validate on every redirect, at most `http.max_redirects`. Enforce `http.timeout` and `limits.max_file_size`.
- Rejection: `403 source_forbidden`.

### Request Identity

- `User-Agent: Papyrus/<version>` from `server/version.py`, RFC 9110 product token only; no config override.
- `http.locale` (BCP 47, default `en-US`) sets the language asked of remote sites, for the fetcher and the browser
  (`specs/browser.md`). It changes what a site serves, never the content Papyrus produces: markitdown does not
  translate, uploads and connector objects are unaffected.
- Fetcher header: `Accept-Language: <tag>,<base>;q=0.9` (`it-IT,it;q=0.9`), the tag alone when it has no
  subtags (`de`), as Chromium sends it. `null` sends no header and lets the site decide.
- Validated at startup with `^[a-zA-Z]{2,3}(-[a-zA-Z]{4})?(-([a-zA-Z]{2}|\d{3}))?$`; no locale library.
- todo: per-request `options.locale` on every op that fetches a URL, overriding `http.locale`, echoed in `options`.

### Outputs

Defined in `specs/api.md`: every JSON response is the `{source, options, result}` envelope plus op data sections.

- `file`: the op file (the artifact, or the JSON document when there are data sections) with its `Content-Type` and
  `Content-Disposition` filename.
- `json`: the envelope; `result.content` holds the artifact as `utf-8` text or `base64`.
- `destination`: the op file is uploaded; the response is the envelope without heavy content, `result.uri` set.

## Routes

| Route                 | Auth | Purpose                                                       |
|-----------------------|------|---------------------------------------------------------------|
| `GET /`               | no   | Service name                                                  |
| `GET /health`         | no   | Liveness, always 200                                          |
| `GET /ready`          | no   | 503 when admission is exhausted so the LB drains the replica  |
| `POST /v1/markdown`   | yes  | Extract markdown (markitdown or OCR), see `specs/markdown.md`, `specs/ocr.md` |
| `POST /v1/thumbnail`  | yes  | Render one page / image into a fixed box, see `specs/render.md`  |
| `POST /v1/render`     | yes  | Render one page / image by width, height or dpi, see `specs/render.md` |
| `POST /v1/screenshot` | yes  | Screenshot a web page in headless Chromium, see `specs/browser.md` |

Op-specific options and results are defined in each task's ADR.
todo: generic `POST /v1/pipeline` with a step DSL, built on the same services.

## Auth

- `Authorization: Bearer <key>`; keys come from `PAPYRUS_API_KEY`, comma-separated for zero-downtime rotation.
- Constant-time comparison. Missing or invalid key: `401 unauthorized`.
- Startup fails when `PAPYRUS_API_KEY` is unset, unless `PAPYRUS_AUTH_DISABLED=true` (local development only).

## Configuration

- Path from `PAPYRUS_CONFIG`, default `/etc/papyrus/config.yml`. Missing file means all defaults.
- `PAPYRUS_*` env vars may also come from a gitignored `.env` in the working directory (local development only; the
  image ships none).
- `${VAR}` placeholders are expanded from the environment in parsed string values (never in raw YAML text, so env
  values cannot inject YAML) before validation; an undefined variable fails startup.
- Unknown keys are rejected. Durations are seconds, sizes accept units (`100MiB`, `2MB`).
- Validated once at boot (fail fast), immutable afterwards.
- CORS (`utils/cors.py`): Starlette `CORSMiddleware`, outermost, built on the first request because the config
  loads in the lifespan. Off by default. Methods, allowed and exposed headers are fixed in code; credentials are
  always off, since auth is a bearer header and never a cookie.

```yaml
workers:
  processes: auto          # available_cpus(): CPU limit or host CPUs
  max_queue: 64            # in-flight requests per container

limits:
  max_file_size: 100MiB
  deadline: 300            # seconds
  tmp_dir: /tmp/papyrus    # default: system temp dir + /papyrus

http:
  enabled: true
  allow_private: false
  allowed_hosts: []
  timeout: 30              # seconds
  max_redirects: 5

browser:
  sandbox: false           # see specs/browser.md

ocr:                       # absent: readMode ocr is disabled, see specs/ocr.md
  type: qwen
  model: Qwen/Qwen3-VL-8B-Instruct
  url: http://vllm:8000/v1

cors:
  allow_origins: []        # empty: no CORS headers; ["*"] or exact scheme://host[:port]

locations:
  connector_uris: true     # s3://<connector>/<bucket>/<key> strings
  objects: false           # JSON locators: s3 (connector or inline) and s3presigned

connectors:
  prod:
    type: s3               # S3Connection fields, see Locations
    endpoint: https://s3.eu-central-1.amazonaws.com
    region: eu-central-1
    access_key_id: ${PROD_S3_KEY}
    secret_access_key: ${PROD_S3_SECRET}
```

- Typed connectors replace `protocol` and the verbatim fsspec `options`: a breaking config change, announced in the
  next release notes. New storage types are new `type` values with their own location.

## Errors

RFC 9457 problem+json with a stable `code` extension. Codes are part of the public contract.

- `utils/problem.py` is generic: `ProblemError` (carries `status`, `code`, `detail`, `headers()`), the generic
  subclasses raised by utils (`ValidationFailed`, `UnsupportedMediaType`, `PayloadTooLarge`), `problem()` and the
  handler installer (problem errors, FastAPI validation, Starlette HTTP errors, unhandled).
- `errors.py` is the application error catalog: every app-specific `ProblemError` subclass, each commented with when
  it is raised. App errors may specialize a generic one (`SourceTooLarge(PayloadTooLarge)`) to refine the `code`.
- FastAPI validation errors are wrapped into the same shape with an `errors` list of `{loc, msg, type}` (inputs are
  never echoed). `ProblemError` takes a single `detail` argument so it pickles across process pools; workers raise
  them directly.

| Status | Codes                                                                              |
|--------|------------------------------------------------------------------------------------|
| 400    | `bad_request` (malformed multipart, too many parts, `metadata` over 1 MiB)         |
| 401    | `unauthorized`                                                                     |
| 403    | `source_forbidden`, `location_forbidden` (locator disabled by `locations`, or wrong direction) |
| 404    | `source_not_found`, `not_found` (unknown route)                                    |
| 405    | `method_not_allowed`                                                               |
| 413    | `payload_too_large` (request body, upload), `source_too_large` (http, connector), `image_too_large` (pixel bomb guard), `too_many_pages` (OCR) |
| 415 | `unsupported_format` (detected format not accepted by the operation), `unsupported_media_type` (request body) |
| 422 | `validation_error`, `unsupported_uri`, `unknown_connector`, `page_out_of_range`, `page_range_unsupported`, `ocr_not_configured`, `unreadable_file` (corrupt, encrypted or empty document), `file_too_complex` (local pool timeout) |
| 500    | `processing_failed`, `internal_error` (unhandled, details only in logs)            |
| 502    | `source_fetch_failed`, `destination_failed`, `ocr_failed`                          |
| 503    | `queue_full` (with `Retry-After`), `not_ready` (`/ready`), `ocr_rate_limited` (with `Retry-After`) |
| 504 | `processing_timeout` (OCR call, browser capture), `deadline_exceeded` |

## Conventions

- **Owned closed value sets are `StrEnum`** (format labels and groups, output modes, chunk kinds, tokenizers, code
  languages). They validate in Pydantic, appear as OpenAPI enums and serialize as plain strings.
- **Open sets owned by libraries are not mirrored:** internally use the library type (magika `ContentTypeLabel`), at
  the API boundary a documented `str` (`source.label`, `source.mimeType`), so library upgrades never
  change the API schema.
- **No domain string literals** outside the module that defines the enum; attributes of a value (MIME of a format)
  live on its registry entry, never as separate literals. Allowlists are `frozenset` of enum members.
- API inputs accept closed enums only; error `code`s stay defined once per `PapyrusError` subclass.
- `OpRequest.output` is the `OutputMode` enum (`file`, `json`), defined in `types/common.py`.

## Code Layout

```
scripts/
  prefetch.py          build-time download of grammars and tokenizers (Docker build, local setup)
  openapi.py           prints the OpenAPI spec of the app, for the docs bundle (never committed)
server/
  __init__.py          empty: pool workers import the package, building the app there costs every worker
  main.py              app = create_app(), the ASGI entrypoint server.main:app
  factory.py           create_app, lifespan, Services registry, config loading
  config.py            config and settings schema only
  auth.py              bearer dependency
  errors.py            application error catalog (ProblemError subclasses)
  types/               wire contract: request, result and option models, public enums
    base.py            ApiModel (shared by common.py and storage.py)
    common.py          OpRequest, OpResponse, FileInfo, Source, Result, Encoding, OutputMode,
                       FormatGroup, FormatLabel, ImageFormat, health responses
    markdown.py        markdown request, options, result, ReadMode, Chunk, Tokenizer, ChunkKind, CodeLanguage
    convert.py         ConvertFormat
    render.py          thumbnail and render requests, options, responses, Fit
    screenshot.py      screenshot request, options, result, WaitUntil
    storage.py         Locator, S3Connection, S3Locator, S3PresignedLocator
  utils/               generic primitives
    problem.py         ProblemError, generic errors, Problem model and codes, problem+json rendering and handlers
    body.py            request body limit middleware, JSON | multipart body reading, caps, size-limited upload copy
    openapi.py         component registration, problem responses per route
    yaml.py            YAML loading with ${VAR} expansion
    logs.py            JSON log formatter, X-Request-ID middleware
    text.py            text decoding, CommonMark fences
    net.py             host resolution and public address policy
    proxy.py           pinning forward proxy (CONNECT and http)
    pool.py            pebble pool helper: start, run, aclose, own timeout and failure errors, worker phases
    sandbox.py         worker hardening: seccomp network filter
  api/
    admission.py       non-blocking in-flight counter (event loop only, no semaphore needed)
    request.py         op context (admission, workspace, deadline), body -> model, OpenAPI request body
    output.py          envelope for file | json | destination responses
    health.py          /, /health, /ready
    markdown.py        route + coordinator
    render.py          /v1/thumbnail and /v1/render routes + shared coordinator
    screenshot.py      route + coordinator
  io/
    resolver.py        locator string parsing, flags, connectors, resolve() -> Location
    locations.py       Location, Materialized, Delivered; Part, Http, S3, S3Presigned locations
    workspace.py       per-request temp dir
    http.py            SSRF-safe httpx fetch
  ocr/                 one adapter per OCR model family: SDK call, prompt, cleaning (specs/ocr.md)
  services/
    base.py            Service base (warm(), aclose(), async context manager), pool_errors()
    detect.py          DetectService (magika, inline), format table and resolution
    chunking.py        chunker, asset configuration, code language resolution
    markdown.py        MarkdownService + worker fns
    convert.py         ConvertService + worker fn (LibreOfficeKit)
    lok.py             LibreOfficeKit ctypes binding
    render.py          RenderService + worker fn (pypdfium2, Pillow)
    browser.py         BrowserService (Playwright), egress policy wiring
    ocr.py             OcrService: slots, retries and error mapping over an adapter
test/                  mirrors server/, shared fixtures in test/fixtures/
Dockerfile
```

### Layering

Imports only point down; a violation is a design bug, not a style nit.

| Layer                    | May import                                   |
|--------------------------|----------------------------------------------|
| `types/`                 | stdlib, pydantic                             |
| `utils/`, `ocr/`         | stdlib, third-party; never other `server.*`  |
| `errors.py`, `config.py` | `utils/`; `config.py` also `types/` (shared `S3Connection`) |
| `io/`, `services/`       | `types/`, `utils/`, `errors.py`, `config.py`; `services/` also `ocr/` |
| `api/`, `auth.py`        | everything above                             |
| `factory.py`             | everything (wiring)                          |

- `types/` holds only what crosses the wire; one module per operation, shared models in `common.py`. Internal models
  (`Format`, `Document`) live with their service. The SDKs mirror these types with their own models and test
  them against the OpenAPI document (`specs/sdk-python.md`, `specs/sdk-typescript.md`).
- `utils/` holds primitives that would work unchanged in another service. Errors they raise are generic
  `ProblemError` subclasses; utils needing a logger take it as a parameter.
- A module that mixes a generic primitive with app logic is split: the primitive goes to `utils/`, the app part stays.
  A helper with one consumer lives in that consumer, not in its own file.
- Build-time and operational scripts live in `scripts/`, never inside the `server` package.
- Coordinators stay in route modules until composition warrants a `pipelines/` package (arrives with the DSL).

## Deployment

- One container = one uvicorn process under `tini` (reaps orphaned Chromium processes). Never use `--workers`: it
  multiplies pools and splits the admission semaphore.
- Image: multi-stage build (`uv sync --locked --no-dev` into `/app/.venv`, then a clean `python:3.14-slim` base
  with LibreOffice and chrome-headless-shell; a `dev` stage for local and CI testing, `specs/development.md`), runs as
  non-root uid 10001, 30s graceful shutdown. Only runtime dependencies are installed, so anything the server needs
  (uvicorn, python-multipart) must be a main dependency, not only part of `fastapi[standard]`.
- Config mounted at `/etc/papyrus/config.yml`; secrets via env.
- No runtime downloads: anything a library would fetch lazily (tree-sitter grammars, tiktoken encodings) is
  prefetched at Docker build into fixed image paths (`specs/chunking.md`).
- Container `HEALTHCHECK` on `/health`; orchestrator readiness on `/ready`.
- Logs: stdlib `logging` under the `papyrus.*` logger namespace, one root handler on stderr set up by
  `server/main.py` (`create_app` leaves logging alone). `PAPYRUS_LOG_FORMAT` is `text` by default, `json` for
  pipelines that parse lines. Levels stay separate: `PAPYRUS_LOG_LEVEL` for `papyrus.*`, uvicorn keeps
  `--log-level` with its loggers routed to the root handler, libraries at warning. `X-Request-ID` echoed (if it
  matches `[A-Za-z0-9._:-]{1,128}`) or generated and bound to every line, access lines included.
- Memory sizing must account for pool processes plus daemons (about 330 MB per convert worker, about 150 MB plus
  150 MB per context for the browser).

## Known Issues

- Pool workers have no memory limit: an image inside a hostile PDF can expand to gigabytes in pdfium, outside Pillow's bomb guard, and the OOM kill can take the API process (Worker Hardening, `limit_memory()`)

## Out of Scope

- Printing: future ADR, plugging into the service kinds above. Conversion: `specs/convert.md`, rendering:
  `specs/render.md`, browser: `specs/browser.md`, OCR: `specs/ocr.md`.
- Metrics, async/webhook delivery, per-service queue caps, pipeline DSL.
