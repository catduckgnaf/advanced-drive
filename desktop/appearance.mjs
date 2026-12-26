// How the viewer looks: its colors and text size. Pure helpers, free of React and the Hermes SDK.
// Light, Dark and the Hermes default colors are fixed here and never read the active theme. "Match Hermes theme"
// takes the painted theme's colors, made opaque and readable.

export const APPEARANCES = [
  ['theme', 'Match Hermes theme'], ['light', 'Light'], ['dark', 'Dark'], ['default', 'Hermes default colors']
]
export const FONT_SIZES = [50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200, 250, 300]
export const LIST_SIZES = [80, 90, 100, 110, 125, 150, 175, 200]
/** WCAG AA for body text. */
export const CONTRAST = 4.5

const LIGHT = { bg: '#ffffff', fg: '#000000', muted: '#555555', accent: '#0b57d0', stroke: '#c9c9c9', dark: false }
const DARK = { bg: '#1e1e1e', fg: '#e6e6e6', muted: '#a8a8a8', accent: '#8ab4f8', stroke: '#4a4a4a', dark: true }
// The Hermes "Nous" theme's colors. The plugin SDK only exposes the painted theme, so these are kept here.
const DEFAULT_LIGHT = { bg: '#ffffff', fg: '#1f2328', muted: '#656d76', accent: '#0053fd', stroke: '#d0d7de', dark: false }
const DEFAULT_DARK = { bg: '#0d1117', fg: '#e6edf3', muted: '#7d8590', accent: '#4a84fe', stroke: '#30363d', dark: true }

export function viewerPreferences(settings = {}) {
  const size = (value, sizes) => (Number.isInteger(value) && value >= sizes[0] && value <= sizes[sizes.length - 1] ? value : 100)
  return {
    appearance: APPEARANCES.some(([k]) => k === settings.viewer_appearance) ? settings.viewer_appearance : 'theme',
    font: size(settings.viewer_font_size, FONT_SIZES),
    list: size(settings.list_font_size, LIST_SIZES)
  }
}

export function viewerPatch(key, value) {
  if (key === 'appearance' && APPEARANCES.some(([k]) => k === value)) return { viewer_appearance: value }
  if (key === 'font' && FONT_SIZES.includes(Number(value))) return { viewer_font_size: Number(value) }
  if (key === 'list' && LIST_SIZES.includes(Number(value))) return { list_font_size: Number(value) }
  throw new Error('Invalid viewer preference')
}

/** The next size up (`by` = 1) or down (-1) from `size`; the ends hold. */
export function stepSize(size, by) {
  if (by > 0) return FONT_SIZES.find(s => s > size) ?? FONT_SIZES[FONT_SIZES.length - 1]
  return [...FONT_SIZES].reverse().find(s => s < size) ?? FONT_SIZES[0]
}

// --------------------------------------------------------------------------- color

/** [r, g, b, alpha] from #hex, rgb(), rgba() or color(srgb ...); null for anything else. */
export function parseColor(text) {
  const s = String(text ?? '').trim().toLowerCase()
  if (s === 'transparent') return [0, 0, 0, 0]
  let m = /^#([0-9a-f]{3,8})$/.exec(s)
  if (m) {
    let h = m[1]
    if (h.length === 3 || h.length === 4) h = [...h].map(c => c + c).join('')
    if (h.length !== 6 && h.length !== 8) return null
    const n = i => parseInt(h.slice(i, i + 2), 16)
    return [n(0), n(2), n(4), h.length === 8 ? n(6) / 255 : 1]
  }
  m = /^(rgba?|color)\((.*)\)$/.exec(s)
  if (!m) return null
  let parts = m[2].split(/[\s,/]+/).filter(Boolean)
  let scale = 1
  if (m[1] === 'color') {
    if (parts[0] !== 'srgb') return null
    parts = parts.slice(1)
    scale = 255
  }
  if (parts.length < 3) return null
  const out = parts.slice(0, 3).map(p => (p.endsWith('%') ? parseFloat(p) * 2.55 : parseFloat(p) * scale))
  const a = parts[3] === undefined ? 1 : parts[3].endsWith('%') ? parseFloat(parts[3]) / 100 : parseFloat(parts[3])
  return [...out, a].every(Number.isFinite) ? [...out, a] : null
}

const hex = c => `#${c.slice(0, 3).map(v => Math.round(Math.min(255, Math.max(0, v))).toString(16).padStart(2, '0')).join('')}`

/** `top` over the opaque `under`. */
function over(top, under) {
  const a = top[3]
  return [0, 1, 2].map(i => top[i] * a + under[i] * (1 - a)).concat(1)
}

const mix = (a, b, t) => [0, 1, 2].map(i => a[i] + (b[i] - a[i]) * t).concat(1)

