import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { localOnly, safeCss } from '../desktop/docsafe.mjs'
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

test('a rendered Word file is cleaned before it is attached to the page', async () => {
  const built = await readFile(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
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
