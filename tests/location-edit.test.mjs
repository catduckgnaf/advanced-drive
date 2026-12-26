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

test('new locations default to read and do not implicitly add local mappings', () => {
  assert.deepEqual(editLocation(null, { label: 'Docs', path: '/docs', type: 'files' }, 'linux'),
    { label: 'Docs', path: '/docs', type: 'files', mode: 'read' })
})
