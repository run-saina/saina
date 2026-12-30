import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Download,
  File,
  Folder,
  FolderOpen,
  GitCompare,
  Network,
  Paperclip,
  Plus,
  RefreshCw,
  Search,
  Shield,
  SquareTerminal,
} from 'lucide-react'
import {
  useWorkspace,
  Worker,
  Session,
  makeTab,
  terminalTab,
  explorerFileType,
  terminalTitle,
  base,
  evidence,
  chat,
  native,
  roles,
  names,
  humanBytes,
  clock,
  useResource,
} from './data'
import { CopyText } from './copy'
import { Changes, Empty, ProviderMark, Spinner, Markdown } from './chat'
import { RunPicker } from './graph'

export function Workers({ session: s, runId }: { session: Session; runId?: string }) {
  const { details, open, workers, terminal } = useWorkspace(),
    sid = s.id
  const runs = details[sid]?.runs.filter((x) => x.graph || x.workers?.length) ?? []
  const [starting, set] = useState('')
  const run = runs.find((x) => x.id === runId) ?? runs.at(-1)
  const start = async (k: string, readonly = false) => {
    set(k)
    try {
      await terminal(sid, k, { readonly })
    } finally {
      set('')
    }
  }
  return (
    <div className="workers scroll">
      {run && <RunPicker runs={runs} current={run} change={(id) => workers(sid, id, undefined, true)} />}
      {run?.workers?.length ? (
        run.workers.map((w) => (
          <button
            className="task-row"
            key={w.n}
            onClick={() => workers(sid, run.id, w.n)}
          >
            <span>
              <ProviderMark id={w.backend} />
              {names[w.backend]} <small>{roles[w.role]}</small>
              <i className="grow" />
              {w.state === 'running' ? (
                <Spinner />
              ) : (
                <span className={w.state === 'completed' ? 'mint' : 'warning'}>{w.state}</span>
              )}
            </span>
            <b>{w.title}</b>
            <small>
              {w.turn ? 'Step ' + w.turn : 'Single worker'} · {w.model}
              {w.commands !== undefined ? ' · ' + w.commands + ' commands' : ''}
            </small>
          </button>
        ))
      ) : (
        <p className="muted">
          {s.busy
            ? 'Waiting for the next assignment.'
            : 'Worker activity will appear here when Saina starts a task.'}
        </p>
      )}
      <h4>Native terminals</h4>
      {s.terminals?.map((t) => (
        <button
          className="setting"
          key={t.id}
          onClick={() => open(terminalTab(sid, t))}
        >
          {t.backend === 'shell' ? <SquareTerminal /> : <ProviderMark id={t.backend} />}
          {terminalTitle(t)}
          <span className="grow" />
          <small>
            {t.exit === null ? (t.readonly ? 'Read-only' : 'Live') : 'Exited'} · {clock(t.started)}
          </small>
          <ArrowUpRight />
        </button>
      ))}
      <p className="muted">
        {s.busy
          ? 'New terminals have read-only access while the harness is running.'
          : 'Terminals share this session’s files. Closing a tab leaves the terminal running. Use End to stop it.'}
      </p>
      {native.map((k) => (
        <div className="native-choice" key={k}>
          <button className="setting" disabled={!!starting} onClick={() => start(k)}>
            <ProviderMark id={k} />
            Open {names[k]}
            <i className="grow" />
            {starting === k ? <Spinner /> : <Plus />}
          </button>
          {!s.busy && (
            <button
              className="icon"
              aria-label={'Open ' + names[k] + ' read-only'}
              title="Open read-only"
              onClick={() => start(k, true)}
            >
              <Shield />
            </button>
          )}
        </div>
      ))}
    </div>
  )
}
import { protectedUrl } from './auth'
type TraceData = { worker: Worker; packet: string; events: { type: string; text: string; time: number }[] }
export function Trace({ runId, index, session: s }: { runId: string; index: number; session: Session }) {
  const { terminal, details, graph } = useWorkspace(),
    sid = s.id
  const run = details[sid]?.runs.find((r) => r.id === runId)
  const live = run?.workers?.[index]?.state === 'running'
  const { data, error } = useResource<TraceData>(
    evidence(sid, runId) + '/trace?n=' + index,
    live ? 'live' : 'done',
    live ? 1600 : 0,
  )
  const [packet, set] = useState(false)
  const log = useRef<HTMLDivElement>(null),
    follow = useRef(true)
  useEffect(() => {
    if (log.current && follow.current && !packet) log.current.scrollTop = log.current.scrollHeight
  }, [data?.events.length, packet])
  if (!data) return <div className="center">{error || <Spinner />}</div>
  const w = data.worker
  return (
    <div className="trace">
      <div className="panel-title">
        <ProviderMark id={w.backend} />
        <h3>{names[w.backend]}</h3>
        <small>
          {roles[w.role]} · {w.state}
        </small>
        {run?.graph ? (
          <button
            className="icon"
            title="Inspect action in graph"
            onClick={() => graph(sid, run.id, w.action, true)}
          >
            <Network />
          </button>
        ) : null}
      </div>
      <div className="worker-title">{w.title}</div>
      <div className="viewhead">
        <div className="seg">
          <button className={!packet ? 'active' : ''} onClick={() => set(false)}>
            Activity
          </button>
          <button className={packet ? 'active' : ''} onClick={() => set(true)}>
            Work packet
          </button>
        </div>
        {!s.busy && w.thread && (
          <button className="small" onClick={() => terminal(sid, w.backend, { run: runId, worker: index })}>
            <SquareTerminal />
            Resume in CLI
          </button>
        )}
      </div>
      <div
        className="log scroll"
        ref={log}
        onScroll={(e) => {
          const n = e.currentTarget
          follow.current = n.scrollHeight - n.scrollTop - n.clientHeight < 55
        }}
      >
        {packet ? (
          <>
            <CopyText text={data.packet} />
            <pre>{data.packet}</pre>
          </>
        ) : (
          <>
            {data.events.map((e, i) => (
              <div key={i} className={'event ' + e.type}>
                {e.type === 'command' && <span>❯ </span>}
                {e.text}
              </div>
            ))}
            {live && (
              <span>
                <Spinner /> Running…
              </span>
            )}
          </>
        )}
      </div>
      <div className="tracefoot">
        {w.model} · {w.effort || 'default'} · {w.commands ?? 0} commands
        {w.cost != null ? ' · $' + w.cost.toFixed(4) : ''}
      </div>
    </div>
  )
}

