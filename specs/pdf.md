# Split and Merge

`POST /v1/split` cuts one PDF into one Result per Page Range, `POST /v1/merge` joins Pages of several PDFs into one Result. They let a caller, typically an agent that has read the document through `/v1/markdown`, rearrange documents deterministically. Reuses Page Ranges (`specs/liteparse.md`, Page Range), Locations and Worker Hardening (`specs/architecture.md`), and extends the Envelope and Output Modes of `specs/api.md` to several Sources and several Results.

## Decisions

- **The caller chooses the Pages.** Papyrus never looks for document boundaries: the same request always gives the same Pages in the same order. Files are not byte-identical between runs, so their hashes are not a cache key.
- **PDF only.** The pages of an office document depend on the layout engine; `/v1/convert` to `pdf` comes first. Anything else is `415 unsupported_format`.
- **Many ranges per split call**, so cutting a bundle takes one request, one Admission slot and one read of the Source. This is why `results[]` exists.
- **A Destination per range, not a folder prefix.** A presigned URL names one object, and a file stored under a known Locator can be the Source of the next request.
- **Explicit ranges only**, no "every N pages": the caller derives intervals from `source.pageCount`. Adding a mode later is not breaking.
- **Explicit order in merge**, the order of `sources`, never file names.
- **pikepdf (qpdf, MPL-2.0)** copies the pages. pdfium drops the form, and pypdf joins fields with the same name in two Sources and loses their values. pypdfium2 stays for rendering, which qpdf cannot do.
- **One `PdfService` with its own pool**, also running Form Reading and Form Filling (`specs/form.md`): the files are untrusted, so the work needs hardened workers, and a separate pool keeps a large merge from delaying thumbnails. Sized as convert, `max(1, processes // 2)`, timeout 120 s.
- **Limits are constants in code**, no configuration until a deployment needs another value.

## Split

```json
{
  "source": "s3://prod/docs/bundle.pdf",
  "ranges": [
    { "pageRange": "1-3", "destination": "s3://prod/docs/invoice.pdf" },
    { "pageRange": "4-17", "destination": "s3://prod/docs/contract.pdf" }
  ]
}
```

- `ranges`: 1 to 100 items. `pageRange` has the grammar and normalization of `specs/liteparse.md`: Pages come out in document order.
- Ranges may overlap, repeat and leave Pages out: coverage is the caller's.
- `destination` is set on every range or on none, otherwise `422 validation_error`. There is no top-level `destination`.
- An error caused by one Destination keeps its Error Code and starts its `detail` with the position: `ranges[1]: ...`, from 0 as in validation `loc`.
- `ranges` is outside `options` because `options` is echoed and a Destination can carry credentials. `options` is an empty `OptionsModel`.

The Envelope has `results` instead of `result`, one per range in request order:

```json
{
  "source": { "uri": "s3://prod/docs/bundle.pdf", "name": "bundle.pdf", "label": "pdf", "pageCount": 17 },
  "options": {},
  "results": [
    { "uri": "s3://prod/docs/invoice.pdf", "name": "bundle-1-3.pdf", "label": "pdf", "pageCount": 3, "pageRange": "1-3" },
    { "uri": "s3://prod/docs/contract.pdf", "name": "bundle-4-17.pdf", "label": "pdf", "pageCount": 14, "pageRange": "4-17" }
  ]
}
```

(File facts shortened.) Each item is a `Result` plus the normalized `pageRange`.

| Mode | Response |
|---|---|
| `output=file` (default) | `<stem>.zip` with every Result in request order, also for a single range: the type never depends on the number of ranges |
| `output=json` | The Envelope, `content` inline in each Result |
| `destination` on the ranges | Every Result uploaded; the light Envelope, `uri` in each Result |

- Names: `<stem>-<range>.pdf`, commas as `_` (`1-3,7` is `bundle-1-3_7.pdf`). A repeated range gets a numeric suffix, so names in the zip are unique.
- **All or nothing:** every range is checked and cut before the first upload, and any error fails the request. Uploads that finished before a failed one stay in storage; the same request overwrites them.

## Merge

```json
{
  "sources": [
    { "source": "s3://prod/docs/cover.pdf" },
    { "source": "file://contract", "pageRange": "2-5" }
  ],
  "destination": "s3://prod/docs/final.pdf"
}
```

