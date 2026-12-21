# Form Reading and Form Filling

`POST /v1/form-fields` lists the Form Fields of a PDF, `POST /v1/fill` writes values into them and returns the PDF. A caller reads the Form Fields, picks the values (often an agent that has read other documents through `/v1/markdown`), then fills. Runs in the `PdfService` of `specs/pdf.md` (pool, hardening, limits as constants); reuses the Envelope, Output Modes and the findings-only response of `specs/api.md` and the Bounding Box of `specs/blocks.md`.

## Decisions

- **pikepdf only**: Form Reading and Form Filling share one walk of the form, since the setters of `pikepdf.form` fill one of several Form Fields with the same name; `pikepdf.form` draws text, qpdf draws choices and flattens, boxes come from the widget `/Rect`, the Page `/CropBox` and `/Rotate`. PyMuPDF is AGPL and excluded by `specs/license.md`; pypdf would be a second PDF writer next to pikepdf.
- **Two Operations**: reading has no Artifact, filling has one. Not a Data Section of Inspection, which runs inline with no pool while an untrusted form needs the hardened workers; not a fill without values that returns the fields, an overloaded contract.
- **Plain JSON values**: the kind of a Form Field says what its value is, so a value needs no type tag.
- **`values` outside `options`**: `options` is echoed, and form values are often personal data.
- **All or nothing**: every value is checked against the Form Fields before anything is written.
- **Both routes refuse what Form Filling cannot fill**, so a caller learns it at the read, not after preparing values.
- **Values are never altered**: text its Form Field cannot hold is refused, not cut.
- **Flattening keeps what prints**: qpdf `flatten_annotations('print')`, then the form is dropped, and the values with it: a tagged PDF would keep them in the file. Only widgets are flattened: qpdf would also flatten the comments, and delete the ones that do not print.
- **Missing appearances are drawn before flattening**: every widget without one, or all of them when the PDF sets `NeedAppearances`, drawn as Form Filling draws them. qpdf's own generation would show the exported value of a choice instead of its label, and multiline text on one line.
- **No `formFields` Data Section on the fill Envelope**: the caller sent the values; Form Reading on the Result checks what was written. Adding it later is not breaking.

## Form Fields

A Form Field is named by its full name, the names of its parents and its own joined by dots (`applicant.address.zip`): the key of its value in a Form Filling. What each kind takes:

| `kind` | Value |
|---|---|
| `text` | a string within the length limit of the Form Field, with line breaks only when it is multiline |
| `checkbox` | a boolean; `true` only when it has an appearance for it |
| `radio` | the export name of one button, never `Off` |
| `choice` | one exported value of `options` |
| `editable_choice` | any string |
| `multi_choice` | a list of exported values of `options` |
| `signature` | none: listed, signing is not filling |

Push buttons and nodes that only group Form Fields are not listed. Form Fields that share a full name and a kind are one Form Field; of different kinds, only the first is listed and filled. Read-only Form Fields are filled as any other.

## Form Reading

`POST /v1/form-fields`: `source` and an empty `options`, no `output` or `destination` (`422 validation_error`), JSON only, as Inspection.

```json
{
  "source": { "uri": "https://axelered.com/job_application.pdf", "name": "job_application.pdf", "label": "pdf", "pageCount": 1 },
  "options": {},
  "formFields": [
    { "name": "contract", "kind": "radio", "value": "full_time",
      "options": [{ "value": "full_time", "label": "full_time" }, { "value": "part_time", "label": "part_time" }],
      "boxes": [{ "pageIndex": 0, "bbox": [0.1, 0.62, 0.13, 0.64] }, { "pageIndex": 0, "bbox": [0.3, 0.62, 0.33, 0.64] }] }
  ]
}
```

(Source facts shortened.)

- Form order. `value` is the value as a Form Filling writes it, omitted when the Form Field holds none; a `checkbox` always has a boolean and a `multi_choice` always a list.
- `options`: the buttons of a radio group (label = value) or the options of a choice, `label` the text the form displays. Empty for the other kinds.
- `boxes`: one per visible widget (a button of a radio group, each place a Form Field shows). `pageIndex` from 0 as Block `index`; `bbox` as fractions of the Page as shown, cropped and rotated, from its top left corner. Hidden widgets have no box.

## Form Filling

```json
{
  "source": "s3://prod/forms/job_application.pdf",
  "values": { "name": "Ada Lovelace", "privacy": true, "contract": "full_time", "languages": ["English", "French"] },
  "options": { "flatten": false },
  "destination": "s3://prod/forms/ada.pdf"
}
```

- `values`: 0 to 1000 entries, each string at most 10,000 characters. Empty is valid: `flatten` alone flattens the form as it is. `""` empties a `text` or an `editable_choice` and `[]` a `multi_choice`; a `radio` or a `choice` cannot be cleared. todo: a way to clear them, when a caller needs it
- `options.flatten` (default `false`): the Form Fields become Page content and the Result has no form left.
- Without `flatten`, the Form Fields in `values` get new appearances, the others keep theirs, and `NeedAppearances` is set, so viewers can redraw them. A choice shows its label and holds its exported value.
- The Envelope is `{ source, options, result }`; `output` (default `file`), `destination` and multipart (the default `file` part) work as in every Operation. Name: `<stem>-filled.pdf`.

## Errors

| Case | Error |
|---|---|
| Not a PDF | `415 unsupported_format` |
| Corrupt, or needs a password | `422 unreadable_file` |
| An XFA form, no Form Fields, or a signed PDF (a `signature` with a value) | `422 unsupported_form`, `detail` says which |
| A name no Form Field has, or a value its kind refuses | `422 invalid_form_values`, `detail` lists every one in request order |
| Over 1000 values, or a value too long | `422 validation_error` |

None is Retryable. `unsupported_form` and `invalid_form_values` are new Error Codes.

## Tests

- **Routes** `/v1/form-fields` and `/v1/fill` through the `client` fixture with the real `PdfService`, following the split and merge tests. They read the Result back with pikepdf for values, appearance states and, flattened, the absence of the form:
  - reading: every kind on `test/data/job_application.pdf`, form order, omitted values, boxes on rotated and cropped Pages, hidden widgets
  - filling: every kind, a radio group, a multi-select list, an empty `values`, `flatten` (hidden values gone, comments kept), every Output Mode and a Destination
  - refusals on both routes: XFA, no Form Fields, signed, encrypted, corrupt, another format; every rejected value listed
- PDFs for XFA, signed and rotated forms are built with pikepdf in `test/fixtures/`, not committed.
- **SDKs** at their clients, as the other Operations (`specs/sdk-python.md`).
- Faked: HTTP (`test/fixtures/http.py`) and S3 (`test/fixtures/storage.py`).

## Known Issues

- Text outside WinAnsi (CJK, most non-Latin scripts) gets no correct appearance: viewers that honour `NeedAppearances` redraw it, a flattened Result shows it wrong. In a multiline field it also puts the whole text on one line.
- Multiline text wraps only when the font of the form lists its character widths, which the standard fonts often leave out: a long line runs past the box until a viewer redraws it, and a flattened Result shows it cut.
- Appearances ignore the alignment (`/Q`) of a text field.
- A `multi_choice` gets its value but no new appearance: it shows until a viewer redraws it, and a flattened one shows the old picks.
- A scrolled list box is flattened as its appearance shows it, picks out of view included.

## Out of Scope

- XFA forms, signing, passwords.
- Flat or scanned forms: finding where a value goes on a Page without Form Fields.
- Creating, removing or renaming Form Fields.
