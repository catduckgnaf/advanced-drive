import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'
import { layoutPatch, layoutPreferences } from '../desktop/layout.mjs'
import { viewerPatch, viewerPreferences } from '../desktop/appearance.mjs'

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const body = src.slice(src.indexOf('  const search = async () => {'), src.indexOf('  const onKeyDown =', src.indexOf('  const search = async () => {')))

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

test('missing-folder fallback invalidates pending search and clears old operations', async () => {
  const h = harness(), pending = h.search('old')
  let currentPath = 'missing', selection = {}, menu = {}, results = {}, text = 'old'
  const reqId = { current: 0 }
  const goBody = src.slice(src.indexOf('  const go = useCallback('), src.indexOf('\n\n  const load = useCallback', src.indexOf('  const go = useCallback(')))
  const makeGo = new Function('useCallback', 'searchId', 'reqId', 'path', 'setResults', 'setSearchText', 'setSel', 'setMenu', 'setPath', `${goBody}; return go`)
  const go = makeGo(fn => fn, h.searchId, reqId, currentPath, v => { results = v }, v => { text = v }, v => { selection = v }, v => { menu = v }, v => { currentPath = v })
  const loadBody = src.slice(src.indexOf('  const load = useCallback(async p => {'), src.indexOf('\n\n  useEffect(() => { void load(path)', src.indexOf('  const load = useCallback(async p => {')))
  const makeLoad = new Function('useCallback', 'reqId', 'setState', 'ctx', 'drive', 'hidden', 'unwrap', 'pathKey', 'go', `${loadBody}; return load`)
  const load = makeLoad(fn => fn, reqId, () => {}, { rest: () => Promise.reject(new Error('not found')) }, { key: 'docs' }, false, v => v, 'path:docs', go)
  await load('missing')
  assert.equal(currentPath, '')
  assert.equal(selection, null); assert.equal(menu, null); assert.equal(results, null); assert.equal(text, '')
  h.requests[0].resolve({ entries: [{ path: 'old' }] }); await pending
  assert.equal(h.states.length, 1)
})

