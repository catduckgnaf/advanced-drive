import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import {
  APPEARANCES, CONTRAST, contrast, paletteStyle, parseColor, readable, recolor, stepSize, viewerPalette, viewerPatch,
  viewerPreferences
} from '../desktop/appearance.mjs'

// The cyberpunk theme that made a Word file hard to read, and a hostile one whose text matches its background.
const neon = { colors: { background: '#0b0d17', foreground: '#e8eaf6', mutedForeground: '#8b91a8', primary: '#ff2bd6', border: '#34304f' } }
const unreadable = { colors: { background: 'rgba(255, 0, 255, 0.4)', foreground: '#ff66ff', mutedForeground: '#ff66ff', primary: '#ff66ff', border: '#ff66ff' } }

test('preferences default to today and reject anything else', () => {
  assert.deepEqual(viewerPreferences(), { appearance: 'theme', font: 100, list: 100 })
  assert.deepEqual(viewerPreferences({ viewer_appearance: 'neon', viewer_font_size: '150', list_font_size: 5000 }),
    { appearance: 'theme', font: 100, list: 100 })
  assert.deepEqual(viewerPreferences({ viewer_appearance: 'dark', viewer_font_size: 150, list_font_size: 125 }),
    { appearance: 'dark', font: 150, list: 125 })
  assert.deepEqual(viewerPatch('appearance', 'light'), { viewer_appearance: 'light' })
  assert.deepEqual(viewerPatch('font', '150'), { viewer_font_size: 150 })
  assert.deepEqual(viewerPatch('list', '125'), { list_font_size: 125 })
  assert.throws(() => viewerPatch('font', '151'))
  assert.equal(stepSize(100, 1), 110)
  assert.equal(stepSize(100, -1), 90)
  assert.equal(stepSize(300, 1), 300)
  assert.equal(stepSize(50, -1), 50)
})

