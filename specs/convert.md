# Document Conversion

Conversion of office, OpenDocument, text and HTML documents with LibreOffice: internally, so existing operations can
accept them (`doc` -> `docx` -> markdown, office -> `pdf` -> render), and publicly through `POST /v1/convert`. HTML to
`pdf` is printed by Chromium instead (`specs/browser.md`, HTML to PDF).
Plugs into the Pool service kind of `specs/architecture.md`; routing uses the format labels of `specs/mime.md`, the
endpoint follows the envelope, output modes and errors of `specs/api.md`.

## Goals

- No soffice startup per conversion: one LibreOffice instance stays loaded per worker process.
- One Python interpreter (3.14 venv), no RPC, no ports, no daemon supervision code.
- Structure survives conversion: legacy text formats become OOXML, not PDF, so markitdown keeps headings and tables.
- Untrusted documents can neither run macros nor reach the network or the local filesystem through links, and a
  document that exploits LibreOffice cannot open a network connection. todo: images referenced inside an SVG still
  read local files (see Security).
- Gotenberg-like public conversion on the same engine: no new service, pool, dependency or configuration.

## Decisions

LibreOfficeKit (LOK), the in-process C API of LibreOffice used by Collabora Online, called through a small `ctypes`
binding inside a pebble pool worker.

| Option                            | Verdict                                                                       |
|-----------------------------------|-------------------------------------------------------------------------------|
| `soffice --convert-to` per call   | Rejected: 1-3s startup per conversion                                         |
| Raw pyuno over a socket           | Rejected: pyuno only loads in Debian's system Python, reimplements unoserver  |
| unoserver daemon                  | Fallback: second interpreter, cross-interpreter version pin, about 150 lines of supervision (spawn, readiness, process group kill, recycle, profile wipe) |
| Gotenberg sidecar                 | Rejected: second container and deployment unit                                |
| LOK in a pebble pool              | **Chosen**: pebble already gives timeout kill, crash isolation, recycling and lazy start |

- No maintained Python LOK binding exists (`pylokit` last released 2016, `pylibreoffice` abandoned after 4 releases
  in Dec 2024), so the binding is ours. It covers only the stable, append-only part of `LibreOfficeKit.h`.
- If the spike gate fails, switch to unoserver behind the same `ConvertService` interface.

## Stack

| Concern    | Choice                                                                                     |
|------------|--------------------------------------------------------------------------------------------|
| Engine     | LibreOffice from Debian trixie (`libreoffice-{writer,calc,impress}-nogui`) in the runtime image |
| Entry      | `/usr/lib/libreoffice/program/libmergedlo.so`, symbol `libreofficekit_hook_2(install, profile_url)` |
| Binding    | `server/services/lok.py`, `ctypes`, no new Python dependency                               |
| Fonts      | `fonts-liberation` (metric compatible with Office fonts, matters for PDF output)           |
| Base image | Stays `python:3.14-slim` (Debian); Alpine rejected: no musl wheels for onnxruntime (magika) |

## Binding

- Declares struct prefixes up to the last member used and checks `nSize` covers them, so newer LibreOffice versions
  with appended members keep working.
- Office: `documentLoadWithOptions`, `getError`, `freeError`. Document: `saveAs(url, format, filter_options)`,
  `destroy`. Nothing else is declared, unsafe members (`runMacro`) are unreachable from Python.
- `saveAs` picks the export filter from the format name (`docx`, `odt`, `csv`, `pdf`, ...).
- `lok_init` runs once per process and LOK is never destroyed: teardown is known to hang or crash, and pebble
  workers exit through `os._exit` (forkserver) without running LibreOffice destructors.
- LOK must run on the main thread of its process; pebble runs tasks on the worker main thread.

## Service

- `ConvertService` (pool kind), worker `convert_document(source, target, format, profiles)`, one `Office` per worker
  created on first task.
- Interface: `await convert.convert(source, target, ConvertFormat, page=None)`; `ConvertFormat`
  (`server/types/convert.py`) lists the targets of the public endpoint, its values are the LOK `saveAs` format names. `page` (PDF target only) exports that single page:
  the service builds the PDF filter option `{"PageRange":{"type":"string","value":"<page>"}}` and passes it as
  `save_options`, so coordinators never write LibreOffice syntax. A range past the last page fails the save; with
  `page > 1` that maps to `422 page_out_of_range` instead of `415`.