test('folder rows are gated by the path that produced them', () => {
  assert.match(src, /setState\(\{ loading: false, data, path: p \}\)/)
  assert.match(src, /else if \(state\.path !== path\) \{\s*body = jsx\('div', \{ className: 'adr-note', children: 'Loading…' \}\)/)
  assert.match(src, /setSel\(null\); setMenu\(null\)/)
})

test('focus does not overwrite an optimistic layout while its save is pending', async () => {
  const hook = src.slice(src.indexOf('function useLayoutPreferences(ctx)'), src.indexOf('\nfunction LayoutControls', src.indexOf('function useLayoutPreferences(ctx)')))
  let layout, focus, resolveSave, reads = 0
  const useState = initial => {
    let value = typeof initial === 'function' ? initial() : initial
    if (typeof value === 'object') layout = value
    return [value, next => { value = typeof next === 'function' ? next(value) : next; if (typeof value === 'object') layout = value }]
  }
  const ctx = {
    rest: () => { reads++; return Promise.resolve({ settings: {} }) },
    addEventListener: (_window, _event, fn) => { focus = fn; return () => {} }
  }
  const post = () => new Promise(resolve => { resolveSave = resolve })
  const makeHook = new Function('useState', 'useRef', 'useEffect', 'layoutPreferences', 'layoutPatch', 'viewerPreferences', 'viewerPatch', 'post', 'okOrThrow', 'window', `${hook}; return useLayoutPreferences`)
  const useLayout = makeHook(useState, current => ({ current }), fn => fn(), layoutPreferences, layoutPatch, viewerPreferences, viewerPatch, post, x => x, {})
  const [, update] = useLayout(ctx)
  await Promise.resolve(); await Promise.resolve()
  update('viewer', 'below')
  await Promise.resolve(); await Promise.resolve()
  focus()
  await Promise.resolve(); await Promise.resolve()
  assert.equal(layout.viewer, 'below')
  assert.equal(reads, 1)
  resolveSave({})
  await new Promise(resolve => setImmediate(resolve))
  focus()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(reads, 2)
})

test('a failed save reconciles after a queued update without losing it', async () => {
  const hook = src.slice(src.indexOf('function useLayoutPreferences(ctx)'), src.indexOf('\nfunction LayoutControls', src.indexOf('function useLayoutPreferences(ctx)')))
  let layout, error
  const useState = initial => {
    let value = typeof initial === 'function' ? initial() : initial
    if (typeof value === 'object') layout = value
    return [value, next => { value = typeof next === 'function' ? next(value) : next; if (typeof value === 'object') layout = value; else error = value }]
  }
  const settings = {}, saves = [], reads = []
  const ctx = {
    rest: () => { reads.push({ ...settings }); return Promise.resolve({ settings: { ...settings } }) },
    addEventListener: () => () => {}
  }
  const post = (_ctx, _path, { settings: patch }) => new Promise((resolve, reject) => saves.push({ patch, resolve: () => { Object.assign(settings, patch); resolve({}) }, reject }))
  const makeHook = new Function('useState', 'useRef', 'useEffect', 'layoutPreferences', 'layoutPatch', 'viewerPreferences', 'viewerPatch', 'post', 'okOrThrow', 'window', `${hook}; return useLayoutPreferences`)
  const [, update] = makeHook(useState, current => ({ current }), fn => fn(), layoutPreferences, layoutPatch, viewerPreferences, viewerPatch, post, x => x, {})(ctx)
  const flush = () => new Promise(resolve => setImmediate(resolve))
  await flush()
  update('viewer', 'below')
  update('browsers', 'side-by-side')
  await flush()
  saves[0].reject(new Error('offline'))
  await flush()
  assert.equal(saves.length, 2)
  assert.deepEqual(saves[1].patch, { browser_layout: 'side-by-side' })
  assert.deepEqual(layout, { viewer: 'below', browsers: 'side-by-side', ...viewerPreferences() })
  assert.equal(reads.length, 1)
  saves[1].resolve()
  await flush()
  assert.deepEqual(layout, { viewer: 'beside', browsers: 'side-by-side', ...viewerPreferences() })
  assert.equal(reads.length, 2)
  assert.match(error, /Could not save layout: offline/)
})

test('a new update during reconciliation invalidates the stale read', async () => {
  const hook = src.slice(src.indexOf('function useLayoutPreferences(ctx)'), src.indexOf('\nfunction LayoutControls', src.indexOf('function useLayoutPreferences(ctx)')))
  let layout
  const useState = initial => {
    let value = typeof initial === 'function' ? initial() : initial
    if (typeof value === 'object') layout = value
    return [value, next => { value = typeof next === 'function' ? next(value) : next; if (typeof value === 'object') layout = value }]
  }
  const reads = [], saves = []
  const ctx = {
    rest: () => new Promise(resolve => reads.push(resolve)),
    addEventListener: () => () => {}
  }
  const post = (_ctx, _path, { settings }) => new Promise((resolve, reject) => saves.push({ settings, resolve, reject }))
  const makeHook = new Function('useState', 'useRef', 'useEffect', 'layoutPreferences', 'layoutPatch', 'viewerPreferences', 'viewerPatch', 'post', 'okOrThrow', 'window', `${hook}; return useLayoutPreferences`)
  const [, update] = makeHook(useState, current => ({ current }), fn => fn(), layoutPreferences, layoutPatch, viewerPreferences, viewerPatch, post, x => x, {})(ctx)
  const flush = () => new Promise(resolve => setImmediate(resolve))
  reads[0]({ settings: {} }); await flush()
  update('viewer', 'below'); await flush()
  saves[0].reject(new Error('offline')); await flush()
  assert.equal(reads.length, 2)
  update('browsers', 'side-by-side')
  reads[1]({ settings: {} }); await flush()
  assert.deepEqual(layout, { viewer: 'below', browsers: 'side-by-side', ...viewerPreferences() })
  assert.equal(saves.length, 2)
  saves[1].resolve({}); await flush()
  assert.equal(reads.length, 3)
  reads[2]({ settings: { browser_layout: 'side-by-side' } }); await flush()
  assert.deepEqual(layout, { viewer: 'beside', browsers: 'side-by-side', ...viewerPreferences() })
})

test('a newer focus settings read wins over an older response', async () => {
  const hook = src.slice(src.indexOf('function useLayoutPreferences(ctx)'), src.indexOf('\nfunction LayoutControls', src.indexOf('function useLayoutPreferences(ctx)')))
  let layout, focus
  const useState = initial => {
    let value = typeof initial === 'function' ? initial() : initial
    if (typeof value === 'object') layout = value
    return [value, next => { value = typeof next === 'function' ? next(value) : next; if (typeof value === 'object') layout = value }]
  }
  const reads = []
  const ctx = { rest: () => new Promise(resolve => reads.push(resolve)), addEventListener: (_w, _e, fn) => { focus = fn; return () => {} } }
  const makeHook = new Function('useState', 'useRef', 'useEffect', 'layoutPreferences', 'layoutPatch', 'viewerPreferences', 'viewerPatch', 'post', 'okOrThrow', 'window', `${hook}; return useLayoutPreferences`)
  makeHook(useState, current => ({ current }), fn => fn(), layoutPreferences, layoutPatch, viewerPreferences, viewerPatch, () => {}, x => x, {})(ctx)
  focus()
  const flush = () => new Promise(resolve => setImmediate(resolve))
  reads[1]({ settings: { viewer_layout: 'below' } }); await flush()
  reads[0]({ settings: {} }); await flush()
  assert.equal(layout.viewer, 'below')
})

test('file changes invalidate in-flight and displayed search results', () => {
  assert.match(src, /useEffect\(\(\) => \{ searchId\.current\+\+; setResults\(null\) \}, \[tick\]\)/)
})

test('filter and search are distinct labelled inputs', () => {
  assert.match(src, /placeholder: 'Filter this folder', 'aria-label': `Filter/)
  assert.match(src, /className: 'adr-filter adr-search'[\s\S]*?'aria-label': `Search/)
})
