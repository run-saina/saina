import test from 'node:test'
import assert from 'node:assert/strict'
import { parsePatch } from '../frontend/patch.ts'

const first = '--- a/a b.js\n+++ b/a b.js\n@@ -2,3 +2,3 @@\n keep\n--- remove\n+++ add\n \n@@ -19 +19,2 @@\n end\n+another'
const second = '--- a/docs/old.md\n+++ /dev/null\n@@ -1 +0,0 @@\n-goodbye'
const third = '--- a/new.txt\n+++ b/new.txt\n@@ -0,0 +1 @@\n+hello'
const code_diff = [first, second, third].join('\n\n')

test('file boundaries, line numbers across hunks, and content that looks like a header', () => {
  const { files, missing } = parsePatch({ code_diff, added_files: ['new.txt', 'photo.png'] })
  assert.equal(missing, 0)
  assert.deepEqual(files.map(f => f.raw), [first, second, third, ''])
  assert.deepEqual(files.map(f => [f.path, f.additions, f.deletions]), [
    ['a b.js', 2, 1], ['docs/old.md', 0, 1], ['new.txt', 1, 0], ['photo.png', 0, 0],
  ])
  assert.equal(files[1].change, 'deleted')
  assert.equal(files[2].change, 'added')
  assert.deepEqual(files[0].rows.map(r => [r.before, r.after]), [
    [undefined, undefined], [2, 2], [3, undefined], [undefined, 3], [4, 4],
    [undefined, undefined], [19, 19], [undefined, 20],
  ])
})

test('summary-only records, missing text patches and line endings', () => {
  const { files } = parsePatch({ code_diff: 'a.js: line endings changed', diff_summary: 'modified(1): a.js; added(1): image, one.png' })
  assert.equal(files.length, 2)
  assert.equal(files[0].rows[0].kind, 'note')
  assert.equal(files[1].path, 'image, one.png')
  assert.equal(files[1].raw, '')
  assert.equal(parsePatch({ diff_summary: 'added(9): a, b, c, d, e, f, g, h' }).missing, 1)
})

test('recovers the change type for patches beyond an older summary preview', () => {
  const data = {
    code_diff: third,
    diff_summary: 'added(9): a, b, c, d, e, f, g, h',
  }
  const { files } = parsePatch(data)
  assert.equal(files.length, 9)
  assert.equal(files[0].change, 'added')
})
