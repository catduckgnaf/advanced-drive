import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'
import { editLocation, stabilizeLocations } from '../desktop/settings.mjs'

// Run the real manager and transport in the same lightweight hook host used by
// the other desktop tests. The fake service retains successful settings writes.
async function mount({ confirm = true, failPost = false } = {}) {
  const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
  const transport = src.slice(src.indexOf('function unwrap('), src.indexOf('const joinRel ='))
  const manager = src.slice(src.indexOf('function LocationManager('), src.indexOf('function DrivePage('))
  let slots = [], cursor = 0, effects = [], mounted = false
  const useState = initial => {
    const i = cursor++
    if (!(i in slots)) slots[i] = initial
    return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
  }
  const useEffect = fn => { if (!mounted) effects.push(fn) }
  const jsx = (type, props) => ({ type, props })
  const original = { key: 'docs', label: 'Documents', path: '/srv/docs', type: 'files', mode: 'read', ignore: ['private'] }
  let saved = [original]
  const calls = [], confirmations = []
  let refreshes = 0
  const ctx = { rest: async (path, init) => {
    calls.push({ path, init })
    if (path === '/settings' && init?.method === 'POST') {
      if (failPost) return { ok: false, message: 'Settings conflict' }
      saved = init.body.settings.roots
      return { ok: true }
    }
    if (path === '/settings') return { settings: { roots: saved }, root_keys: saved.map(r => r.key) }
    if (path === '/locations/suggestions') return { suggestions: [] }
    if (path === '/locations/check') return { ok: true }
    throw new Error(`Unexpected request: ${path}`)
  } }
  const create = new Function('useState', 'useEffect', 'useCallback', 'jsx', 'jsxs', 'Button', '$settings', 'stabilizeLocations', 'editLocation', 'OS', 'window', `${transport}\n${manager}\nreturn LocationManager`)
  const component = create(useState, useEffect, fn => fn, jsx, jsx, 'button', { set() {} }, stabilizeLocations, editLocation, 'linux', {
    confirm: message => { confirmations.push(message); return confirm }
  })
  const render = () => { cursor = 0; return component({ ctx, onChange: async () => { refreshes++ } }) }
  render(); mounted = true; effects.forEach(fn => fn())
  await settle()
  return { render, calls, confirmations, original, refreshes: () => refreshes }
}
const settle = () => new Promise(resolve => setImmediate(resolve))
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes)
  if (!tree || typeof tree !== 'object') return []
  return [tree, ...nodes(tree.props?.children)]
}
function button(tree, label) {
  const found = nodes(tree).find(n => n.type === 'button' && n.props.children === label)
  assert.ok(found, `missing button ${label}`)
  return found
}
function switchNode(tree) {
  const found = nodes(tree).find(n => n.props?.role === 'switch')
  assert.ok(found, 'missing read/write switch')
  return found
}
const posts = app => app.calls.filter(c => c.init?.method === 'POST')

test('accepted removal updates the list and refreshes the drive page without deleting files', async () => {
  const app = await mount()
  button(app.render(), 'Remove').props.onClick()
  await settle()
  assert.match(app.confirmations[0], /files will not be touched/i)
  assert.deepEqual(posts(app).map(c => c.path), ['/settings'])
  assert.deepEqual(posts(app)[0].init.body, { settings: { roots: [] }, expected_roots: [app.original] })
  assert.equal(app.refreshes(), 1)
  assert.equal(nodes(app.render()).some(n => n.type === 'span' && n.props.children === 'Documents'), false)
})

test('write switch refreshes from saved settings and switching back to read needs no confirmation', async () => {
  const app = await mount()
  assert.equal(switchNode(app.render()).props.checked, false)
  switchNode(app.render()).props.onChange({ target: { checked: true } })
  await settle()
  assert.match(app.confirmations[0], /skills.*approval/i)
  assert.equal(switchNode(app.render()).props.checked, true)
  assert.equal(app.refreshes(), 1)
  switchNode(app.render()).props.onChange({ target: { checked: false } })
  await settle()
  assert.equal(app.confirmations.length, 1)
  assert.equal(switchNode(app.render()).props.checked, false)
  assert.equal(app.refreshes(), 2)
  const writes = posts(app)
  assert.deepEqual(writes[0].init.body.expected_roots, [app.original])
  assert.deepEqual(writes[0].init.body.settings.roots, [{ ...app.original, mode: 'write' }])
  assert.deepEqual(writes[1].init.body.expected_roots, [{ ...app.original, mode: 'write' }])
  assert.deepEqual(writes[1].init.body.settings.roots, [app.original])
})

test('failed write leaves switch unchanged, displays the error and does not refresh', async () => {
  const app = await mount({ failPost: true })
  switchNode(app.render()).props.onChange({ target: { checked: true } })
  await settle()
  assert.equal(switchNode(app.render()).props.checked, false)
  assert.equal(app.refreshes(), 0)
  assert.ok(nodes(app.render()).some(n => n.props?.role === 'alert' && /Settings conflict/.test(n.props.children)))
  assert.equal(app.calls.filter(c => c.path === '/settings' && !c.init).length, 1)
})

test('editor write access requires confirmation before validation or persistence', async () => {
  const app = await mount({ confirm: false })
  button(app.render(), 'Edit').props.onClick()
  const checkbox = nodes(app.render()).find(n => n.type === 'input' && n.props.type === 'checkbox' && !n.props.role)
  assert.ok(checkbox)
  checkbox.props.onChange({ target: { checked: true } })
  const form = nodes(app.render()).find(n => n.type === 'form')
  assert.ok(form)
  await form.props.onSubmit({ preventDefault() {} })
  assert.match(app.confirmations[0], /skills.*approval/i)
  assert.deepEqual(posts(app), [])
  assert.equal(app.refreshes(), 0)
  assert.ok(nodes(app.render()).some(n => n.type === 'form'), 'editor remains open')
})
