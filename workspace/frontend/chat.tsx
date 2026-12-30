import React, { memo, useEffect, useRef, useState } from 'react'
import {
  Boxes,
  ArrowUp,
  ArrowDown,
  Plus,
  Check,
  FileText,
  X,
  ChevronDown,
  ChevronRight,
  Network,
  FolderOpen,
  ScanSearch,
  ListTree,
  Square,
  Paperclip,
  ChartNoAxesColumn,
  LoaderCircle,
  FileCode2,
  CheckCircle2,
  CircleAlert,
  GitCompare,
  TerminalSquare,
  Waypoints,
  SendHorizontal,
  RotateCcw,
  Cpu,
} from 'lucide-react'
import { CopyText } from './copy'
import { Diff } from './diff'
import { Patch } from './patch'
import { protectedUrl } from './auth'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {
  useWorkspace,
  useResource,
  base,
  evidence,
  explorerFileType,
  makeTab,
  Run,
  stepLabel,
  clock,
  capital,
  names,
  short,
  request,
  errorText,
  Model,
  Session,
} from './data'

export function Mark({ size = 24 }: { size?: number }) {
  return <img src="/mark.svg" width={size} height={size} alt="" />
}
export function Spinner() {
  return <LoaderCircle className="spin" size={16} />
}
export function ProviderMark({ id }: { id: string }) {
  if (id === 'agy')
    return (
      <svg viewBox="0 0 20 20" width="16" height="16" aria-hidden>
        <path d="M10 1Q11 9 19 10Q11 11 10 19Q9 11 1 10Q9 9 10 1" fill="#93baf7" />
      </svg>
    )
  if (id === 'claude')
    return (
      <svg viewBox="0 0 20 20" width="16" height="16" aria-hidden>
        {Array.from({ length: 12 }, (_, i) => (
          <path
            key={i}
            d="M10 10L10 2"
            transform={'rotate(' + 30 * i + ' 10 10)'}
            stroke="#e39a70"
            strokeWidth={i % 2 ? 1.7 : 2.2}
            strokeLinecap="round"
          />
        ))}
      </svg>
    )
  return id === 'codex' ? <TerminalSquare size={16} className="codex-icon" /> : <Cpu size={16} />
}
function MessageLink({ sid, href, children }: { sid?: string; href?: string; children?: React.ReactNode }) {
  const { details, open } = useWorkspace()
  if (sid && href && !/^(?:[a-z][a-z+.-]*:|\/\/|#)/i.test(href)) {
    const [uri, anchor] = href.split('#')
    const prefix = details[sid]?.path + '/'
    let path: string
    try {
      path = decodeURIComponent(uri)
    } catch {
      return <>{children}</>
    }
    path = path.startsWith(prefix) ? path.slice(prefix.length) : path.replace(/^\.\//, '')
    if (!path || path.startsWith('/') || path.split('/').includes('..')) return <>{children}</>
    const line = Number(anchor?.match(/^L(\d+)/)?.[1]) || undefined
    return (
      <button
        className="local-link"
        title={path}
        onClick={() => open(makeTab(sid, 'files', { target: path, line }), 'right')}
      >
        {children}
      </button>
    )
  }
  return (
    <a target="_blank" rel="noreferrer" href={href}>
      {children}
    </a>
  )
}

export const Markdown = memo(function Markdown({ text, sid }: { text: string; sid?: string }) {
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => (
            <MessageLink sid={sid} href={href}>
              {children}
            </MessageLink>
          ),
          img: ({ alt }) => <span>{alt}</span>,
          pre: ({ children }) => {
            const code = (children as React.ReactElement<{ children: string }>)?.props?.children
            return (
              <section className="codebox">
                {typeof code === 'string' && <CopyText text={code} />}
                <pre>{children}</pre>
              </section>
            )
          },
          table: ({ children }) => (
            <div className="tablewrap">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
})
export function Empty({
  icon,
  title,
  children,
}: {
  icon: React.ReactNode
  title: string
  children?: React.ReactNode
}) {
  return (
    <div className="empty">
      <div className="emptyicon">{icon}</div>
      <h3>{title}</h3>
      <div>{children}</div>
    </div>
  )
}
function Constellation() {
  return (
    <div className="constellation" aria-hidden>
      <svg viewBox="0 0 356 112" fill="none">
        <defs>
          <linearGradient id="threads">
            <stop stopColor="#6ecba4" stopOpacity="0" />
            <stop offset=".39" stopColor="#93e8c5" stopOpacity=".58" />
            <stop offset=".6" stopColor="#83d4b5" stopOpacity=".58" />
            <stop offset="1" stopColor="#96dfba" stopOpacity="0" />
          </linearGradient>
          <pattern id="dots" x="4" y="7" width="14" height="14" patternUnits="userSpaceOnUse">
            <circle cx="1" cy="1" r=".85" fill="#b5e3cf" opacity=".2" />
          </pattern>
          <radialGradient id="disc">
            <stop stopColor="#203b31" />
            <stop offset="1" stopColor="#1a2924" />
          </radialGradient>
        </defs>
        <rect x="0" width="356" height="112" fill="url(#dots)" className="fadeout" />
        <g stroke="url(#threads)" strokeWidth="1.2">
          <path d="M0 55H136 M206 55H356" />
          <path d="M25 27H83C105 27 103 55 125 55H156 M201 55H231C253 55 253 27 275 27H332" />
          <path d="M27 83H69C99 83 92 55 121 55H158 M201 55H240C259 55 259 83 280 83H335" />
          <path d="M48 0V10Q48 27 65 27H83 M329 110V104Q329 83 304 83H264" opacity=".55" />
          <path
            d="M110 12H114Q129 12 129 27V36Q129 55 153 55H163 M193 55H203Q227 55 227 76V85Q227 100 242 100H246"
            opacity=".55"
          />
        </g>
        {[
          [51, 55, 2],
          [84, 27, 3],
          [69, 83, 2.6],
          [110, 55, 3.8],
          [129, 26, 1.8],
          [265, 55, 2.5],
          [227, 84, 2.4],
          [275, 27, 3.6],
          [281, 83, 3],
          [307, 55, 1.7],
        ].map(([x, y, r], i) => (
          <g key={i}>
            <circle cx={x} cy={y} r={r + 3.5} fill="#75caa7" opacity=".07" />
            <circle
              cx={x}
              cy={y}
              r={r}
              fill={i === 3 || i === 7 ? '#8bdbb9' : '#213a30'}
              stroke="#5c9f83"
              strokeWidth="1.2"
            />
          </g>
        ))}
        <circle cx="178" cy="55" r="42" fill="#101713" stroke="#84c8aa" strokeOpacity=".12" />
        <circle cx="178" cy="55" r="34" fill="url(#disc)" stroke="#548672" strokeOpacity=".8" />
      </svg>
      <Mark size={40} />
    </div>
  )
}

function Progress({ sid, run }: { sid: string; run: Run }) {
  const { graph, workers: inspectWorkers, inspectors, details } = useWorkspace()
  const view = inspectors[sid]
  const workerMode = view?.mode === 'workers'
  const visible = view && view.mode !== 'browser' && (view.run ?? details[sid]?.runs.findLast((r) => r.graph || (workerMode && r.workers?.length))?.id) === run.id
  const [expanded, set] = useState(false)
  const busy = run.state === 'running'
  const workers = run.workers ?? []
  const steps = run.steps ?? []
  return (
    <div className={'progress ' + run.state}>
      <div className="progress-head">
        <button className="phase" onClick={() => set(!expanded)} aria-expanded={expanded}>
          {busy ? (
            <Spinner />
          ) : run.state === 'verified' ? (
            <CheckCircle2 className="mint" />
          ) : run.state === 'completed' ? (
            <Check className="mint" />
          ) : (
            <CircleAlert />
          )}
          <span>{/^Planning\b/.test(run.phase) ? 'Deciding what to do next…' : run.phase}</span>
          {!busy && (
            <small>
              {run.route === 'single_worker'
                ? '1 worker'
                : steps.length + (steps.length === 1 ? ' step' : ' steps') + ' · ' +
                  workers.length + (workers.length === 1 ? ' worker' : ' workers')}
            </small>
          )}
          {expanded ? <ChevronDown /> : <ChevronRight />}
        </button>
        {!!run.graph && (
          <button
            className={'small ' + (visible && !workerMode ? 'on' : '')}
            aria-pressed={!!visible && !workerMode}
            aria-label="Graph"
            title="Graph"
            onClick={() => graph(sid, run.id)}
          >
            <Network />
            <span>Graph</span>
          </button>
        )}
        {!!workers.length && (
          <button
            className={'small ' + (visible && workerMode ? 'on' : '')}
            aria-label="Workers"
            title="Workers"
            aria-pressed={!!visible && workerMode}
            onClick={() => inspectWorkers(sid, run.id)}
          >
            <Boxes />
            <span>Workers</span>
          </button>
        )}
      </div>
      {run.escalation && (
        <button className="handoff" onClick={() => graph(sid, run.id, 'r1', true)}>
          <Network />
          <span>
            <b>Expanded investigation</b>
            {run.escalation.reason}
            {run.escalation.dependents?.length
              ? ' Affected files include ' + run.escalation.dependents.join(', ') + '.'
              : ''}
          </span>
          <ChevronRight />
        </button>
      )}
      {expanded && run.finalSummary && (
        <details className="summary">
          <summary>Summary</summary>
          <Markdown sid={sid} text={run.finalSummary} />
        </details>
      )}
      {(expanded || busy) && (
        <div className="activity">
          {(expanded ? steps : steps.slice(-1)).map((step) => (
            <div className="step" key={step.turn}>
              <small>{stepLabel(run, step.turn)}</small>
              {step.text}
            </div>
          ))}
          {workers.map((w) => (
            <button
              key={w.n}
              className="workerline"
              onClick={() => inspectWorkers(sid, run.id, w.n)}
            >
              <ProviderMark id={w.backend} />
              <b>{names[w.backend]}</b>
              <span className="truncate">{w.title}</span>
              {w.state === 'running' ? (
                <Spinner />
              ) : w.state === 'completed' ? (
                <Check className="mint" />
              ) : w.state === 'escalated' ? (
                <Network className="mint" aria-label="Escalated" />
              ) : (
                <CircleAlert />
              )}
            </button>
          ))}
        </div>
      )}
      {run.steers.map((s, i) => (
        <div key={i} className="steerline">
          <Waypoints />
          {s.text || s.op.replaceAll('_', ' ') + ' ' + s.id}
        </div>
      ))}
    </div>
  )
}

type StreamState = { id: string; message: string; answer: string }
function useStream(sid: string, run?: Run) {
  const { refresh } = useWorkspace()
  const [state, set] = useState<StreamState>()
  const id = run?.streaming && run.state === 'running' ? run.id : ''
  useEffect(() => {
    if (!id) return
    const source = new EventSource(protectedUrl(evidence(sid, id) + '/events'))
    const current = { id, message: '', answer: '' }
    let frame = 0
    source.onmessage = (event) => {
      const chunk = JSON.parse(event.data)
      const field = chunk.channel as 'message' | 'answer'
      current[field] = chunk.op === 'replace' ? chunk.text : current[field] + chunk.text
      if (!frame)
        frame = requestAnimationFrame(() => {
          frame = 0
          set({ ...current })
        })
    }
    source.addEventListener('complete', () => {
      source.close()
      refresh()
    })
    return () => {
      cancelAnimationFrame(frame)
      source.close()
    }
  }, [sid, id, refresh])
  return state?.id === id ? state : null
}
function Messages({ sid, runs }: { sid: string; runs: Run[] }) {
  const { open, edit, focus, draft } = useWorkspace()
  const ref = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const [bottom, setBottom] = useState(true)
  const last = runs.at(-1)
  const stream = useStream(sid, last)
  useEffect(() => {
    follow.current = true
    setBottom(true)
  }, [last?.id])
  useEffect(() => {
    if (follow.current && ref.current) ref.current.scrollTop = ref.current.scrollHeight
  }, [last?.updated, last?.answer, last?.id, last?.phase, last?.workers?.length, last?.messages?.length, stream])
  return (
    <div className="messages-wrap">
      <div
        className="messages scroll"
        ref={ref}
        onScroll={(e) => {
          const el = e.currentTarget
          follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
          setBottom(follow.current)
        }}
      >
        <div className="transcript">
          {runs.map((run) => (
            <article key={run.id} className="exchange">
              <div className="user-message">
                <div>{run.text}</div>
                {run.attachments.map((f) => (
                  <button
                    className="chip"
                    key={f}
                    onClick={() => open(makeTab(sid, 'files', { target: f }), 'right')}
                  >
                    <Paperclip />
                    {f}
                  </button>
                ))}
              </div>
              <div className="sender">
                <Mark size={19} />
                Saina<span>{short(run.selection)}</span>
                {run.deepWork && <span className="mode-label">Deep work</span>}
                <time>{clock(run.created)}</time>
              </div>
              {run.note && <p className="note">{run.note}</p>}
              {run.id === stream?.id && stream.message && !run.note && (
                <div className="streaming">
                  <Markdown sid={sid} text={stream.message} />
                </div>
              )}
              {(run.graph > 0 ||
                !!run.workers?.length ||
                (run.state === 'running' && !(run.id === stream?.id && stream.message)) ||
                run.state === 'stopped') && <Progress sid={sid} run={run} />}
              {run.messages?.map((message) => (
                <div key={message.id} className="user-message follow-up">
                  <div>{message.text}</div>
                  <small>
                    {message.step != null ? 'Included in step ' + message.step
                      : run.state === 'running' ? 'Queued for the next step' : (
                        <>
                          Not delivered
                          <button className="small" onClick={() => {
                            edit(sid, {text: [draft(sid).text, message.text].filter(Boolean).join('\n\n')})
                            focus(sid)
                          }}>Restore to draft</button>
                        </>
                      )}
                  </small>
                </div>
              ))}
              {run.id === stream?.id && stream.answer && !run.answer && (
                <div className="streaming">
                  <Markdown sid={sid} text={stream.answer} />
                </div>
              )}
              {run.answer && <Markdown sid={sid} text={run.answer} />}
              {(run.answer || (run.state !== 'running' && !!run.changes?.length)) && (
                <ResponseActions sid={sid} run={run} />
              )}
              {run.error && (
                <div className="alert">
                  {run.error}
                  <button
                    className="small"
                    onClick={() => {
                      edit(sid, { text: run.text, files: run.attachments })
                      focus(sid)
                    }}
                  >
                    <RotateCcw />
                    Restore prompt
                  </button>
                </div>
              )}
            </article>
          ))}
        </div>
      </div>
      {!bottom && (
        <button
          className="icon to-bottom"
          aria-label="Scroll to latest"
          onClick={() => {
            follow.current = true
            ref.current?.scrollTo({ top: ref.current.scrollHeight, behavior: 'smooth' })
          }}
        >
          <ArrowDown />
        </button>
      )}
    </div>
  )
}
function SelectModel({ sid, model }: { sid: string; model?: Model }) {
  const { show, providers } = useWorkspace()
  const waiting = !providers.length
  return (
    <>
      <button
        className="model"
        title="Interface model"
        aria-label="Choose interface model"
        onClick={() => show({ kind: 'models', sid })}
      >
        {model ? <ProviderMark id={model.backend} /> : waiting ? <Spinner /> : <Cpu />}
        <span className="truncate">{waiting ? 'Loading models' : short(model)}</span>
        <ChevronDown />
      </button>
      {!!model?.efforts.length && (
        <button
          className="effort"
          title="Reasoning effort"
          aria-label="Choose reasoning effort"
          onClick={() => show({ kind: 'effort', sid })}
        >
          <ChartNoAxesColumn />
          <span>{capital(model.effort)}</span>
          <ChevronDown />
        </button>
      )}
    </>
  )
}

export function Changes({ sid, run }: { sid: string; run: Run }) {
  const { graph } = useWorkspace()
  const [choice, set] = useState('')
  const receipts = run.changes ?? []
  const id = choice || receipts.at(-1)?.id
  const { data, error } = useResource<Patch>(
    id ? evidence(sid, run.id) + '/diff?id=' + encodeURIComponent(id) : '',
  )
  if (!id)
    return (
      <Empty title="No changes recorded" icon={<GitCompare />}>
        Changes will appear when a worker edits files.
      </Empty>
    )
  return (
    <div className="changes scroll">
      {id !== 'single' && (
        <div className="dialog-line">
          <select aria-label="Write revision" value={id} onChange={(e) => set(e.target.value)}>
            {receipts.map((r) => (
              <option value={r.id} key={r.id}>Revision {r.revision} · {r.id}</option>
            ))}
          </select>
          <button className="small" onClick={() => graph(sid, run.id, id, true)}>
            <Network /> Evidence
          </button>
        </div>
      )}
      {error ? <p className="alert">{error}</p> : !data ? <Spinner /> : <Diff key={id} data={data} />}
    </div>
  )
}

function ResponseActions({ sid, run }: { sid: string; run: Run }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <>
      <div className="after-message">
        {run.answer && <CopyText text={run.answer} />}
        {!!run.changes?.length && (
          <button className="small" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            <GitCompare /> {expanded ? 'Hide diff' : 'View diff'}
          </button>
        )}
      </div>
      {expanded && <Changes sid={sid} run={run} />}
    </>
  )
}

export function Chat({ session: s }: { session: Session }) {
  const { details, sessions, draft, edit, model, notify, refresh, show, online, focus, mobile, setMeta } = useWorkspace(),
    sid = s.id
  const data = details[sid],
    runs = data?.runs ?? [],
    last = runs.at(-1)
  const d = draft(sid),
    selected = model(sid)
  const filesRef = useRef<HTMLInputElement>(null),
    input = useRef<HTMLTextAreaElement>(null)
  const [switching, setSwitching] = useState(false)
  const [pending, setPending] = useState(false),
    [uploading, upload] = useState(false),
    [hovering, hover] = useState('')
  const busy = s.busy || last?.state === 'running'
  const queue = !!(busy && last && s.phase !== 'Copying files')
  const empty = !runs.length
  useEffect(() => {
    const el = input.current
    if (el) {
      el.style.height = '0px'
      el.style.height = Math.min(el.scrollHeight, Math.max(100, window.innerHeight * 0.28)) + 'px'
    }
  }, [d.text, empty])
  async function attach(list: File[]) {
    if (!list.length || uploading || pending) return
    if (busy) {
      notify('Wait until this run finishes to attach a file.')
      return
    }
    upload(true)
    const names = [...d.files]
    try {
      for (const f of list) {
        if (f.size > 33554432) throw new Error(f.name + ' exceeds 32 MiB.')
        await request(base(sid) + '/upload?name=' + encodeURIComponent(f.name), f)
        names.push(f.name)
        edit(sid, { files: [...names] })
      }
    } catch (e) {
      notify(errorText(e))
    } finally {
      upload(false)
      focus(sid)
    }
  }
  async function toggleDeepWork() {
    setSwitching(true)
    try {
      await setMeta(sid, { deepWork: !s.deepWork })
      if (!mobile) focus(sid)
    } catch (e) {
      notify(errorText(e))
    } finally {
      setSwitching(false)
    }
  }
  async function send() {
    if (!d.text.trim() || switching || pending || uploading || !online || (!selected && !queue) || (busy && !queue)) return
    setPending(true)
    try {
      await request(base(sid) + '/message', {
        text: d.text,
        deepWork: !!s.deepWork,
        attachments: d.files,
        model: selected ?? last?.selection,
        planner: s.routing?.planner,
        workers: s.routing ?? {},
      })
      edit(sid, { text: '', files: [] })
      await refresh()
      if (!mobile) focus(sid)
    } catch (e) {
      notify(errorText(e))
    } finally {
      setPending(false)
    }
  }
  const stop = async () => {
    try {
      await request(base(sid) + '/stop', { run: last!.id })
      await refresh()
    } catch (e) {
      notify(errorText(e))
    }
  }
  const prompt = (text: string) => {
    edit(sid, { text })
    focus(sid)
  }
  const label = data?.folderError ? 'Choose another folder' : s.project
    ? 'Host · ' + s.project.split('/').pop()
    : s.trusted ? 'Host · ' + (s.source ? 'Session copy' : 'Choose folder')
    : s.source ? 'Isolated · ' + s.source.split('/').pop() + ' copy'
    : data?.empty ? 'Isolated · Import folder' : 'Isolated · Session files'
  if (!data)
    return (
      <div className="center">
        <Spinner />
      </div>
    )
  return (
    <div
      className={'chat ' + (empty ? 'blank' : 'started')}
      onDrop={(e) => {
        hover('')
        if (e.dataTransfer.types.includes(explorerFileType)) {
          e.preventDefault()
          e.stopPropagation()
          if (pending || uploading) return
          const ref = e.dataTransfer.getData(explorerFileType)
          const split = ref.indexOf(':')
          const source = sessions.find((session) => session.id === ref.slice(0, split))
          const path = ref.slice(split + 1)
          if (!source || !path || (source.id !== sid && (!s.project || source.project !== s.project))) {
            notify('Drop the file into a chat using the same working folder.')
            return
          }
          if (!d.files.includes(path)) edit(sid, { files: [...d.files, path] })
          focus(sid)
        } else if (e.dataTransfer.files.length) {
          e.preventDefault()
          e.stopPropagation()
          attach([...e.dataTransfer.files])
        }
      }}
      onDragOver={(e) => {
        const reference = e.dataTransfer.types.includes(explorerFileType)
        if (reference || e.dataTransfer.types.includes('Files')) {
          e.preventDefault()
          if (reference) e.dataTransfer.dropEffect = 'copy'
          hover(reference ? 'Drop to reference this file' : 'Drop files to attach')
        }
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) hover('')
      }}
    >
      {!empty && <Messages sid={sid} runs={runs} />}
      <div className="compose-area">
        {empty && (
          <div className="welcome">
            <Constellation />
            <h1>What are we working on?</h1>
          </div>
        )}
        {s.writableTerminal && (
          <div className="terminal-warning" role="status">
            <CircleAlert aria-hidden="true" />
            Writable terminal open. Avoid editing the same files during a task. Rollback can undo terminal edits.
          </div>
        )}
        <div className="composer">
          {(d.files.length > 0 || uploading) && (
            <div className="attachments">
              {d.files.map((f) => (
                <button
                  key={f}
                  className="chip"
                  title={'Remove ' + f + ' from message'}
                  aria-label={'Remove ' + f + ' from message'}
                  onClick={() => edit(sid, { files: d.files.filter((n) => n !== f) })}
                >
                  <FileText />
                  <span className="truncate">{f}</span>
                  <X />
                </button>
              ))}
              {uploading && <Spinner />}
            </div>
          )}
          <textarea
            ref={input}
            readOnly={pending}
            id={'text-' + sid}
            value={d.text}
            rows={1}
            aria-label="Message Saina"
            placeholder={
              queue
                ? 'Add a message for the next step…'
                : busy
                  ? 'Draft your next message…'
                  : s.deepWork ? 'Describe the goal for Deep work…' : 'Ask Saina anything…'
            }
            onChange={(e) => edit(sid, { text: e.target.value })}
            onPaste={(e) => {
              if (e.clipboardData.files.length) {
                e.preventDefault()
                attach([...e.clipboardData.files])
              }
            }}
            onKeyDown={(e) => {
              if (
                e.key === 'Enter' &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing &&
                (!mobile || e.ctrlKey || e.metaKey)
              ) {
                e.preventDefault()
                send()
              }
            }}
          />
          <div className="compose-toolbar">
            <input
              hidden
              type="file"
              ref={filesRef}
              multiple
              onChange={(e) => {
                attach([...(e.target.files || [])])
                e.target.value = ''
              }}
            />
            <button
              className="icon plus"
              aria-label="Attach files"
              title="Attach files or images"
              disabled={!!busy || uploading || pending}
              onClick={() => filesRef.current?.click()}
            >
              <Plus />
            </button>
            <i className="divider" />
            <SelectModel sid={sid} model={selected} />
            <button
              className="deep-work"
              aria-label="Deep work"
              aria-pressed={!!s.deepWork}
              title={busy ? 'Change modes after this task finishes' : s.deepWork
                ? 'Deep work mode is on. Switch to regular chat.'
                : 'Enable Deep work for multi-step planning, execution and verification.'}
              disabled={!!busy || switching || pending || !online}
              onClick={toggleDeepWork}
            >
              {switching ? <Spinner /> : <Waypoints />}
              <span>Deep work</span>
            </button>
            <div className="grow" />
            {queue && last && (
              <button className="send stop" title="Stop run" aria-label="Stop run" onClick={stop}>
                <Square fill="currentColor" />
              </button>
            )}
            {(!busy || (queue && d.text.trim())) && (
              <button
                className="send"
                aria-label={queue ? 'Queue message' : 'Send message'}
                title={queue ? 'Queue message' : 'Send message'}
                disabled={switching || pending || uploading || !d.text.trim() || !online || (!selected && !queue)}
                onClick={send}
              >
                {pending ? <Spinner /> : queue ? <SendHorizontal /> : <ArrowUp />}
              </button>
            )}
          </div>
        </div>
        <div className="contextline">
          <button
            className={s.trusted ? 'host-label' : ''}
            aria-label={'Working directory · ' + label}
            onClick={() => show({ kind: 'folder', sid })}
            disabled={!!busy || pending || uploading}
            title={data.folderError || (s.trusted ? 'Trusted host · ' : 'Isolated · ') + data.path}
          >
            <FolderOpen />
            <span className="truncate">{label}</span>
          </button>
          <div className="grow" />
          {busy ? (
            <span>{queue ? 'Send to queue for the next step' : 'Copying files…'}</span>
          ) : (
            <span className="keytip">
              <kbd>↵</kbd> Send <kbd>⇧ ↵</kbd> New line
            </span>
          )}
        </div>
        {empty && (
          <div className="starters">
            <button
              onClick={() => prompt('Review the code in this workspace for correctness and regressions. ')}
            >
              <FileCode2 />
              Review code
            </button>
            <button onClick={() => prompt('Help me investigate this issue. ')}>
              <ScanSearch />
              Investigate a bug
            </button>
            <button onClick={() => prompt('Help me plan the following change before implementing it. ')}>
              <ListTree />
              Plan a change
            </button>
          </div>
        )}
      </div>
      {hovering && (
        <div className="upload-overlay">
          <Paperclip />
          {hovering}
        </div>
      )}
    </div>
  )
}
