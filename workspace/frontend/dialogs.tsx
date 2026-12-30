import { useState, useEffect, useRef } from 'react'
import {
  Archive,
  ArrowLeft,
  Boxes,
  Check,
  ChevronRight,
  Columns2,
  Copy,
  Folder,
  FolderOpen,
  HelpCircle,
  MessageSquare,
  SquareTerminal,
  Plus,
  RefreshCw,
  Rows2,
  Search,
  Settings2,
  SlidersHorizontal,
  Trash2,
  Undo2,
  X,
} from 'lucide-react'
import {
  useWorkspace,
  clock,
  terminalTab,
  terminalTitle,
  errorText,
  ModalSpec,
  Model,
  capital,
  native,
  roles,
  names,
  defaults,
  request,
  short,
  makeTab,
  base,
  chat,
  useResource,
} from './data'
import { Spinner, ProviderMark } from './chat'

const headers = {
  'new-tab': 'New tab',
  settings: 'Session settings',
  folder: 'Working directory',
  rename: 'Rename session',
  search: 'Find a session',
  archive: 'Archived sessions',
  layout: 'Split workspace',
  provider: 'Connect an API',
  confirm: 'Confirm',
  help: 'Keyboard shortcuts',
  session: 'Session options',
  models: 'Interface model',
  effort: 'Reasoning effort',
}
export function Dialog({ spec: m }: { spec: ModalSpec }) {
  const { show } = useWorkspace(),
    dialog = useRef<HTMLDialogElement>(null)
  const back = m.route || m.kind === 'provider'
  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    el.querySelector<HTMLElement>('[data-autofocus]')?.focus()
    return () => el.close()
  }, [m.kind])
  const title =
    m.title ||
    (m.kind === 'models' && m.route
      ? (roles[m.route] || 'Planner') + ' model'
      : m.kind === 'provider' && m.provider
        ? 'Edit provider'
        : headers[m.kind])
  return (
    <dialog
      className={'dialog ' + m.kind}
      ref={dialog}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault()
        show(null)
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) show(null)
      }}
    >
      <div className="dialog-inner">
        <header>
          {back && (
            <button className="icon" aria-label="Back" onClick={() => show({ kind: 'settings', sid: m.sid })}>
              <ArrowLeft />
            </button>
          )}
          <h2>{title}</h2>
          <button className="icon" aria-label="Close dialog" onClick={() => show(null)}>
            <X />
          </button>
        </header>
        <div className="dialog-content scroll">
          {m.kind === 'provider' ? (
            <ProviderEditor m={m} />
          ) : m.kind === 'folder' ? (
            <Folders m={m} />
          ) : (
            <Options m={m} />
          )}
        </div>
      </div>
    </dialog>
  )
}

