// pdf.js decodes JBIG2 and JPEG 2000 images (most scans) with WebAssembly it fetches from a wasmUrl. This page
// has no such URL, so the two decoders are built into the bundle and handed over from memory. Without them those
// pages draw blank.

/** A pdf.js BinaryDataFactory that serves ``files`` (name to bytes) and nothing else. */
export function decoderFactory(files) {
  return class {
    async fetch({ kind, filename }) {
      const data = kind === 'wasmUrl' && Object.hasOwn(files, filename) ? files[filename] : null
      if (!data) throw new Error(`No bundled data for ${filename}`)
      return data.slice()   // pdf.js may take the buffer over
    }
  }
}
