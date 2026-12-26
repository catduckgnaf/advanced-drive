import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { settingsDraft, settingsPatch, shouldActivate } from '../desktop/settings.mjs'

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