- Sizing heuristics: `processes = max(1, workers.processes // 2)` (LibreOffice RAM), timeout 120s, `max_tasks` 50
  (recycles the instance against leaks, LOK init takes about 0.3s).
- Profiles: each worker uses `<limits.tmp_dir>/lo-profiles/<pid>`; a starting worker removes directories of dead
  pids, `aclose()` removes the root. Profiles are never shared (LibreOffice locks them).
- The profile `user/registrymodifications.xcu` disables document lock files (`UseDocumentOOoLockFile`,
  `UseDocumentSystemFileLocking`): a worker killed mid-load otherwise leaves `.~lock.<name>#` next to the source and
  every later load of that file fails.
- `XDG_CACHE_HOME` points into the profile: dconf and fontconfig need a writable cache and the runtime user has no
  home.

### Routing

| Detected label        | Converted to | Then        |
|-----------------------|--------------|-------------|
| `doc`, `rtf`, `odt`   | `docx`       | markdown    |
| `ppt`, `odp`          | `pptx`       | markdown    |
| `ods`                 | `xlsx`       | markdown    |
| `xls`                 | none         | markitdown reads it natively |

- The markdown route converts by format label before the markdown worker (`CONVERSIONS` in `api/markdown.py`);
  the converted file is a new workspace file and `source` still reports the original format.
- `ConvertService` is registered in `Services` (`factory.py`) with profiles in `<limits.tmp_dir>/lo-profiles`; the
  pool starts on the first legacy request, so deployments that never convert pay no RAM.
- Without LibreOffice (host development) legacy requests fail with `500 processing_failed`; API tests replace the
  service with a fake writing OOXML samples, end to end tests carry the `full` mark and run only in the image
  (`specs/development.md`).
- The render routes convert office to `pdf` with the `PageRange=<page>` export option so only the requested page is
  exported (`specs/render.md`); HTML renders go through the browser.

## Public Endpoint

`POST /v1/convert` in `server/api/convert.py`: a document to another format of its family, or to PDF, keeping its layout. Synchronous like every other operation: no jobs, persistence, idempotency or long polling.

```json
POST /v1/convert
{
  "source": "https://axelered.com/report.docx",
  "output": "file",
  "options": { "format": "pdf" }
}
```

| Field | Type | Default | Notes |
|---|---|---|---|
| `options.format` | `ConvertFormat` | none | Required target; an unknown value fails with `422 validation_failed` |
| `output` | `file \| json` | `file` | The produced file is the point of the operation, like render |

### Support Matrix

A source converts to the formats of its own family and to PDF, never to its own format. `TARGETS` in `server/api/convert.py` maps detected labels to targets.

| Family | Sources (detected label) | Targets |
|---|---|---|
| document | `docx, doc, odt, rtf, txt, html` | `docx, odt, txt, html, pdf` |
| spreadsheet | `xlsx, xls, ods, csv` | `xlsx, ods, csv, html, pdf` |
| presentation | `pptx, ppt, odp` | `pptx, odp, pdf` |

- Legacy formats (`doc, xls, ppt`) and `rtf` are sources only, Papyrus never produces them.
- Not sources: PDF (LibreOffice opens it in Draw, the result is not faithful), images, `markdown`, `tsv`, `epub` and derived text formats; they have no faithful LibreOffice route.
- `csv` targets export the active sheet only. todo: `options.sheet` (activate the sheet with openpyxl before converting).
- HTML to `pdf` goes to `BrowserService.pdf()` (`specs/browser.md`, HTML to PDF), with the origin of HTML Thumbnails (`specs/render.md`): Chrome's print layout with JS and remote assets, the same PDF as `/v1/render` uses. Browser failures map as `/v1/screenshot`. The other HTML targets stay on LibreOffice.
- HTML to `docx`/`odt` works through LOK as is, no `HTML (StarWriter)` input filter is needed.
- `csv` input: LOK picks the import filter from the extension and detection keeps or sets `.csv` (in any case), so Calc opens it. Calc splits on semicolons by default, so `.csv` sources load with `CSV_LOAD_OPTIONS` (`44,34,76,1`: comma, `"` quotes, UTF-8, from line 1); LOK passes what follows its own load options to the import filter as `FilterOptions`. todo: semicolon separated CSV loads as one column, sniff the separator if users need it.
- `txt` output starts with a UTF-8 BOM (LibreOffice text export).

