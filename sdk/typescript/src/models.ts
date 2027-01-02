import * as z from 'zod/mini'

// mirrors server/types without bounds and validators, test/schema.test.ts fails when they drift (specs/sdk-typescript.md)

// - - - Enums

export const imageFormat = z.enum(['png', 'jpeg', 'webp'])
export const convertFormat = z.enum(['pdf', 'docx', 'xlsx', 'pptx', 'odt', 'ods', 'odp', 'html', 'txt', 'csv'])
export const fit = z.enum(['contain', 'cover'])
export const waitUntil = z.enum(['load', 'domcontentloaded', 'networkidle'])
export const readMode = z.enum(['text', 'auto', 'ocr'])
export const imageMode = z.enum(['omit', 'embed'])
export const tokenizer = z.enum(['o200k_base', 'cl100k_base', 'word', 'character'])
export const encoding = z.enum(['utf-8', 'base64'])
export const formatGroup = z.enum([
  'document',
  'spreadsheet',
  'presentation',
  'email',
  'archive',
  'markup',
  'data',
  'code',
  'text',
  'image',
  'unknown',
])
export const formFieldKind = z.enum([
  'text',
  'checkbox',
  'radio',
  'choice',
  'editable_choice',
  'multi_choice',
  'signature',
])
export const chunkKind = z.enum(['text', 'table', 'code'])
export const codeLanguage = z.enum([
  'python',
  'javascript',
  'typescript',
  'tsx',
  'java',
  'kotlin',
  'go',
  'rust',
  'c',
  'cpp',
  'csharp',
  'php',
  'ruby',
  'swift',
  'scala',
  'bash',
  'powershell',
  'sql',
  'yaml',
  'toml',
  'json',
  'html',
  'css',
  'dockerfile',
  'hcl',
])

/** What a form field takes in a fill, `signature` takes nothing */
export type FormFieldKind = z.infer<typeof formFieldKind>
/** Raster output */
export type ImageFormat = z.infer<typeof imageFormat>
/** How a page fills the thumbnail box */
export type Fit = z.infer<typeof fit>
/** Conversion target: a format of the source family (document, spreadsheet, presentation) or `pdf` */
export type ConvertFormat = z.infer<typeof convertFormat>
/** Page event awaited before a screenshot */
export type WaitUntil = z.infer<typeof waitUntil>
/** Where the Markdown comes from: the text stored in the file, or page images read by a vision model */
export type ReadMode = z.infer<typeof readMode>
/** Whether image blocks carry their bytes as a data URL */
export type ImageMode = z.infer<typeof imageMode>
export type Tokenizer = z.infer<typeof tokenizer>
/** How `result.content` carries the artifact */
export type Encoding = z.infer<typeof encoding>
export type FormatGroup = z.infer<typeof formatGroup>
export type ChunkKind = z.infer<typeof chunkKind>
export type CodeLanguage = z.infer<typeof codeLanguage>

// - - - Locations

/**
 * An S3 object through a configured `connector`, or an inline connection (anonymous without keys). `connector`
 * excludes every connection field. For internal services only, the server enables objects with `locations.objects`
 */
export const s3Locator = z.object({
  type: z.literal('s3'),
  connector: z.optional(z.string()),
  bucket: z.string(),
  key: z.string(),
  endpoint: z.optional(z.string()),
  region: z.optional(z.string()),
  accessKeyId: z.optional(z.string()),
  secretAccessKey: z.optional(z.string()),
  sessionToken: z.optional(z.string()),
})

/** A presigned S3 URL, signed for GET as a source or PUT as a destination */
export const s3PresignedLocator = z.object({
  type: z.literal('s3presigned'),
  url: z.string(),
})

export type S3Locator = z.infer<typeof s3Locator>
export type S3PresignedLocator = z.infer<typeof s3PresignedLocator>
/** A source or destination given as an object rather than a URI string */
export type Locator = S3Locator | S3PresignedLocator

export const cutRange = z.object({
  pageRange: z.string(),
  destination: z.optional(z.union([z.string(), s3Locator, s3PresignedLocator])),
})
/**
 * One file of a cut: `pageRange` lists pages from 1 (`'1-3,7'`), `destination` is where the server writes it, a
 * connector URI or a location object, set on every range or on none
 */
export type CutRange = z.infer<typeof cutRange>

// - - - Files

// absent facts are undefined, the server never sends null
const fileFacts = {
  pageCount: z.optional(z.int()),
  width: z.optional(z.int()),
  height: z.optional(z.int()),
  title: z.optional(z.string()),
}

