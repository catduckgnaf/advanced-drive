// A Word file is untrusted, and docx-preview copies values from it (font names, list text, shape styles) into
// stylesheets and style attributes as they are written. Before the rendered tree is attached to the page: every
// stylesheet is rebuilt from the rules the browser parses and confined to the document, and nothing that would
// load from anywhere but the file itself (data: and blob:) is kept.

const LOCAL_URL = /url\(\s*(?:"(?:data:|blob:|#)[^"]*"|'(?:data:|blob:|#)[^']*'|(?:data:|blob:|#)[^\s"')]*)\s*\)/gi
const LOADER = /(?:url|image-set|image|cross-fade|src)\s*\(/i

/** CSS with its escapes resolved, so `u\72l(` reads as `url(`. */
const unescapeCss = text => text.replace(/\\([0-9a-f]{1,6})\s?|\\([\s\S])/gi,
  (_, hex, ch) => (hex ? String.fromCodePoint(Math.min(parseInt(hex, 16), 0x10ffff)) : ch))

/** Whether a CSS value (or an attribute holding one) stays inside the document. */
export function localOnly(value) {
  return !LOADER.test(unescapeCss(String(value)).replace(LOCAL_URL, ''))
}

/** Drop what would load from elsewhere out of a parsed declaration block. false when it cannot be cleaned. The
 *  block is read whole (cssText): a shorthand written with var() reads as empty through its longhands. */
function clean(style) {
  if (localOnly(style.cssText)) return true
  for (const name of Array.from(style)) if (!localOnly(style.getPropertyValue(name))) style.removeProperty(name)
  return localOnly(style.cssText)
}

const declarations = style => (clean(style) ? style.cssText : '')

// @font-face is document-wide whatever stylesheet holds it, so a file's "Arial" would become the app's Arial. Each
// family a file declares is renamed, and the references inside the preview follow; the old name stays as fallback.
const FAMILY = /"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|[^,"'()]+/g
const familyKey = name => unescapeCss(name.trim().replace(/^(["'])([\s\S]*)\1$/, '$2')).toLowerCase()
let renders = 0

function renameFonts(style, aliases) {
  if (!aliases?.size) return
  for (const name of Array.from(style)) {
    // docx-preview keeps the theme's fonts in --docx-*-font and refers to them with var().
    if (name !== 'font-family' && !/^--docx-.*-font$/.test(name)) continue
    const value = style.getPropertyValue(name)
    const next = value.replace(FAMILY, (token, at) => {
      const alias = value[at + token.length] !== '(' && aliases.get(familyKey(token))
      return alias ? `${token.match(/^\s*/)[0]}"${alias}", ${token.trim()}` : token
    })
    if (next !== value) style.setProperty(name, next, style.getPropertyPriority(name))
  }
}

/** The families the stylesheet texts declare with @font-face, each mapped to a name used by nothing else. */
export function fontAliases(texts, Sheet = globalThis.CSSStyleSheet) {
  const prefix = `adr-font-${++renders}-`
  const aliases = new Map()
  for (const text of texts) {
    const sheet = new Sheet()
    sheet.replaceSync(text)
    for (const rule of sheet.cssRules) {
      if (rule.constructor.name !== 'CSSFontFaceRule') continue
      const key = familyKey(rule.style.getPropertyValue('font-family'))
      if (key && !aliases.has(key)) aliases.set(key, prefix + aliases.size)
    }
  }
  return aliases
}

/** The stylesheet text to use instead of `text`: only style and @font-face rules, the styles scoped to `scope` and
 *  the font faces under their names in `aliases` (a face without one is dropped). */
export function safeCss(text, scope, Sheet = globalThis.CSSStyleSheet, aliases = fontAliases([text], Sheet)) {
  const sheet = new Sheet()
  sheet.replaceSync(text)
  const styles = []
  const fonts = []
  for (const rule of sheet.cssRules) {
    const kind = rule.constructor.name
    if (kind === 'CSSStyleRule') {
      const selector = rule.selectorText.replace(/:root\b/g, ':scope')
      renameFonts(rule.style, aliases)
      styles.push(`${selector} { ${declarations(rule.style)} }`)
    } else if (kind === 'CSSFontFaceRule') {
      const alias = aliases.get(familyKey(rule.style.getPropertyValue('font-family')))
      if (!alias) continue
      rule.style.setProperty('font-family', `"${alias}"`)
      fonts.push(`@font-face { ${declarations(rule.style)} }`)
    }
  }
  return `${fonts.join('\n')}\n@scope (${scope}) {\n${styles.join('\n')}\n}`
}

export function secureStyles(container, scope, Sheet) {
  const sheets = Array.from(container.querySelectorAll('style'))
  const aliases = fontAliases(sheets.map(style => style.textContent), Sheet)
  for (const style of sheets) style.textContent = safeCss(style.textContent, scope, Sheet, aliases)
  for (const el of container.querySelectorAll('*')) {
    for (const { name, value } of Array.from(el.attributes)) {
      if (name === 'style') {
        renameFonts(el.style, aliases)
        if (!clean(el.style)) el.removeAttribute(name)
      } else if (/^(?:image)?srcset$/i.test(name)) {
        // A list of candidates cannot be judged by how it starts, and docx-preview writes none.
        el.removeAttribute(name)
      } else if (/^(?:src|poster|data|background|(?:xlink:)?href)$/i.test(name) && el.localName !== 'a') {
        if (!/^(?:data:|blob:|#)/i.test(value.trim())) el.removeAttribute(name)
      } else if (!localOnly(value)) {
        el.removeAttribute(name)
      }
    }
  }
}