test('light, dark and Hermes default colors never depend on the active theme', () => {
  for (const appearance of ['light', 'dark', 'default']) {
    for (const mode of ['light', 'dark']) {
      assert.deepEqual(viewerPalette(appearance, neon, mode), viewerPalette(appearance, unreadable, mode))
      assert.doesNotMatch(JSON.stringify(Object.values(paletteStyle(viewerPalette(appearance, neon, mode)))), /var\(/)
    }
  }
  assert.equal(viewerPalette('light', neon, 'dark').bg, '#ffffff')
  assert.equal(viewerPalette('default', neon, 'dark').bg, '#0d1117')
  assert.equal(viewerPalette('default', neon, 'light').bg, '#ffffff')
  assert.equal(viewerPalette('theme', neon, 'dark').bg, '#0b0d17')
})

test('every appearance has an opaque page and readable text, whatever the theme', () => {
  for (const [appearance] of APPEARANCES) {
    for (const theme of [neon, unreadable, undefined]) {
      for (const mode of ['light', 'dark']) {
        const style = paletteStyle(viewerPalette(appearance, theme, mode))
        const page = style['--adr-page']
        assert.match(page, /^#[0-9a-f]{6}$/)
        assert.equal(style.backgroundColor, page)
        for (const name of ['--adr-ink', '--ui-text-primary', '--ui-text-tertiary', '--ui-accent', '--ui-destructive'])
          for (const surface of [page, style['--ui-bg-secondary']])
            assert.ok(contrast(style[name], surface) >= CONTRAST, `${appearance}/${mode} ${name} ${style[name]} on ${surface}`)
      }
    }
  }
})

test('colors parse as the browser writes them', () => {
  assert.deepEqual(parseColor('rgb(1, 2, 3)'), [1, 2, 3, 1])
  assert.deepEqual(parseColor('rgba(0, 0, 0, 0)'), [0, 0, 0, 0])
  assert.deepEqual(parseColor('color(srgb 1 0 0 / 0.5)'), [255, 0, 0, 0.5])
  assert.equal(parseColor('var(--x)'), null)
  const red = parseColor(readable('#800000', '#1e1e1e'))
  assert.ok(red[0] > red[1] && red[0] > red[2], 'dark red stays red')
})

/** Just enough DOM for recolor: elements with inline styles whose text color and size are inherited. */
function page(spec) {
  const all = []
  const build = ([style, children = []], parent) => {
    const el = { tagName: 'SPAN', parentElement: parent, style: { color: '', backgroundColor: '', borderTopColor: '', borderRightColor: '', borderBottomColor: '', borderLeftColor: '', ...style } }
    all.push(el)
    for (const child of children) build(child, el)
    return el
  }
  build(spec, null)
  const computed = el => {
    let color = 'rgb(0, 0, 0)'
    for (let at = el; at; at = at.parentElement) if (at.style.color) { color = at.style.color; break }
    return { ...el.style, color, backgroundColor: el.style.backgroundColor || 'rgba(0, 0, 0, 0)',
      borderTopWidth: el.style.borderTopColor ? '1px' : '0px', borderRightWidth: '0px', borderBottomWidth: '0px', borderLeftWidth: '0px' }
  }
  return { container: { querySelectorAll: () => all }, all, computed }
}

test('a dark page keeps black, colored, shaded and highlighted Word text readable, and Light undoes it', () => {
  const dark = viewerPalette('dark', neon, 'dark')
  const doc = page([{}, [
    [{ color: '#000000' }],
    [{ color: '#c00000' }],
    [{ color: '#1f3864' }],
    [{ backgroundColor: '#d9e2f3' }, [[{}], [{ color: '#c00000' }]]],
    [{ backgroundColor: 'rgb(255, 255, 0)' }, [[{}]]],
    [{ borderTopColor: '#000000' }],
  ]])
  const before = doc.all.map(el => ({ ...el.style }))
  recolor(doc.container, dark, doc.computed)
  for (const el of doc.all) {
    let back = dark.bg
    for (let at = el; at; at = at.parentElement) if (at.style.backgroundColor) { back = at.style.backgroundColor; break }
    const ink = doc.computed(el).color
    assert.ok(contrast(ink, back) >= CONTRAST, `${ink} on ${back}`)
  }
  const [, black, red, , shade, , , highlight, , line] = doc.all
  assert.equal(black.style.color, dark.fg)
  assert.ok(parseColor(red.style.color)[0] > parseColor(red.style.color)[2], 'red stays red')
  assert.ok(contrast(shade.style.backgroundColor, dark.bg) < 3, 'table shading is turned down')
  const yellow = parseColor(highlight.style.backgroundColor)
  assert.ok(yellow[0] > yellow[2] * 1.3, 'the highlight stays yellow')
  assert.ok(contrast(line.style.borderTopColor, dark.bg) >= 1.5)
  // Recoloring twice starts from the file's colors again; no palette restores them.
  recolor(doc.container, dark, doc.computed)
  recolor(doc.container, null, doc.computed)
  assert.deepEqual(doc.all.map(el => ({ ...el.style })), before)
})

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')

test('unknown size shows nothing, never 0', () => {
  const body = src.slice(src.indexOf('function fmtSize('), src.indexOf('function fmtTime(')) +
    src.slice(src.indexOf('const sizeLabel ='), src.indexOf('/** The viewer\'s colors, from'))
  const sizeLabel = new Function(`${body}; return sizeLabel`)()
  for (const unknown of [undefined, null, NaN, -1, '12']) assert.equal(sizeLabel(unknown), '')
  assert.equal(sizeLabel(0), '0 B')
  assert.equal(sizeLabel(2048), '2 KB')
})

test('the viewer header and selection bar show the size, and Word keeps embedded HTML off', () => {
  assert.match(src, /known && jsx\('span', \{ className: 'adr-size'/)
  assert.match(src, /selSize && jsx\('span', \{ className: 'adr-size'/)
  assert.match(src, /renderAltChunks: false/)
  assert.match(src, /secureLinks\(staging/)
})

test('a narrow pane keeps Size and drops Modified: the rule comes after the row rules it overrides', () => {
  const rule = src.indexOf('@container (max-width:30em)')
  assert.ok(rule > src.indexOf('.adr-row{display:grid'))
  assert.match(src, /@container \(max-width:30em\)\{[^\n]*\.adr-row>:nth-child\(4\)\{display:none\}\}/)
})
