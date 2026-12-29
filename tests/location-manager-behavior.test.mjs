import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'
import { editLocation, stabilizeLocations } from '../desktop/settings.mjs'

async function mount(confirmation = false) {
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
  const calls = [], confirmations = []
  const root = { label: 'Documents', path: '/srv/docs', key: 'docs', local: { linux: '/home/docs' }, ignore: ['private'], custom: { retained: true } }
  const ctx = { rest: async (path, init) => {
    calls.push({ path, init })
    if (init?.method === 'POST') return { ok: true }
    if (path === '/locations/suggestions') return { suggestions: [{ label: 'active Skills', path: '/profile/skills', type: 'files', mode: 'read' }] }
    return { settings: { roots: [root] }, root_keys: ['docs'] }
  } }
  const create = new Function('useState', 'useEffect', 'useCallback', 'jsx', 'jsxs', 'Button', 'ctxUnused', '$settings', 'stabilizeLocations', 'editLocation', 'OS', 'window', `${transport}\n${manager}\nreturn LocationManager`)
  const component = create(useState, useEffect, fn => fn, jsx, jsx, 'button', null, { set() {} }, stabilizeLocations, editLocation, 'linux', { confirm: message => { confirmations.push(message); return confirmation } })
  const render = () => { cursor = 0; return component({ ctx }) }
  render(); mounted = true; effects.forEach(fn => fn())
  await new Promise(resolve => setImmediate(resolve))
  return { render, calls, confirmations, root }
}
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes)
  if (!tree || typeof tree !== 'object') return []
  return [tree, ...nodes(tree.props?.children)]
}
function button(tree, label) { return nodes(tree).find(n => n.type === 'button' && n.props.children === label) }

test('Manage locations exposes mounted filesystem writes with an explanation and persists the choice', async () => {
  const app = await mount(true)
  const tree = app.render()
  button(tree, 'Edit').props.onClick()
  const editor = app.render()
  const label = nodes(editor).find(node => node.type === 'label' && node.props.children?.[1] === ' Allow writes inside mounted filesystems')
  assert.ok(label)
  const toggle = label.props.children[0]
  assert.match(JSON.stringify(editor), /Deletes stay in trash on that filesystem/)
  toggle.props.onChange({ target: { checked: true } })
  const form = nodes(app.render()).find(node => node.type === 'form')
  await form.props.onSubmit({ preventDefault() {} })
  const saved = app.calls.find(call => call.path === '/settings' && call.init?.method === 'POST')
  assert.equal(saved.init.body.settings.roots[0].allow_mount_writes, true)
})

test('suggestions are only added on click, read-only and with optimistic roots', async () => {
  const app = await mount()
  assert.equal(app.calls.filter(c => c.init?.method === 'POST').length, 0)
  const add = button(app.render(), 'Add active Skills')
  assert.ok(add)
  await add.props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  const call = app.calls.find(c => c.path === '/settings' && c.init?.method === 'POST')
  assert.deepEqual(call.init.body.expected_roots, [app.root])
  assert.deepEqual(call.init.body.settings.roots, [app.root, { label: 'active Skills', path: '/profile/skills', type: 'files', mode: 'read' }])
})

test('declining write access leaves the backend unchanged and warns about skills', async () => {
  const app = await mount(false)
  const toggle = nodes(app.render()).find(n => n.props?.role === 'switch')
  assert.ok(toggle)
  toggle.props.onChange({ target: { checked: true } })
  assert.match(app.confirmations[0], /skills.*approval/i)
  assert.equal(app.calls.filter(c => c.init?.method === 'POST').length, 0)
})

test('removal asks for confirmation and does not delete files', async () => {
  const app = await mount(false)
  button(app.render(), 'Remove').props.onClick()
  assert.match(app.confirmations[0], /files will not be touched/i)
  assert.equal(app.calls.filter(c => c.init?.method === 'POST').length, 0)
})

test('accepted write switch preserves location metadata and sends optimistic original roots', async () => {
  const app = await mount(true)
  nodes(app.render()).find(n => n.props?.role === 'switch').props.onChange({ target: { checked: true } })
  await new Promise(resolve => setImmediate(resolve))
  const call = app.calls.find(c => c.path === '/settings' && c.init?.method === 'POST')
  assert.ok(call)
  assert.deepEqual(call.init.body.expected_roots, [app.root])
  assert.deepEqual(call.init.body.settings.roots, [{ ...app.root, mode: 'write' }])
})
