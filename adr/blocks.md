# Blocks

`POST /v1/markdown` builds every document as typed blocks with bounding boxes, ported from idp (`idp/src/ai/blocks/`, `idp/src/ai/parser/`), and serializes the markdown from them. `options.blocks` returns the blocks as the `document` data section. Goals: idp uses Papyrus as its parser and maps the document 1:1 to its `PagedDocument`; clients cite and highlight the page region a chunk or an answer comes from. Covers `text` (LiteParse, markitdown) and `ocr` (Mistral, Qwen) modes; extends `adr/markdown.md`, `adr/ocr.md` and `adr/liteparse.md`.

## Decisions

- **Blocks are the primary structure.** Readers return a `PagedDocument`; `result.content` is its serialization, `chunks` are computed on it as today. Offsets are exact by construction.
- **Output change:** `result.content` of PDFs (LiteParse) and Mistral pages is the serialized blocks, no longer the reader's own markdown (escaping, table spacing, image references).
- The idp model is kept whole, so idp parses the section without a mapping; Papyrus adds `CodeBlock`.
- `to_html` and `to_text` are not ported: Papyrus has no HTML or text output, idp keeps them on its side.

## Model

`server/blocks/block.py`, the idp model on `ApiModel` (camelCase), discriminated by `type`:

| Class | `type` | Fields beyond the base |
|---|---|---|
| `TextBlock` | `text` | `content` |
| `HeaderBlock(TextBlock)` | `header` | `level` 0..6, `content` without `#` |
| `TableBlock(TextBlock)` | `table` | `content` as a pipe table |
| `CodeBlock(TextBlock)` | `code` | `language` (fence info string), `content` without the fence; new in Papyrus |
| `ImageBlock` | `img` | `imageUrl` (data URL), `annotation` |
| `PageBlock` | `page` | `index`, `children: DataBlock[]`, `summary` (`index` serialized before `children`) |
| `PagedDocument` | `document` | `children: PageBlock[]`, `summary`, `title` |

- Base fields of every block: `id`, `offset`, `bbox`, `metadata` (as idp). `metadata` values are `bool | int | float | str`: idp also allows `bytes`, which JSON cannot carry.
- Schema: `id` is required (the serializer always sets it), `children` and `metadata` have literal defaults, so the SDKs type them as always present; `offset` and `bbox` are plain tuples on the wire (`TextOffset` and `BoundingBox` build them), so OpenAPI has no tuple components.
- `id`: `uuid5(NAMESPACE, f'{source sha256}:{reader}:{page index}:{position}')`, a page without `index` keyed `-{page position}` so a cover before the first marker never takes the ids of page 1, assigned by the serializer; `reader` is `liteparse`, `markitdown`, `code`, `mistral` or `qwen` (`OcrAdapter.name`). The same source read by the same reader gives the same ids; another reader (`text` and `ocr`, or another OCR backend) gives other blocks, so other ids (idp uses `uuid4`, still a valid UUID for it).
- `offset`: `[lower, upper]` character offsets into `result.content`, the same space as `chunks[].start/end`; set on data blocks and pages (marker included). todo: idp documents the pair as inclusive; Papyrus uses `upper` exclusive like `chunks[].end`, align idp's docstring.
- `bbox`: `[x1, y1, x2, y2]` fractions of the page, clamped and rounded to 4 decimals (`BoundingBox.normalize`, `server/blocks/bbox.py`); `null` when the reader has no layout.
- `index`: page position in the document from **0** (document page number − 1; page markers and `chunks[].page` stay from 1); `null` for formats without pages, which give one `PageBlock`.
- `title`: `source.title`; `summary` and `metadata` stay empty, Papyrus calls no LLM for them.

## Contract

```jsonc
"options": {
  "blocks": false,      // true adds the `document` data section
  "images": "omit"      // ImageMode: omit | embed; embed fills ImageBlock.imageUrl where the reader has the bytes
}
```

```jsonc
{ "source": { ... }, "options": { ... }, "result": { "content": "<!-- Page number: 1 -->\n\n# Acme BILL OF LADING..." },
  "document": {
    "type": "document", "id": "...", "metadata": {}, "offset": [0, 4210],
    "children": [
      { "type": "page", "index": 0, "id": "...", "offset": [0, 2105], "children": [
        { "type": "header", "level": 1, "content": "Acme BILL OF LADING", "id": "...",
          "offset": [25, 46], "bbox": [0.0458, 0.0354, 0.9542, 0.0606], "metadata": {} },
        { "type": "img", "annotation": "Company logo", "offset": [48, 64], "bbox": [...] }
      ] }
    ] } }
```

