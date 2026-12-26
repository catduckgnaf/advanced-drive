import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { stabilizeLocations } from '../desktop/settings.mjs'

test('freezes derived keys without mutating raw entries or explicit keys', () => {
  const roots = ['/srv/docs', { path: '/srv/other', label: 'docs', local: { linux: '/home/docs' }, extra: 3 }, { path: '/srv/third', key: 'My Key' }]
  const stable = stabilizeLocations(roots, ['docs', 'docs-2', 'my-key'])
  assert.deepEqual(stable.map(r => r.key), ['docs', 'docs-2', 'My Key'])
  assert.equal(stable[1].extra, 3)
  assert.deepEqual(stable[1].local, { linux: '/home/docs' })
  assert.equal(roots[0], '/srv/docs')
  assert.equal(roots[1].key, undefined)
})

test('refuses invalid and ambiguous identities instead of redirecting them', () => {
  assert.throws(() => stabilizeLocations(['/bad'], [null]), /invalid/)
  assert.throws(() => stabilizeLocations([{ path: '/a', key: 'same' }, { path: '/b', key: 'same' }], ['same', 'same-2']), /ambiguous/)
  assert.throws(() => stabilizeLocations([{ path: '/a', key: 'wrong' }], ['different']), /ambiguous/)
})
