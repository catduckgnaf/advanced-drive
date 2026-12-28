// pdf.js draws JPEG 2000, JBIG2 and fax (CCITT) images only with compiled WebAssembly decoders. A listed plugin may
// not ship compiled code (Nous plugin catalog rule 17), so this page has none and those images stay blank. This
// looks for them, so the viewer can say so. It is a hint, not a PDF parser: unusual, damaged or encrypted files can
// be missed.

const FORMATS = new Map([['JPXDecode', 'JPEG 2000'], ['JBIG2Decode', 'JBIG2'], ['CCITTFaxDecode', 'fax (CCITT)']])
// The short names pdf.js also takes. Anything in a PDF may be called this, so they count only as a filter's value.
const SHORT = new Map([['JPX', 'JPEG 2000'], ['CCF', 'fax (CCITT)']])
const FILTER_KEY = /\/F(?:ilter)?\s*(?:\[[^\]]*)?$/

// A whole PDF name as long as a filter name above can be: 3 characters plain, 14 characters written as #XX.
const NAME = /\/([^\0\t\n\f\r ()<>[\]{}/%]{3,42})(?![^\0\t\n\f\r ()<>[\]{}/%])/g

// Page content is inflated up to this many characters per file, so a crafted PDF cannot exhaust memory.
const MAX_INFLATED = 32 * 1024 * 1024
const MAX_DICT = 4096

// Any character of a name may be written as # and two hex digits.
const plain = text => text.replace(/#([0-9A-Fa-f]{2})/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)))

function scan(text, found) {
  for (const { 1: raw, index } of text.matchAll(NAME)) {
    const name = plain(raw)
    if (FORMATS.has(name)) found.add(FORMATS.get(name))
    else if (SHORT.has(name) && FILTER_KEY.test(plain(text.slice(Math.max(0, index - 80), index)))) found.add(SHORT.get(name))
  }
}

/** Inflate zlib data given as a binary string, up to `limit` characters. '' when it is damaged. */
async function inflate(data, limit) {
  const bytes = Uint8Array.from(data, c => c.charCodeAt(0))
  const reader = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate')).getReader()
  const decoder = new TextDecoder('latin1')
  let text = ''
  try {
    while (text.length < limit) {
      const { done, value } = await reader.read()
      if (done) break
      text += decoder.decode(value, { stream: true })
    }
  } catch { /* damaged: keep what was read */ }
  reader.cancel().catch(() => {})
  return text
}

/** The compressed streams that can be page content, as binary strings. */
function* contentStreams(binary) {
  // ISO 32000-1, 7.3.8.1: "stream" is followed by CRLF or LF, never by a CR alone.
  const START = /stream\r?\n/g
  for (let match; (match = START.exec(binary));) {
    const start = START.lastIndex
    const end = binary.indexOf('endstream', start)
    if (end < 0) return
    START.lastIndex = end + 'endstream'.length
    const before = binary.slice(Math.max(0, match.index - MAX_DICT), match.index)
    const dict = plain(before.slice(before.lastIndexOf('obj') + 3))
    if (!/\/Fl(?:ateDecode)?(?![A-Za-z0-9])/.test(dict)) continue
    // Pixels, font files (Length1), object and cross-reference streams hold no page content.
    if (/\/Subtype\s*\/Image|\/Length1|\/Type\s*\/(?:ObjStm|XRef)/.test(dict)) continue
    // Bytes after the zlib data are an error, so leave out the line end before "endstream".
    const length = Number(dict.match(/\/Length\s+(\d+)(?!\s+\d+\s+R|\d)/)?.[1])
    const exact = length > 0 && /^\s*$/.test(binary.slice(start + length, end)) && start + length <= end
    yield exact ? binary.slice(start, start + length) : binary.slice(start, end).replace(/\r?\n$|\r$/, '')
  }
}

/** The image formats in a PDF (its bytes as a binary string) that this page cannot draw. The dictionary of an image
 *  object is readable in the file itself; an inline image's sits in page content, which is usually compressed. */
export async function undrawnFormats(binary) {
  const found = new Set()
  scan(binary, found)
  let left = MAX_INFLATED
  for (const data of contentStreams(binary)) {
    if (left <= 0) break
    const text = await inflate(data, left)
    left -= text.length
    scan(text, found)
  }
  return [...found].sort()
}

/** The note above a drawn PDF that holds such images, or null. */
export function undrawnNote(formats, localPath) {
  if (!formats?.length) return null
  const why = `This PDF has ${formats.join(' and ')} images, which this preview cannot draw. Scanned pages may look blank.`
  return localPath
    ? { action: 'open', message: `${why} Open the original on this computer to see them.`, target: localPath }
    : { action: 'copy', message: `${why} This drive has no local path on this computer, so copy its path instead.` }
}
