import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowUpRight,
  Boxes,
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
  Tab,
  Run,
  Worker,
  Session,
  makeTab,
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
import { CopyText, Empty, ProviderMark, Spinner, Markdown } from './chat'
import { RunPicker, Diff } from './graph'

export function Workers({ session: s, tab }: { session: Session; tab: Tab }) {
  const { details, open, show, terminal } = useWorkspace(),
    sid = s.id
  const runs = details[sid]?.runs.filter((x) => x.graph || x.workers?.length) ?? []
  const [rid, select] = useState(tab.run ?? '')
  const [starting, set] = useState('')
  const run = runs.find((x) => x.id === rid) ?? runs.at(-1)
  const start = async (k: string, readonly = false) => {
    set(k)
    try {
      await terminal(sid, k, undefined, undefined, readonly)
    } finally {
      set('')
    }
  }
  return (
    <div className="workers scroll">
      <div className="panel-title">
        <Boxes />
        <h3>Workers</h3>
        <button className="small" onClick={() => show({ kind: 'settings', sid })}>
          Configure
        </button>
      </div>
      {run && <RunPicker runs={runs} current={run} change={select} />}
      {run?.workers?.length ? (
        run.workers.map((w) => (
          <button
            className="task-row"
            key={w.n}
            onClick={() =>
              open(
                makeTab(sid, 'trace', {
                  target: run.id + '-' + w.n,
                  run: run.id,
                  worker: w.n,
                  label: names[w.backend],
                }),
              )
            }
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
              {w.turn ? 'Turn ' + w.turn : 'Single worker'} · {w.model}
              {w.commands !== undefined ? ' · ' + w.commands + ' commands' : ''}
            </small>
          </button>
        ))
      ) : (
        <p className="muted">
          {s.busy
            ? 'Waiting for the planner to assign a task.'
            : 'Worker activity will appear here when Saina starts a task.'}
        </p>
      )}
      <h4>Native terminals</h4>
      {s.terminals?.map((t) => (
        <button
          className="setting"
          key={t.id}
          onClick={() => open(makeTab(sid, 'terminal', { target: t.id, label: names[t.backend] }))}
        >
          <ProviderMark id={t.backend} />
          {names[t.backend]}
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
          : 'Interactive terminals use this session’s files. End a writable terminal before starting another harness run.'}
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
type TraceData = { worker: Worker; packet: string; events: { type: string; text: string; time: number }[] }
export function Trace({ tab, session: s }: { tab: Tab; session: Session }) {
  const { terminal, details, graph } = useWorkspace(),
    sid = s.id
  const run = details[sid]?.runs.find((r) => r.id === tab.run)
  const live = run?.workers?.[tab.worker!]?.state === 'running'
  const { data, error } = useResource<TraceData>(
    evidence(sid, tab.run!) + '/trace?n=' + tab.worker,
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
          <button className="small" onClick={() => terminal(sid, w.backend, tab.run, tab.worker)}>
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
        <a className="icon" title="Download" download href={url + '&download=1'}>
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

function Changes({ sid, run }: { sid: string; run: Run }) {
  const { graph } = useWorkspace()
  const url = evidence(sid, run.id)
  const { data, error } = useResource<any>(url + (run.single ? '/single' : '/graph'), run.graph)
  const receipts: any[] = data?.graph?.receipt_index.filter((r: any) => r.tool_scope === 'read_write') || []
  const [choice, set] = useState('')
  const id = choice || receipts.at(-1)?.id
  const resp = useResource<any>(id ? url + '/receipt?id=' + encodeURIComponent(id) : '')
  if (error || resp.error) return <p className="alert">{error || resp.error}</p>
  if (!data)
    return (
      <div className="center">
        <Spinner />
      </div>
    )
  if (run.single)
    return (
      <div className="changes scroll">
        <p>{data.diff_summary || 'No edits recorded.'}</p>
        {data.code_diff && (
          <>
            <CopyText text={data.code_diff} />
            <Diff text={data.code_diff} />
          </>
        )}
      </div>
    )
  if (!id)
    return (
      <Empty title="No changes recorded" icon={<GitCompare />}>
        Changes will appear when a worker edits files.
      </Empty>
    )
  return (
    <div className="changes scroll">
      <div className="dialog-line">
        <select aria-label="Write revision" value={id} onChange={(e) => set(e.target.value)}>
          {receipts.map((r) => (
            <option value={r.id} key={r.id}>
              Revision {r.write_revision} · {r.id}
            </option>
          ))}
        </select>
        <button className="small" onClick={() => graph(sid, run.id, id, true)}>
          <Network />
          Evidence
        </button>
      </div>
      <p>{resp.data?.diff_summary || 'No text changes for this revision.'}</p>
      {resp.data?.code_diff && (
        <>
          <CopyText text={resp.data.code_diff} />
          <Diff text={resp.data.code_diff} />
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
        Attach files in chat or import a project copy.
        {!s.busy && !s.source && (
          <button className="small" onClick={() => show({ kind: 'folder', sid: s.id })}>
            Import folder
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
                title={f.path + (f.dir ? '' : ' · ' + humanBytes(f.size))}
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
  const { details, draft } = useWorkspace(),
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
        <span className="truncate" title={s.title}>
          {s.source?.split('/').pop() || s.title}
        </span>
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
