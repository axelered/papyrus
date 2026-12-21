import { APIError, PapyrusError } from './errors.ts'
import {
  type ChunkingOptions,
  type ConvertOptions,
  type ConvertResponse,
  convertResponse,
  type FillOptions,
  type FillResponse,
  type FormField,
  type FormFieldsResponse,
  fillResponse,
  formFieldsResponse,
  type InspectResponse,
  inspectResponse,
  type Locator,
  type MarkdownOptions,
  type MarkdownResponse,
  type MergeResponse,
  markdownResponse,
  type RenderOptions,
  type RenderResponse,
  renderResponse,
  type ScreenshotOptions,
  type ScreenshotResponse,
  type SplitRange,
  type SplitResponse,
  type StatusResponse,
  screenshotResponse,
  splitResponse,
  type ThumbnailOptions,
  type ThumbnailResponse,
  type Traced,
  thumbnailResponse,
} from './models.ts'
import * as wire from './wire.ts'

export interface ProbeParams {
  signal?: AbortSignal | undefined
}

export interface RequestParams extends ProbeParams {
  /** Milliseconds for one attempt, overrides the client's */
  timeout?: number | undefined
}

export interface UploadParams {
  /** Name of an upload; its extension refines detection. Defaults to the name of the `File`, else `file` */
  filename?: string | undefined
}

export interface DestinationParams {
  /** Where the server writes the result, a connector URI or a location object; the response then has no content */
  destination?: string | Locator | undefined
}

export type MarkdownParams = Omit<Partial<MarkdownOptions>, 'chunking'> & {
  chunking?: Partial<ChunkingOptions> | undefined
} & UploadParams &
  DestinationParams &
  RequestParams
export type RenderParams = Partial<RenderOptions> & UploadParams & DestinationParams & RequestParams
export type ThumbnailParams = Partial<ThumbnailOptions> & UploadParams & DestinationParams & RequestParams
export type ScreenshotParams = Partial<ScreenshotOptions> & DestinationParams & RequestParams
export type ConvertParams = ConvertOptions & UploadParams & DestinationParams & RequestParams
export type SplitParams = {
  /**
   * Pages of each PDF, from 1 (`'1-3,7'`), always taken in document order; ranges may overlap and repeat. With a
   * `destination` on every range the server writes the files there, and the results have no content
   */
  ranges: readonly (string | SplitRange)[]
} & UploadParams &
  RequestParams
export type MergeParams = DestinationParams & RequestParams
export type InspectParams = UploadParams & RequestParams
export type FormFieldsParams = UploadParams & RequestParams
export type FillParams = {
  /**
   * The value of each form field to fill, by the full name `formFields` lists: a string for a text, a choice or a radio
   * group, a boolean for a checkbox, a list for a multiple choice. Nothing is filled unless every value fits its field
   */
  values: Readonly<Record<string, NonNullable<FormField['value']>>>
} & Partial<FillOptions> &
  UploadParams &
  DestinationParams &
  RequestParams

/**
 * Client of the Papyrus API
 *
 * Every operation takes one document (`merge` a list of them): a string or `URL` is always a URI, a `Blob`, `File`, `ArrayBuffer` or
 * `Uint8Array` is uploaded, an `S3Locator` or `S3PresignedLocator` is sent as is. Local paths are never read. Options
 * left out take the server defaults.
 */
export class Papyrus {
  // private at run time too, the key must not show up in logs
  readonly #settings: wire.Settings

  constructor(options: wire.PapyrusOptions = {}) {
    this.#settings = wire.resolveSettings(options)
  }

  /** Markdown of a document or web page, from its text or page images per `readMode`, chunked with `chunking` */
  async markdown(input: wire.Input, params: MarkdownParams = {}): Promise<MarkdownResponse> {
    return this.#send(wire.operationCall('/v1/markdown', markdownResponse, input, params), params)
  }

  /** One page or image frame at a readable size */
  async render(input: wire.Input, params: RenderParams = {}): Promise<RenderResponse> {
    return this.#send(wire.operationCall('/v1/render', renderResponse, input, params), params)
  }

  /** One page, image or web page fitted into a box */
  async thumbnail(input: wire.Input, params: ThumbnailParams = {}): Promise<ThumbnailResponse> {
    return this.#send(wire.operationCall('/v1/thumbnail', thumbnailResponse, input, params), params)
  }

