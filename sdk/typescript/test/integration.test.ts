import assert from 'node:assert/strict'
import { openAsBlob } from 'node:fs'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, test } from 'node:test'
import { APIError, bytes, Papyrus, text } from '../src/index.ts'

// a real server, from PAPYRUS_BASE_URL and PAPYRUS_API_KEY; unset fails, a skip would hide drift
const client = new Papyrus()

const CSV = new Blob(['name,price\npen,2\n'])
const HTML = new Blob(['<!doctype html><html><head><title>Hi</title></head><body><h1>Hello</h1></body></html>'])
const RTF = new Blob(['{\\rtf1\\ansi Hello from rtf}'])
const PDF = pdf(2)

/** Blank pages of 200x100 points */
function pdf(pages: number): Uint8Array {
  const kids = Array.from({ length: pages }, (_, i) => `${i + 3} 0 R`).join(' ')
  return documentOf([
    '<< /Type /Catalog /Pages 2 0 R >>',
    `<< /Type /Pages /Kids [${kids}] /Count ${pages} >>`,
    ...Array.from({ length: pages }, () => '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] >>'),
  ])
}

function documentOf(objects: string[]): Uint8Array {
  let body = '%PDF-1.4\n'
  const offsets = objects.map((object, i) => {
    const offset = body.length
    body += `${i + 1} 0 obj\n${object}\nendobj\n`
    return `${String(offset).padStart(10, '0')} 00000 n \n`
  })
  const xref = `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.join('')}`
  const trailer = `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${body.length}\n%%EOF\n`
  return new TextEncoder().encode(body + xref + trailer)
}

/** One page with an empty text field, checkbox and list */
function form(): Uint8Array {
  const font = '<< /Font << /Helv << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >>'
  const widget = '/Type /Annot /Subtype /Widget /F 4 /P 3 0 R'
  return documentOf([
    `<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [4 0 R 5 0 R 6 0 R] /DA (/Helv 10 Tf 0 g) /DR ${font} >> >>`,
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Annots [4 0 R 5 0 R 6 0 R] >>',
    `<< ${widget} /T (name) /FT /Tx /Rect [20 70 120 90] >>`,
    `<< ${widget} /T (privacy) /FT /Btn /Rect [20 50 30 60] /AS /Off /AP << /N << /Yes 7 0 R /Off 7 0 R >> >> >>`,
    `<< ${widget} /T (languages) /FT /Ch /Ff 2097152 /Rect [20 10 120 40] /Opt [[(en) (English)] [(fr) (French)]] >>`,
    '<< /Type /XObject /Subtype /Form /BBox [0 0 10 10] /Length 0 >>\nstream\n\nendstream',
  ])
}

function magic(content: Uint8Array): string {
  return String.fromCharCode(...content.subarray(0, 4))
}