function Options({ m }: { m: ModalSpec }) {
  const w = useWorkspace(),
    { sessions, providers, show, model, setMeta, open, notify, create, loadModels } = w
  const sid = m.sid,
    s = sessions.find((x) => x.id === sid)!
  const [q, query] = useState(m.kind === 'rename' ? s.title : ''),
    [wait, waiting] = useState(false)
  const [filter, choose] = useState('')
  const selected = m.route ? s.routing?.[m.route] : model(sid)
  const close = () => show(null)
  const safe = async (fn: () => Promise<unknown>) => {
    waiting(true)
    try {
      await fn()
    } catch (e) {
      notify(errorText(e))
    } finally {
      waiting(false)
    }
  }
  const update = (x: Partial<typeof s>) =>
    safe(async () => {
      await setMeta(sid, x)
      close()
    })
  const pick = (item?: Model) =>
    safe(async () => {
      if (m.route) {
        await setMeta(sid, { routing: { ...s.routing, [m.route]: item } })
        show({ kind: 'settings', sid })
      } else {
        await setMeta(sid, { model: item })
        close()
        w.focus(sid)
      }
    })
  const search = (
    <label className="searchbox">
      <Search />
      <input
        value={q}
        placeholder="Search…"
        aria-label="Search"
        data-autofocus
        onChange={(e) => query(e.target.value)}
      />
    </label>
  )
  const refresh = (
    <button className="small" onClick={() => safe(() => loadModels(true))} disabled={wait}>
      {wait ? <Spinner /> : <RefreshCw />}Refresh
    </button>
  )
  const match = (str: string) => str.toLowerCase().includes(q.toLowerCase())
  const list = sessions.filter((x) => match(x.title) && !!x.archived === (m.kind === 'archive'))
  if (m.kind === 'search' || m.kind === 'archive')
    return (
      <>
        {search}
        <div className="options">
          {list.map((x) => (
            <button
              key={x.id}
              onClick={() =>
                safe(async () => {
                  if (x.archived) await setMeta(x.id, { archived: false })
                  open(chat(x.id))
                  close()
                })
              }
            >
              {x.archived ? <Undo2 /> : <Search />}
              <span className="truncate">{x.title}</span>
              {x.archived && <small>Restore</small>}
            </button>
          ))}
          {!list.length && (
            <p className="muted">No {m.kind === 'archive' ? 'archived' : 'matching'} sessions.</p>
          )}
        </div>
      </>
    )
  if (m.kind === 'new-tab') {
    const shells = s.terminals?.filter((t) => t.backend === 'shell') ?? []
    return (
      <>
        <div className="tab-choices">
          <button
            data-autofocus
            disabled={wait}
            onClick={() => safe(async () => {
              close()
              await create('center', m.pane)
            })}
          >
            <span><MessageSquare /></span>
            <strong>Chat</strong>
            <small>Start a new conversation with Saina.</small>
          </button>
          <button
            disabled={wait}
            onClick={() => safe(async () => {
              close()
              await w.terminal(sid, 'shell', { pane: m.pane })
            })}
          >
            <span><SquareTerminal /></span>
            <strong>Terminal</strong>
            <small>Open a Bash shell in the current folder.</small>
          </button>
        </div>
        <div className="tab-location">
          <Folder />
          <span className="truncate" title={s.project || s.title}>{s.project || 'Session files · ' + s.title}</span>
          {s.busy && <small>Read-only</small>}
        </div>
        {shells.length > 0 && (
          <>
            <h4>Session terminals</h4>
            {shells.map((t) => (
              <button key={t.id} className="setting" disabled={wait} onClick={() => {
                close()
                open(terminalTab(sid, t), 'center', m.pane)
              }}>
                <SquareTerminal />{terminalTitle(t)} · {clock(t.started)}
                <span className="grow" />
                <small>{t.exit === null ? (t.readonly ? 'Read-only' : 'Live') : 'Exited'}</small>
                <ChevronRight />
              </button>
            ))}
          </>
        )}
      </>
    )
  }
  if (m.kind === 'confirm')
    return (
      <>
        <p>{m.message}</p>
        <footer>
          <button onClick={close}>Cancel</button>
          <button
            className="primary"
            onClick={() => {
              close()
              m.confirm?.()
            }}
          >
            {m.label || 'Confirm'}
          </button>
        </footer>
      </>
    )
  if (m.kind === 'rename')
    return (
      <form
        onSubmit={(e) => {
          e.preventDefault()
          update({ title: q.trim() })
        }}
      >
        <input
          data-autofocus
          aria-label="Session title"
          maxLength={128}
          value={q}
          onFocus={(e) => e.target.select()}
          onChange={(e) => query(e.target.value)}
        />
        <footer>
          <button type="button" onClick={close}>
            Cancel
          </button>
          <button className="primary" disabled={!q.trim() || wait}>
            Save
          </button>
        </footer>
      </form>
    )
  if (m.kind === 'effort')
    return (
      <div className="options">
        {selected?.efforts.map((level) => (
          <button key={level} onClick={() => pick({ ...selected, effort: level })}>
            {capital(level)}
            <span className="grow" />
            {selected.effort === level && <Check className="mint" />}
          </button>
        ))}
      </div>
    )
  if (m.kind === 'help')
    return (
      <div className="shortcuts">
        {Object.entries({
          'New tab': 'Ctrl Shift O',
          'Find session': 'Ctrl K',
          'Split right': 'Ctrl \\',
          'Toggle sidebar': 'Ctrl B',
          'Open files': 'Ctrl Shift E',
          'Open graph': 'Ctrl Shift G',
          'Focus composer': '/',
          'New line': 'Shift Enter',
        }).map(([name, keys]) => (
          <div key={name}>
            {name}
            <kbd>{keys}</kbd>
          </div>
        ))}
        <p>
          Drag a tab to an edge to split. Drop in the center to group tabs. Double-click a divider to equalize
          panels.
        </p>
      </div>
    )
  if (m.kind === 'layout')
    return (
      <>
        <div className="layout-buttons">
          {(['right', 'bottom'] as const).map((edge) => (
            <button
              key={edge}
              onClick={() => {
                close()
                create(edge, m.pane)
              }}
            >
              {edge === 'right' ? <Columns2 /> : <Rows2 />}New chat {edge === 'right' ? 'on right' : 'below'}
            </button>
          ))}
        </div>
        <h4>Session tools</h4>
        <div className="options">
          {(['workers', 'files'] as const).map((kind) => (
            <button
              key={kind}
              onClick={() => {
                if (kind === 'workers') w.workers(sid, undefined, undefined, true)
                else open(makeTab(sid, kind), 'right', m.pane)
                close()
              }}
            >
              {kind === 'workers' ? <Boxes /> : <FolderOpen />}
              {capital(kind)}
            </button>
          ))}
        </div>
        {sessions.some((x) => !x.archived && x.id !== sid) && (
          <>
            <h4>Another session</h4>
            <div className="options">
              {sessions
                .filter((x) => !x.archived && x.id !== sid)
                .map((x) => (
                  <button
                    key={x.id}
                    onClick={() => {
                      open(chat(x.id), 'right', m.pane)
                      close()
                    }}
                  >
                    <Columns2 />
                    <span className="truncate">{x.title}</span>
                  </button>
                ))}
            </div>
          </>
        )}
      </>
    )
  if (m.kind === 'models') {
    const groups = providers.filter((p) => !m.route || m.route === 'planner' || native.includes(p.id))
    return (
      <>
        <div className="dialog-line">
          {search}
          {refresh}
        </div>
        <div className="filters scroll">
          {[{ id: '', name: 'All' }, ...groups].map((p) => (
            <button className={filter === p.id ? 'active' : ''} key={p.id} onClick={() => choose(p.id)}>
              {p.name}
            </button>
          ))}
        </div>
        {m.route && (
          <button className="setting" onClick={() => pick()}>
            <Settings2 />
            Use {m.route === 'planner' ? 'interface model' : names[defaults[m.route]] + ' default'}
            {!selected && <Check className="mint" />}
          </button>
        )}
        <div className="model-list scroll">
          {groups
            .filter((p) => !filter || p.id === filter)
            .map((p) => {
              const choices = p.models.filter((v) => match([short(v), v.id, p.name].join(' ')))
              if (!choices.length && !p.error) return null
              return (
                <section key={p.id}>
                  <h4>
                    <ProviderMark id={p.id} />
                    {p.name}
                  </h4>
                  {p.error && <p className="muted">{p.error}</p>}
                  <div className="options">
                    {choices.map((v) => {
                      const checked = selected?.id === v.id && selected?.backend === p.id
                      return (
                        <button
                          key={v.id}
                          title={v.target}
                          aria-pressed={checked}
                          onClick={() => pick(checked ? selected : v)}
                        >
                          <span className="truncate">{short(v)}</span>
                          {v.selected && <small>Default</small>}
                          <div className="grow" />
                          {checked && <Check className="mint" />}
                        </button>
                      )
                    })}
                  </div>
                </section>
              )
            })}
        </div>
        {(!m.route || m.route === 'planner') && (
          <footer>
            <button className="wide" onClick={() => show({ kind: 'provider', sid })}>
              <Plus />
              Add OpenAI-compatible API
            </button>
          </footer>
        )}
      </>
    )
  }
  if (m.kind === 'session')
    return (
      <div className="options">
        <button onClick={() => show({ kind: 'rename', sid })}>Rename</button>
        <button onClick={() => show({ kind: 'settings', sid })}>
          <SlidersHorizontal />
          Session settings
        </button>
        <button
          onClick={() => {
            open(chat(sid), 'right')
            close()
          }}
        >
          <Columns2 />
          Move to right split
        </button>
        <button disabled={s.busy} onClick={() => update({ archived: true })}>
          <Archive />
          Archive session
        </button>
      </div>
    )
  const routeChoices = { planner: 'Graph planner', ...roles }
  return (
    <>
      <h4>{s.title}</h4>
      <button className="setting" onClick={() => show({kind: 'folder', sid})}>
        <FolderOpen />Working directory
        <span className="truncate">{s.trusted ? 'Trusted host' : 'Isolated'} · {s.project?.split('/').pop() || 'Session files'}</span>
        <ChevronRight />
      </button>
      <div className="routing">
        {Object.entries(routeChoices).map(([key, label]) => {
          const option = s.routing?.[key]
          return (
            <div key={key}>
              <button className="setting" onClick={() => show({ kind: 'models', sid, route: key })}>
                <span>{label}</span>
                <span className="truncate">
                  {option ? short(option) : key === 'planner' ? 'Interface model' : names[defaults[key]]}
                </span>
                <ChevronRight />
              </button>
              {option && option.efforts.length > 0 && (
                <select
                  aria-label={label + ' effort'}
                  value={option.effort}
                  onChange={(e) =>
                    safe(() =>
                      setMeta(sid, {
                        routing: { ...s.routing, [key]: { ...option, effort: e.target.value } },
                      }),
                    )
                  }
                >
                  {option.efforts.map((l) => (
                    <option key={l} value={l}>
                      {capital(l)}
                    </option>
                  ))}
                </select>
              )}
            </div>
          )
        })}
      </div>
      <p className="muted">
        Changes apply to your next message. A worker you name in the prompt takes precedence. The verifier
        gets an independent session.
      </p>
      <div className="dialog-line">
        <h4>Model providers</h4>
        <div className="grow" />
        {refresh}
      </div>
      {providers.map((p) => (
        <button
          className="setting"
          key={p.id}
          disabled={!p.url}
          onClick={() => show({ kind: 'provider', sid, provider: p })}
        >
          <ProviderMark id={p.id} />
          <span className="truncate">{p.name}</span>
          <div className="grow" />
          <span>{p.error || p.models.length + ' models'}</span>
          {p.url && <ChevronRight />}
        </button>
      ))}
      <button className="setting add" onClick={() => show({ kind: 'provider', sid })}>
        <Plus />
        Add OpenAI-compatible API
      </button>
      <p className="muted">
        Only connect providers you trust. Your selected models receive the conversation, task context and
        relevant files.
      </p>
      <div className="border-top">
        <button className="setting" onClick={() => show({ kind: 'help', sid })}>
          <HelpCircle />
          Keyboard shortcuts
          <ChevronRight />
        </button>
      </div>
    </>
  )
}

