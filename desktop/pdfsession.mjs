// One open PDF: pdf.js's loading task and the page being drawn, so closing the viewer can stop both.
// The document pdf.js resolves to has no destroy(); only the loading task does (pdfjs-dist 6).
// Nothing here throws on close: React runs it as an effect cleanup, where an error takes the whole page down.

/** Run a teardown call, swallowing what it throws or rejects with. */
function quietly(fn) {
  try { fn()?.catch?.(() => {}) } catch { /* closing anyway */ }
}

export function pdfSession(getDocument, params) {
  const task = getDocument(params)
  let render = null
  let closed = false
  const cancel = () => quietly(() => render?.cancel())
  return {
    document: task.promise,
    get closed() { return closed },
    /** Draw one page. false when the session closed before it could start. */
    async draw(page, options) {
      if (closed) return false
      const mine = page.render(options)
      render = mine
      try { await mine.promise } finally { if (render === mine) render = null }
      return true
    },
    cancel,
    close() {
      if (closed) return
      closed = true
      cancel()
      quietly(() => task.destroy())
    }
  }
}