type Entry = { path: string; name: string; dir: boolean; size: number }
export function FileView({
  sid,
  path,
  back,
  line,
}: {
  sid: string
  path: string
  back: () => void
  line?: number
}) {
  const { edit, draft, open, notify } = useWorkspace()
  const url = base(sid) + '/file?path=' + encodeURIComponent(path)
  const [stamp, reload] = useState(0)
  const { data, error } = useResource<{ text: string; truncated: boolean } | Blob>(url, stamp)
  const selected = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (line) selected.current?.scrollIntoView({ block: 'center' })
  }, [line, data])
  const [src, set] = useState(''),
    [render, preview] = useState(false)
  useEffect(() => {
    if (data instanceof Blob) {
      const src = URL.createObjectURL(data)
      set(src)
      return () => URL.revokeObjectURL(src)
    }
  }, [data])
  const attach = () => {
    edit(sid, { files: [...new Set([...draft(sid).files, path])] })
    open(chat(sid))
    notify('Attached to your next message.')
  }
  return (
    <div className="fileview">
      <div className="panel-title">
        <button className="icon" onClick={back} title="Close preview">
          <ArrowLeft />
        </button>
        <code className="truncate" title={path}>
          {path}
        </code>
        <div className="grow" />
        <button className="icon" aria-label="Attach to chat" title="Attach to chat" onClick={attach}>
          <Paperclip />
        </button>
        <button className="icon" title="Refresh file" onClick={() => reload(stamp + 1)}>
          <RefreshCw />
        </button>
        <a className="icon" title="Download" download href={protectedUrl(url + '&download=1')}>
          <Download />
        </a>
        {data && !(data instanceof Blob) && <CopyText text={data.text} />}
      </div>
      {error ? (
        <p className="muted pad">{error}</p>
      ) : !data ? (
        <div className="center">
          <Spinner />
        </div>
      ) : data instanceof Blob ? (
        <div className="scroll imageview">{src && <img alt={path} src={src} />}</div>
      ) : (
        <>
          {path.endsWith('.md') && (
            <button className="small previewToggle" onClick={() => preview(!render)}>
              {render ? 'View source' : 'Preview Markdown'}
            </button>
          )}
          {data.truncated && <small>Previewing first 512 KiB</small>}
          {render ? (
            <div className="scroll pad">
              <Markdown text={data.text} />
            </div>
          ) : (
            <pre className="source scroll">
              {data.text.split('\n').map((content, i) => (
                <div
                  key={i}
                  ref={i + 1 === line ? selected : undefined}
                  className={i + 1 === line ? 'cited-line' : undefined}
                >
                  <span>{i + 1}</span>
                  {content}
                </div>
              ))}
            </pre>
          )}
        </>
      )}
    </div>
  )
}