function Folders({ m }: { m: ModalSpec }) {
  const { sessions, details, draft, edit, refresh, show, notify } = useWorkspace()
  const s = sessions.find((x) => x.id === m.sid)!
  const [host, mode] = useState(!!s.trusted)
  const [path, go] = useState(s.project || '')
  const [filter, search] = useState('')
  const [error, fail] = useState('')
  const [pending, wait] = useState(false)
  const { data, error: issue } = useResource<{ dirs: string[]; parent: string; selectable: boolean }>(
    host ? '/api/folders?host=1&path=' + encodeURIComponent(path) : '',
  )
  const choose = (name: string) => {
    go(name)
    search('')
    fail('')
  }
  async function apply(project: string) {
    wait(true)
    try {
      await request(base(m.sid) + '/workspace', { trusted: host, project })
      if ((s.project || '') !== project && draft(m.sid).files.length) edit(m.sid, { files: [] })
      await refresh()
      show(null)
      notify(project ? 'Opened ' + project : host ? 'Trusted host enabled.' : 'Using isolated session files.')
    } catch (e) {
      fail(errorText(e))
    } finally {
      wait(false)
    }
  }
  const sessionButton = (
    <button disabled={pending} onClick={() => apply('')}>
      {host ? 'Use host with session files' : 'Use isolated session files'}
    </button>
  )
  return (
    <>
      {s.canTrust && (
        <div className="seg access-mode">
          <button disabled={pending} className={host ? 'active' : ''} onClick={() => mode(true)}>Trusted host</button>
          <button disabled={pending} className={!host ? 'active' : ''} onClick={() => mode(false)}>Isolated</button>
        </div>
      )}
      {details[m.sid]?.folderError && <p className="alert">{details[m.sid].folderError}</p>}
      {error && <p className="alert">{error}</p>}
      {host ? (
        <>
          <p className="muted">Workers can read your home, use credentials and call external services. Edits and rollback affect the selected folder directly. Use trusted models and projects only.</p>
          <div className="dialog-line folderpath">
            <button className="icon" title="Parent" disabled={!path || pending} onClick={() => choose(data?.parent || '')}><ArrowLeft /></button>
            <code>{path || 'Project locations'}</code>
          </div>
          <label className="searchbox">
            <Search />
            <input value={filter} placeholder="Filter folders" onChange={(e) => search(e.target.value)} />
          </label>
          <div className="options folderlist scroll">
            {data?.dirs.filter((d) => (path ? d.split('/').pop()! : d).toLowerCase().includes(filter.toLowerCase())).map((d) => (
              <button key={d} disabled={pending} onClick={() => choose(d)}>
                <Folder /><span className="truncate">{path ? d.split('/').pop() : d}</span>
                <span className="grow" /><ChevronRight />
              </button>
            ))}
            {!data && !issue && <Spinner />}
            {data && !data.dirs.length && <p className="muted">No subfolders.</p>}
          </div>
          {issue && <p className="alert">{issue}</p>}
          <footer>
            {sessionButton}
            <button className="primary" disabled={pending || !data?.selectable} onClick={() => apply(path)}>
              <FolderOpen />Open folder
            </button>
          </footer>
        </>
      ) : s.project || s.source || !details[m.sid]?.empty ? (
        <>
          <p className="muted">Return to this chat’s separate files and private home. The host project stays in place. Switching access does not erase chat history.</p>
          <footer>{sessionButton}</footer>
        </>
      ) : (
        <>
          {s.trusted && <div className="options">{sessionButton}</div>}
          <ImportCopy m={m} />
        </>
      )}
    </>
  )
}

