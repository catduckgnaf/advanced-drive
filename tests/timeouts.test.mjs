import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const block = src.slice(src.indexOf('const SLOW_MS'), src.indexOf('.then(okOrThrow)', src.indexOf('const SLOW_MS')) + '.then(okOrThrow)'.length)
const post = new Function('okOrThrow', `${block}; return post`)(x => x)

test('slow file work outlives the Desktop request timeout and other posts keep it', async () => {
  const seen = []
  const ctx = { rest: async (path, opts) => { seen.push([path, opts.timeoutMs]); return {} } }
  for (const path of ['/upload', '/copy', '/move', '/delete', '/restore', '/purge', '/save']) await post(ctx, path, {})
  assert.deepEqual(seen.map(([, ms]) => ms), [600000, 600000, 600000, 600000, 600000, 600000, undefined])
})

test('previews get the same time', () => {
  assert.equal(src.match(/ctx\.rest\(`\/preview[^\n]*timeoutMs: SLOW_MS/g).length, 2)
})
