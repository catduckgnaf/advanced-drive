import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { editLocation } from '../desktop/settings.mjs'

test('editing a location preserves its identity, ignore rules, unknown fields and other local mappings', () => {
  const original = { key: 'stable', label: 'Before', type: 'files', path: '/old', mode: 'read',
    ignore: ['private'], local: { windows: { '': 'C:\\old', nested: 'D:\\nested' }, linux: { '': '/local' } },
    future_option: { enabled: true } }
  const updated = editLocation(original, { label: 'After', path: '/new', localPath: 'C:\\new' }, 'windows')
  assert.deepEqual(updated, { ...original, label: 'After', path: '/new',
    local: { windows: { '': 'C:\\new', nested: 'D:\\nested' }, linux: { '': '/local' } } })
  assert.equal(original.label, 'Before')
  assert.equal(original.local.windows[''], 'C:\\old')
})

test('editing a location persists its mounted filesystem write setting', () => {
  const original = { key: 'stable', path: '/docs', mode: 'write' }
  assert.deepEqual(editLocation(original, { allow_mount_writes: true }, 'linux'),
    { ...original, allow_mount_writes: true })
})

test('editing a string local mapping preserves other platforms and clearing removes only this one', () => {
  const original = { path: '/docs', local: '/shared' }
  assert.deepEqual(editLocation(original, { localPath: '' }, 'linux').local,
    { windows: '/shared', macos: '/shared' })
  assert.deepEqual(editLocation({ path: '/docs', local: { linux: '/old' } }, { localPath: '' }, 'linux').local, {})
})

test('editing a legacy path string retains its path and defaults to read', () => {
  assert.deepEqual(editLocation('/docs', { label: 'Documents' }, 'linux'),
    { path: '/docs', label: 'Documents', mode: 'read' })
})

test('new locations default to read and do not implicitly add local mappings', () => {
  assert.deepEqual(editLocation(null, { label: 'Docs', path: '/docs', type: 'files' }, 'linux'),
    { label: 'Docs', path: '/docs', type: 'files', mode: 'read' })
})
