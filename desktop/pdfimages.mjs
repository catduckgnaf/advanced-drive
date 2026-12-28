// pdf.js draws JPEG 2000, JBIG2 and fax (CCITT) images only with compiled WebAssembly decoders. A listed plugin may
// not ship compiled code (Nous plugin catalog rule 17), so this page has none and those images stay blank. This
// finds them, so the viewer can say so instead of showing an empty page.

const FORMATS = new Map([['JPXDecode', 'JPEG 2000'], ['JBIG2Decode', 'JBIG2'], ['CCITTFaxDecode', 'fax (CCITT)']])

// A whole PDF name as long as a filter name above can be: 9 characters plain, 14 characters written as #XX.
const NAME = /\/([^\0\t\n\f\r ()<>[\]{}/%]{9,42})(?![^\0\t\n\f\r ()<>[\]{}/%])/g

/** The image formats named in a PDF (its bytes as a binary string) that this page cannot draw. An image's
 *  dictionary is never inside a compressed object stream, so its filter name is readable in the file itself. */
export function undrawnFormats(binary) {
  const found = new Set()
  for (const [, raw] of binary.matchAll(NAME)) {
    // Any character of a name may be written as # and two hex digits.
    const name = raw.replace(/#([0-9A-Fa-f]{2})/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)))
    if (FORMATS.has(name)) found.add(FORMATS.get(name))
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