- `document` is a data section (`adr/api.md`): `output=file` and `destination` give the full JSON `<stem>.json`, as with chunking; a `destination` response carries no `document`.
- `images` has effect only with `blocks: true`. The markdown always writes `![annotation]()` for images, so `content` and chunks never carry base64.
- Images are opt-in because base64 makes a response several MB per document.
- Blocks are always built; `blocks: false` only skips writing and returning the section.
- Null fields are omitted as everywhere in the API (`adr/api.md`): no `bbox` without layout, no `index` without pages, no `imageUrl` without `embed`; idp's model defaults them to `null`.
- Readers write the section as `<stem>.document.json` in the workspace (`Outputs` of the markdown worker, `document_target` of `OcrService.read`), read back into the response.

## Readers

| Reader | Blocks | `bbox` | `img` bytes with `embed` |
|---|---|---|---|
| LiteParse (`text`, PDF) | `extract_blocks=True`, own renderer | Yes, points over `page.width/height` | `extract_images=True` |
| markitdown (`text`, others) | markdown parser | No | Only `data:` URLs already in the markdown |
| `fence_code` | one `CodeBlock` | No | No |
| Mistral (`ocr`) | `include_blocks=True`, idp `_to_block` | Yes, pixels over `page.dimensions` | `include_image_base64=True` |
| Qwen (`ocr`) | markdown parser on the answer | No | No |

### LiteParse

Renderer from `LayoutBlock.kind` in `server/blocks/liteparse.py` (LiteParse objects duck typed, imported only by the worker):

| `kind` | Block |
|---|---|
| `heading` | `HeaderBlock`, `level` |
| `paragraph` | `TextBlock` from `text` (inline markdown kept), wrapped in `**`/`*` when the whole block is `bold`/`italic` |
| `list_item` | Consecutive items are one `TextBlock`, a tight list as LiteParse writes it: `marker` when `ordered`, else `-`, indented two spaces per `level` (nesting depth from 0); `bbox` the union of the items |
| `table` | `TableBlock`: `header` (or the first row when `null`) and `rows` cell text as a pipe table, `\|` escaped, whitespace collapsed, rows padded to the widest |
| `code`, `grid_fallback` | `CodeBlock`, `lines` joined, `language` from `lang` |
| `figure` | `ImageBlock`, bytes matched by `id` with `embed`; an image LiteParse deduplicated without bytes follows `duplicate_of` |
| `rule` | dropped |

- On the sample PDFs (`test/data/`) the serialized pages equal LiteParse's markdown but for image references (`![]()`) and rules.
- Building our own renderer instead of slicing LiteParse's markdown: slicing breaks silently on escaping or blank lines inside a block.
- `result.content` has no trailing newline (as OCR output before); a code source ends with its closing fence.

### OCR Adapters

```python
class OcrAdapter(ABC):
    async def read(self, image: Path, images: bool = False) -> PageBlock:
        """ Blocks of one page in reading order, bbox as page fractions; empty for a blank page """
```

- The adapter normalizes the bbox, only it knows the coordinate space. `index`, `id` and `offset` are set by the service and the serializer.
- Mistral: idp `_to_block` (unknown blocks validated as text, empty text dropped, title level from the `#` run). `title` is a `HeaderBlock`, `table` a `TableBlock`, `code` a `CodeBlock` (its fence parsed away), `image` an `ImageBlock` from the response image (`image_base64`, `image_annotation`); every other kind (`text`, `list`, `caption`, `equation`, page `header` and `footer`, `aside_text`, `references`, `signature`) a `TextBlock`. No blocks in the answer (older models) falls back to parsing `page.markdown`, image references matched to the response images by id. `_without_images` is removed.
- Qwen: prompt unchanged, the answer goes through `_clean` and the markdown parser (`markdown_to_page`: one page, markers written by the model dropped).
- `OcrService` strips page markers from each block's `content`, code excepted (verbatim); spacing and line endings are left to the serializer; retries, slots, timeouts and errors are unchanged. `join_pages` is replaced by the serializer.

## Markdown Parser

`server/blocks/markdown.py`: `markdown_to_document(markdown, title) -> PagedDocument`, on the top level tokens of `markdown-it-py` (`commonmark` + `table`; becomes a direct dependency). One block per token:

