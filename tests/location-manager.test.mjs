import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { readFile } from 'node:fs/promises'

// Verify the actual manager is available in both entry points, including an empty page.
test('location management is reachable from the Drive page and settings', async () => {
  const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
  assert.match(src, /function LocationManager\(/)
  const page = src.slice(src.indexOf('function DrivePage('), src.indexOf('function SettingsPage('))
  const settings = src.slice(src.indexOf('function SettingsPage('), src.indexOf('\nexport default {'))
  assert.match(page, /LocationManager/)
  assert.match(settings, /LocationManager/)
  const empty = page.slice(page.indexOf('if (!drives.length)'), page.indexOf('const keys ='))
  assert.match(empty, /LocationManager|Add location/)
})