type TreeProps = {
  session: Session
  dir: string
  selected?: string
  stamp: string
  query: string
  depth: number
}
function Directory(props: TreeProps) {
  const { session: s, dir, stamp, depth, query, selected } = props
  const { open, show } = useWorkspace()
  const [expanded, set] = useState<string[]>([])
  const { data, error } = useResource<Entry[]>(
    base(s.id) + '/files?path=' + encodeURIComponent(dir),
    stamp,
    s.busy ? 2500 : 0,
  )
  if (error) return <p className="alert">{error}</p>
  if (!data)
    return (
      <div className="center">
        <Spinner />
      </div>
    )
  if (!data.length)
    return dir ? (
      <small style={{ paddingLeft: 18 + depth * 14 }}>Empty folder</small>
    ) : (
      <Empty title="This folder is empty" icon={<FolderOpen />}>
        {s.project ? 'This is the live working directory.' : 'Attach files or choose a working directory.'}
        {!s.busy && !s.source && !s.project && (
          <button className="small" onClick={() => show({ kind: 'folder', sid: s.id })}>
            Choose folder
          </button>
        )}
      </Empty>
    )
  return (
    <>
      {data
        .filter((f) => f.dir || f.name.toLowerCase().includes(query.toLowerCase()))
        .map((f) => {
          const active = expanded.includes(f.path)
          return (
            <div key={f.path}>
              <button
                aria-expanded={f.dir ? active : undefined}
                aria-current={selected === f.path ? 'page' : undefined}
                title={f.path + (f.dir ? '' : ' · ' + humanBytes(f.size) + ' · Drag into chat to reference')}
                draggable={!f.dir}
                onDragStart={(e) => {
                  if (f.dir) return
                  e.dataTransfer.setData(explorerFileType, s.id + ':' + f.path)
                  e.dataTransfer.effectAllowed = 'copy'
                }}
                style={{ paddingLeft: 8 + depth * 14 }}
                onClick={() =>
                  f.dir
                    ? set(active ? expanded.filter((x) => x !== f.path) : [...expanded, f.path])
                    : open(makeTab(s.id, 'files', { target: f.path }), selected ? 'center' : 'right')
                }
              >
                {f.dir ? (
                  <>
                    {active ? <ChevronDown /> : <ChevronRight />}
                    {active ? <FolderOpen className="mint" /> : <Folder className="mint" />}
                  </>
                ) : (
                  <File />
                )}
                <span className="truncate">{f.name}</span>
              </button>
              {f.dir && active && <Directory {...props} dir={f.path} depth={depth + 1} />}
            </div>
          )
        })}
    </>
  )
}

export function Explorer({ session: s, selected }: { session: Session; selected?: string }) {
  const { details, draft, show } = useWorkspace(),
    sid = s.id
  const [q, filter] = useState(''),
    [diff, mode] = useState(false),
    [rid, choose] = useState(''),
    [stamp, reload] = useState(0)
  const runs = details[sid]?.runs.filter((r) => r.graph || r.single) ?? [],
    run = runs.find((r) => r.id === rid) ?? runs.at(-1)
  return (
    <div className="files">
      <div className="viewhead">
        <div className="seg">
          <button className={!diff ? 'active' : ''} onClick={() => mode(false)}>
            <Folder />
            Files
          </button>
          <button className={diff ? 'active' : ''} onClick={() => mode(true)}>
            <GitCompare />
            Changes
          </button>
        </div>
        {!diff && (
          <button className="icon" aria-label="Refresh files" onClick={() => reload(stamp + 1)}>
            <RefreshCw />
          </button>
        )}
      </div>
      <div className="folder-name">
        <button className="folder-switch" title="Change working directory"
          onClick={() => show({ kind: 'folder', sid })}>
          <span className="truncate">{s.project?.split('/').pop() || s.source?.split('/').pop() || s.title}</span>
        </button>
        {details[sid] && <CopyText text={details[sid].path} />}
      </div>
      {diff ? (
        run ? (
          <>
            <RunPicker runs={runs} current={run} change={choose} />
            <Changes key={run.id} sid={sid} run={run} />
          </>
        ) : (
          <Empty title="No changes yet" icon={<GitCompare />}>
            Run a task to compare edits with its starting files.
          </Empty>
        )
      ) : (
        <>
          <label className="searchbox node-search">
            <Search />
            <input
              placeholder="Filter files"
              aria-label="Filter files"
              value={q}
              onChange={(e) => filter(e.target.value)}
            />
          </label>
          <div className="filelist scroll">
            <Directory
              key={s.project || sid}
              session={s}
              dir=""
              depth={0}
              selected={selected}
              query={q}
              stamp={[stamp, s.source, s.busy, s.updated, draft(sid).files.length].join('-')}
            />
          </div>
        </>
      )}
    </div>
  )
}
