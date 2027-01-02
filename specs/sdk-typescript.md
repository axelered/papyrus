# TypeScript SDK

Official TypeScript client of the Papyrus API, published on npm as `@axelered/papyrus`. It follows `specs/sdk-python.md`: what is not stated here (options, `output=json`, errors, retries, probes, versions) is the same.

## Decisions

| Concern | Choice |
|---|---|
| Implementation | Handwritten, as the Python SDK. Not generated: `openapi-typescript` gives types and validates nothing |
| Runtimes | Web standard APIs only (`fetch`, `FormData`, `Blob`), never the disk. Node >= 22.12 and Bun are tested; Deno, edge runtimes and browsers are supported, not tested |
| Client | One `Papyrus` class, everything is asynchronous |
| HTTP | Global `fetch`, replaceable. `undici` rejected: Node only. `ky` and `ofetch` rejected: same `fetch`, same limits, and retries to rewrite anyway |
| Models | `zod/mini` schemas, types derived with `z.infer` |
| Location | `sdk/typescript/`, standalone project, tests inside |
| Package | ESM only: `require()` of ESM works from Node 22.12, so no second build |
| Build | `tsc`. Vite rejected: it does not emit declarations, so `tsc` is needed anyway, and `vite-plugin-dts` fails on TypeScript 7. `tsdown` if several entry points or a CDN build are needed |
| Tools | `bun` (packages), `node:test` and `node:assert` (they run on Node and Bun), Biome (format and lint) |
| Dependencies | `zod` only; `typescript`, `@types/node` and `@biomejs/biome` in development |

## Layout

```
sdk/typescript/
  package.json, bun.lock, tsconfig.json, tsconfig.build.json, biome.json
  README.md          npm page
  LICENSE, NOTICE    as sdk/python
  src/
    index.ts         public names
    client.ts        Papyrus: I/O and retry loop only
    wire.ts          request building, response parsing, retry decision
    models.ts        schemas and types, text(), bytes()
    errors.ts
    version.ts
  test/
    package/         consumer fixtures of the package check: package.json, use.mjs, use.cjs, use.ts, tsconfigs
```

- Sources run unbuilt on Node and Bun: relative imports end in `.ts`, `erasableSyntaxOnly`, and `rewriteRelativeImportExtensions` for the build.
- zod is imported as `import * as z from 'zod/mini'`: about 5 KB gzipped, `import { z }` is not tree-shaken and takes about 90 KB.
- `version.ts` and `package.json` keep `0.0.0` in git; a test checks that they match. Both are stamped on release and published to npm with Trusted Publishing (`specs/development.md`, Release).
- `node_modules/` is added to `.gitignore`. `dist/` and `openapi.json` are already ignored.

## Client

```ts
import { openAsBlob } from 'node:fs'
import { bytes, Papyrus, text } from '@axelered/papyrus'

const client = new Papyrus({ baseUrl: 'http://127.0.0.1:8000', apiKey: 'dev' })

const doc = await client.markdown(await openAsBlob('sample.pdf'), {
  filename: 'sample.pdf',
  chunking: { maxTokens: 512 },
})
text(doc.result)
doc.chunks

const page = await client.render('https://axelered.com', { page: 1, format: 'png' })
bytes(page.result)
```

| Field | Default | Notes |
|---|---|---|
| `baseUrl` | `PAPYRUS_BASE_URL`, else `TypeError` | `http(s)://`, without credentials: `fetch` refuses them, echoing the URL |
| `apiKey` | `PAPYRUS_API_KEY`, else no header | Same checks as Python, the key is never echoed |
| `timeout` | `310_000` ms | Total for one attempt: connection, upload, wait and read. Also per call. `RangeError` unless positive and within 32 bits |
| `maxRetries` | 2 | `RangeError` unless an integer, zero or more |
| `fetch` | global | For proxies, private CAs, longer timeouts and tests |

- The environment is read through `globalThis.process?.env`, absent in browsers.
- The key is in a `#private` field: not in `console.log`, `util.inspect` or `JSON.stringify`.
- `redirect: 'manual'`. No `close()`, the connection pool belongs to the runtime.
- `User-Agent: papyrus-typescript/<version>`, sent where `process.versions.node` exists, so not by browsers: it is not among the server's CORS headers and would fail the preflight.
- The constructor throws, methods reject.

### Timeouts

`fetch` has no separate connect and read timeouts, so `timeout` is total. The server's deadline covers the upload too, so the two values stay comparable.

- **Node stops at about 301 s** whatever `timeout` is (`UND_ERR_HEADERS_TIMEOUT`, measured on Node 26: answers at 300.5 s arrive, at 301.5 s do not). With the default `limits.deadline` of 300 s `deadline_exceeded` still comes first, by less than a second. It becomes `TimedOut`, with a message pointing to the recipe below.
- Raising `limits.deadline` on Node needs a custom `fetch`:

