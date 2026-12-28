// The real PdfPreview source on the pinned pdf.js (its Node build) and a real canvas: no stub stands in for the
// library, so a teardown call that pdf.js does not have fails here as it does in Desktop.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createCanvas } from '@napi-rs/canvas'
import { getDocument } from 'pdfjs-dist/legacy/build/pdf.mjs'
import * as pdfWorker from 'pdfjs-dist/legacy/build/pdf.worker.mjs'
import { undrawnFormats, undrawnNote } from '../desktop/pdfimages.mjs'
import { pdfSession } from '../desktop/pdfsession.mjs'

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const component = src.slice(src.indexOf('function PdfPreview('), src.indexOf('/** A text file: shown as it is'))

/** A small valid PDF with `pages` pages, each with a filled rectangle. */
function makePdf(pages) {
  const objects = ['<< /Type /Catalog /Pages 2 0 R >>',
    `<< /Type /Pages /Count ${pages} /Kids [${Array.from({ length: pages }, (_, i) => `${3 + i * 2} 0 R`).join(' ')}] >>`]
  for (let i = 0; i < pages; i++) {
    const draw = '0 0 0 rg 10 10 50 50 re f'
    objects.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents ${4 + i * 2} 0 R >>`,
      `<< /Length ${draw.length} >>\nstream\n${draw}\nendstream`)
  }
  let out = '%PDF-1.4\n'
  const offsets = objects.map((body, i) => {
    const at = out.length
    out += `${i + 1} 0 obj\n${body}\nendobj\n`
    return at
  })
  const xref = out.length
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n` +
    offsets.map(o => `${String(o).padStart(10, '0')} 00000 n \n`).join('') +
    `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`
  return Buffer.from(out, 'latin1').toString('base64')
}

const tick = () => new Promise(resolve => setImmediate(resolve))
async function until(check, what) {
  const end = Date.now() + 10000
  while (!check()) {
    assert.ok(Date.now() < end, `timed out waiting for ${what}`)
    await tick()
  }
}

/** Mount the component with a tiny hook host. `open` renders a file (running the previous cleanup first, as React
 *  does when the file changes); `close` runs the cleanup. */
function mount({ rest, pages = 3 } = {}) {
  let slots = [], cursor = 0, effects = [], cleanups = [], deps = [], queued = false, shown = null, zoom = 100
  const useState = initial => {
    const i = cursor++
    if (!(i in slots)) slots[i] = initial
    return [slots[i], value => {
      const next = typeof value === 'function' ? value(slots[i]) : value
      if (next === slots[i]) return
      slots[i] = next
      // Render again soon, as React does, so an effect that depends on this state runs.
      if (shown !== null && !queued) {
        queued = true
        queueMicrotask(() => { queued = false; if (shown !== null) render() })
      }
    }]
  }
  const useRef = initial => useState({ current: initial })[0]
  const useMemo = fn => useState(fn())[0]
  const useEffect = (fn, next) => {
    const i = effects.length
    effects.push({ fn, changed: !deps[i] || !next || next.some((d, n) => d !== deps[i][n]), next })
  }
  const canvases = []
  const box = { clientWidth: 400, children: [], replaceChildren() { this.children = [] }, append(c) { this.children.push(c) } }
  const document = { createElement: () => {
    const canvas = createCanvas(1, 1)
    canvas.style = {}
    canvas.setAttribute = () => {}
    canvases.push(canvas)
    return canvas
  } }
  const unwrap = x => x
  const calls = []
  const ctx = { rest: rest || (async path => { calls.push(path); return { content: makePdf(pages) } }) }
  const jsx = (type, props) => ({ type, props })
  const create = new Function('useState', 'useRef', 'useMemo', 'useEffect', 'jsx', 'jsxs', 'Pane', 'Button', 'actions', 'toLocal',
    'pdfFallback', 'unwrap', 'query', 'getPdf', 'pdfWorker', 'pdfSession', 'document', 'window', 'MAX_PDF_PAGES', 'PDF_PIXELS',
    'undrawnFormats', 'undrawnNote', 'SLOW_MS',
    `${component}\nreturn PdfPreview`)
  const PdfPreview = create(useState, useRef, useMemo, useEffect, jsx, jsx, 'pane', 'button', () => ({}), () => null,
    () => null, unwrap, p => new URLSearchParams(p).toString(), getDocument, pdfWorker, pdfSession, document,
    { devicePixelRatio: 1 }, 60, 128e6, undrawnFormats, undrawnNote, 600000)
  const state = () => slots.find(s => s && typeof s === 'object' && 'loading' in s)
  const render = () => {
    cursor = 0; effects = []
    PdfPreview({ ctx, item: { root: 'd', rel: shown, name: shown }, drive: {}, nav: {}, onClose() {},
      view: { pdfZoom: zoom } })
    // The pages box is the component's first ref.
    slots.find(s => s && typeof s === 'object' && 'current' in s && (s.current === null || s.current === box)).current = box
    effects.forEach((e, i) => {
      if (!e.changed) return
      cleanups[i]?.()
      cleanups[i] = e.fn()
      deps[i] = e.next
    })
  }
  const open = rel => { shown = rel; render() }
  const setZoom = value => { zoom = value; render() }
  const close = () => { shown = null; cleanups.forEach(c => c?.()); cleanups = []; deps = [] }
  return { open, close, setZoom, state, box, canvases, calls }
}

/** pdf.js rejects late and off the call stack; anything unhandled fails the test. */
async function settled(fn) {
  const loose = []
  const catcher = e => loose.push(e)
  process.on('unhandledRejection', catcher)
  try {
    await fn()
    await new Promise(resolve => setTimeout(resolve, 200))
  } finally {
    process.off('unhandledRejection', catcher)
  }
  assert.deepEqual(loose, [])
}

test('opening a PDF draws its pages and closing it does not throw', () => settled(async () => {
  const view = mount()
  view.open('a.pdf')
  await until(() => view.state().loading === false, 'the pages')
  assert.equal(view.state().error, undefined)
  assert.equal(view.box.children.length, 3)
  assert.doesNotThrow(view.close)
}))

test('switching files tears the first one down and draws the second', () => settled(async () => {
  const view = mount()
  view.open('a.pdf')
  await until(() => view.state().loading === false, 'the first file')
  assert.doesNotThrow(() => view.open('b.pdf'))
  await until(() => view.state().loading === false && view.calls.length === 2, 'the second file')
  assert.equal(view.state().error, undefined)
  assert.equal(view.box.children.length, 3)
  view.close()
}))

test('zooming draws the open file again without fetching it, even mid-draw', () => settled(async () => {
  const view = mount()
  view.open('a.pdf')
  await until(() => view.state().loading === false, 'the pages')
  const width = view.box.children[0].width
  view.setZoom(150)
  view.setZoom(200)
  await until(() => view.box.children.length === 3 && view.box.children[0].width > width * 1.9, 'the zoomed pages')
  await new Promise(resolve => setTimeout(resolve, 100))
  assert.equal(view.state().error, undefined)
  assert.equal(view.box.children.length, 3)
  assert.equal(view.calls.length, 1)
  view.close()
}))

test('closing before the backend answers draws nothing', () => settled(async () => {
  let answer
  const view = mount({ rest: () => new Promise(resolve => { answer = resolve }) })
  view.open('a.pdf')
  assert.doesNotThrow(view.close)
  answer({ content: makePdf(1) })
  await tick()
  assert.equal(view.canvases.length, 0)
  assert.equal(view.state().loading, true)
}))

test('closing while pdf.js is loading or drawing does not throw', () => settled(async () => {
  // Every point between the answer arriving and the last page: each step closes one turn later than the one before.
  for (let turns = 0; turns < 40; turns++) {
    const view = mount({ pages: 4 })
    view.open('a.pdf')
    for (let i = 0; i < turns; i++) await tick()
    assert.doesNotThrow(view.close, `closing after ${turns} turns`)
  }
}))

test('a session cancels an unfinished page render and ignores a second close', () => settled(async () => {
  globalThis.pdfjsWorker = pdfWorker
  const session = pdfSession(getDocument, { data: new Uint8Array(Buffer.from(makePdf(1), 'base64')) })
  const doc = await session.document
  const page = await doc.getPage(1)
  const viewport = page.getViewport({ scale: 4 })
  const canvas = createCanvas(viewport.width, viewport.height)
  const drawing = session.draw(page, { canvasContext: canvas.getContext('2d'), canvas, viewport })
  session.close()
  await assert.rejects(drawing, { name: 'RenderingCancelledException' })
  assert.doesNotThrow(() => session.close())
  assert.equal(await session.draw(page, {}), false)
}))
