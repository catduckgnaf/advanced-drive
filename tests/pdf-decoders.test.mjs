import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createCanvas } from '@napi-rs/canvas'
import { getDocument } from 'pdfjs-dist/legacy/build/pdf.mjs'
import * as pdfWorker from 'pdfjs-dist/legacy/build/pdf.worker.mjs'
import { decoderFactory } from '../desktop/pdfdecoders.mjs'

globalThis.pdfjsWorker = pdfWorker

// One 64x64 page holding a red JPEG 2000 image, as a scanner would write it.
const PDF = 'JVBERi0xLjUKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFI+PgplbmRvYmoKMiAwIG9iago8PC9UeXBlL1BhZ2VzL0tpZHNbMyAwIFJdL0NvdW50IDE+PgplbmRvYmoKMyAwIG9iago8PC9UeXBlL1BhZ2UvUGFyZW50IDIgMCBSL01lZGlhQm94WzAgMCA2NCA2NF0vUmVzb3VyY2VzPDwvWE9iamVjdDw8L0kgNCAwIFI+Pj4+L0NvbnRlbnRzIDUgMCBSPj4KZW5kb2JqCjQgMCBvYmoKPDwvVHlwZS9YT2JqZWN0L1N1YnR5cGUvSW1hZ2UvV2lkdGggNjQvSGVpZ2h0IDY0L0NvbG9yU3BhY2UvRGV2aWNlUkdCL0JpdHNQZXJDb21wb25lbnQgOC9GaWx0ZXIvSlBYRGVjb2RlL0xlbmd0aCAyNTc+PgpzdHJlYW0KAAAADGpQICANCocKAAAAFGZ0eXBqcDIgAAAAAGpwMiAAAAAtanAyaAAAABZpaGRyAAAAQAAAAEAAAwcHAAAAAAAPY29scgEAAAAAABAAAAC0anAyY/9P/1EALwAAAAAAQAAAAEAAAAAAAAAAAAAAAEAAAABAAAAAAAAAAAAAAwcBAQcBAQcBAf9SAAwAAAABAAUEBAAB/1wAE0BASEhQSEhQSEhQSEhQSEhQ/2QAJQABQ3JlYXRlZCBieSBPcGVuSlBFRyB2ZXJzaW9uIDIuNS40/5AACgAAAAAALQAB/5PPtAwByr/fgBAIkN+AEAiQgICAgICAgICAgICAgICA/9kKZW5kc3RyZWFtCmVuZG9iago1IDAgb2JqCjw8L0xlbmd0aCAyND4+CnN0cmVhbQpxIDY0IDAgMCA2NCAwIDAgY20gL0kgRG8gUQplbmRzdHJlYW0KZW5kb2JqCnhyZWYKMCA2CjAwMDAwMDAwMDAgNjU1MzUgZiAKMDAwMDAwMDAwOSAwMDAwMCBuIAowMDAwMDAwMDU0IDAwMDAwIG4gCjAwMDAwMDAxMDUgMDAwMDAgbiAKMDAwMDAwMDIxNyAwMDAwMCBuIAowMDAwMDAwNjI2IDAwMDAwIG4gCnRyYWlsZXIKPDwvU2l6ZSA2L1Jvb3QgMSAwIFI+PgpzdGFydHhyZWYKNzAwCiUlRU9G'

test('a JPEG 2000 page is drawn with the bundled decoder', async () => {
  const wasm = await readFile(new URL('../node_modules/pdfjs-dist/wasm/openjpeg.wasm', import.meta.url))
  const task = getDocument({ data: new Uint8Array(Buffer.from(PDF, 'base64')),
    BinaryDataFactory: decoderFactory({ 'openjpeg.wasm': new Uint8Array(wasm) }) })
  const page = await (await task.promise).getPage(1)
  const canvas = createCanvas(64, 64)
  await page.render({ canvas, canvasContext: canvas.getContext('2d'), viewport: page.getViewport({ scale: 1 }) }).promise
  assert.deepEqual(Array.from(canvas.getContext('2d').getImageData(32, 32, 1, 1).data), [255, 0, 0, 255])
  await task.destroy()
})

test('the built page hands pdf.js both decoders from memory', async () => {
  const built = await readFile(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
  assert.match(built, /"openjpeg\.wasm": openjpeg/)
  assert.match(built, /"jbig2\.wasm": jbig2/)
  assert.match(built, /BinaryDataFactory: PDF_DECODERS/)
})