export const fetchInfo = z.object({
  url: z.string(),
  status: z.optional(z.int()),
  link: z.optional(z.string()),
})

export const source = z.object({
  uri: z.string(),
  name: z.optional(z.string()),
  size: z.optional(z.int()),
  mimeType: z.optional(z.string()),
  extension: z.optional(z.string()),
  label: z.optional(z.string()),
  group: z.optional(formatGroup),
  ...fileFacts,
  fetch: z.optional(fetchInfo),
})

export const result = z.object({
  uri: z.optional(z.string()),
  name: z.string(),
  size: z.int(),
  mimeType: z.string(),
  extension: z.string(),
  label: z.string(),
  group: formatGroup,
  ...fileFacts,
  encoding: z.optional(encoding),
  content: z.optional(z.string()),
})

/** Final URL after redirects and HTTP status of the document */
export type Fetch = z.infer<typeof fetchInfo>
/** The input document; navigated pages have no file facts. `size` is in bytes, `extension` has no dot */
export type Source = z.infer<typeof source>
/** The primary artifact, read with `text()` or `bytes()`; without content when it was written to a destination */
export type Result = z.infer<typeof result>

export const cutResult = z.extend(result, { pageRange: z.string() })
/** One file of a cut, `pageRange` as normalized by the server */
export type CutResult = z.infer<typeof cutResult>

export const mergedSource = z.extend(source, { pageRange: z.optional(z.string()) })
/** One source document of a merge, `pageRange` as normalized by the server, undefined when all pages were taken */
export type MergedSource = z.infer<typeof mergedSource>

// - - - Options

export const chunkingOptions = z.object({
  maxTokens: z.int(),
  overlap: z.int(),
  tokenizer,
})

export const ocrOptions = z.object({
  backend: z.optional(z.string()),
})

export const markdownOptions = z.object({
  readMode,
  pageRange: z.optional(z.string()),
  ocr: z.optional(ocrOptions),
  chunking: z.optional(chunkingOptions),
  blocks: z.boolean(),
  images: imageMode,
})

export const thumbnailOptions = z.object({
  page: z.int(),
  width: z.int(),
  height: z.int(),
  fit,
  format: imageFormat,
})

export const renderOptions = z.object({
  page: z.int(),
  width: z.optional(z.int()),
  height: z.optional(z.int()),
  dpi: z.optional(z.int()),
  format: imageFormat,
})

export const screenshotOptions = z.object({
  width: z.int(),
  height: z.int(),
  fullPage: z.boolean(),
  scale: z.int(),
  waitUntil,
  delay: z.int(),
  format: imageFormat,
})

export const convertOptions = z.object({ format: convertFormat })

export const inspectOptions = z.object({})

export const cutOptions = z.object({})
export const mergeOptions = z.object({})

export const formFieldsOptions = z.object({})
export const fillOptions = z.object({ flatten: z.boolean() })

/** Token budget of every chunk, tokens of overlap between prose chunks, and the tokenizer counting them */
export type ChunkingOptions = z.infer<typeof chunkingOptions>
/** Which OCR backend of the server reads the pages, its default when left out; in a response the one used */
export type OcrOptions = z.infer<typeof ocrOptions>
/**
 * `readMode` in a response is the mode used, `text` or `ocr`: `auto` resolves per document, formats without pages fall back to `text`.
 * `pageRange` reads only those pages, from 1 (`'1-5,8'`): PDFs in every mode, other paged formats with `ocr`; a response echoes it normalized.
 * `blocks` adds `document`, the pages as typed blocks; `images: 'embed'` puts the image bytes in it
 */
export type MarkdownOptions = z.infer<typeof markdownOptions>
export type ThumbnailOptions = z.infer<typeof thumbnailOptions>
export type RenderOptions = z.infer<typeof renderOptions>
/** `width` and `height` are the viewport, `delay` is in milliseconds */
export type ScreenshotOptions = z.infer<typeof screenshotOptions>
export type ConvertOptions = z.infer<typeof convertOptions>
export type InspectOptions = z.infer<typeof inspectOptions>
export type CutOptions = z.infer<typeof cutOptions>
export type MergeOptions = z.infer<typeof mergeOptions>
export type FormFieldsOptions = z.infer<typeof formFieldsOptions>
/** `flatten` turns the form fields into page content, the result has no form left */
export type FillOptions = z.infer<typeof fillOptions>

// - - - Responses

export const inspectChecks = z.object({
  extensionMatch: z.optional(z.boolean()),
})

export const formFieldOption = z.object({ value: z.string(), label: z.string() })