| Token | Block |
|---|---|
| `heading_open` | `HeaderBlock`, `level` from the tag, `content` the inline text |
| `table_open` | `TableBlock` |
| `fence`, `code_block` | `CodeBlock`, `language` from the info string |
| `paragraph_open` holding only one image | `ImageBlock`: `annotation` = alt, `imageUrl` = src only if `data:` |
| `paragraph_open`, `bullet_list_open`, `ordered_list_open` (whole list), `blockquote_open`, `html_block` | `TextBlock` |
| `hr` | dropped |

- `content` is the source slice of the token (`token.map` lines), so tables and inline formatting are kept.
- Lines no token covers (link reference definitions) become `TextBlock`s, so re-serializing loses no source text.
- `<!-- Page|Slide number: N -->` markers split pages (`index` N − 1); without markers one page, `index` `null`. The marker kind is kept on the document (`PagedDocument.unit`, not on the wire) so the serializer writes the same one back (`Slide` for presentations).
- Replaces idp's parser, which emits no headings and merges everything between two tables into one text block.

## Serializer

`server/blocks/serialize.py`: `to_markdown(document, sha256, reader) -> str`, filling `offset` and `id` in place.

- Each page with an `index` opens with its marker (`adr/ocr.md`, Page Markers); blocks and pages are joined by a blank line; empty blocks are dropped from `children`, except code (an empty code file is still fenced).
- No cleanup pass after writing (idp's regexes), it would shift the offsets: content is normalized per block before it is written (stripped, `\r\n` to `\n`).
- `HeaderBlock` writes `#` × `level` (at least 1), `CodeBlock` its fence (`fence()` of `adr/markdown.md`, Code), `ImageBlock` `![annotation]()` with `[`, `]` and `\` escaped.
- Invariant, tested on every reader: `content[offset.lower:offset.upper]` is the block's serialized text.

## Pipeline

- `text`: the markdown worker reads into a `PagedDocument`, serializes it, writes the `.md`, the document JSON when `blocks` is set, and chunks as today; one pool task.
- `ocr`: `OcrService` gathers the pages from the adapters in order, serializes in the event loop (cheap), writes the same files; chunking stays in the worker (`MarkdownService.chunk`).
- `source sha256` for the ids is computed once in the route, off the event loop, from the source as received (`original.path`): modernized and converted copies differ on every request (LibreOffice timestamps). Readers receive it (`Outputs.sha256`, `OcrService.read(sha256=)`). todo: compute it once and share it with `FileInfo.sha256` (AGENTS.md TODO, API Contract: `sha256` in `FileInfo`); implement both together, whichever lands first adds the hashing.

## Surface

- Request model and OpenAPI: `blocks`, `images` (`ImageMode` enum), the `document` section with the block union as named components.
- Python and TypeScript SDKs: `blocks` and `images` options, `ImageMode`, the block models and `document` on the markdown response; parity tests cover them (the TypeScript one ignores zod spellings: closed tuples, record key types, the uuid pattern, the union discriminator).
- Bruno: a PDF in `text` with blocks, a PDF page with `images: embed`, Mistral blocks from a real Mistral response; every response echo carries `blocks` and `images`.
- Docs: markdown (Cite and highlight with blocks, offsets in code points vs UTF-16), OCR and SDK guides; `adr/markdown.md`, `adr/ocr.md` (adapter contract, page markers from the serializer), `adr/liteparse.md` (`extract_blocks`, out of scope line).

## Tests

- Unit: markdown parser per token kind and page markers; LiteParse renderer per kind; serializer offsets invariant and deterministic ids; bbox normalize.
- Adapters: Mistral blocks, fallback without blocks and image bytes on `MockTransport`; Qwen answer to blocks.
- API (`full`): `blocks` on a PDF (bbox present), DOCX (no bbox, `index` null), PPTX (slides), code; `pageRange` indexes; `images: embed`; chunk offsets unchanged against the serialized content; file output as JSON.

## Out of Scope

- Qwen grounding (layout prompt with bboxes) and a Dots adapter: change OCR quality, need their own benchmark.
- Chunk to block links (`chunks[].blocks` ids): additive later; clients map `chunks[].start/end` onto `offset`.
- `SectionBlock`, `SectionedDocument`, summaries, embeddings.
- Image bytes for markitdown formats (DOCX media), crops from page renders.
- HTML and text serializers.