```ts
import { Agent } from 'undici'

const extra: object = { dispatcher: new Agent({ headersTimeout: 0, bodyTimeout: 0 }) }
const client = new Papyrus({
  timeout: 900_000,
  fetch: (url, init) => fetch(url, { ...init, ...extra }),
})
```

- `undici@7` is the version that works with the `fetch` of both Node 22 and Node 26: 6 fails on 26, 8 on 22. `object` keeps it compiling, its types and Node's own differ.
- The `fetch` exported by `undici` must not be passed: it does not recognize the global `FormData` and silently sends `[object FormData]` as text. README and guide say so.
- `signal` per call, combined with the timeout by `AbortSignal.any`, also interrupts the wait between retries. An abort rejects with `signal.reason` unchanged, not with a `PapyrusError`.

## Operations

`client.<operation>(input, { ...options, destination, filename, timeout, signal })`, one flat object. `screenshot(url, …)` takes a `string` or `URL` only, `inspect` has no `destination`, `health` and `ready` accept `signal`.

- Names are camelCase as on the wire, no conversion.
- The client takes its own four fields and sends all the others: a typo in plain JavaScript is the server's `422`, never ignored. `undefined` is not sent.
- Input option types are `Partial` of the echoed options (`Partial<RenderOptions>`, `chunking` and `ocr` included), so every option is written once.

- `cut(input, { ranges })` takes Page Range strings or `{ pageRange, destination }`; `merge(items, options)` takes inputs or `{ input, pageRange, filename }` (`specs/sdk-python.md`, Cut and Merge).

### Input

| Type | Meaning |
|---|---|
| `string`, `URL` | Always a URI, sent as is. Without `://` a `TypeError` explains how to upload a file |
| `Blob`, `File`, `Bun.file()` | Upload |
| `ArrayBuffer`, `Uint8Array` (`Buffer` included) | Upload |
| `S3Locator`, `S3PresignedLocator` (`{type: 's3' \| 's3presigned', …}`) | A location object, sent as is; `destination` takes them too |
| Anything else, `ReadableStream` included | `TypeError`: a stream has no known length and a retry could not read it again |

- A string is never a local path: the untrusted input risk of the Python SDK does not exist here, and `source=` and `file=` are not needed.
- Types are checked at runtime too.
- One byte of an upload is read before every attempt. A file deleted or changed after `openAsBlob` rejects there, with the runtime's own error and before anything is sent; inside Node's `fetch` it would be an unhandled rejection that ends the process. It narrows the window, it does not close it.
- `filename` defaults to the last segment of `File.name` (`Bun.file` has a whole path there), else `file`. `TypeError` with a URI. It matters: the server ignores the part's `Content-Type` and refines detection by extension.

## Models

- Responses are validated. Unknown fields are ignored, unknown enum values are `InvalidResponse`, `label` is a `string`, bounds are not copied.
- Absent facts are `undefined`, never `null`: the server omits them (`exclude_none`). Echoed options that always have a value are required.
- Enums are literal unions. Types are exported, schemas are not. The declarations do import zod's types: avoiding it would mean writing every type twice. For the same reason comments on single fields do not reach editors (inferred types drop them in declarations), so they go on the type.
- `requestId` is a plain field of the response.

### Content

Responses are plain objects, unlike Python: class instances lose their methods in `structuredClone`, `postMessage` and caches, and React refuses them from Server to Client Components.

- `text(result)` is a `string`, `TypeError` when binary. `bytes(result)` is a `Uint8Array`, decoded per `encoding`.
- Both throw `TypeError` when the result was written to a `destination`, pointing to `result.uri`.
- No `save()`, the SDK does not touch the disk.
- base64 is decoded with `atob` and a loop (22 MB in 34 ms); `Uint8Array.fromBase64` is missing on Node 22.

## Errors

Same tree and meaning as Python: `PapyrusError`, `ConnectionFailed`, `TimedOut`, `InvalidResponse`, `APIError(status, code, detail, errors, requestId, retryAfter, retryable)`. The original error is `cause`.

- `code` is `ProblemCode | (string & {}) | undefined`: known codes are suggested, new ones are not rejected.
- `retryAfter` is in seconds, as the header.
- `retryable` is the problem's flag, `undefined` with `code`; informative only, as in Python.
- A redirect is an `APIError` with its status; browsers hide it, the status is `0`.

## Retries