function luminance(c) {
  const [r, g, b] = c.slice(0, 3).map(v => {
    const x = v / 255
    return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

export function contrast(a, b) {
  const [x, y] = [luminance(parseColor(a) || a), luminance(parseColor(b) || b)].sort((p, q) => q - p)
  return (x + 0.05) / (y + 0.05)
}

const WHITE = [255, 255, 255, 1]
const BLACK = [0, 0, 0, 1]

/** `color` as it is when it reads on the opaque `bg`; otherwise moved toward white or black, whichever can get
 *  further from `bg`, just far enough. Hue survives, so red text stays reddish. */
export function readable(color, bg, ratio = CONTRAST) {
  const back = parseColor(bg)
  const ink = over(parseColor(color) || BLACK, back)
  if (contrast(ink, back) >= ratio) return hex(ink)
  const end = contrast(WHITE, back) > contrast(BLACK, back) ? WHITE : BLACK
  let low = 0
  let high = 1
  for (let i = 0; i < 12; i++) {
    const t = (low + high) / 2
    // Measure the rounded color that will actually be written.
    if (contrast(hex(mix(ink, end, t)), back) >= ratio) high = t
    else low = t
  }
  return hex(mix(ink, end, high))
}

const saturation = c => (Math.max(...c.slice(0, 3)) - Math.min(...c.slice(0, 3))) / 255

/** A light shading or highlight turned down for a dark page: the same hue, dark enough to carry light text. */
function dimmed(color, page) {
  let out = color
  for (let t = 0; luminance(out) > 0.09 && t <= 1; t += 0.05) out = mix(color, page, t)
  return out
}

// --------------------------------------------------------------------------- palettes

/** The viewer's colors for an appearance. `theme` is the painted Hermes theme, `mode` the user's light/dark pick. */
export function viewerPalette(appearance, theme, mode) {
  if (appearance === 'light') return LIGHT
  if (appearance === 'dark') return DARK
  const fallback = mode === 'dark' ? DEFAULT_DARK : DEFAULT_LIGHT
  let base = fallback
  const c = appearance === 'theme' ? theme?.colors : null
  const bg = parseColor(c?.background)
  if (bg) {
    const page = over(bg, parseColor(fallback.bg))
    const dark = contrast(page, WHITE) > contrast(page, BLACK)
    const family = dark ? DEFAULT_DARK : DEFAULT_LIGHT
    const pick = (value, other) => (parseColor(value) ? value : other)
    base = {
      bg: hex(page), dark, fg: pick(c.foreground, family.fg), muted: pick(c.mutedForeground, family.muted),
      accent: pick(c.primary, family.accent), stroke: hex(over(parseColor(pick(c.border, family.stroke)), page))
    }
  }
  const soft = hex(mix(parseColor(base.bg), parseColor(base.dark ? '#ffffff' : '#000000'), 0.05))
  // Muted text sits on the soft surface too, which is the harder of the two.
  const on = color => readable(readable(color, soft), base.bg)
  return { ...base, soft, fg: on(base.fg), muted: on(base.muted), accent: on(base.accent) }
}

/** CSS custom properties that repaint everything inside the viewer body, without the theme's variables. */
export function paletteStyle(p) {
  const soft = p.soft || hex(mix(parseColor(p.bg), parseColor(p.dark ? '#ffffff' : '#000000'), 0.05))
  const on = color => readable(readable(color, soft), p.bg)
  return {
    '--adr-page': p.bg, '--adr-ink': p.fg,
    '--ui-text-primary': p.fg, '--ui-text-secondary': on(p.muted), '--ui-text-tertiary': on(p.muted),
    '--ui-text-quaternary': on(p.muted), '--ui-bg-primary': p.bg, '--ui-bg-secondary': soft, '--ui-bg-tertiary': soft,
    '--ui-bg-elevated': soft, '--ui-stroke-primary': p.stroke, '--ui-stroke-secondary': p.stroke,
    '--ui-accent': on(p.accent), '--ui-success': on(p.dark ? '#56d364' : '#116329'),
    '--ui-destructive': on(p.dark ? '#ff7b72' : '#b3261e'), '--ui-warn': on(p.dark ? '#d29922' : '#8a5300'),
    backgroundColor: p.bg, color: p.fg, colorScheme: p.dark ? 'dark' : 'light'
  }
}

// --------------------------------------------------------------------------- Word documents

const SIDES = ['Top', 'Right', 'Bottom', 'Left']
const TOUCHED = ['color', 'backgroundColor', ...SIDES.map(s => `border${s}Color`)]

/** Make a rendered Word page readable in `palette`; `null` puts the file's own colors back. The container must be
 *  attached to the document, because styles are read as the browser computes them. */
export function recolor(container, palette, getStyle) {
  for (const [el, before] of container.adrOriginals || []) Object.assign(el.style, before)
  container.adrOriginals = []
  if (!palette) return
  const page = parseColor(palette.bg)
  const backgrounds = new Map()
  // Document order: a parent is settled before its children look through it for their background.
  for (const el of container.querySelectorAll('*')) {
    if (el.tagName === 'STYLE' || !el.style) continue
    const style = getStyle(el)
    const under = backgrounds.get(el.parentElement) || page
    const own = parseColor(style.backgroundColor)
    const change = {}
    let back = under
    if (own && own[3] > 0) {
      back = over(own, under)
      if (palette.dark && luminance(back) > 0.09) {
        back = dimmed(back, page)
        change.backgroundColor = hex(back)
      }
    }
    // Keep what was written, so children see exactly the surface they sit on.
    back = parseColor(hex(back))
    backgrounds.set(el, back)
    const ink = parseColor(style.color)
    if (ink && contrast(over(ink, back), back) < CONTRAST) {
      // Black and grey text takes the palette's ink; colored text keeps its hue.
      change.color = readable(saturation(ink) < 0.15 ? palette.fg : hex(ink), hex(back))
    }
    for (const side of SIDES) {
      if (!(parseFloat(style[`border${side}Width`]) > 0)) continue
      const line = parseColor(style[`border${side}Color`])
      if (line && line[3] > 0 && contrast(over(line, back), back) < 1.5) change[`border${side}Color`] = palette.stroke
    }
    if (Object.keys(change).length) {
      container.adrOriginals.push([el, Object.fromEntries(TOUCHED.map(k => [k, el.style[k]]))])
      Object.assign(el.style, change)
    }
  }
}
