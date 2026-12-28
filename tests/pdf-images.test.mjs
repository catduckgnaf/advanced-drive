import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { deflateSync } from 'node:zlib'
import { undrawnFormats, undrawnNote } from '../desktop/pdfimages.mjs'
import { compiledFindings } from '../scripts/sdk-surface.mjs'

// One 64x64 page holding a red JPEG 2000 image, as a scanner would write it.
const PDF = 'JVBERi0xLjUKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFI+PgplbmRvYmoKMiAwIG9iago8PC9UeXBlL1BhZ2VzL0tpZHNbMyAwIFJdL0NvdW50IDE+PgplbmRvYmoKMyAwIG9iago8PC9UeXBlL1BhZ2UvUGFyZW50IDIgMCBSL01lZGlhQm94WzAgMCA2NCA2NF0vUmVzb3VyY2VzPDwvWE9iamVjdDw8L0kgNCAwIFI+Pj4+L0NvbnRlbnRzIDUgMCBSPj4KZW5kb2JqCjQgMCBvYmoKPDwvVHlwZS9YT2JqZWN0L1N1YnR5cGUvSW1hZ2UvV2lkdGggNjQvSGVpZ2h0IDY0L0NvbG9yU3BhY2UvRGV2aWNlUkdCL0JpdHNQZXJDb21wb25lbnQgOC9GaWx0ZXIvSlBYRGVjb2RlL0xlbmd0aCAyNTc+PgpzdHJlYW0KAAAADGpQICANCocKAAAAFGZ0eXBqcDIgAAAAAGpwMiAAAAAtanAyaAAAABZpaGRyAAAAQAAAAEAAAwcHAAAAAAAPY29scgEAAAAAABAAAAC0anAyY/9P/1EALwAAAAAAQAAAAEAAAAAAAAAAAAAAAEAAAABAAAAAAAAAAAAAAwcBAQcBAQcBAf9SAAwAAAABAAUEBAAB/1wAE0BASEhQSEhQSEhQSEhQSEhQ/2QAJQABQ3JlYXRlZCBieSBPcGVuSlBFRyB2ZXJzaW9uIDIuNS40/5AACgAAAAAALQAB/5PPtAwByr/fgBAIkN+AEAiQgICAgICAgICAgICAgICA/9kKZW5kc3RyZWFtCmVuZG9iago1IDAgb2JqCjw8L0xlbmd0aCAyND4+CnN0cmVhbQpxIDY0IDAgMCA2NCAwIDAgY20gL0kgRG8gUQplbmRzdHJlYW0KZW5kb2JqCnhyZWYKMCA2CjAwMDAwMDAwMDAgNjU1MzUgZiAKMDAwMDAwMDAwOSAwMDAwMCBuIAowMDAwMDAwMDU0IDAwMDAwIG4gCjAwMDAwMDAxMDUgMDAwMDAgbiAKMDAwMDAwMDIxNyAwMDAwMCBuIAowMDAwMDAwNjI2IDAwMDAwIG4gCnRyYWlsZXIKPDwvU2l6ZSA2L1Jvb3QgMSAwIFI+PgpzdGFydHhyZWYKNzAwCiUlRU9G'

test('a PDF with images the page cannot draw is recognized', async () => {
  assert.deepEqual(await undrawnFormats(atob(PDF)), ['JPEG 2000'])
  assert.deepEqual(await undrawnFormats('<</Filter[/FlateDecode/JBIG2Decode]>> <</Filter /CCITTFaxDecode>> /JBIG2Decode'),
    ['JBIG2', 'fax (CCITT)'])
  assert.deepEqual(await undrawnFormats('<</Filter/DCTDecode>> /JPXDecoder JBIG2Decode'), [])
})

test('a filter name spelled with #XX escapes is recognized', async () => {
  assert.deepEqual(await undrawnFormats('<</Filter/JPX#44ecode/Length 9>>'), ['JPEG 2000'])
  assert.deepEqual(await undrawnFormats('<</Filter[/#4a#42#49#47#32#44#65#63#6F#64#65]>> /CCITTFax#44ecode'),
    ['JBIG2', 'fax (CCITT)'])
  assert.deepEqual(await undrawnFormats('/JPXDecode#41 /JPX#4Gecode /JPX#2344ecode /constructor'), [])
})

test('the short filter names pdf.js accepts are recognized, but only as a filter', async () => {
  assert.deepEqual(await undrawnFormats('BI /W 8 /H 8 /F /CCF /DP <</K -1>> ID x EI'), ['fax (CCITT)'])
  assert.deepEqual(await undrawnFormats('<</Filter[/A85 /CCF]>> <</#46/JP#58>>'), ['JPEG 2000', 'fax (CCITT)'])
  assert.deepEqual(await undrawnFormats('/CCF 12 Tf /ColorSpace/JPX /Filter[/Fl]/Name/CCF /Filter/CCFX'), [])
})

test('an inline image inside compressed page content is found', async () => {
  const page = (text, dict = '', length = n => n) => {
    const data = deflateSync(Buffer.from(text, 'latin1')).toString('latin1')
    return `4 0 obj\n<</Filter/FlateDecode/Length ${length(data.length)}${dict}>>\nstream\r\n${data}\nendstream\nendobj\n`
  }
  const fax = 'q BI /W 8 /H 8 /F/CCF ID x EI Q'
  assert.deepEqual(await undrawnFormats(page('0 0 9 9 re f') + page(fax)), ['fax (CCITT)'])
  assert.deepEqual(await undrawnFormats(page(fax, '', () => '9 0 R')), ['fax (CCITT)'])
  // The pixels of an image are not page content, and a damaged stream is skipped.
  assert.deepEqual(await undrawnFormats(page(fax, '/Subtype/Image')), [])
  assert.deepEqual(await undrawnFormats('4 0 obj <</Filter/FlateDecode>> stream\nbroken\nendstream' + page(fax)), ['fax (CCITT)'])
  assert.deepEqual(await undrawnFormats('4 0 obj <</Filter/FlateDecode>> stream\nnever ends'), [])
})

test('the note names the formats and offers the original', () => {
  assert.equal(undrawnNote([], '/x.pdf'), null)
  assert.equal(undrawnNote(undefined, '/x.pdf'), null)
  const open = undrawnNote(['JBIG2', 'JPEG 2000'], '/x.pdf')
  assert.equal(open.action, 'open')
  assert.equal(open.target, '/x.pdf')
  assert.match(open.message, /JBIG2 and JPEG 2000/)
  assert.equal(undrawnNote(['JBIG2'], null).action, 'copy')
})

// Plugin catalog rule 17.
test('the built page holds no compiled code', async () => {
  const built = await readFile(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
  assert.deepEqual(compiledFindings(built), [])
  assert.match(built, /useWasm: false/)
})

test('compiled code written as base64 is found', async () => {
  const wasm = await readFile(new URL('../node_modules/pdfjs-dist/wasm/jbig2.wasm', import.meta.url))
  assert.equal(compiledFindings(`x\nvar a = "${wasm.toString('base64')}"`)[0].line, 2)
  assert.equal(compiledFindings(`"${Buffer.concat([Buffer.from('7f454c46', 'hex'), Buffer.alloc(300)]).toString('base64')}"`).length, 1)
  assert.deepEqual(compiledFindings(`"${Buffer.alloc(300, 'text').toString('base64')}"`), [])
})
