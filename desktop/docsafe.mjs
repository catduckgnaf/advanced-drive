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

/** The stylesheet text to use instead of `text`: only style and @font-face rules, the styles scoped to `scope`. */
export function safeCss(text, scope, Sheet = globalThis.CSSStyleSheet) {
  const sheet = new Sheet()
  sheet.replaceSync(text)
  const styles = []
  const fonts = []
  for (const rule of sheet.cssRules) {
    const kind = rule.constructor.name
    if (kind === 'CSSStyleRule') {
      const selector = rule.selectorText.replace(/:root\b/g, ':scope')
      styles.push(`${selector} { ${declarations(rule.style)} }`)
    } else if (kind === 'CSSFontFaceRule') {
      fonts.push(`@font-face { ${declarations(rule.style)} }`)
    }
  }
  return `${fonts.join('\n')}\n@scope (${scope}) {\n${styles.join('\n')}\n}`
}

export function secureStyles(container, scope, Sheet) {
  for (const style of container.querySelectorAll('style')) style.textContent = safeCss(style.textContent, scope, Sheet)
  for (const el of container.querySelectorAll('*')) {
    for (const { name, value } of Array.from(el.attributes)) {
      if (name === 'style') {
        if (!clean(el.style)) el.removeAttribute(name)
      } else if (/^(?:src|srcset|poster|data|background|(?:xlink:)?href)$/i.test(name) && el.localName !== 'a') {
        if (!/^(?:data:|blob:|#)/i.test(value.trim())) el.removeAttribute(name)
      } else if (!localOnly(value)) {
        el.removeAttribute(name)
      }
    }
  }
}