### Response and Errors

- `result` is `<source stem>.<target extension>`, its facts from the format table (`result_of`).
- `result.encoding` is `utf-8` for `txt`, `csv` and `html`, `base64` for the rest; the text exports are UTF-8 for non-ASCII content.
- `source` reports the original format; no `pageCount` (LOK does not report it cheaply, as on the render path).
- A source label outside the matrix, a pair outside it, or the same format in and out fails with `415 unsupported_format` before LibreOffice starts; the engine errors below apply after. No new error code.
- Shares the convert pool with legacy markdown, office renders and OCR (HTML to `pdf` uses the browser instead); admission control and `503 queue_full` bound overload.

### Tests and Delivery

- API tests with a fake service: every output mode and `destination`, a sample of matrix pairs, same format and unsupported source `415`, unknown target `422`, text targets inline as `utf-8`.
- `full` tests: one conversion per target format, HTML to `docx`/`odt`, HTML to `pdf` through the browser (A4, CSS background, JS marker), `csv` input including an uppercase `.CSV`.
- SDKs: `convert` in `sdk/python` (sync and async) and `sdk/typescript`; Bruno `Convert.yml`, `docs/convert.mdx`, `docs/formats.mdx`. No configuration.

## Security

LOK enforces these on every load:

- `MacroExecutionMode=NEVER_EXECUTE` and `DisableMacrosExecution` unless `EnableMacrosExecution=true` is passed
  (never).
- `Batch=true` load option: dialogs are cancelled silently, so password protected files fail instead of hanging.

Set in the worker environment before `lok_init`:

- `LOK_HOST_ALLOWLIST=invalid`: remote hosts must fully match the regex, the reserved `invalid` name matches nothing
  real, so linked remote resources are never fetched (would bypass the SSRF guard of `io/http.py`).
- `LOK_ALLOWED_EXTREF_PATHS=` (empty): blocks all `file://` external references, so a document cannot pull local
  files (`/etc/...`, other workspaces) into its output. Defense in depth: linked Writer sections were not updated on
  load even without it, so no positive control exists yet.
- The remote guard is proven: without `LOK_HOST_ALLOWLIST` a linked image is fetched during both `pdf` and `docx`
  export, with it nothing is requested.

Written to the profile `registrymodifications.xcu` (`REGISTRY`), so link paths outside the allowlist check stay off
(keys checked against LibreOffice 25.2.3 of the image):

| Key                                                          | Default | Set    | Covers                                |
|--------------------------------------------------------------|---------|--------|---------------------------------------|
| `Office.Common/Security/Scripting/BlockUntrustedRefererLinks` | `false` | `true` | remote and local resources a document links to |
| `Office.Calc/Content/Update/Link`                            | `2`     | `1`    | external sheet links, never updated   |
| `Office.Writer/Content/Update/Link`                          | `1`     | `0`    | linked sections, never updated        |

- `BlockUntrustedRefererLinks` alone stops the linked image fetch without `LOK_HOST_ALLOWLIST`: a second, independent
  layer for remote resources.
- It also covers local paths: the link manager follows no link of a document outside the trusted locations, and the
  trusted list is empty. Linked images are not external references, so without it an image linked by local path
  (`file://` URI, absolute or relative path) in HTML, ODT or DOCX (`TargetMode="External"`) is read from the worker's
  filesystem and embedded in a `pdf` export, through render and convert. Pictures stored in the document (package
  paths, `data:` URIs) are kept. `full` tests cover the four linked cases and three embedded pictures.
- Gap: the SVG importer loads `<image href>` without the link manager. An SVG inlined in HTML as a `data:` URI whose `<image>` points to a local file embeds that file in the `pdf`; SVGs inside ODT, DOCX and PPTX packages leak the same way (probe on 2026-12-02, with a `data:` image control per format); HTML to `pdf` no longer goes through LibreOffice, office files still do. A strict `xfail` test records it. Low risk: only files that decode as images leak (no text, keys or config), workspaces have random `mkdtemp` names so other requests' files are hard to target, and the image holds only icons and LibreOffice's own pictures. It matters when a deployment mounts image data the API user can read (a volume, a `protocol: file` connector). A probe found that `http://` hrefs inside an SVG are not fetched.
- todo: a filesystem sandbox for the convert workers (Landlock, set up in the worker, no new deployment unit) closes
  the SVG gap and every other local read, and contains a LibreOffice exploit that runs code.
