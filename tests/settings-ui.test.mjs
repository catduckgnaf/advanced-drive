import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { MAX_NAME, settingsDraft, settingsPatch, shouldActivate } from '../desktop/settings.mjs'
import { readFile } from 'node:fs/promises'

// Exercise the actual SettingsPage and transport helpers with a tiny hook/JSX host.
// This avoids a browser dependency while keeping assertions about observable UI and requests.
async function mountSettings(response, options = {}) {
  const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
  const transport = src.slice(src.indexOf('function unwrap('), src.indexOf('const joinRel ='))
  const page = src.slice(src.indexOf('function SettingsPage('), src.indexOf('\nexport default {'))
  let slots = [], cursor = 0, effects = [], mounted = false
  const useState = initial => {
    const i = cursor++
    if (!(i in slots)) slots[i] = initial
    return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
  }
  const useEffect = fn => { if (!mounted) effects.push(fn) }
  const jsx = (type, props) => ({ type, props })
  const calls = [], confirmations = []
  const ctx = { rest: async (path, init) => {
    calls.push({ path, init })
    if (init?.method === 'POST') {
      if (options.postError) throw new Error(options.postError)
      return options.postResponse ?? { ok: true }
    }
    if (options.getError) throw new Error(options.getError)
    return response
  } }
  const create = new Function('useState', 'useEffect', 'jsx', 'jsxs', 'useDrives', 'settingsDraft', 'settingsPatch', '$settings', 'Button', 'CONFIG_HINT', 'LocationManager', 'useLayoutPreferences', 'LayoutControls', 'ViewerControls', 'MAX_NAME', 'window',
    `${transport}\n${page}\nreturn SettingsPage`)
  const component = create(useState, useEffect, jsx, jsx, () => ({ drives: [], error: '' }), settingsDraft, settingsPatch, { set() {} }, 'button', '', 'location-manager', () => [{}, () => {}, ''], 'layout-controls', 'viewer-controls', MAX_NAME,
    { confirm: message => { confirmations.push(message); return options.confirm !== false } })
  const render = () => { cursor = 0; return component({ ctx }) }
  render(); mounted = true
  effects.forEach(fn => fn())
  await new Promise(resolve => setImmediate(resolve))
  return { render, calls, confirmations }
}

function nodes(tree) {
  if (!tree || typeof tree !== 'object') return []
  return [tree, ...[].concat(tree.props?.children ?? []).flatMap(nodes)]
}
function text(tree) {
  if (tree == null || typeof tree === 'boolean') return ''
  if (typeof tree !== 'object') return String(tree)
  return [].concat(tree.props?.children ?? []).map(text).join(' ')
}
function field(tree, prefix) {
  const label = nodes(tree).find(n => n.type === 'label' && text(n).includes(prefix))
  assert.ok(label, `missing ${prefix} label`)
  const input = nodes(label).find(n => n.type === 'input' || n.type === 'select')
  assert.ok(input, `missing ${prefix} input`)
  return input
}
async function submit(tree) {
  const form = nodes(tree).find(n => n.type === 'form')
  assert.ok(form, 'settings form is present')
  await form.props.onSubmit({ preventDefault() {} })
}
const sharedResponse = (sharing = true, readonly = true) => ({
  settings: { max_entries: 3456, trash_days: 22, shared_settings: sharing,
    single_click_files: false, single_click_folders: false, generated_files: {} },
  source: 'Shared configuration at /srv/drive.yaml', shared_readonly: readonly
})

test('settings load shows the descriptive source and save wraps the patch for the backend', async () => {
  const app = await mountSettings(sharedResponse(false, false))
  assert.match(text(app.render()), /Shared configuration at \/srv\/drive\.yaml/)
  field(app.render(), 'Maximum entries').props.onChange({ target: { value: '4000' } })
  await submit(app.render())
  assert.deepEqual(app.calls.map(c => [c.path, c.init?.method ?? 'GET']), [
    ['/settings', 'GET'], ['/settings', 'POST'], ['/settings', 'GET']
  ])
  assert.deepEqual(app.calls[1].init.body, { settings: {
    max_entries: 4000, trash_days: 22, shared_settings: false,
    single_click_files: false, single_click_folders: false, generated_files: {}
  } })
  assert.match(text(app.render()), /Settings saved/)
})

test('shared read-only settings disable protected controls and omit them from the patch', async () => {
  const app = await mountSettings(sharedResponse())
  let tree = app.render()
  assert.equal(field(tree, 'Maximum entries').props.disabled, true)
  assert.equal(field(tree, 'Trash retention').props.disabled, true)
  assert.match(text(tree), /read.only/i)
  field(tree, 'Open files').props.onChange({ target: { checked: true } })
  await submit(app.render())
  const patch = app.calls[1].init.body.settings
  assert.equal(Object.hasOwn(patch, 'max_entries'), false)
  assert.equal(Object.hasOwn(patch, 'trash_days'), false)
  assert.equal(patch.single_click_files, true)
})

