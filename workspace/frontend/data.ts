import React from 'react'
import { lock, protectedUrl } from './auth'
export const native = ['codex', 'claude', 'agy']
export const names: Record<string, string> = { shell: 'Terminal', codex: 'Codex', claude: 'Claude Code', agy: 'Antigravity' }
export const roles: Record<string, string> = {
  read_only: 'Investigate',
  read_write: 'Implement',
  blind_verify: 'Verify',
}
export const defaults: Record<string, string> = {
  read_only: 'claude',
  read_write: 'codex',
  blind_verify: 'agy',
}
export type Model = {
  id: string
  name: string
  backend: string
  effort: string
  efforts: string[]
  target: string
  selected: boolean
}
export type Provider = {
  id: string
  name: string
  models: Model[]
  url?: string
  error?: string
  effort?: boolean
  stream?: boolean
  hasKey?: boolean
}
export type Routing = Record<string, Model | undefined>
export type Term = { id: string; number?: number; backend: string; started: number; readonly: boolean; exit: number | null }
export type Session = {
  id: string
  title: string
  archived?: boolean
  deepWork?: boolean
  created: number
  updated: number
  model?: Model
  routing?: Routing
  source?: string
  trusted?: boolean
  canTrust?: boolean
  project?: string
  busy?: boolean
  phase?: string
  last?: string
  terminals?: Term[]
  writableTerminal?: boolean
  browser?: { open: boolean; manual: boolean; waiting: boolean; notice: string } | null
}
export type Worker = {
  n: number
  worker: string
  action: string
  role: string
  title: string
  backend: string
  model: string
  effort: string
  turn: number
  state: string
  started: number
  ended?: number
  thread?: string
  commands?: number
  successful?: number
  cost?: number | null
}
export type Steer = { op: string; parent_id?: string; id?: string; text?: string }
export type Run = {
  id: string
  created: number
  text: string
  attachments: string[]
  graph: number
  selection: Model
  deepWork?: boolean
  answer?: string
  error?: string
  route?: 'chat' | 'single_worker' | 'harness'
  initialRoute?: string
  escalation?: { reason: string; trigger: string; dependents?: string[] }
  single?: boolean
  changes?: { id: string; revision: number }[]
  finalSummary?: string
  note?: string
  streaming?: boolean
  state: string
  phase: string
  steps?: { turn: number; text: string; outcome: string }[]
  workers?: Worker[]
  steers: Steer[]
  messages?: { id: string; text: string; created: number; step: number | null }[]
  updated?: number
  ended?: number
  readOnly?: boolean
  outcome?: string
}
export function stepLabel(run: Run, step: number) {
  if (step === 0) return 'Initial handoff'
  const outcome = run.steps?.find((s) => s.turn === step)?.outcome
  const roles = new Set(run.workers?.filter((w) => w.turn === step).map((w) => w.role))
  let action = 'Review findings'
  if (outcome === 'finish') action = 'Wrap up'
  else if (outcome === 'stop_unresolved') action = 'Report what’s unresolved'
  else if (outcome === 'rollback') action = 'Revisit the approach'
  else if (roles.has('read_write')) action = 'Make changes'
  else if (roles.has('blind_verify')) action = 'Check results'
  else if (roles.has('read_only')) action = 'Gather evidence'
  return 'Step ' + step + ' · ' + action
}

export type Detail = { session: Session; path: string; folderError?: string; empty: boolean; runs: Run[] }
export type Kind = 'chat' | 'files' | 'terminal'
export type Tab = {
  key: string
  sid: string
  kind: Kind
  target?: string
  label?: string
  line?: number
}
export type InspectorView = { sid: string; run?: string; mode?: 'graph' | 'workers' | 'browser'; node?: string; worker?: number }
export type Edge = 'left' | 'right' | 'top' | 'bottom' | 'center'
export type ModalSpec = {
  kind:
    | 'new-tab'
    | 'settings'
    | 'folder'
    | 'rename'
    | 'search'
    | 'archive'
    | 'layout'
    | 'session'
    | 'provider'
    | 'help'
    | 'confirm'
    | 'models'
    | 'effort'
  sid: string
  provider?: Provider
  route?: string
  title?: string
  message?: string
  confirm?: () => void
  label?: string
  pane?: string
}
export const explorerFileType = 'application/x-saina-workspace-file'
export type Draft = { text: string; files: string[] }
export const base = (sid: string) => '/api/s/' + sid
export const evidence = (sid: string, rid: string) => base(sid) + '/r/' + rid
export const chat = (sid: string): Tab => ({ key: sid + ':chat', kind: 'chat', sid })
export const makeTab = (sid: string, kind: Kind, opts: Partial<Tab> = {}): Tab => ({
  key: [sid, kind, ...(opts.target ? [opts.target] : [])].join(':'),
  sid,
  kind,
  ...opts,
})
export const terminalTitle = (t: Term) => t.number ? 'Terminal ' + t.number : names[t.backend]
export const terminalTab = (sid: string, t: Term) =>
  makeTab(sid, 'terminal', { target: t.id, label: terminalTitle(t) })
