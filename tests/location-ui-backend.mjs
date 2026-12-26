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
opened = await open()
assert.equal(opened.editable, true)
assert.equal((await save('saved through route\n', opened.sha256)).ok, true)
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