test('turning sharing off makes both values editable even when the shared file is read-only', async () => {
  const app = await mountSettings(sharedResponse())
  field(app.render(), 'Use shared').props.onChange({ target: { checked: false } })
  let tree = app.render()
  assert.equal(field(tree, 'Maximum entries').props.disabled, false)
  assert.equal(field(tree, 'Trash retention').props.disabled, false)
  field(tree, 'Maximum entries').props.onChange({ target: { value: '5000' } })
  field(app.render(), 'Trash retention').props.onChange({ target: { value: '10' } })
  await submit(app.render())
  assert.equal(app.calls[1].init.body.settings.shared_settings, false)
  assert.equal(app.calls[1].init.body.settings.max_entries, 5000)
  assert.equal(app.calls[1].init.body.settings.trash_days, 10)
})

test('read/write default access is saved only after one confirmation', async () => {
  const declined = await mountSettings(sharedResponse(false, false), { confirm: false })
  assert.equal(field(declined.render(), 'Default access').props.value, 'read')
  field(declined.render(), 'Default access').props.onChange({ target: { value: 'write' } })
  await submit(declined.render())
  assert.equal(declined.confirmations.length, 1)
  assert.equal(declined.calls.length, 1, 'nothing is saved without the confirmation')

  const app = await mountSettings(sharedResponse(false, false))
  field(app.render(), 'Default access').props.onChange({ target: { value: 'write' } })
  await submit(app.render())
  assert.equal(app.calls[1].init.body.settings.default_mode, 'write')
  assert.match(app.confirmations[0], /skills.*approval/i)
})

test('a stored read/write default asks nothing again, and going back to read-only needs no confirmation', async () => {
  const response = sharedResponse(false, false)
  response.settings.default_mode = 'write'
  const app = await mountSettings(response)
  await submit(app.render())
  assert.equal(Object.hasOwn(app.calls[1].init.body.settings, 'default_mode'), false)
  field(app.render(), 'Default access').props.onChange({ target: { value: 'read' } })
  await submit(app.render())
  assert.equal(app.calls[3].init.body.settings.default_mode, 'read')
  assert.deepEqual(app.confirmations, [])
})

test('turning sharing off does not copy the root profile\'s default access', async () => {
  const response = sharedResponse()
  response.settings.default_mode = 'write'
  const app = await mountSettings(response)
  assert.equal(field(app.render(), 'Default access').props.disabled, true)
  field(app.render(), 'Use shared').props.onChange({ target: { checked: false } })
  await submit(app.render())
  assert.equal(Object.hasOwn(app.calls[1].init.body.settings, 'default_mode'), false)
  assert.deepEqual(app.confirmations, [])
})

test('the sidebar name is trimmed, limited and editable under sharing', async () => {
  const app = await mountSettings(sharedResponse())
  assert.equal(field(app.render(), 'Name in the sidebar').props.disabled, false)
  field(app.render(), 'Name in the sidebar').props.onChange({ target: { value: `  Files ${'x'.repeat(90)}` } })
  await submit(app.render())
  assert.equal(app.calls[1].init.body.settings.sidebar_name, `Files ${'x'.repeat(90)}`.slice(0, MAX_NAME))
})

test('backend load and save errors are visible and never reported as saved', async () => {
  const failedLoad = await mountSettings(null, { getError: 'backend unavailable' })
  assert.match(text(failedLoad.render()), /backend unavailable/)
  assert.ok(nodes(failedLoad.render()).some(n => n.props?.role === 'alert'))
  const failedSave = await mountSettings(sharedResponse(false, false), {
    postResponse: { ok: false, code: 'invalid', message: 'Settings rejected by backend' }
  })
  await submit(failedSave.render())
  assert.match(text(failedSave.render()), /Settings rejected by backend/)
  assert.ok(nodes(failedSave.render()).some(n => n.props?.role === 'alert'))
  assert.doesNotMatch(text(failedSave.render()), /Settings saved/)
  assert.equal(failedSave.calls.length, 2, 'failed POST must not trigger a refresh')
})

test('single click is opt-in separately for files and folders', () => {
  assert.equal(shouldActivate({}, false, 1), false)
  assert.equal(shouldActivate({ single_click_files: true }, false, 1), true)
  assert.equal(shouldActivate({ single_click_files: true }, true, 1), false)
  assert.equal(shouldActivate({ single_click_folders: true }, true, 1), true)
  assert.equal(shouldActivate({ single_click_folders: true }, true, 2), false)
})

test('draft defaults and valid patch preserve generated file mappings', () => {
  const draft = settingsDraft({ generated_files: { 'SOUL.md': 'Edit persona' } })
  assert.equal(draft.max_entries, '2000')
  assert.equal(draft.single_click_files, false)
  assert.deepEqual(settingsPatch(draft).generated_files, { 'SOUL.md': 'Edit persona' })
})

test('settings reject malformed mappings and out of range numbers', () => {
  const draft = settingsDraft({})
  assert.throws(() => settingsPatch({ ...draft, max_entries: '49' }))
  assert.throws(() => settingsPatch({ ...draft, trash_days: '1.5' }))
  assert.throws(() => settingsPatch({ ...draft, generated_files: '[]' }))
  assert.throws(() => settingsPatch({ ...draft, generated_files: '{"a":3}' }))
})
