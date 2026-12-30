import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, File, Folder, Maximize2, PanelLeft, Search, X } from 'lucide-react'
import { CopyText } from './copy'
import { FilePatch, parsePatch, Patch } from './patch'

function Counts({ plus, minus }: { plus: number; minus: number }) {
  return (
    <span className="patch-counts" aria-label={plus + ' additions, ' + minus + ' deletions'}>
      <span>+{plus}</span><span>−{minus}</span>
    </span>
  )
}

const Lines = memo(function Lines({ file }: { file: FilePatch }) {
  const largest = file.rows.reduce((max, r) => Math.max(max, r.before ?? 0, r.after ?? 0), 0)
  const digits = Math.max(2, String(largest).length)
  return (
    <div className="patch-lines" style={{ gridTemplateColumns: `repeat(2, ${digits + 2}ch) minmax(0, 1fr)` }}>
      {file.rows.length ? file.rows.map((row, i) => (
        <div key={i} className={'patch-row ' + row.kind}>
          <span aria-hidden="true">{row.before}</span>
          <span aria-hidden="true">{row.after}</span>
          <code>{row.text}</code>
        </div>
      )) : <div className="patch-empty">No text diff available</div>}
    </div>
  )
})

type Tree = { dirs: Map<string, Tree>; files: FilePatch[] }

function treeFor(files: FilePatch[], filter: string): Tree {
  const root: Tree = { dirs: new Map(), files: [] }
  for (const file of files) {
    if (!file.path.toLowerCase().includes(filter)) continue
    let parent = root
    for (const part of file.path.split('/').slice(0, -1)) {
      if (!parent.dirs.has(part)) parent.dirs.set(part, { dirs: new Map(), files: [] })
      parent = parent.dirs.get(part)!
    }
    parent.files.push(file)
  }
  return root
}

function FileTree({ tree, selected, choose }: {
  tree: Tree; selected: FilePatch; choose: (file: FilePatch) => void
}) {
  return (
    <>
      {[...tree.dirs].map(([name, dir]) => (
        <details key={name} open>
          <summary><ChevronRight /><Folder /><span className="truncate">{name}</span></summary>
          <FileTree tree={dir} selected={selected} choose={choose} />
        </details>
      ))}
      {tree.files.map((file) => (
        <button key={file.path} title={file.path} aria-label={file.path}
          aria-current={selected === file ? 'true' : undefined} onClick={() => choose(file)}>
          <File />
          <span className="truncate">{file.path.split('/').at(-1)}</span>
          <span className={'patch-tag ' + file.change} title={file.change ?? 'modified'}>
            {file.change === 'added' ? 'A' : file.change === 'deleted' ? 'D' : 'M'}
          </span>
        </button>
      ))}
    </>
  )
}

export function Diff({ data }: { data: Patch }) {
  const { files, missing } = useMemo(() => parsePatch(data), [data])
  const [path, select] = useState('')
  const [query, filter] = useState('')
  const [expanded, expand] = useState(false)
  const [drawer, showFiles] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const tree = useMemo(() => treeFor(files, query.trim().toLowerCase()), [files, query])
  const file = files.find((f) => f.path === path) ?? files[0]
  const count = files.length + missing
  useEffect(() => {
    if (expanded) dialog.current?.showModal()
  }, [expanded])
  if (!file) return <p>{data.diff_summary || 'No text diff available.'}</p>
  const review = (
    <div className="diff">
      <div className="patch-overview">
        <button className="icon toggle-files" aria-label="Changed files" aria-expanded={drawer}
          onClick={() => showFiles(!drawer)}><PanelLeft /></button>
        <strong>{count} {count === 1 ? 'file changed' : 'files changed'}</strong>
        <Counts plus={files.reduce((n, f) => n + f.additions, 0)} minus={files.reduce((n, f) => n + f.deletions, 0)} />
        <span className="grow" />
        {data.code_diff && <CopyText text={data.code_diff} label="Copy full diff" />}
        {expanded ? (
          <button className="icon" aria-label="Close review" title="Close review" onClick={() => dialog.current?.close()}>
            <X />
          </button>
        ) : (
          <button className="icon" aria-label="Expand review" title="Expand review" onClick={() => expand(true)}>
            <Maximize2 />
          </button>
        )}
      </div>
      <div className="patch-body">
        <nav className={'patch-tree scroll' + (drawer ? ' shown' : '')} aria-label="Changed files">
          <label>
            <Search />
            <input type="search" placeholder="Filter files" aria-label="Filter changed files" value={query}
              onChange={(e) => filter(e.target.value)} />
          </label>
          <FileTree key={query} tree={tree} selected={file} choose={(f) => {
            select(f.path)
            showFiles(false)
          }} />
          {!tree.files.length && !tree.dirs.size && <p>No matching files</p>}
          {missing > 0 && <p>{missing} more {missing === 1 ? 'file' : 'files'} without a saved text diff.</p>}
        </nav>
        {drawer && <button className="patch-shade" aria-label="Dismiss file list" onClick={() => showFiles(false)} />}
        <section key={file.path} className="patch-file scroll" aria-label={'Diff for ' + file.path}>
          <div className="patch-header">
            <span className="patch-path">{file.path}</span>
            {file.change && file.change !== 'modified' && <span className={'patch-tag ' + file.change}>{file.change}</span>}
            {!!(file.additions || file.deletions) && <Counts plus={file.additions} minus={file.deletions} />}
            {file.raw && <CopyText text={file.raw} label={'Copy diff for ' + file.path} />}
          </div>
          <Lines file={file} />
        </section>
      </div>
    </div>
  )
  return expanded ? (
    <dialog ref={dialog} className="review-dialog" aria-label="Review changes"
      onClose={() => expand(false)} onKeyDown={(e) => e.stopPropagation()}>
      {review}
    </dialog>
  ) : review
}