- `sources` replaces `source`: 1 to 50 items, merged in list order, all Pages when `pageRange` is omitted. Pages of one Source are reordered by listing it more than once.
- Multipart: up to 50 file parts, each named by a `file://<part>` Source. No default part.
- The Envelope has `sources`, in request order, instead of `source`: each is a `Source` with its `pageCount`, plus the normalized `pageRange` when it was set. `options` is empty, `result` is one `Result`.
- `output` (default `file`) and `destination` work as in every Operation.
- Name: `<stem of the first Source>-merged.pdf`.
- An error caused by one Source keeps its Error Code and starts its `detail` with the position: `sources[2]: ...`, from 0 as in validation `loc`.

## What Survives

| Content | Outcome |
|---|---|
| Page content, text layer, annotations, layers | Kept |
| Bookmarks | Kept when they lead to a copied Page |
| Form fields | Those on the copied Pages kept and fillable (Partial Forms). A name already taken by another Source is renamed (`name+1`) |
| Automatic calculation of form fields | Can stop: the calculation order and XFA cover the whole source document, so they are dropped. The values stay |
| Title, author and other document properties | Dropped |
| Digital signatures | Not valid on the new file: its bytes are different |
| Open restrictions (a PDF that opens without a password but limits printing or copying) | Dropped, the Result is not encrypted |

A PDF that needs a password is `422 unreadable_file`, as everywhere else.

### Partial Forms

A copied field brings its whole group along: every field under the same parent, with the values of Pages the Result does not contain, invisible but readable in the file.

- The Result keeps only the fields shown on its Pages, fillable and with their values. The others are removed from their group, and so is a field shown on no Page. No value of an excluded Page is in the file.
- A field shown on several Pages keeps its value wherever one of them is copied.
- A radio group whose selected choice is on an excluded Page has no choice selected.
- Actions lose their links to removed fields, such as the fields a reset button clears.
- A signature loses its references to the source document, which can carry the whole of it.
- The same holds for a PDF whose fields are not registered in a form.
- Chosen over flattening the form, which would also remove the fields the reader can still fill.

## Limits and Errors

| Case | Error |
|---|---|
| Not a PDF | `415 unsupported_format` |
| Corrupt, or needs a password | `422 unreadable_file` |
| A Page past the end | `422 page_out_of_range`, never clipped |
| More than 100 ranges or 50 Sources, or an invalid range | `422 validation_error` |
| Merge Sources over `limits.max_file_size` in total | `413 source_too_large` (`payload_too_large` when the upload itself is too large) |
| Split Results over twice `limits.max_file_size` in total | `413 result_too_large` (`ResultTooLarge`), not retryable |

- The total of the merge Sources keeps disk use and the request body limit as they are for one Source.
- Split output needs its own cap: overlapping ranges multiply the Source, and Pages that share fonts and images each carry a copy. The worker stops as soon as the total passes it. The error is not `source_too_large`, whose fix is another Source: here it is fewer or smaller ranges.

## Tests

- **Routes** `/v1/split` and `/v1/merge` through the `client` fixture with the real `PdfService`, following the convert and render API tests. They prove the contracts above in every Output Mode, reading the produced PDFs back for Pages, order, fields and bookmarks:
  - split: overlapping, repeated and partial ranges, zip names and order, Destinations on some ranges only, a Page past the end uploads nothing, a failed upload midway
  - merge: order, the same Source twice, `pageRange` per Source, mixed uploads and URLs, two Sources with the same field names and different values, the position in errors
  - partial forms: a field group spread over two Pages; the excluded value is not in the decompressed bytes, the included one is still fillable; a field on no Page, fields outside a form, a reset button, a signature, checkboxes and radio groups
  - a PDF that needs a password, a corrupt one, another format, both totals
- **SDKs** at their clients, as the other Operations (`specs/sdk-python.md`).
- Faked: HTTP (`test/fixtures/http.py`) and S3 (`test/fixtures/storage.py`).

## Known Issues

- Small splits can weigh more together than the Source, and merging them back does not remove the duplicates.
- Two ranges with the same Destination are accepted: the later one overwrites the earlier.
- A Destination that is the Source itself is accepted: when a later upload fails, the Source is already replaced, and the same request would cut the wrong file.
- A Source listed twice in a merge is fetched twice and counts twice in the total. todo: fetch equal Locators once if callers reorder large files.
- Scripts of a kept field that read a removed one stop working.
- The export labels of a radio group (`/Opt`) are kept whole, so they can name a choice of an excluded Page, never whether it was selected.

## Out of Scope

- Finding where one document ends and the next begins.
- Formats other than PDF, images in a merge included.
- Passwords, for reading or writing.
- Rotating, stamping or setting document properties.