function ImportCopy({ m }: { m: ModalSpec }) {
  const { refresh, notify, show } = useWorkspace()
  const [path, set] = useState(''),
    [q, filter] = useState(''),
    [pending, wait] = useState(false),
    [err, error] = useState('')
  const { data, error: fail } = useResource<{ root: string; dirs: string[]; excludes: string[] }>(
    '/api/folders?path=' + encodeURIComponent(path),
  )
  const go = (p: string) => {
    set(p)
    filter('')
    error('')
  }
  const copy = async () => {
    wait(true)
    try {
      const copied = await request(base(m.sid) + '/import', { path })
      await refresh()
      show(null)
      notify('Copied ' + copied.count + ' files into this session.')
    } catch (e) {
      error(errorText(e))
    } finally {
      wait(false)
    }
  }
  return (
    <>
      <p className="muted">
        Copy up to 512 MiB from ~/Projects into this chat. Workers see the copy and have a separate home
        directory. Host credentials and tools are not inherited.
      </p>
      <div className="dialog-line folderpath">
        <button
          disabled={!path || pending}
          className="icon"
          title="Parent"
          onClick={() => go(path.split('/').slice(0, -1).join('/'))}
        >
          <ArrowLeft />
        </button>
        <code>~/Projects/{path}</code>
      </div>
      <label className="searchbox">
        <Search />
        <input
          data-autofocus
          value={q}
          onChange={(e) => filter(e.target.value)}
          placeholder="Filter folders"
        />
      </label>
      <div className="options folderlist scroll">
        {data?.dirs
          .filter((x) => x.toLowerCase().includes(q.toLowerCase()))
          .map((name) => (
            <button key={name} disabled={pending} onClick={() => go([path, name].filter(Boolean).join('/'))}>
              <Folder />
              <span className="truncate">{name}</span>
              <span className="grow" />
              <ChevronRight />
            </button>
          ))}
        {!data && !fail && <Spinner />}
        {!data?.dirs.length && data && <p className="muted">No subfolders.</p>}
      </div>
      <details className="excluded">
        <summary>Excluded files and folders</summary>Symbolic links, special files, and{' '}
        {data?.excludes.join(', ')}. Check the folder for other secrets before sending.
      </details>
      {(err || fail) && <p className="alert">{err || fail}</p>}
      <footer>
        <button onClick={() => show(null)}>Cancel</button>
        <button className="primary" disabled={!path || pending} onClick={copy}>
          {pending ? <Spinner /> : <Copy />}Import copy
        </button>
      </footer>
    </>
  )
}

