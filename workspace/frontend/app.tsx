import React, { lazy, Suspense, useEffect, useRef, useState, useCallback } from 'react'
import { AuthGate, SignOut } from './auth'
import { createRoot } from 'react-dom/client'
import {
  Archive,
  Boxes,
  Check,
  CircleAlert,
  Columns2,
  Ellipsis,
  Folder,
  Globe,
  Keyboard,
  MessageSquare,
  Network,
  PanelLeft,
  PanelLeftClose,
  Plus,
  Search,
  Settings2,
  SlidersHorizontal,
  SquareTerminal,
  WifiOff,
  X,
} from 'lucide-react'
import {
  Context,
  useWorkspace,
  saved,
  save,
  request,
  base,
  chat,
  makeTab,
  terminalTab,
  relative,
  Session,
  Term,
  Model,
  Provider,
  Detail,
  Edge,
  Tab,
  InspectorView,
  ModalSpec,
  Draft,
  Workspace,
  errorText,
} from './data'
import {
  Group,
  Layout,
  leaves,
  locate,
  group,
  replace,
  insert,
  remove,
  select,
  filterTree,
  zone,
  balanced,
} from './layout'
import { Chat, Spinner, Mark } from './chat'
import { Dialog } from './dialogs'
import { Conversation } from './conversation'
import { FileView, Explorer } from './panels'
import '@xterm/xterm/css/xterm.css'
import './style.css'