export const formFieldBox = z.object({
  pageIndex: z.int(),
  bbox: z.tuple([z.number(), z.number(), z.number(), z.number()]),
})

export const formField = z.object({
  name: z.string(),
  kind: formFieldKind,
  value: z.optional(z.union([z.string(), z.boolean(), z.array(z.string())])),
  options: z.array(formFieldOption),
  boxes: z.array(formFieldBox),
})

export const chunk = z.object({
  index: z.int(),
  kind: chunkKind,
  text: z.string(),
  language: z.optional(codeLanguage),
  headings: z.array(z.string()),
  slide: z.optional(z.int()),
  page: z.optional(z.int()),
  start: z.int(),
  end: z.int(),
  tokens: z.int(),
})

// - - - Blocks

// absent fields are undefined: the server omits null `offset`, `bbox`, `index` and the others
const blockFields = {
  id: z.uuid(),
  offset: z.optional(z.tuple([z.int(), z.int()])),
  bbox: z.optional(z.tuple([z.number(), z.number(), z.number(), z.number()])),
  metadata: z.record(z.string(), z.union([z.boolean(), z.int(), z.number(), z.string()])),
}

export const textBlock = z.object({ type: z.literal('text'), ...blockFields, content: z.optional(z.string()) })
export const headerBlock = z.object({
  type: z.literal('header'),
  ...blockFields,
  content: z.optional(z.string()),
  level: z.int(),
})
export const tableBlock = z.object({ type: z.literal('table'), ...blockFields, content: z.optional(z.string()) })
export const codeBlock = z.object({
  type: z.literal('code'),
  ...blockFields,
  content: z.optional(z.string()),
  language: z.optional(z.string()),
})
export const imageBlock = z.object({
  type: z.literal('img'),
  ...blockFields,
  imageUrl: z.optional(z.string()),
  annotation: z.optional(z.string()),
})
const dataBlock = z.discriminatedUnion('type', [textBlock, headerBlock, tableBlock, codeBlock, imageBlock])
export const pageBlock = z.object({
  type: z.literal('page'),
  ...blockFields,
  index: z.optional(z.int()),
  children: z.array(dataBlock),
  summary: z.optional(z.string()),
})
export const pagedDocument = z.object({
  type: z.literal('document'),
  ...blockFields,
  children: z.array(pageBlock),
  summary: z.optional(z.string()),
  title: z.optional(z.string()),
})

/** Paragraph, list, quote or raw HTML, inline Markdown kept */
export type TextBlock = z.infer<typeof textBlock>
/** `level` is 0 when unknown, written as 1 */
export type HeaderBlock = z.infer<typeof headerBlock>
/** `content` is a pipe table */
export type TableBlock = z.infer<typeof tableBlock>
/** `content` is the code without the fence */
export type CodeBlock = z.infer<typeof codeBlock>
/** `imageUrl` is a data URL, only with `images: 'embed'` */
export type ImageBlock = z.infer<typeof imageBlock>
/** A block of a page, discriminated by `type` */
export type DataBlock = z.infer<typeof dataBlock>
/** `index` is the page in the document from 0, undefined for formats without pages */
export type PageBlock = z.infer<typeof pageBlock>
/**
 * The document as pages of blocks. `offset` is `[lower, upper)` into `result.content` in code points (Python string
 * indices), `bbox` is `[x1, y1, x2, y2]` as fractions of the page; ids are deterministic per file and reader
 */
export type PagedDocument = z.infer<typeof pagedDocument>

export const markdownResponse = z.object({
  source,
  result,
  options: markdownOptions,
  chunks: z.optional(z.array(chunk)),
  document: z.optional(pagedDocument),
})

export const thumbnailResponse = z.object({ source, result, options: thumbnailOptions })
export const renderResponse = z.object({ source, result, options: renderOptions })
export const screenshotResponse = z.object({ source, result, options: screenshotOptions })
export const convertResponse = z.object({ source, result, options: convertOptions })
export const cutResponse = z.object({ source, options: cutOptions, results: z.array(cutResult) })
export const mergeResponse = z.object({ sources: z.array(mergedSource), options: mergeOptions, result })
export const inspectResponse = z.object({ source, options: inspectOptions, checks: inspectChecks })
export const formFieldsResponse = z.object({ source, options: formFieldsOptions, formFields: z.array(formField) })
export const fillResponse = z.object({ source, result, options: fillOptions })
export const statusResponse = z.object({ status: z.literal('ok') })

export interface Traced {
  /** `X-Request-ID` of the response, to find the request in the server logs */
  requestId?: string
}