Same table as Python. `fetch` reports every connection failure as a `TypeError`, so a failure before the connection is recognized by a closed list of codes: `ECONNREFUSED`, `ENOTFOUND`, `EAI_AGAIN`, `UND_ERR_CONNECT_TIMEOUT`, plus `ConnectionRefused`. They are in `cause.code` on Node and in `code` on Bun, with the same names (checked on Bun 1.4) except a refused connection on Windows, which Bun reports as `ConnectionRefused`. Any other code, and every failure in browsers, is `ConnectionFailed` and is not retried.

- No connect timeout of its own: `undici` has 10 s on Node, elsewhere an unreachable host can take the whole `timeout`.
- `undici` drops idle connections at 4 s, below uvicorn's 5 s. On Bun, POSTs sent around the 5 s mark never failed against uvicorn. Neither runtime sends a POST again by itself; Bun does for GETs, so for probes only.
- The same `FormData` can be sent again, file-backed blobs included (checked on Node and Bun).
- In browsers `Retry-After` is not readable (CORS), only the backoff applies.

## Browsers

Allowed where the server sets `cors.allow_origins`, with no opt-in flag. README and guide warn that the API key is visible to whoever opens the page.

## Tests

`sdk/typescript/test/`, on Node 22, the current Node and Bun. Running the sources needs Node 22.18 (type stripping), the built package 22.12. The server under test is the one of `specs/sdk-python.md` (dekit `sdk/server`), from `PAPYRUS_BASE_URL` and `PAPYRUS_API_KEY`.

1. `schema.test.ts`: `z.toJSONSchema` against `GET /openapi.json` of the server under test. Components, fields, enums, problem codes, `destination` and one method per `/v1/*` path. A field added only to the server fails, naming where to add it; so does a server option named as a client field (`filename`, `destination`, `timeout`, `signal`).
2. `client.test.ts`: fake `fetch` and a local `node:http` server. Retries, timeouts, `signal`, connection codes, unreadable files, redirects, non `problem+json` errors, inputs, configuration, key secrecy.
3. `models.test.ts`: `text`, `bytes`, unknown fields and enum values, responses through `structuredClone` and JSON.
4. `integration.test.ts`: every operation against the server under test, with `Blob`, `Uint8Array` and `File`, a non-ASCII file name, real errors, `health` and `ready`. The SSRF guard refuses local pages, so for `screenshot` it checks the refusal; a successful capture is covered by the fake `fetch`.

Scripts, each running every test on one runtime, so a failure names it:

| Script | Runs |
|---|---|
| `check` | `tsc` and Biome |
| `test:node` | `node --test 'test/*.test.ts'`, 1 to 4 on the Node on `PATH` (Node expands the quoted glob, so no shell differences) |
| `test:bun` | `bun test ./test`, 1 to 4 |
| `test:all` | `check`, `test:node`, `test:bun`: the local run of dekit `sdk/typescript` |

- An unset or unreachable server fails, it does not skip: a silent skip would hide drift. The host needs no Docker and no server Python environment; the root `.gitignore` keeps `openapi.json` for `scripts/openapi.py`.
- Locally only the installed Node runs. Node 22 and the package check run in CI (`_sdk_typescript.yml`, `specs/development.md`), as the Python wheel check.
- Package check, CI steps over the fixtures of `test/package/`, no script: `npm pack` into `papyrus.tgz` (ignored) with `README.md`, `LICENSE`, `NOTICE`, `dist/index.js` and `dist/index.d.ts` present; `npm install --no-save` of it into `test/package/`; `use.mjs` and `use.cjs` on Node 22.12, the declared minimum, and `use.mjs` on Bun; `tsc -p` of `use.ts` with `tsconfig.nodenext.json` and `tsconfig.bundler.json`, a strict consumer with `exactOptionalPropertyTypes` and its own `@types/node`. The root `tsconfig.json` excludes `test/package`, which imports the installed package.
- dekit task `sdk/typescript`: deps `sdk/typescript-install` and `sdk/server`, `PAPYRUS_BASE_URL=http://localhost:8003`, `PAPYRUS_API_KEY=dev`, runs `test:all`. `sdk/typescript-server` is removed.

## Documentation

- `sdk/typescript/README.md`: install, example, input per runtime, errors, the `Agent` recipe, the `undici` `fetch` and browser key warnings.
- `docs/typescript.mdx` in the SDKs group after `python`, with `docs/meta.json` and the structure table of `specs/docs.md`. Docs go out with every tag, so the package must be on npm before the next one: until then `npm install @axelered/papyrus` fails. It needs the `axelered` organization on npm.

## Out of Scope

- todo: `Retry-After` in `EXPOSE_HEADERS` of `server/utils/cors.py`.
- todo: add `zod` and the development tools to `specs/license.md` once `feat/license` is merged.
- todo: local paths (a `/node` entry point), streaming input and output, CDN build.
