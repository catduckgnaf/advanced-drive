import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { localOnly, safeCss, secureStyles } from '../desktop/docsafe.mjs'
import { noteLink } from '../desktop/doclinks.mjs'

test('only values that stay inside the file are kept', () => {
  for (const ok of ['red', "'Times New Roman'", 'url("blob:app/1-2")', 'url(data:font/ttf;base64,AA==)', 'url(#clip)',
    '"counter(a, decimal)."']) assert.equal(localOnly(ok), true, ok)
  for (const bad of ['url(https://example.com/a)', 'URL( "//example.com/a" )', 'u\\72l(https://example.com/a)',
    '\\75 rl(x.png)', 'image-set("https://example.com/a" 1x)', 'url(data:a), url(https://example.com/b)',
    "url('file:///etc/passwd')"]) assert.equal(localOnly(bad), false, bad)
})

test('a rebuilt stylesheet is scoped to the document and drops other at-rules', () => {
  class CSSStyleRule { constructor(selectorText, cssText) { Object.assign(this, { selectorText, style: Object.assign([], { cssText }) }) } }
  class CSSImportRule {}
  class Sheet {
    replaceSync() { this.cssRules = [new CSSImportRule(), new CSSStyleRule(':root', 'counter-reset: a 0;')] }
  }
  const out = safeCss('ignored', '.adr-doc', Sheet)
  assert.match(out, /@scope \(\.adr-doc\) \{\n:scope \{ counter-reset: a 0; \}/)
  assert.doesNotMatch(out, /import/)
})

test('a font a Word file declares is renamed, so it cannot replace a font outside the preview', () => {
  class Style {
    constructor(props) { this.props = new Map(Object.entries(props)); this.sync() }
    sync() { Object.keys(this).forEach(k => /^\d+$/.test(k) && delete this[k]); [...this.props.keys()].forEach((k, i) => { this[i] = k }); this.length = this.props.size }
    getPropertyValue(k) { return this.props.get(k) ?? '' }
    getPropertyPriority() { return '' }
    setProperty(k, v) { this.props.set(k, v); this.sync() }
    removeProperty(k) { this.props.delete(k); this.sync() }
    get cssText() { return [...this.props].map(([k, v]) => `${k}: ${v};`).join(' ') }
  }
  class CSSFontFaceRule { constructor(props) { this.style = new Style(props) } }
  class CSSStyleRule { constructor(selectorText, props) { this.selectorText = selectorText; this.style = new Style(props) } }
  const rules = {
    fonts: () => [new CSSFontFaceRule({ 'font-family': '"Segoe UI"', src: 'url("blob:app/1")' })],
    styles: () => [new CSSStyleRule('.docx', { '--docx-minorHAnsi-font': 'Segoe UI' }),
      new CSSStyleRule('p', { 'font-family': 'var(--docx-minorHAnsi-font), "segoe ui", serif' })]
  }
  class Sheet { replaceSync(text) { this.cssRules = rules[text]() } }
  const inline = new Style({ 'font-family': '"Segoe UI"' })
  const sheets = [{ textContent: 'styles' }, { textContent: 'fonts' }]
  const span = { localName: 'span', attributes: [{ name: 'style', value: 'x' }], style: inline }
  secureStyles({ querySelectorAll: q => (q === 'style' ? sheets : [span]) }, '.adr-doc', Sheet)
  const [styles, fonts] = sheets.map(s => s.textContent)
  const alias = /@font-face \{ font-family: "(adr-font-\d+-0)"; src: url\("blob:app\/1"\);/.exec(fonts)?.[1]
  assert.ok(alias, fonts)
  assert.ok(styles.includes(`--docx-minorHAnsi-font: "${alias}", Segoe UI;`), styles)
  assert.ok(styles.includes(`font-family: var(--docx-minorHAnsi-font), "${alias}", "segoe ui", serif;`), styles)
  assert.equal(inline.getPropertyValue('font-family'), `"${alias}", "Segoe UI"`)
})

test('a rendered Word file is cleaned before it is attached to the page', async () => {
  const built = await readFile(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
  assert.match(built, /\.adr-doc\{[^}]*contain:paint/)
  assert.match(built, /secureStyles\(staging, "\.adr-doc"\);[\s\S]{0,600}?target\.replaceChildren\(\.\.\.staging\.childNodes\)/)
})

test('a note link opens web and email links, copies Obsidian links and ignores the rest', () => {
  assert.equal(noteLink('https://example.com/a'), 'open')
  assert.equal(noteLink('mailto:a@example.com'), 'open')
  assert.equal(noteLink('obsidian://open?vault=v&file=a'), 'copy')
  for (const bad of ['C:/Windows/System32/calc.exe', 'file:///etc/passwd', '/usr/bin/true', 'javascript:alert(1)', '']) {
    assert.equal(noteLink(bad), null, bad)
  }
})

test('a source list is dropped whole, so a local first candidate cannot carry a remote one', () => {
  const removed = []
  const img = {
    localName: 'img',
    attributes: [{ name: 'srcset', value: 'data:image/png;base64,AA== 1x, https://example.com/x 2x' },
      { name: 'imagesrcset', value: 'blob:app/1 1x, //example.com/y 2x' }, { name: 'src', value: 'blob:app/1' }],
    removeAttribute: name => removed.push(name)
  }
  secureStyles({ querySelectorAll: q => (q === 'style' ? [] : [img]) }, '.adr-doc')
  assert.deepEqual(removed, ['srcset', 'imagesrcset'])
})