export const short = (m?: Model) =>
  !m
    ? 'Select model'
    : m.backend === 'claude'
      ? m.id === 'default'
        ? m.target
            .replace(/^claude-/, '')
            .replace(/^(\w+)-(\d+)-(\d+)$/, (_, s, a, b) => 'Claude ' + capital(s) + ' ' + a + '.' + b)
        : 'Claude ' + m.name
      : m.name
export const capital = (s: string) => (s ? s[0].toUpperCase() + s.slice(1) : '')
export const clock = (seconds: number) =>
  new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
export const relative = (seconds: number) => {
  const diff = Math.max(0, Date.now() / 1000 - seconds)
  return diff < 60
    ? 'now'
    : diff < 3600
      ? Math.floor(diff / 60) + 'm'
      : diff < 86400
        ? Math.floor(diff / 3600) + 'h'
        : Math.floor(diff / 86400) + 'd'
}
export function humanBytes(n: number) {
  return n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(1) + ' KB' : (n / 1048576).toFixed(1) + ' MB'
}
export const errorText = (e: unknown) => (e instanceof Error ? e.message : 'Something went wrong.')
export function saved<T>(key: string, fallback: T): T {
  try {
    return JSON.parse(localStorage.getItem('sw.' + key) ?? 'null') ?? fallback
  } catch {
    return fallback
  }
}
export function save(key: string, value: unknown) {
  try {
    localStorage.setItem('sw.' + key, JSON.stringify(value))
  } catch {}
}
export async function request<T = any>(url: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const opts: RequestInit = { cache: 'no-store', signal }
  if (body !== undefined) {
    opts.method = 'POST'
    opts.headers = {
      'X-Saina': 'workspace',
      'Content-Type': body instanceof Blob ? 'application/octet-stream' : 'application/json',
    }
    opts.body = body instanceof Blob ? body : JSON.stringify(body)
  }
  const r = await fetch(protectedUrl(url), opts)
  if (r.status === 401) lock()
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'Request failed (' + r.status + ').')
  return (r.headers.get('content-type')?.startsWith('image/') ? await r.blob() : await r.json()) as T
}
export function useResource<T>(url: string, stamp?: string | number, interval = 0) {
  const [state, set] = React.useState<{ url: string; data?: T; error?: string }>({ url: '' })
  React.useEffect(() => {
    if (!url) return
    let timer: number,
      alive = true
    const controller = new AbortController()
    async function load() {
      try {
        const data = await request<T>(url, undefined, controller.signal)
        if (alive) set({ url, data })
      } catch (e) {
        if (alive) set({ url, error: errorText(e) })
      }
      if (interval && alive) timer = window.setTimeout(load, interval)
    }
    load()
    return () => {
      alive = false
      clearTimeout(timer)
      controller.abort()
    }
  }, [url, stamp, interval])
  return state.url === url ? state : { url }
}
export interface Workspace {
  inspectors: Record<string, InspectorView>
  browser: (sid: string, force?: boolean) => void
  workers: (sid: string, run?: string, worker?: number, force?: boolean) => void
  graph: (sid: string, run?: string, node?: string, force?: boolean) => void
  sessions: Session[]
  details: Record<string, Detail>
  providers: Provider[]
  mobile: boolean
  online: boolean
  open: (tab: Tab, edge?: Edge, pane?: string) => void
  close: (key: string) => void
  refresh: () => Promise<void>
  create: (edge?: Edge, pane?: string) => Promise<Session>
  show: (spec: ModalSpec | null) => void
  setMeta: (id: string, fields: Partial<Session>) => Promise<void>
  notify: (message: string) => void
  draft: (sid: string) => Draft
  edit: (sid: string, changes: Partial<Draft>) => void
  loadModels: (refresh?: boolean) => Promise<void>
  model: (sid: string) => Model | undefined
  terminal: (sid: string, backend: string, options?: {
    run?: string
    worker?: number
    readonly?: boolean
    pane?: string
  }) => Promise<void>
  focus: (sid: string) => void
  sidebar: (open: boolean) => void
}
export const Context = React.createContext<Workspace>(null!)
export const useWorkspace = () => React.useContext(Context)