/** Every check is true when passed, false when failed and undefined when it does not apply */
export type InspectChecks = z.infer<typeof inspectChecks>
/** `value` is what a fill takes, `label` what the form displays */
export type FormFieldOption = z.infer<typeof formFieldOption>
/** `pageIndex` counts from 0, `bbox` is `[x1, y1, x2, y2]` as fractions of the page as shown, from its top left */
export type FormFieldBox = z.infer<typeof formFieldBox>
/**
 * `name` is the full name (`applicant.address.zip`), the key of its value in a fill, and `value` is undefined when the
 * field holds none. `options` are the buttons of a radio group or the options of a choice, `boxes` the places it shows
 */
export type FormField = z.infer<typeof formField>
/**
 * `start` and `end` (exclusive) locate the chunk in the Markdown, overlap not included. `slide` is set for pptx and every
 * presentation read with `ocr`, `page` is where the chunk starts in the other documents read with `ocr`
 */
export type Chunk = z.infer<typeof chunk>
/** `chunks` is present with `chunking` and `document` with `blocks`, both absent with a destination */
export type MarkdownResponse = z.infer<typeof markdownResponse> & Traced
export type ThumbnailResponse = z.infer<typeof thumbnailResponse> & Traced
export type RenderResponse = z.infer<typeof renderResponse> & Traced
export type ScreenshotResponse = z.infer<typeof screenshotResponse> & Traced
export type ConvertResponse = z.infer<typeof convertResponse> & Traced
/** `results` has one PDF per range, in request order */
export type CutResponse = z.infer<typeof cutResponse> & Traced
export type MergeResponse = z.infer<typeof mergeResponse> & Traced
export type InspectResponse = z.infer<typeof inspectResponse> & Traced
/** `formFields` is in form order */
export type FormFieldsResponse = z.infer<typeof formFieldsResponse> & Traced
export type FillResponse = z.infer<typeof fillResponse> & Traced
export type StatusResponse = z.infer<typeof statusResponse>

// - - - Problems

export const PROBLEM_CODES = [
  'bad_request',
  'deadline_exceeded',
  'destination_failed',
  'file_too_complex',
  'http_error',
  'image_too_large',
  'internal_error',
  'invalid_form_values',
  'location_forbidden',
  'method_not_allowed',
  'not_found',
  'not_ready',
  'ocr_failed',
  'ocr_not_configured',
  'ocr_rate_limited',
  'page_out_of_range',
  'page_range_unsupported',
  'payload_too_large',
  'processing_failed',
  'processing_timeout',
  'queue_full',
  'result_too_large',
  'source_fetch_failed',
  'source_forbidden',
  'source_not_found',
  'source_too_large',
  'too_many_pages',
  'unauthorized',
  'unknown_connector',
  'unknown_ocr_backend',
  'unreadable_file',
  'unsupported_form',
  'unsupported_format',
  'unsupported_media_type',
  'unsupported_uri',
  'validation_error',
] as const

export const problemIssue = z.object({
  loc: z.array(z.union([z.string(), z.int()])),
  msg: z.string(),
  type: z.string(),
})

export const problem = z.object({
  type: z.optional(z.string()),
  title: z.string(),
  status: z.int(),
  detail: z.nullish(z.string()),
  // open, so that new codes are not rejected
  code: z.string(),
  retryable: z.boolean(),
  errors: z.nullish(z.array(problemIssue)),
})

/** Error codes known to this SDK version */
export type ProblemCode = (typeof PROBLEM_CODES)[number]
/** One invalid field of a `validation_error` */
export type ProblemIssue = z.infer<typeof problemIssue>

// - - - Content

/** The artifact as text. Throws TypeError when it is binary or was written to a destination */
export function text(result: Result): string {
  const content = contentOf(result)
  if (result.encoding !== 'utf-8') {
    throw new TypeError(`${result.name} is binary (${result.mimeType}), use bytes()`)
  }
  return content
}

/** The artifact as bytes. Throws TypeError when it was written to a destination */
export function bytes(result: Result): Uint8Array<ArrayBuffer> {
  const content = contentOf(result)
  if (result.encoding !== 'base64') return new TextEncoder().encode(content)
  const binary = atob(content)
  // Uint8Array.from with a callback is 20 times slower
  const data = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) data[i] = binary.charCodeAt(i)
  return data
}

function contentOf(result: Result): string {
  if (result.content === undefined) {
    throw new TypeError(`the result was written to ${result.uri}, the response has no content`)
  }
  return result.content
}
