import React from 'react'
export const native = ['codex', 'claude', 'agy']
export const names: Record<string, string> = { codex: 'Codex', claude: 'Claude Code', agy: 'Antigravity' }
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
export type Term = { id: string; backend: string; started: number; readonly: boolean; exit: number | null }
export type Session = {
  id: string
  title: string
  archived?: boolean
  created: number
  updated: number
  model?: Model
  routing?: Routing
  source?: string
  busy?: boolean
  phase?: string
  last?: string
  terminals?: Term[]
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
  answer?: string
  error?: string
  route?: 'chat' | 'single_worker' | 'harness'
  initialRoute?: string
  escalation?: { reason: string; trigger: string; dependents?: string[] }
  single?: boolean
  finalSummary?: string
  note?: string
  streaming?: boolean
  state: string
  phase: string
  steps?: { turn: number; text: string; outcome: string }[]
  workers?: Worker[]
  steers: Steer[]
  updated?: number
  ended?: number
  readOnly?: boolean
  outcome?: string
}
export type Detail = { session: Session; path: string; runs: Run[] }
export type Kind = 'chat' | 'workers' | 'files' | 'terminal' | 'trace'
export type Tab = {
  key: string
  sid: string
  kind: Kind
  target?: string
  label?: string
  run?: string
  worker?: number
  node?: string
  line?: number
}
export type GraphView = { sid: string; run?: string; node?: string }
export type Edge = 'left' | 'right' | 'top' | 'bottom' | 'center'
export type ModalSpec = {
  kind:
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
  const r = await fetch(url, opts)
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
  graphs: Record<string, GraphView>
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
  terminal: (sid: string, backend: string, run?: string, worker?: number, readonly?: boolean) => Promise<void>
  focus: (sid: string) => void
  sidebar: (open: boolean) => void
}
export const Context = React.createContext<Workspace>(null!)
export const useWorkspace = () => React.useContext(Context)
