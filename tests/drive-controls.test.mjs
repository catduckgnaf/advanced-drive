import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'
import { editLocation, stabilizeLocations } from '../desktop/settings.mjs'

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const between = (from, to) => {
  const a = src.indexOf(from), b = src.indexOf(to, a)
  assert.ok(a >= 0 && b > a, `source has ${from} before ${to}`)
  return src.slice(a, b)
}
const transport = between('function unwrap(', 'const joinRel =')
const jsx = (type, props) => ({ type, props })
const settle = () => new Promise(resolve => setImmediate(resolve))
const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes)
  : tree && typeof tree === 'object' ? [tree, ...nodes(tree.props?.children)] : []

// A settings service that keeps what is saved and resolves modes as the backend does.
function service({ roots, defaultMode = 'read', shared = false, conflict = false }) {
  const calls = []
  const state = { roots }
  const rest = async (path, init) => {
    calls.push({ path, init })
    if (path === '/settings' && init?.method === 'POST') {
      if (conflict) return { ok: false, code: 'conflict', message: 'locations changed in another session' }
      state.roots = init.body.settings.roots
      return { ok: true }
    }
    if (path === '/settings') return { settings: { roots: state.roots, default_mode: defaultMode }, shared_readonly: shared,
      root_keys: state.roots.map(r => r.key || 'derived'), root_modes: state.roots.map(r => r.mode || defaultMode) }
    if (path === '/locations/suggestions') return { suggestions: [] }
    return { ok: true }
  }
  return { state, ctx: { rest }, posts: () => calls.filter(c => c.path === '/settings' && c.init?.method === 'POST') }
}

function switcher(confirm = true) {
  const confirmations = [], notices = []
  const make = new Function('window', 'host', 'stabilizeLocations', 'editLocation', 'OS', 'useState', 'jsx',
    `${transport}\n${between('function confirmWrite(', 'function useLayoutPreferences(')}\nreturn { changeDriveMode, ModeSwitch }`)
  return { confirmations, notices, ...make({ confirm: m => { confirmations.push(m); return confirm } },
    { notify: n => notices.push(n) }, stabilizeLocations, editLocation, 'linux', v => [v, () => {}], jsx) }
}

test('the badge turns write on after the usual confirmation and off without one, storing an explicit mode', async () => {
  const root = { key: 'docs', path: '/srv/docs', extra: 'kept' }
  const api = service({ roots: [root], defaultMode: 'write' }), page = switcher()
  let reloads = 0
  const reload = async () => { reloads++ }
  await page.changeDriveMode(api.ctx, { key: 'docs' }, false, reload)
  assert.deepEqual(page.confirmations, [])
  assert.deepEqual(api.posts()[0].init.body, { settings: { roots: [{ ...root, mode: 'read' }] }, expected_roots: [root] })
  await page.changeDriveMode(api.ctx, { key: 'docs' }, true, reload)
  assert.match(page.confirmations[0], /skills.*approval/i)
  assert.equal(api.state.roots[0].mode, 'write')
  assert.equal(reloads, 2)
})

test('declining, a conflict and shared drives all leave the drive as it was', async () => {
  const root = { key: 'docs', path: '/srv/docs', mode: 'read' }
  const declined = service({ roots: [root] })
  await switcher(false).changeDriveMode(declined.ctx, { key: 'docs' }, true, async () => {})
  assert.equal(declined.posts().length, 0)

  const stale = service({ roots: [root], conflict: true }), page = switcher()
  let reloads = 0
  await page.changeDriveMode(stale.ctx, { key: 'docs' }, true, async () => { reloads++ })
  assert.match(page.notices[0].message, /another session/)
  assert.equal(reloads, 1)

  const shared = service({ roots: [root], shared: true }), other = switcher()
  await other.changeDriveMode(shared.ctx, { key: 'docs' }, true, async () => {})
  assert.equal(shared.posts().length, 0)
  assert.match(other.notices[0].message, /root profile/)
})