- "Never" follows the LibreOffice enums (Calc `ScLkUpdMode` `LM_NEVER = 1`, Writer `linkenum` `NEVER = 0`), each
  default being "on request"; the compiled schema has no descriptions. The update keys have no positive control: in
  LOK with `Batch=true`, Writer linked sections, DDE fields (no DDE on Linux), Calc `WEBSERVICE()` cells, external
  references and linked sheets fetched nothing even with every layer off, a trusted location, global "always" and
  `settings.xml` `LinkUpdateMode` always. They stay as cheap insurance against a release that changes this.
- `DisableActiveContent` (24.8+) is not set: it also drops embedded objects, a pptx or xlsx chart rendered to PDF
  loses its bars (39 page objects down to 2).

### Network Filter

Defense in depth for what configuration cannot stop: an exploit runs its own code and opens sockets directly. Every
pool worker installs a seccomp filter on itself before loading LibreOffice (`specs/architecture.md`, Worker
hardening), so conversions run with no inet sockets under the default Docker and Kubernetes profiles, without
privileges or user namespaces. Legitimate link code gets `EPERM` and the conversion still succeeds without the
linked content.

## Errors

| Case                                                  | Error                        |
|-------------------------------------------------------|------------------------------|
| Document cannot be loaded (corrupt, truncated, encrypted) | `415 unsupported_format` |
| Document type has no export filter for the target     | `415 unsupported_format`     |
| LibreOffice missing or fails to initialize            | `500 processing_failed`      |
| Worker crash (segfault on a hostile document)         | `500 processing_failed`      |
| Exceeds 120s                                          | `504 processing_timeout`     |

- Bytes no import filter recognizes are not rejected: LibreOffice falls back to its text filter and converts them as
  plain text. Routing only sends magika-detected formats, so this cannot be reached through the API.

## Spike Gate

Passed. `test/services/test_convert.py` covers it as `full` tests, run in the image (no LibreOffice on the host):

1. `ctypes` loads LOK from Debian trixie and converts `doc`, `ppt`, `xls`, `rtf`, `odt`; OOXML keeps `Heading1`.
   Legacy fixtures are produced by the engine itself, encrypted ones through the `,Password=...PASSWORDEND` save
   option.
2. Truncated and encrypted input fails with `415`, encrypted without hanging.
3. Recycling (`max_tasks=1`) re-initializes LibreOffice in a fresh worker without hanging.
4. A timed out conversion kills the worker, the next worker converts the same file and the stale profile is pruned.
5. Remote linked images are not fetched; `file://` sections are not embedded.
6. Without `LOK_HOST_ALLOWLIST`, a linked image is fetched with a bare profile and `network=True` (control), and not
   fetched with only the network filter or only `REGISTRY`: each layer holds on its own, the conversion succeeds.
7. A pptx chart keeps its bars in the PDF, guarding against `DisableActiveContent`.

Run with the dekit `test` task locally; CI runs them on every change (`specs/development.md`).

## Resources

- Image grows by about 630 MB (1.52 GB total).
- Measured per worker: about 200 MB RSS after init, about 330 MB after warm conversions, flat over 40 conversions.
  Large spreadsheets or decks can spike past 1 GB.
- Measured latency: about 0.2s per small document warm, about 0.9s for the first; serial per worker, scale with
  workers and replicas.

## Known Issues

- `/v1/convert` shares the convert pool with legacy markdown, renders and OCR: large public conversions delay them
- LibreOffice adds about 630 MB to the image and about 330 MB RAM per convert worker, 1 GB+ spikes on large files (Resources)

## Out of Scope

- OCR, printing, document comparison, password supply for encrypted input.
- Asynchronous conversions, markdown to `docx`/`pdf` (needs a markdown renderer, not LibreOffice), legacy targets.
- todo: `options.pageRange` for PDF targets (markdown `pageRange` parser plus the LOK `PageRange` filter option).
- todo: PDF/A and other PDF export options.