  /** A web page captured in headless Chromium */
  async screenshot(url: string | URL, params: ScreenshotParams = {}): Promise<ScreenshotResponse> {
    return this.#send(wire.operationCall('/v1/screenshot', screenshotResponse, wire.uriOf(url), params), params)
  }

  /** The document in another format of its family (document, spreadsheet, presentation) or in `pdf` */
  async convert(input: wire.Input, params: ConvertParams): Promise<ConvertResponse> {
    return this.#send(wire.operationCall('/v1/convert', convertResponse, input, params), params)
  }

  /** One PDF per page range of a PDF, in `ranges` order */
  async split(input: wire.Input, { ranges, ...params }: SplitParams): Promise<SplitResponse> {
    const fields = { ranges: ranges.map((item) => (typeof item === 'string' ? { pageRange: item } : item)) }
    return this.#send(wire.operationCall('/v1/split', splitResponse, input, params, fields), params)
  }

  /**
   * One PDF with the pages of several, in `items` order; `{ input, pageRange, filename }` chooses the pages of a
   * document or names it, and listing it more than once reorders its pages
   */
  async merge(items: readonly (wire.Input | wire.MergeSource)[], params: MergeParams = {}): Promise<MergeResponse> {
    return this.#send(wire.mergeCall(items, params), params)
  }

  /** Detected format and checks of a document, without processing it */
  async inspect(input: wire.Input, params: InspectParams = {}): Promise<InspectResponse> {
    return this.#send(wire.operationCall('/v1/inspect', inspectResponse, input, params), params)
  }

  /** The fields of a PDF form, with their values, options and places on the pages */
  async formFields(input: wire.Input, params: FormFieldsParams = {}): Promise<FormFieldsResponse> {
    return this.#send(wire.operationCall('/v1/form-fields', formFieldsResponse, input, params), params)
  }

  /** The PDF with `values` in its form fields; `flatten` turns the form into page content */
  async fill(input: wire.Input, { values, ...params }: FillParams): Promise<FillResponse> {
    return this.#send(wire.operationCall('/v1/fill', fillResponse, input, params, { values }), params)
  }

  /** Rejects unless the server is up; a public route, the API key is not verified */
  async health({ signal }: ProbeParams = {}): Promise<StatusResponse> {
    const { status } = await this.#attempt(wire.HEALTH, wire.PROBE_TIMEOUT, signal)
    return { status }
  }

  /** False when the server is at capacity, rejects when it is unreachable; the API key is not verified */
  async ready({ signal }: ProbeParams = {}): Promise<boolean> {
    try {
      await this.#attempt(wire.READY, wire.PROBE_TIMEOUT, signal)
      return true
    } catch (error) {
      if (error instanceof APIError && error.code === 'not_ready') return false
      throw error
    }
  }

  async #send<T>(call: wire.Call<T>, { timeout, signal }: RequestParams): Promise<T & Traced> {
    const limit = timeout === undefined ? this.#settings.timeout : wire.checkTimeout(timeout)
    for (let attempt = 0; ; attempt++) {
      try {
        return await this.#attempt(call, limit, signal)
      } catch (error) {
        const retry = error instanceof PapyrusError && wire.isRetryable(error)
        if (!retry || attempt >= this.#settings.maxRetries) throw error
        await wire.sleep(wire.waitBefore(attempt, error), signal)
      }
    }
  }

  async #attempt<T>(call: wire.Call<T>, timeout: number, signal: AbortSignal | undefined): Promise<T & Traced> {
    signal?.throwIfAborted()
    // a file deleted or changed since it was opened rejects here: inside fetch it would crash the Node process
    for (const upload of call.uploads ?? []) await upload.slice(0, 1).arrayBuffer()
    const settings = this.#settings
    const expiry = AbortSignal.timeout(timeout)
    let response: Response
    let content: string
    try {
      response = await settings.fetch(settings.baseUrl + call.path, {
        method: call.method,
        headers: wire.headersOf(settings, call),
        body: call.body ?? null,
        redirect: 'manual',
        signal: signal ? AbortSignal.any([signal, expiry]) : expiry,
      })
      content = await response.text()
    } catch (error) {
      // the caller's own abort is not a failure of the request
      if (signal?.aborted) throw signal.reason
      throw wire.connectionError(error, expiry.aborted ? timeout : undefined)
    }
    return wire.parseResponse(call, response, content)
  }
}