describe('operations', () => {
  test('markdown of a Blob, named by the caller', async () => {
    const doc = await client.markdown(CSV, { filename: 'prezzi è.csv' })

    assert.match(text(doc.result), /\| pen \| 2 \|/)
    assert.deepEqual([doc.source.name, doc.source.label], ['prezzi è.csv', 'csv'])
    assert.deepEqual(doc.options, { readMode: 'text', blocks: false, images: 'omit' })
    assert.equal(doc.chunks, undefined)
    assert.ok(doc.requestId)
  })

  test('markdown of selected PDF pages', async () => {
    const doc = await client.markdown(pdf(3), { filename: 'a.pdf', readMode: 'text', pageRange: '3, 2' })

    assert.equal(doc.options.pageRange, '2-3')
    assert.match(text(doc.result), /^<!-- Page number: 2 -->/)
    assert.doesNotMatch(text(doc.result), /Page number: 1 /)
    assert.equal(doc.source.pageCount, 3)
  })

  test('blocks of a Markdown document', async () => {
    const file = new File(['# Title\n\nSome *text*\n'], 'a.md')

    const doc = await client.markdown(file, { blocks: true })

    assert.equal(doc.options.images, 'omit')
    const content = text(doc.result)
    assert.deepEqual(doc.document?.offset, [0, content.length])
    const [page] = doc.document?.children ?? []
    assert.ok(page)
    assert.equal(page.index, undefined)
    const [header, paragraph] = page.children
    assert.ok(header?.type === 'header' && paragraph?.type === 'text')
    assert.deepEqual([header.level, header.content], [1, 'Title'])
    assert.ok(paragraph.offset)
    assert.equal(content.slice(...paragraph.offset), 'Some *text*')
  })

  test('blocks of selected PDF pages', async () => {
    const doc = await client.markdown(pdf(3), { filename: 'a.pdf', readMode: 'text', pageRange: '2-3', blocks: true })

    assert.deepEqual(
      doc.document?.children.map((page) => page.index),
      [1, 2],
    )
  })

  test('chunks of a File', async () => {
    const file = new File(['# One\n\nfirst\n\n# Two\n\nsecond\n'], 'a.md')

    const doc = await client.markdown(file, { chunking: { maxTokens: 64, tokenizer: 'word' } })

    assert.deepEqual(doc.options.chunking, { maxTokens: 64, overlap: 0, tokenizer: 'word' })
    assert.deepEqual(
      doc.chunks?.map((chunk) => chunk.index),
      doc.chunks?.map((_, i) => i),
    )
    assert.ok(doc.chunks?.every((chunk) => chunk.kind === 'text'))
  })

  test('markdown through LibreOffice', async () => {
    const doc = await client.markdown(RTF, { filename: 'a.rtf' })

    assert.match(text(doc.result), /Hello from rtf/)
  })

  test('render of a Uint8Array', async () => {
    const page = await client.render(PDF, { page: 2, width: 400, format: 'jpeg' })

    assert.deepEqual([page.result.width, page.result.height, page.result.mimeType], [400, 200, 'image/jpeg'])
    assert.deepEqual(page.options, { page: 2, width: 400, format: 'jpeg' })
    assert.equal(page.source.pageCount, 2)
    assert.deepEqual([...bytes(page.result).subarray(0, 3)], [0xff, 0xd8, 0xff])
    assert.equal(bytes(page.result).length, page.result.size)
    assert.throws(() => text(page.result), TypeError)
  })

  test('thumbnail of an ArrayBuffer', async () => {
    const content = await new Blob([PDF.slice()]).arrayBuffer()

    const thumb = await client.thumbnail(content, { width: 64, height: 64 })

    assert.equal(magic(bytes(thumb.result)), 'RIFF')
    assert.deepEqual(thumb.options, { page: 1, width: 64, height: 64, fit: 'contain', format: 'webp' })
  })

  test('thumbnail through Chromium', async () => {
    const thumb = await client.thumbnail(HTML, { filename: 'a.html', format: 'png' })

    assert.equal(magic(bytes(thumb.result)), '\x89PNG')
  })

  test('convert of a Blob to a binary format', async () => {
    const sheet = await client.convert(CSV, { filename: 'prices.csv', format: 'xlsx' })

    assert.deepEqual([sheet.result.name, sheet.result.label, sheet.result.encoding], ['prices.xlsx', 'xlsx', 'base64'])
    assert.deepEqual(sheet.options, { format: 'xlsx' })
    assert.equal(magic(bytes(sheet.result)), 'PK\x03\x04')
  })

  test('convert to a text format', async () => {
    const page = await client.convert(HTML, { filename: 'a.html', format: 'txt' })

    assert.equal(page.result.encoding, 'utf-8')
    assert.match(text(page.result), /Hello/)
  })

  test('cut of a Uint8Array', async () => {
    const { source, results } = await client.cut(pdf(3), { filename: 'bundle.pdf', ranges: ['3,1', '2'] })

    assert.equal(source.pageCount, 3)
    assert.deepEqual(
      results.map(({ name, pageRange, pageCount }) => [name, pageRange, pageCount]),
      [
        ['bundle-1_3.pdf', '1,3', 2],
        ['bundle-2.pdf', '2', 1],
      ],
    )
    for (const result of results) assert.equal(magic(bytes(result)), '%PDF')
  })

  test('merge of uploads', async () => {
    const { sources, result } = await client.merge([
      { input: PDF, filename: 'cover.pdf' },
      { input: pdf(3), filename: 'contract.pdf', pageRange: '3,1' },
    ])

    assert.deepEqual(
      sources.map(({ name, pageCount, pageRange }) => [name, pageCount, pageRange]),
      [
        ['cover.pdf', 2, undefined],
        ['contract.pdf', 3, '1,3'],
      ],
    )
    assert.deepEqual([result.name, result.pageCount], ['cover-merged.pdf', 4])
    assert.equal(magic(bytes(result)), '%PDF')
  })

  test('form fields of an upload', async () => {
    const { source, formFields } = await client.formFields(form(), { filename: 'job.pdf' })

    assert.deepEqual([source.name, source.pageCount], ['job.pdf', 1])
    const [name, privacy, languages] = formFields
    assert.deepEqual(name, {
      name: 'name',
      kind: 'text',
      options: [],
      boxes: [{ pageIndex: 0, bbox: [0.1, 0.1, 0.6, 0.3] }],
    })
    assert.deepEqual([privacy?.kind, privacy?.value], ['checkbox', false])
    assert.deepEqual([languages?.kind, languages?.value], ['multi_choice', []])
    assert.deepEqual(languages?.options[0], { value: 'en', label: 'English' })
  })

  test('fill of an upload', async () => {
    const values = { name: 'Ada Lovelace', privacy: true, languages: ['en', 'fr'] }

    const { result, options } = await client.fill(form(), { filename: 'job.pdf', values })

    assert.deepEqual([result.name, options], ['job-filled.pdf', { flatten: false }])
    const { formFields } = await client.formFields(bytes(result))
    assert.deepEqual(Object.fromEntries(formFields.map(({ name, value }) => [name, value])), values)
  })

  test('fill flattened', async () => {
    const { result, options } = await client.fill(form(), { values: { name: 'Ada Lovelace' }, flatten: true })

    assert.deepEqual(options, { flatten: true })
    const doc = await client.markdown(bytes(result), { filename: 'ada.pdf', readMode: 'text' })
    assert.match(text(doc.result), /Ada Lovelace/)
    await assert.rejects(client.formFields(bytes(result)), { status: 422, code: 'unsupported_form' })
  })

  test('inspect of a file on disk', async (t) => {
    const dir = await mkdtemp(join(tmpdir(), 'papyrus-'))
    t.after(() => rm(dir, { recursive: true }))
    const path = join(dir, 'a.pdf')
    await writeFile(path, PDF)

    const { source, checks } = await client.inspect(await openAsBlob(path), { filename: 'a.txt' })

    assert.deepEqual([source.label, source.group, source.size], ['pdf', 'document', PDF.length])
    assert.equal(checks.extensionMatch, false)
  })
})

