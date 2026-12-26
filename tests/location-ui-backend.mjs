// Run the production LocationManager and transport with real backend routes.
// As in the existing manager tests, JSX and hooks use a lightweight host, not a browser.
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'
import http from 'node:http'
import { editLocation, stabilizeLocations } from '../desktop/settings.mjs'

const source = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const transport = source.slice(source.indexOf('function unwrap('), source.indexOf('const joinRel ='))
const manager = source.slice(source.indexOf('function LocationManager('), source.indexOf('function DrivePage('))
let slots = [], cursor = 0, effects = [], mounted = false, refreshes = 0
const confirmations = []
const useState = initial => {
  const i = cursor++
  if (!(i in slots)) slots[i] = initial
  return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
}
const useEffect = fn => { if (!mounted) effects.push(fn) }
const jsx = (type, props) => ({ type, props })
const ctx = { rest: (path, init) => new Promise((resolve, reject) => {
  const req = http.request({ socketPath: process.argv[2], path, method: init?.method || 'GET', headers: { 'Content-Type': 'application/json' } }, response => {
    let body = ''
    response.setEncoding('utf8')
    response.on('data', chunk => { body += chunk })
    response.on('end', () => {
      try { assert.equal(response.statusCode, 200, `HTTP error for ${path}`); resolve(JSON.parse(body)) } catch (e) { reject(e) }
    })
  })
  req.on('error', reject)
  req.end(init?.body ? JSON.stringify(init.body) : undefined)
}) }
const create = new Function('useState', 'useEffect', 'useCallback', 'jsx', 'jsxs', 'Button', '$settings', 'stabilizeLocations', 'editLocation', 'OS', 'window', `${transport}\n${manager}\nreturn LocationManager`)
const component = create(useState, useEffect, fn => fn, jsx, jsx, 'button', { set() {} }, stabilizeLocations, editLocation, 'linux', {
  confirm: message => { confirmations.push(message); return true }
})
const render = () => { cursor = 0; return component({ ctx, onChange: async () => { refreshes++ } }) }
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes)
  if (!tree || typeof tree !== 'object') return []
  return [tree, ...nodes(tree.props?.children)]
}
const switchNode = () => nodes(render()).find(n => n.props?.role === 'switch')
async function waitFor(predicate, description) {
  const end = Date.now() + 5000
  while (Date.now() < end) {
    if (predicate()) return
    await new Promise(resolve => setTimeout(resolve, 10))
  }
  assert.fail(`Timed out waiting for ${description}; UI: ${JSON.stringify(render())}`)
}
const open = () => ctx.rest('/text?root=docs&path=notes.txt')
const save = (content, base) => ctx.rest('/save', { method: 'POST', body: { root: 'docs', path: 'notes.txt', content, base } })

// Mount the actual Drive text editor in the same host, retaining the manager state.
async function saveWithEditor() {
  const managerSlots = slots, managerMounted = mounted
  slots = []; mounted = false; effects = []
  const textView = source.slice(source.indexOf('function TextView('), source.indexOf('// ------------------------------------------------------------------ Obsidian notes'))
  const makeEditor = new Function('useState', 'useEffect', 'useCallback', 'jsx', 'jsxs', 'Button', 'Pane', 'host', 'changed', 'openDialog', 'CANCEL', `${transport}\n${textView}\nreturn TextView`)
  const editor = makeEditor(useState, useEffect, fn => fn, jsx, jsx, 'button', 'pane', { notify() {} }, () => {}, () => {}, {})
  const renderEditor = () => { cursor = 0; return editor({ ctx, item: { root: 'docs', rel: 'notes.txt', name: 'notes.txt', edit: true }, drive: { type: 'files', writable: true }, nav: {}, onClose() {} }) }
  renderEditor(); mounted = true; effects.forEach(fn => fn())
  await waitFor(() => nodes(renderEditor()).some(n => n.type === 'textarea'), 'text editor')
  nodes(renderEditor()).find(n => n.type === 'textarea').props.onChange({ target: { value: 'saved through route\n' } })
  const saveButton = renderEditor().props.tools.find(n => n.props.children === 'Save')
  assert.equal(saveButton.props.disabled, false)
  saveButton.props.onClick()
  await waitFor(() => renderEditor().props.tools.find(n => n.props.children === 'Save')?.props.disabled, 'editor save')
  await waitFor(() => slots[0]?.text === 'saved through route\n', 'editor save completion')
  slots = managerSlots; mounted = managerMounted
}

render(); mounted = true; effects.forEach(fn => fn())
await waitFor(() => switchNode(), 'initial location')
assert.equal(switchNode().props.checked, false)
let opened = await open()
assert.equal(opened.editable, false)
switchNode().props.onChange({ target: { checked: true } })
await waitFor(() => refreshes === 1, 'write settings persisted and reloaded')
assert.match(confirmations[0], /skills.*approval/i)
assert.equal(confirmations.length, 1)
assert.equal(switchNode().props.checked, true)
const settingsAfterSave = await ctx.rest('/settings')
assert.deepEqual(settingsAfterSave.root_keys, ['docs', 'a'.repeat(40), 'a'.repeat(40) + '-2'])
assert.equal(settingsAfterSave.settings.roots[2].key, 'a'.repeat(40) + '-2')
assert.equal(settingsAfterSave.settings.roots[2].extra, 'kept')
assert.equal(nodes(render()).filter(n => n.props?.role === 'switch').length, 3)
opened = await open()
assert.equal(opened.editable, true)
await saveWithEditor()
opened = await open()
assert.equal(opened.text, 'saved through route\n')
switchNode().props.onChange({ target: { checked: false } })
await waitFor(() => refreshes === 2, 'read settings persisted and reloaded')
assert.equal(confirmations.length, 1)
assert.equal(switchNode().props.checked, false)
opened = await open()
assert.equal(opened.editable, false)
const denied = await save('must not overwrite\n', opened.sha256)
assert.equal(denied.ok, false)
assert.equal(denied.status, 403)
assert.equal((await open()).text, 'saved through route\n')
const thirdSwitch = () => nodes(render()).filter(n => n.props?.role === 'switch')[2]
thirdSwitch().props.onChange({ target: { checked: true } })
await waitFor(() => refreshes === 3, 'long duplicate location edited and reloaded')
const reloaded = await ctx.rest('/settings')
assert.equal(reloaded.root_keys[2], 'a'.repeat(40) + '-2')
assert.equal(reloaded.settings.roots[2].mode, 'write')
assert.equal(reloaded.settings.roots[2].extra, 'kept')
assert.equal(thirdSwitch().props.checked, true)