test('a drive without a stored key is found by the key the backend derives', async () => {
  const api = service({ roots: ['/srv/docs'] })
  await switcher().changeDriveMode(api.ctx, { key: 'derived' }, true, async () => {})
  assert.deepEqual(api.state.roots, [{ path: '/srv/docs', key: 'derived', mode: 'write' }])
})

test('the badge is a button that does not select its row, and is off for SOUL and shared drives', async () => {
  const { ModeSwitch } = switcher()
  const asked = []
  let stopped = 0
  const badge = ModeSwitch({ drive: { label: 'Docs', mode: 'read' }, label: 'read', onMode: (d, on) => asked.push(on) })
  assert.equal(badge.type, 'button')
  assert.equal(badge.props.disabled, false)
  await badge.props.onClick({ stopPropagation: () => stopped++ })
  assert.deepEqual([asked, stopped], [[true], 1])
  assert.equal(ModeSwitch({ drive: { type: 'hermes-soul', mode: 'read' } }).props.disabled, true)
  assert.equal(ModeSwitch({ drive: { mode: 'write', locked: true } }).props.disabled, true)
  assert.match(between('function Browser(', '/** One column of drives'), /jsx\(ModeSwitch, \{ drive, onMode/)
  assert.match(between('function DrivePage(', 'function SettingsPage('), /jsx\(ModeSwitch, \{ drive: d, onMode/)
})

test('the gear opens this plugin\'s settings page', () => {
  const page = between('function DrivePage(', 'function SettingsPage(')
  assert.match(page, /openSettings = \(\) => leaveEdits\(\(\) => host\.navigate\(pluginSettingsHref\(ID\)\)\)/)
  assert.match(page, /'aria-label': 'Advanced Drive settings',\s*onClick: openSettings/)
})

test('write buttons follow the listing: refused folders say why, mounts and a missing trash are held back', () => {
  const body = between('  const access = state.data?.mode', '  const isVault =')
  const run = new Function('state', 'drive', `${body}\nreturn { editable, writable, refused, noTrash }`)
  const drive = { mode: 'write', writable: true, type: 'files' }
  const listing = data => ({ data: { mode: 'write', writable: true, readonly_reason: null, trash_reason: null, ...data } })
  assert.deepEqual(run(listing({}), drive), { editable: true, writable: true, refused: '', noTrash: '' })
  assert.deepEqual(run(listing({ writable: false, readonly_reason: 'another filesystem' }), drive),
    { editable: false, writable: false, refused: 'another filesystem', noTrash: '' })
  assert.equal(run(listing({ trash_reason: 'no trash' }), drive).noTrash, 'no trash')
  assert.equal(run(listing({ mode: 'read' }), drive).writable, false, 'a listing from before the switch')
  assert.equal(run({}, drive).writable, false, 'nothing listed yet')
  assert.equal(run(listing({}), { ...drive, type: 'hermes-config' }).editable, true)
  const browser = between('function Browser(', '/** One column of drives')
  assert.match(browser, /writable && !here && !mount/)
  assert.equal(browser.match(/writable && !sel\.mount && jsx\(Button/g).length, 2)
})

test('Manage locations shows the effective mode, stores read explicitly and keeps following the default otherwise', async () => {
  const api = service({ roots: [{ key: 'docs', label: 'Docs', path: '/srv/docs' }], defaultMode: 'write' })
  const slots = [], effects = []
  let cursor = 0, mounted = false
  const useState = initial => {
    const i = cursor++
    if (!(i in slots)) slots[i] = initial
    return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
  }
  const make = new Function('useState', 'useEffect', 'useCallback', 'jsx', 'jsxs', 'Button', '$settings', 'stabilizeLocations',
    'editLocation', 'OS', 'window', `${transport}\n${between('function LocationManager(', 'function DrivePage(')}\nreturn LocationManager`)
  const manager = make(useState, fn => { if (!mounted) effects.push(fn) }, fn => fn, jsx, jsx, 'button', { set() {} },
    stabilizeLocations, editLocation, 'linux', { confirm: () => assert.fail('no confirmation is needed') })
  const render = () => { cursor = 0; return manager({ ctx: api.ctx }) }
  render(); mounted = true; effects.forEach(fn => fn())
  await settle()
  const toggle = () => nodes(render()).find(n => n.props?.role === 'switch')
  assert.equal(toggle().props.checked, true)

  nodes(render()).find(n => n.type === 'button' && n.props.children === 'Edit').props.onClick()
  nodes(render()).find(n => n.type === 'input' && n.props.value === 'Docs').props.onChange({ target: { value: 'Papers' } })
  await nodes(render()).find(n => n.type === 'form').props.onSubmit({ preventDefault() {} })
  await settle()
  assert.equal(api.state.roots[0].label, 'Papers')
  assert.equal(Object.hasOwn(api.state.roots[0], 'mode'), false)

  toggle().props.onChange({ target: { checked: false } })
  await settle()
  assert.equal(api.state.roots[0].mode, 'read')
  assert.equal(toggle().props.checked, false)
})

test('the chosen name replaces the sidebar row and page title in place, as plain text', async () => {
  const atom = value => { const subs = new Set(); return { get: () => value, set: v => { value = v; subs.forEach(f => f(v)) },
    subscribe: f => { subs.add(f); f(value); return () => subs.delete(f) } } }
  const $settings = atom({})
  const body = src.slice(src.indexOf('export default {')).replace('export default', 'return')
  const plugin = new Function('ID', 'NAME', 'PATH', 'CSS', '$settings', '$request', 'host', 'document', 'window', 'jsx', 'unwrap',
    'DrivePage', 'SettingsPage', 'ROUTES_AREA', 'SIDEBAR_NAV_AREA', 'PALETTE_AREA', 'lastSession', body)(
    'advanced-drive', 'Advanced Drive', '/advanced-drive', '', $settings, atom(null),
    { state: { focusedStoredSessionId: atom(null) }, navigate() {} },
    { createElement: () => ({ remove() {} }), head: { append() {} } }, {}, jsx, r => r, 'page', 'settings', 'routes', 'nav', 'palette', null)
  const registry = new Map()
  let removed = 0
  plugin.register({ onDispose() {}, addEventListener() {}, registerSettingsPage() {},
    registerMany: list => { list.forEach(c => registry.set(`${c.area}:${c.id}`, c)); return () => { removed++ } },
    rest: async () => ({ roots: [], sidebar_name: '<b>Files</b>' }) })
  const first = registry.get('routes:page')
  assert.equal(registry.get('nav:nav').data.label, 'Advanced Drive')
  await settle()
  assert.equal(registry.get('nav:nav').data.label, '<b>Files</b>')
  assert.equal(registry.get('routes:page').title, '<b>Files</b>')
  assert.equal(registry.get('routes:page').data.path, '/advanced-drive')
  assert.equal(registry.get('routes:page').render, first.render, 'an open page is not remounted')
  $settings.set({ sidebar_name: '' })
  assert.equal(registry.get('nav:nav').data.label, 'Advanced Drive')
  assert.equal(removed, 0, 'the open route is never removed')
})

test('a refused delete reloads the listing, so the page can say why before the next click', async () => {
  let dialog, reloads = 0
  const make = new Function('openDialog', 'CANCEL', 'post', 'changed', 'leafOf',
    `${between('function fileOps(', '/** One drive')}\nreturn fileOps`)
  const fileOps = make(d => { dialog = d }, {}, async () => { throw new Error('no trash here') }, () => { reloads++ }, r => r)
  fileOps({}, { key: 'docs', root: '/srv/docs', label: 'Docs' }, { path: '', setSel: () => assert.fail('nothing was deleted') })
    .remove({ rel: 'a.txt' })
  await assert.rejects(dialog.buttons[1].run(), /no trash here/)
  assert.equal(reloads, 1)
})