function ProviderEditor({ m }: { m: ModalSpec }) {
  const { loadModels, show, setMeta } = useWorkspace(),
    p = m.provider
  const [name, setName] = useState(p?.name ?? ''),
    [url, setURL] = useState(p?.url ?? ''),
    [key, setKey] = useState('')
  const [clear, clearKey] = useState(false),
    [stream, setStream] = useState(p?.stream ?? true),
    [effort, setEffort] = useState(!!p?.effort)
  const [ids, setIds] = useState(p?.models.map((x) => x.id).join(', ') ?? ''),
    [available, setAvailable] = useState<string[]>([])
  const [err, error] = useState(''),
    [action, set] = useState(''),
    [removing, remove] = useState(false)
  const models = ids
    .split(/[,\n]/)
    .map((t) => t.trim())
    .filter(Boolean)
  const post = async (kind: string) => {
    set(kind)
    error('')
    try {
      const data = await request('/api/providers', {
        id: p?.id,
        name,
        url,
        key,
        clear,
        stream,
        effort,
        models,
        discover: kind === 'discover',
        delete: kind === 'delete',
      })
      if (kind === 'discover') {
        setAvailable(data)
        if (!data.length) error('No models advertised. Enter an ID manually.')
        return
      }
      await loadModels(true)
      if (kind === 'save' && !p) await setMeta(m.sid, { model: { backend: data.id, id: models[0] } as Model })
      show({ kind: 'settings', sid: m.sid })
    } catch (e) {
      error(errorText(e))
    } finally {
      set('')
    }
  }
  return (
    <form
      className="provider-form"
      onSubmit={(e) => {
        e.preventDefault()
        post('save')
      }}
      autoComplete="off"
    >
      <label>
        Provider name
        <input
          required
          data-autofocus
          placeholder="My provider"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      <label>
        API base URL
        <input
          type="url"
          required
          placeholder="https://example.com/v1"
          value={url}
          onChange={(e) => setURL(e.target.value)}
        />
      </label>
      <label>
        API key
        <input
          type="password"
          autoComplete="new-password"
          placeholder={p?.hasKey ? 'Stored on server · leave blank to keep' : 'Optional for local servers'}
          value={key}
          disabled={clear}
          onChange={(e) => setKey(e.target.value)}
        />
      </label>
      {p?.hasKey && (
        <label className="toggle">
          <input
            type="checkbox"
            checked={clear}
            onChange={(e) => {
              clearKey(e.target.checked)
              setKey('')
            }}
          />
          Remove saved key
        </label>
      )}
      <div className="dialog-line">
        Model IDs <div className="grow" />
        <button className="small" type="button" disabled={!url || !!action} onClick={() => post('discover')}>
          {action === 'discover' ? <Spinner /> : <RefreshCw />}Discover
        </button>
      </div>
      <textarea
        aria-label="Model IDs"
        placeholder="Model IDs, separated by commas"
        rows={2}
        value={ids}
        onChange={(e) => setIds(e.target.value)}
        required
      />
      {available.length > 0 && (
        <select
          aria-label="Discovered models"
          value=""
          onChange={(e) => setIds([...new Set([...models, e.target.value])].join(', '))}
        >
          <option value="" disabled>
            Add a discovered model…
          </option>
          {available.map((x) => (
            <option key={x} value={x}>
              {x}
            </option>
          ))}
        </select>
      )}
      <label className="toggle">
        <input type="checkbox" checked={stream} onChange={(e) => setStream(e.target.checked)} />
        Stream chat completions
      </label>
      <label className="toggle">
        <input type="checkbox" checked={effort} onChange={(e) => setEffort(e.target.checked)} />
        Send reasoning_effort
      </label>
      <p className="muted">
        Keys are stored on this machine. The selected model receives chat and task context. Use HTTPS for
        remote endpoints.{!p ? ' Saving selects the first model for this session.' : ''}
      </p>
      {url.startsWith('http:') && (
        <p className="warning">HTTP sends request data and keys without encryption.</p>
      )}
      {err && <p className="alert">{err}</p>}
      <footer>
        {p && (
          <button type="button" className="danger" onClick={() => (removing ? post('delete') : remove(true))}>
            <Trash2 />
            {removing ? 'Confirm removal' : 'Remove'}
          </button>
        )}
        <div className="grow" />
        <button type="button" onClick={() => show(null)}>
          Cancel
        </button>
        <button className="primary" disabled={!models.length || !!action}>
          {action === 'save' ? <Spinner /> : <Check />}Save
        </button>
      </footer>
    </form>
  )
}