describe('errors', () => {
  const cases: [string, () => Promise<unknown>, number, string][] = [
    ['a wrong key', () => new Papyrus({ apiKey: 'wrong' }).inspect(CSV), 401, 'unauthorized'],
    ['a page out of range', () => client.render(PDF, { page: 3 }), 422, 'page_out_of_range'],
    ['a cut past the end', () => client.cut(PDF, { ranges: ['1-3'] }), 422, 'page_out_of_range'],
    [
      'a cut to an unknown connector',
      () => client.cut(PDF, { ranges: [{ pageRange: '1', destination: 's3://nope/docs/a.pdf' }] }),
      422,
      'unknown_connector',
    ],
    ['a merge past the end', () => client.merge([PDF, { input: PDF, pageRange: '3' }]), 422, 'page_out_of_range'],
    [
      'a value the form does not take',
      () => client.fill(form(), { values: { surname: 'Lovelace' } }),
      422,
      'invalid_form_values',
    ],
    ['an invalid option', () => client.render(PDF, { page: 0 }), 422, 'validation_error'],
    ['an unknown option', () => client.render(PDF, { pgae: 1 } as object), 422, 'validation_error'],
    [
      'an option inspect does not have',
      () => client.inspect(CSV, { destination: 's3://a/b' } as object),
      422,
      'validation_error',
    ],
    [
      'a conversion outside the family',
      () => client.convert(CSV, { filename: 'a.csv', format: 'docx' }),
      415,
      'unsupported_format',
    ],
    [
      'an OCR backend on a server without any',
      () => client.markdown(CSV, { filename: 'a.csv', ocr: { backend: 'mistral' } }),
      422,
      'ocr_not_configured',
    ],
    ['an unknown connector', () => client.markdown('s3://nope/bucket/a.pdf'), 422, 'unknown_connector'],
    [
      'a location object on a server without objects',
      () => client.markdown({ type: 's3', connector: 'nope', bucket: 'bucket', key: 'a.pdf' }),
      403,
      'location_forbidden',
    ],
    ['an unsupported format', () => client.markdown(new Uint8Array([0, 1, 2, 3, 255])), 415, 'unsupported_format'],
    [
      'a page range without pages',
      () => client.markdown(CSV, { filename: 'a.csv', pageRange: '1' }),
      422,
      'page_range_unsupported',
    ],
    ['a private address', () => client.markdown('http://127.0.0.1:8000/'), 403, 'source_forbidden'],
    ['a private page', () => client.screenshot('http://127.0.0.1:8000/'), 403, 'source_forbidden'],
  ]
  for (const [name, call, status, code] of cases) {
    test(name, async () => {
      await assert.rejects(call(), (error) => {
        assert.ok(error instanceof APIError, String(error))
        assert.deepEqual([error.status, error.code], [status, code], String(error))
        assert.ok(error.requestId)
        return true
      })
    })
  }

  test('name the invalid field', async () => {
    await assert.rejects(client.render(PDF, { page: 0 }), (error) => {
      assert.ok(error instanceof APIError)
      assert.deepEqual(error.errors[0]?.loc.slice(-2), ['options', 'page'])
      return true
    })
  })
})

test('probes', async () => {
  assert.deepEqual(await client.health(), { status: 'ok' })
  assert.equal(await client.ready(), true)
})
