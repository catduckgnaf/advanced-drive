import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const src = await readFile(new URL('../desktop/plugin.src.js', import.meta.url), 'utf8')
const block = src.slice(src.indexOf('let unsaved = null'), src.indexOf('\n}\n', src.indexOf('function leaveEdits')) + 2)

function guard() {
  const dialogs = []
  const api = new Function('openDialog', `${block}; return { leaveEdits, edit: name => { unsaved = name } }`)(d => dialogs.push(d))
  return { ...api, dialogs }
}

test('with nothing unsaved the page moves on at once', () => {
  const g = guard()
  let moved = 0
  g.leaveEdits(() => moved++)
  assert.equal(moved, 1)
  assert.equal(g.dialogs.length, 0)
})

test('unsaved edits are only dropped after Discard', () => {
  const g = guard()
  let moved = 0
  g.edit('a.txt')
  g.leaveEdits(() => moved++)
  assert.equal(moved, 0)
  assert.match(g.dialogs[0].message, /a\.txt/)
  assert.equal(g.dialogs[0].buttons[0].run, undefined)   // Keep editing only closes the dialog
  g.dialogs[0].buttons[1].run()
  assert.equal(moved, 1)
})

test('opening a file, Back and Insert in chat all ask first', () => {
  assert.match(src, /setPreview = useCallback\(item => leaveEdits\(/)
  assert.match(src, /back: stack\.length > 1 \? \(\) => leaveEdits\(/)
  assert.match(src, /insert: abs => leaveEdits\(/)
  assert.match(src, /\(unsaved \? drives : visible\)\.some/)
})

test('a config save replaces the editor text with the newly masked file', () => {
  assert.match(src, /if \(res\.text !== undefined\) setDraft\(current => \(current === null \? null : res\.text\)\)/)
})
