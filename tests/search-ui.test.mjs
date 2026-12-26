import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const body = src.slice(src.indexOf('  const search = async () => {'), src.indexOf('  const onKeyDown =', src.indexOf('  const search = async () => {'))

function harness(isVault = false, path = '') {
  const requests = [], states = [], searchId = { current: 0 }
  const get = (_ctx, path, params) => new Promise((resolve, reject) => requests.push({ path, params, resolve, reject }))
  const create = new Function('searchText', 'isVault', 'searchId', 'setResults', 'setSel', 'get', 'ctx', 'drive', 'path', `${body}; return search`)
  const search = q => create(q, isVault, searchId, v => states.push(v), () => {}, get, {}, { key: 'docs' }, path)()
  return { search, requests, states, searchId }
}

test('file and vault searches use their respective backend endpoints', async () => {
  for (const [vault, endpoint] of [[false, '/filenames'], [true, '/search']]) {
    const h = harness(vault, 'notes/deep'), pending = h.search('garden')
    assert.equal(h.requests[0].path, endpoint)
    assert.deepEqual(h.requests[0].params, vault ? { root: 'docs', q: 'garden' } : { root: 'docs', q: 'garden', path: 'notes/deep' })
    h.requests[0].resolve({}); await pending
    assert.equal(h.states.at(-1).q, 'garden')
  }
})

test('late search success or failure cannot replace newer results', async () => {
  const h = harness(), old = h.search('old'), current = h.search('new')
  h.requests[1].resolve({ entries: [{ path: 'new' }] }); await current
  h.requests[0].reject(new Error('late')); await old
  assert.equal(h.states.at(-1).q, 'new')
  assert.equal(h.states.at(-1).data.entries[0].path, 'new')
})

test('invalidating a pending search on navigation prevents it landing', async () => {
  const h = harness(), pending = h.search('old')
  h.searchId.current++
  h.requests[0].resolve({ entries: [{ path: 'old' }] }); await pending
  assert.equal(h.states.length, 1)
  assert.equal(h.states[0].loading, true)
})

test('filter and search are distinct labelled inputs', () => {
  assert.match(src, /placeholder: 'Filter', 'aria-label': `Filter/)
  assert.match(src, /placeholder: 'Search',[\s\S]*?'aria-label': `Search/)
})
