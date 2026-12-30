export type Patch = {
  code_diff?: string
  diff_summary?: string
  modified_files?: string[]
  added_files?: string[]
  deleted_files?: string[]
}

type Change = 'modified' | 'added' | 'deleted'
export type FilePatch = {
  path: string
  change?: Change
  raw: string
  additions: number
  deletions: number
  rows: { kind: 'ins' | 'del' | 'context' | 'hunk' | 'note'; before?: number; after?: number; text: string }[]
}

const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/
const endings = ': line endings changed'

function parseFile(raw: string): FilePatch {
  const lines = raw.split('\n')
  const file: FilePatch = { path: '', raw, additions: 0, deletions: 0, rows: [] }
  if (lines.length === 1 && raw.endsWith(endings)) {
    file.path = raw.slice(0, -endings.length)
    file.rows.push({ kind: 'note', text: 'Line endings changed' })
    return file
  }
  if (!lines[0].startsWith('--- ') || !lines[1]?.startsWith('+++ ')) {
    file.path = 'Saved patch'
    file.rows.push({ kind: 'note', text: raw })
    return file
  }
  const oldPath = lines[0].slice(4)
  const newPath = lines[1].slice(4)
  if (oldPath === '/dev/null') file.change = 'added'
  if (newPath === '/dev/null') file.change = 'deleted'
  file.path = (file.change === 'deleted' ? oldPath : newPath).replace(/^[ab]\//, '')
  let before = 0, after = 0
  for (const text of lines.slice(2)) {
    const start = hunk.exec(text)
    if (start) {
      before = Number(start[1])
      after = Number(start[2])
      file.rows.push({ kind: 'hunk', text })
    } else if (text.startsWith('+')) {
      file.additions++
      file.rows.push({ kind: 'ins', after: after++, text })
    } else if (text.startsWith('-')) {
      file.deletions++
      file.rows.push({ kind: 'del', before: before++, text })
    } else if (text.startsWith(' ')) {
      file.rows.push({ kind: 'context', before: before++, after: after++, text })
    } else if (text) file.rows.push({ kind: 'note', text })
  }
  return file
}

export function parsePatch(data: Patch) {
  // The SDK separates files with a blank line. Blank lines inside hunks
  // always have a prefix, including unchanged lines (one space).
  const files = (data.code_diff || '').split('\n\n').filter(Boolean).map(parseFile)
  const byPath = new Map(files.map((f) => [f.path, f]))
  let total = 0
  const truncated: Change[] = []
  for (const change of ['modified', 'added', 'deleted'] as const) {
    let names = data[`${change}_files`]
    if (names) total += names.length
    else {
      // Earlier workspace servers return only the summary and unified patch.
      const part = data.diff_summary?.split('; ').find((s) => s.startsWith(change + '('))
      const match = part?.match(/^\w+\((\d+)\): (.*)$/)
      if (!match) continue
      const count = Number(match[1])
      total += count
      names = count === 1 ? [match[2]] : match[2].split(', ')
      if (names.length !== Math.min(count, 8)) continue
      if (count > names.length) truncated.push(change)
    }
    for (const path of names) {
      const file = byPath.get(path)
      if (file) file.change = change
      else files.push({ path, change, raw: '', additions: 0, deletions: 0, rows: [] })
    }
  }
  // When only one list was shortened, the remaining patches all belong to it.
  if (truncated.length === 1 && files.length === total) {
    for (const file of files) file.change ??= truncated[0]
  }
  return { files, missing: Math.max(0, total - files.length) }
}