const Terminal = lazy(() => import('./terminal'))
const map = {
  chat: MessageSquare,
  files: Folder,
  terminal: SquareTerminal,
}
const label = { chat: 'Chat', files: 'Files', terminal: 'Terminal' }
const dragType = 'application/x-saina-tab'
type Drop = { panel: string; edge: Edge; before?: string }
interface Dock {
  tree: Layout
  active: string
  left: boolean
  drop?: Drop
  setTree: (t: Layout) => void
  setActive: (s: string) => void
  drag: (e: React.DragEvent, t: Tab) => void
  dragging?: Tab
  preview: (d?: Drop) => void
  place: (d: Drop) => void
}
const LayoutCtx = React.createContext<Dock>(null!)
function status(s: Session) {
  return s.busy ? (
    <Spinner />
  ) : s.last === 'verified' ? (
    <Check className="mint" />
  ) : s.last === 'error' ? (
    <CircleAlert className="warning" />
  ) : (
    <MessageSquare />
  )
}
function ActivityBar({
  current,
  view,
  change,
}: {
  current: string
  view: string
  change: (next: string) => void
}) {
  const { show } = useWorkspace()
  return (
    <nav className="activity-bar" aria-label="Workspace navigation">
      <div className="app-mark">
        <Mark size={25} />
      </div>
      <button
        title="Sessions"
        aria-label="Sessions"
        aria-pressed={view === 'sessions'}
        onClick={() => change('sessions')}
      >
        <MessageSquare />
      </button>
      <button
        title="File explorer (Ctrl Shift E)"
        aria-label="File explorer"
        aria-pressed={view === 'files'}
        onClick={() => change('files')}
      >
        <Folder />
      </button>
      <span className="grow" />
      <SignOut />
      <button title="Settings" aria-label="Settings" onClick={() => show({ kind: 'settings', sid: current })}>
        <Settings2 />
      </button>
    </nav>
  )
}
function Sidebar({ current, view, selected }: { current: string; view: string; selected?: string }) {
  const { sessions, sidebar, show, online, open, mobile } = useWorkspace()
  const dock = React.useContext(LayoutCtx)
  const visible = sessions.filter((s) => !s.archived)
  const busy = visible.filter((s) => s.busy).length
  const [width, resize] = useState(saved('drawerWidth', 242))
  const update = (n: number) => {
    const px = Math.max(218, Math.min(540, n))
    resize(px)
    save('drawerWidth', px)
  }
  const s = visible.find((x) => x.id === current)
  const files = view === 'files' && s
  return (
    <aside
      className={'sidebar ' + (files ? 'explorer' : '')}
      style={{ '--drawer-width': width + 'px' } as React.CSSProperties}
    >
      <div className="brand">
        {files ? (
          <b>Explorer</b>
        ) : (
          <>
            <b>Saina</b>
            <span>Harness</span>
          </>
        )}
        <div className="grow" />
        <button
          className="icon"
          title="Hide sidebar (Ctrl B)"
          aria-label="Hide sidebar"
          onClick={() => sidebar(false)}
        >
          {mobile ? <X /> : <PanelLeftClose />}
        </button>
      </div>
      {files ? (
        <Explorer session={s} selected={selected} key={current} />
      ) : (
        <>
          <div className="side-actions">
            <button className="new" onClick={() => show({ kind: 'new-tab', sid: current, pane: dock.active })}>
              <Plus />
              New tab<kbd>⇧ ⌘ O</kbd>
            </button>
            <button onClick={() => show({ kind: 'search', sid: current })}>
              <Search />
              Search<kbd>⌘ K</kbd>
            </button>
          </div>
          <div className="side-section">
            Sessions<span>{visible.length}</span>
          </div>
          <div className="sessions scroll">
            {visible.map((s) => (
              <div
                className={'session ' + (current === s.id ? 'active' : '')}
                key={s.id}
                draggable
                onDragStart={(e) => dock.drag(e, chat(s.id))}
                onDragEnd={() => dock.preview()}
              >
                <button
                  title={s.title}
                  onClick={() => open(chat(s.id))}
                  onDoubleClick={() => show({ kind: 'rename', sid: s.id })}
                >
                  {status(s)}
                  <span className="truncate">{s.title}</span>
                  <time>{relative(s.updated)}</time>
                </button>
                <button
                  className="icon more"
                  aria-label={'Options for ' + s.title}
                  onClick={() => show({ kind: 'session', sid: s.id })}
                >
                  <Ellipsis />
                </button>
              </div>
            ))}
          </div>
          <div className="side-bottom">
            <button onClick={() => show({ kind: 'archive', sid: current })}>
              <Archive />
              Archived
            </button>
          </div>
        </>
      )}
      {!mobile && (
        <div
          className="drawer-grip"
          role="separator"
          aria-label="Resize sidebar"
          aria-orientation="vertical"
          tabIndex={0}
          onDoubleClick={() => update(242)}
          onPointerDown={(e) => {
            e.preventDefault()
            e.currentTarget.setPointerCapture(e.pointerId)
          }}
          onPointerMove={(e) => {
            if (e.currentTarget.hasPointerCapture(e.pointerId))
              update(e.clientX - e.currentTarget.parentElement!.getBoundingClientRect().left)
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowLeft') update(width - 15)
            if (e.key === 'ArrowRight') update(width + 15)
          }}
        />
      )}
      <div className="connect">
        <i className={'dot ' + (!online ? 'off' : '')} />
        {online ? (busy ? busy + ' running' : 'Connected') : 'Reconnecting'}
        <span className="grow" />
        <button
          title="Keyboard shortcuts"
          className="icon"
          onClick={() => show({ kind: 'help', sid: current })}
        >
          <Keyboard />
        </button>
      </div>
    </aside>
  )
}
function Panel({ tab }: { tab: Tab }) {
  const { sessions, close } = useWorkspace()
  const session = sessions.find((s) => s.id === tab.sid)
  if (!session) return null
  switch (tab.kind) {
    case 'chat':
      return (
        <Conversation session={session}>
          <Chat session={session} />
        </Conversation>
      )

    case 'files':
      return <FileView key={session.project || session.id} sid={session.id} path={tab.target!} line={tab.line} back={() => close(tab.key)} />
    case 'terminal':
      return (
        <Suspense
          fallback={
            <div className="center">
              <Spinner />
            </div>
          }
        >
          <Terminal tab={tab} />
        </Suspense>
      )
  }
}
function Pane({ pane: p }: { pane: Group }) {
  const w = useWorkspace(),
    d = React.useContext(LayoutCtx)
  const activeTab = p.tabs.find((t) => t.key === p.active) ?? p.tabs[0]
  const sid = activeTab.sid
  const focused = d.active === p.id
  const drop = d.drop?.panel === p.id ? d.drop : undefined
  const strip = useRef<HTMLDivElement>(null)
  useEffect(() => {
    strip.current
      ?.querySelector('[aria-selected=true]')
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [p.active, w.mobile])
  const dragTarget = (e: React.DragEvent, before = ''): Drop => {
    const header = (e.target as HTMLElement).closest('.pane-header')
    return {
      panel: p.id,
      edge: header ? 'center' : zone(e, e.currentTarget as HTMLElement),
      before: before || (e.target as HTMLElement).closest<HTMLElement>('[data-key]')?.dataset.key,
    }
  }
  const tabs = w.mobile ? leaves(d.tree).flatMap((x) => x.tabs) : p.tabs
  return (
    <section
      className={'pane ' + (focused ? 'focused' : '')}
      onPointerDown={() => {
        if (!focused) d.setActive(p.id)
      }}
      onFocus={() => {
        if (!focused) d.setActive(p.id)
      }}
      onDragOver={(e) => {
        if (!d.dragging) return
        e.preventDefault()
        e.dataTransfer.dropEffect = 'move'
        d.preview(dragTarget(e))
      }}
      onDrop={(e) => {
        if (d.dragging) {
          e.preventDefault()
          d.place(dragTarget(e))
        }
      }}
    >
      <div className="pane-header">
        {w.mobile && (
          <button
            className="icon reveal"
            title="Show sidebar"
            aria-label="Show sidebar"
            onClick={() => w.sidebar(true)}
          >
            <PanelLeft />
          </button>
        )}
        <div
          ref={strip}
          role="tablist"
          className="tabs"
          onWheel={(e) => {
            if (e.deltaY) e.currentTarget.scrollLeft += e.deltaY
          }}
        >
          {tabs.map((t) => {
            const s = w.sessions.find((x) => x.id === t.sid),
              Glyph = map[t.kind]
            const title =
              t.kind === 'chat'
                ? s?.title
                : t.kind === 'files'
                  ? t.target?.split('/').pop()
                  : t.label || label[t.kind]
            return (
              <div
                className={
                  'tab ' +
                  (drop?.before === t.key ? 'insert' : '') +
                  (t.key === activeTab.key ? ' selected' : '')
                }
                draggable={!w.mobile}
                key={t.key}
                data-key={t.key}
                onDragStart={(e) => d.drag(e, t)}
                onDragEnd={() => d.preview()}
              >
                <button
                  role="tab"
                  title={t.kind === 'chat' ? s?.title : title + ' · ' + s?.title}
                  aria-selected={t.key === activeTab.key}
                  onClick={() => w.open(t, undefined, p.id)}
                  onDoubleClick={() => w.show({ kind: 'rename', sid: t.sid })}
                >
                  {s?.busy && t.kind === 'chat' ? <Spinner /> : <Glyph />}
                  <span className="truncate">{title}</span>
                </button>
                <button
                  className="icon close"
                  aria-label={'Close ' + title}
                  title={t.kind === 'terminal' ? 'Close tab and keep the terminal running. Use End to stop it.' : 'Close panel'}
                  onClick={() => w.close(t.key)}
                >
                  <X />
                </button>
              </div>
            )
          })}
        </div>
        <button
          className="icon add-tab"
          title="New tab"
          aria-label="New tab"
          aria-haspopup="dialog"
          onClick={() => w.show({ kind: 'new-tab', sid, pane: p.id })}
        >
          <Plus />
        </button>
        <span className="grow" />
        <div className="pane-tools">
          {activeTab.kind === 'chat' && (['browser', 'graph', 'workers'] as const).map((mode) => {
            const state = w.sessions.find((s) => s.id === sid)?.browser
            if (mode === 'browser' && state === undefined) return null
            const view = w.inspectors[sid]
            const selected = !!view && (view.mode ?? 'graph') === mode
            const Glyph = mode === 'browser' ? Globe : mode === 'graph' ? Network : Boxes
            const waiting = mode === 'browser' && state?.waiting
            const name = mode === 'browser' ? 'Browser' : mode === 'graph' ? 'Graph' : 'Workers'
            return (
              <button
                key={mode}
                className={waiting ? 'waiting' : selected ? 'on' : ''}
                title={waiting ? 'Saina is waiting for browser control' : 'Toggle ' + mode + ' in this chat'}
                aria-label={name}
                aria-pressed={selected}
                onClick={() => w[mode](sid)}
              >
                <Glyph />
                <span>{name}</span>
              </button>
            )
          })}
          <i className="divider" />
          <button
            className="split-icon"
            title="Split workspace"
            aria-label="Split workspace"
            onClick={() => w.show({ kind: 'layout', sid, pane: p.id })}
          >
            <Columns2 />
          </button>
          <button
            className="pane-opts"
            title="Session settings"
            aria-label="Session settings"
            onClick={() => w.show({ kind: 'settings', sid })}
          >
            <SlidersHorizontal />
          </button>
        </div>
      </div>
      <main className="panel">
        <Panel tab={activeTab} key={activeTab.key} />
      </main>
      {drop && !drop.before && (
        <div className={'drop-target ' + drop.edge}>
          <div>{drop.edge === 'center' ? 'Group tabs' : 'Split ' + drop.edge}</div>
        </div>
      )}
    </section>
  )
}

function Branch({ node }: { node: Layout }) {
  const d = React.useContext(LayoutCtx)
  const root = useRef<HTMLDivElement>(null)
  if ('tabs' in node) return <Pane pane={node} />
  const horizontal = node.axis === 'x'
  const resize = (ratio: number) =>
    d.setTree(replace(d.tree, node.id, { ...node, ratio: Math.max(0.13, Math.min(0.87, ratio)) }))
  const track = (e: React.PointerEvent) => {
    if (!e.currentTarget.hasPointerCapture(e.pointerId) || !root.current) return
    const r = root.current.getBoundingClientRect()
    resize(horizontal ? (e.clientX - r.left) / r.width : (e.clientY - r.top) / r.height)
  }
  return (
    <div className={'split ' + node.axis} ref={root}>
      <div className="branch" style={{ flex: node.ratio }}>
        <Branch node={node.first} />
      </div>
      <div
        className="sash"
        role="separator"
        aria-label="Resize panels"
        tabIndex={0}
        aria-orientation={horizontal ? 'vertical' : 'horizontal'}
        onDoubleClick={() => d.setTree(replace(d.tree, node.id, balanced(node)))}
        onPointerDown={(e) => {
          e.preventDefault()
          e.currentTarget.setPointerCapture(e.pointerId)
        }}
        onPointerMove={track}
        onKeyDown={(e) => {
          if (['ArrowLeft', 'ArrowUp'].includes(e.key)) resize(node.ratio - 0.05)
          if (['ArrowRight', 'ArrowDown'].includes(e.key)) resize(node.ratio + 0.05)
        }}
      />
      <div className="branch" style={{ flex: 1 - node.ratio }}>
        <Branch node={node.second} />
      </div>
    </div>
  )
}
const smallScreen = () => window.innerWidth <= 720
function App() {
  const [sessions, list] = useState<Session[]>([]),
    [details, detail] = useState<Record<string, Detail>>({}),
    [providers, models] = useState<Provider[]>([])
  const [inspectors, updateInspectors] = useState<Record<string, InspectorView>>(() => saved('inspectors', saved('graphs', {})))
  const [tree, root] = useState<Layout | null>(null),
    [active, activate] = useState(saved('active', '')),
    [modal, show] = useState<ModalSpec | null>(null)
  const [view, switchView] = useState(saved('drawer', 'sessions'))
  const [mobile, phone] = useState(smallScreen),
    [left, sidebar] = useState(!smallScreen() && saved('left', true))
  const [drop, preview] = useState<Drop>(),
    [dragging, draggingTab] = useState<Tab>()
  const [toast, say] = useState(''),
    [online, connected] = useState(true),
    [failure, fail] = useState('')
  const [drafts, draftsSet] = useState<Record<string, Draft>>(saved('drafts', {}))
  const treeRef = useRef<Layout | null>(null),
    current = useRef(active),
    seq = useRef(0),
    timer = useRef<number | undefined>(undefined)
  const initialized = useRef(false)
  const notify = useCallback((text: string) => {
    say(text)
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => say(''), 5300)
  }, [])
  function setTree(t: Layout) {
    treeRef.current = t
    root(t)
    save('layout', t)
  }
  function setActive(id: string) {
    current.current = id
    activate(id)
    save('active', id)
  }
  function focus(sid: string) {
    requestAnimationFrame(() => document.getElementById('text-' + sid)?.focus())
  }
  const loadModels = useCallback(
    async (refresh = false) => {
      try {
        models(await request('/api/models' + (refresh ? '?refresh=1' : '')))
      } catch (e) {
        notify(errorText(e))
      }
    },
    [notify],
  )
  const refresh = useCallback(async () => {
    const ticket = ++seq.current
    try {
      let items = await request<Session[]>('/api/sessions')
      if (ticket !== seq.current) return
      if (!items.some((s) => !s.archived)) {
        const added = await request<Session>('/api/sessions', {})
        items = [added, ...items]
      }
      let t = treeRef.current ?? saved<Layout | null>('layout', null)
      const seen = new Set(items.filter((s) => !s.archived).map((s) => s.id))
      const prev = t
      if (t) {
        try {
          t = filterTree(
            t,
            (tab) =>
              ['chat', 'files', 'terminal'].includes(tab.kind) &&
              (tab.kind !== 'files' || !!tab.target) &&
              seen.has(tab.sid) &&
              (tab.kind !== 'terminal' ||
                !!items.find((s) => s.id === tab.sid)?.terminals?.find((v) => v.id === tab.target)),
          )
        } catch {
          t = null
        }
      }
      if (!t) t = group(chat([...seen][0]))
      if (!initialized.current && location.hash.startsWith('#session/')) {
        const sid = location.hash.split('/')[1]
        if (seen.has(sid)) {
          const tab = chat(sid)
          t = locate(t, tab.key) ? select(t, tab) : insert(t, tab, current.current)
          setActive(locate(t, tab.key)!.id)
        }
      }
      if (!treeRef.current || prev !== t) setTree(t)
      if (!leaves(t).some((x) => x.id === current.current)) setActive(leaves(t)[0].id)
      initialized.current = true
      list(items)
      connected(true)
      fail('')
      const visible = new Set(
        leaves(t).flatMap((g) => g.tabs.filter((tab) => tab.key === g.active).map((tab) => tab.sid)),
      )
      const records = await Promise.all([...visible].map((id) => request<Detail>(base(id))))
      if (ticket === seq.current)
        detail((old) => ({ ...old, ...Object.fromEntries(records.map((x) => [x.session.id, x])) }))
    } catch (e) {
      connected(false)
      if (!treeRef.current) fail(errorText(e))
    }
  }, [])
  useEffect(() => {
    let live = true,
      handle: number
    const tick = async () => {
      await refresh()
      if (live) handle = window.setTimeout(tick, document.hidden ? 4600 : 1500)
    }
    tick()
    loadModels()
    const resize = () => {
      if (smallScreen() !== mobileRef.current) {
        mobileRef.current = smallScreen()
        phone(smallScreen())
        sidebar(!smallScreen() && saved('left', true))
      }
    }
    const visibility = () => {
      if (!document.hidden) refresh()
    }
    const end = () => {
      draggingTab(undefined)
      preview(undefined)
    }
    window.addEventListener('resize', resize)
    window.addEventListener('dragend', end)
    window.addEventListener('drop', end)
    document.addEventListener('visibilitychange', visibility)
    return () => {
      live = false
      clearTimeout(handle)
      window.removeEventListener('resize', resize)
      window.removeEventListener('dragend', end)
      window.removeEventListener('drop', end)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [])
  const mobileRef = useRef(mobile)
  const panes = tree ? leaves(tree) : [],
    pane = panes.find((x) => x.id === active) || panes[0]
  const tab = pane?.tabs.find((x) => x.key === pane.active),
    sid = tab?.sid || ''
  useEffect(() => {
    if (!mobile) save('left', left)
  }, [mobile, left])
  useEffect(() => {
    if (sid) {
      document.title = (sessions.find((s) => s.id === sid)?.title || 'Workspace') + ' · Saina Harness'
    }
  }, [sid, sessions])
  useEffect(() => {
    save('drafts', drafts)
  }, [drafts])
  useEffect(() => {
    save('inspectors', inspectors)
  }, [inspectors])
  function drawer(next: string) {
    switchView(next)
    save('drawer', next)
    sidebar(!left || next !== view)
  }
  function open(t: Tab, edge?: Edge, panel?: string) {
    if (t.kind === 'files' && !t.target) {
      const p = treeRef.current && locate(treeRef.current, chat(t.sid).key)
      if (p && p.active === chat(t.sid).key) setActive(p.id)
      switchView('files')
      save('drawer', 'files')
      sidebar(true)
      return
    }
    const prev = treeRef.current
    let target = panel || current.current
    if (prev && t.kind === 'files' && t.target && !mobile) {
      const preview = leaves(prev).find((p) =>
        p.tabs.some((tab) => tab.kind === 'files' && tab.sid === t.sid),
      )
      if (preview) {
        target = preview.id
        edge = 'center'
      }
    }
    let next: Layout
    if (!prev) next = group(t)
    else if (locate(prev, t.key) && (!edge || t.kind !== 'chat' || mobile)) next = select(prev, t)
    else next = insert(prev, t, target, mobile ? 'center' : edge)
    setTree(next)
    setActive(locate(next, t.key)!.id)
    if (mobile) sidebar(false)
    refresh()
  }
  async function create(edge: Edge = 'center', panel?: string) {
    try {
      const s = await request<Session>('/api/sessions', {})
      list((old) => [s, ...old.filter((x) => x.id !== s.id)])
      open(chat(s.id), edge, panel)
      focus(s.id)
      return s
    } catch (e) {
      notify(errorText(e))
      throw e
    }
  }
  function close(key: string) {
    if (!treeRef.current) return
    const next = remove(treeRef.current, key)
    if (!next) {
      const other = sessions.find((s) => !s.archived && s.id !== sid)
      if (other) setTree(group(chat(other.id)))
      else if (tab?.kind !== 'chat') setTree(group(chat(sid)))
      else if (details[sid]?.runs.length || sessions.find((s) => s.id === sid)?.source) {
        create()
          .then(() => close(key))
          .catch(() => {})
        return
      } else {
        notify('This is the only open session.')
        return
      }
      if (treeRef.current) setActive(leaves(treeRef.current)[0].id)
    } else {
      setTree(next)
      if (!leaves(next).some((p) => p.id === current.current)) setActive(leaves(next)[0].id)
    }
    refresh()
  }
  async function setMeta(id: string, fields: Partial<Session>) {
    const updated = await request<Session>(base(id) + '/settings', fields)
    if (fields.model) save('model', updated.model)
    list((old) => old.map((s) => (s.id === id ? updated : s)))
    await refresh()
  }
  function model(id: string) {
    const s = sessions.find((x) => x.id === id)
    const savedModel = s?.model ?? saved<Model | undefined>('model', undefined)
    const found = providers
      .find((g) => g.id === savedModel?.backend)
      ?.models.find((m) => m.id === savedModel?.id)
    if (found && savedModel)
      return {
        ...found,
        effort: found.efforts.includes(savedModel.effort) ? savedModel.effort : found.effort,
      }
    if (s?.model) return undefined
    const first = providers.find((p) => p.models.length)
    return first?.models.find((m) => m.selected) ?? first?.models[0]
  }
  const terminal: Workspace['terminal'] = async (id, backend, { pane, ...options } = {}) => {
    try {
      const t = await request<Term>(base(id) + '/terminal', { backend, ...options })
      list((old) => old.map((s) => s.id === id
        ? { ...s, terminals: [...(s.terminals ?? []).filter((v) => v.id !== t.id), t] }
        : s))
      open(terminalTab(id, t), backend === 'shell' ? 'center' : 'right', pane)
    } catch (e) {
      notify(errorText(e))
    }
  }
  function graph(sid: string, run?: string, node?: string, force = false) {
    inspect({ sid, mode: 'graph', run, node }, force)
  }
  function workers(sid: string, run?: string, worker?: number, force = false) {
    inspect({ sid, mode: 'workers', run, worker }, force || worker !== undefined)
  }
  function inspect(requested: InspectorView, force: boolean) {
    const { sid: id, mode, run } = requested
    updateInspectors((previous) => {
      const view = previous[id]
      const next = { ...previous }
      const runs = details[id]?.runs ?? []
      const relevant = (r: Detail['runs'][number]) => !!r.graph || (mode === 'workers' && !!r.workers?.length)
      const visible = runs.find((r) => r.id === view?.run) ?? runs.findLast(relevant)
      if (!force && view && (view.mode ?? 'graph') === mode && (!run || run === visible?.id)) {
        delete next[id]
      } else {
        next[id] = { ...requested, run: run ?? visible?.id }
      }
      return next
    })
    const target = chat(id)
    if (!treeRef.current || !leaves(treeRef.current).some((p) => p.active === target.key)) open(target)
  }
  const onKey = (e: KeyboardEvent) => {
    if (!sid || modal || (e.target as HTMLElement).closest('.xterm, .browser-view')) return
    const key = e.key.toLowerCase(),
      cmd = e.metaKey || e.ctrlKey
    if (cmd && key === 'k') {
      show({ kind: 'search', sid })
    } else if (cmd && key === 'b') sidebar(!left)
    else if (cmd && key === '\\') create('right')
    else if (cmd && e.shiftKey && key === 'o') show({ kind: 'new-tab', sid, pane: current.current })
    else if (cmd && e.shiftKey && key === 'e') open(makeTab(sid, 'files'), 'right')
    else if (cmd && e.shiftKey && key === 'g') graph(sid)
    else if (key === '/' && !(e.target as HTMLElement).matches('input,textarea,select')) {
      open(chat(sid))
      focus(sid)
    } else if (key === 'escape' && mobile) sidebar(false)
    else return
    e.preventDefault()
  }
  useEffect(() => {
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  if (!tree || !pane || !tab || !sessions.length)
    return (
      <div className="center boot">
        <Mark size={38} />
        {failure || 'Opening workspace…'}
      </div>
    )
  const w: Workspace = {
    graph,
    browser: (sid, force = false) => inspect({ sid, mode: 'browser' }, force),
    workers,
    inspectors,
    sessions,
    details,
    providers,
    mobile,
    online,
    open,
    close,
    refresh,
    create,
    show,
    setMeta,
    notify,
    draft: (id) => drafts[id] ?? { text: '', files: [] },
    edit: (id, c) =>
      draftsSet((old) => ({ ...old, [id]: { ...(old[id] ?? { text: '', files: [] }), ...c } })),
    loadModels,
    model,
    terminal,
    focus,
    sidebar,
  }
  const d: Dock = {
    tree,
    active,
    left,
    drop,
    setTree,
    setActive,
    dragging,
    preview,
    drag: (e, t) => {
      e.dataTransfer.setData(dragType, t.key)
      e.dataTransfer.effectAllowed = 'move'
      draggingTab(t)
    },
    place: (drop) => {
      if (!dragging) return
      const next = insert(tree, dragging, drop.panel, drop.edge, drop.before)
      setTree(next)
      setActive(locate(next, dragging.key)!.id)
      preview(undefined)
      draggingTab(undefined)
      refresh()
    },
  }
  return (
    <Context.Provider value={w}>
      <LayoutCtx.Provider value={d}>
        {left && mobile && (
          <button className="shade" aria-label="Close sidebar" onClick={() => sidebar(false)} />
        )}
        {(!mobile || left) && <ActivityBar current={sid} view={left ? view : ''} change={drawer} />}
        {left && (
          <Sidebar current={sid} view={view} selected={tab.kind === 'files' ? tab.target : undefined} />
        )}
        <div className={'workspace ' + (dragging ? 'dragging' : '')}>
          {!online && (
            <div className="offline">
              <WifiOff />
              Disconnected · retrying…
            </div>
          )}
          {mobile ? <Pane pane={pane} /> : <Branch node={tree} />}
        </div>
        {modal && <Dialog key={modal.kind + (modal.route || '')} spec={modal} />}
        {toast && (
          <button className="toast" role="status" onClick={() => say('')}>
            {toast}
            <X />
          </button>
        )}
      </LayoutCtx.Provider>
    </Context.Provider>
  )
}
createRoot(document.getElementById('root')!).render(
  <AuthGate>
    <App />
  </AuthGate>,
)
