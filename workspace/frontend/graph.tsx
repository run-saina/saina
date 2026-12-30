import React, { useState, useRef, useLayoutEffect, useEffect, useMemo } from 'react'
import {
  Minimize2,
  Maximize2,
  ArrowUpRight,
  ChevronRight,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  CircleHelp,
  GitBranch,
  History,
  ListTree,
  Maximize,
  Minus,
  Network,
  Plus,
  Search,
  Target,
  TerminalSquare,
  X,
  Zap,
  Lightbulb,
  ScanLine,
  ShieldCheck,
  FileText,
} from 'lucide-react'
import {
  useWorkspace,
  useResource,
  request,
  evidence,
  base,
  makeTab,
  errorText,
  capital,
  Run,
  GraphView,
  Session,
  Steer,
  roles,
  saved,
  save,
} from './data'
import { Empty, Spinner, CopyText } from './chat'

type Raw = Record<string, any>
type Point = {
  id: string
  parent: string
  name: string
  type: string
  state: string
  line: string
  raw: Raw
  links: string[]
  receipts: string[]
  level: number
}
type GraphData = { graph: Raw; turns: number[]; events: Raw[]; telemetry?: Raw }
const kinds: Record<string, { name: string; Icon: typeof Target }> = {
  goal: { name: 'Goal', Icon: Target },
  conditions: { name: 'Condition', Icon: CircleCheck },
  facts: { name: 'Fact', Icon: ScanLine },
  hypothesis: { name: 'Hypothesis', Icon: Lightbulb },
  conflicts: { name: 'Conflict', Icon: CircleAlert },
  questions: { name: 'Question', Icon: CircleHelp },
  actions: { name: 'Action', Icon: Zap },
  receipt: { name: 'Receipt', Icon: FileText },
}
const attrs = [
  'receipt_ids',
  'evidence_receipt_ids',
  'answer_receipt_ids',
  'resolution_receipt_ids',
  'context_receipt_ids',
]
const extra = [
  'depends_on',
  'preconditions',
  'target_hypothesis_ids',
  'target_question_ids',
  'target_condition_ids',
]
const unique = (a: string[]) => [...new Set(a.filter(Boolean))]
const human = (key: string) => capital(key.replaceAll('_', ' '))
const visibleStates = ['satisfied', 'verified', 'done', 'resolved', 'confirmed', 'answered', 'incorporated']
function color(node: Point) {
  if (visibleStates.includes(node.state)) return 'success'
  if (
    ['falsified', 'failed', 'unsatisfied', 'conflicting', 'unresolved'].includes(node.state) ||
    node.type === 'conflicts'
  )
    return 'fail'
  if (node.state === 'running') return 'working'
  return node.type
}
function points(g: Raw) {
  const all = new Map<string, Point>()
  function add(type: string, v: Raw) {
    const id = v.id,
      receipts = unique([...attrs.flatMap((key) => v[key] || []), v.receipt_id])
    const links = unique([...extra.flatMap((key) => v[key] || []), v.target_id, ...receipts])
    const name = kinds[type].name
    const line = v.title || v.text || v.statement || v.prompt || v.summary_preview || v.goal_statement || id
    all.set(id, {
      id,
      parent: v.parent_id || v.action_id || 'g1',
      type,
      name,
      state: v.status || v.goal_status || 'open',
      line,
      raw: v,
      links,
      receipts,
      level: 0,
    })
  }
  add('goal', {
    id: 'g1',
    goal_statement: g.goal_statement,
    goal_status: g.goal_status,
    latest_write_revision: g.latest_write_revision,
  })
  for (const type of ['conditions', 'questions', 'facts', 'conflicts', 'actions']) {
    for (const v of Object.values(g[type] || {}) as Raw[])
      add(type === 'facts' && v.type === 'predicted' ? 'hypothesis' : type, v)
  }
  for (const r of g.receipt_index || []) add('receipt', r)
  const children = new Map<string, Point[]>()
  for (const p of all.values()) {
    if (p.type === 'goal') continue
    if (!all.has(p.parent)) p.parent = 'g1'
    if (!children.has(p.parent)) children.set(p.parent, [])
    children.get(p.parent)!.push(p)
  }
  const placed = new Set<string>(),
    list: Point[] = []
  function walk(node: Point, depth: number) {
    if (placed.has(node.id)) return
    placed.add(node.id)
    node.level = depth
    list.push(node)
    for (const child of children.get(node.id) || []) walk(child, depth + 1)
  }
  walk(all.get('g1')!, 0)
  for (const p of all.values()) if (!placed.has(p.id)) walk(p, 1)
  return { all, children, list }
}
type Tree = ReturnType<typeof points>
function Icon({ node: p }: { node: Point }) {
  const Glyph = kinds[p.type].Icon
  return <Glyph className={color(p)} />
}
function GraphMap({
  tree,
  selected,
  select,
}: {
  tree: Tree
  selected: string
  select: (id: string) => void
}) {
  const stage = useRef<HTMLDivElement>(null)
  const [{ x, y, k }, set] = useState({ x: 20, y: 30, k: 0.83 })
  const moved = useRef(false)
  const [cross, toggle] = useState(false)
  const [dims, dim] = useState({ w: 0, h: 0 })
  const [full, expand] = useState(false)
  const [unfold, toggleNode] = useState<string[]>([])
  const { coords, branch, folded } = useMemo(() => {
    // Pack leaves once, then center each parent between its first and last child.
    // Large trees start folded at the first useful level. Expanding reveals real nodes.
    const map = new Map<string, { x: number; y: number }>()
    const folded = new Set<string>(),
      branch: Point[] = []
    let y = 0
    const path = new Set<string>()
    let at = tree.all.get(selected)
    while (at && at.id !== 'g1' && !path.has(at.parent)) {
      path.add(at.parent)
      at = tree.all.get(at.parent)
    }
    function place(p: Point) {
      const c = { x: p.level * 228, y: 0 }
      map.set(p.id, c)
      branch.push(p)
      const kids = (tree.children.get(p.id) ?? []).filter((k) => k.level === p.level + 1)
      const show = full || tree.list.length < 11 || p.level === 0 || unfold.includes(p.id) || path.has(p.id)
      if (show && kids.length) {
        for (const child of kids) place(child)
        c.y = (map.get(kids[0].id)!.y + map.get(kids.at(-1)!.id)!.y) / 2
      } else {
        if (kids.length) folded.add(p.id)
        c.y = y
        y += 87
      }
    }
    place(tree.all.get('g1')!)
    return { coords: map, branch, folded }
  }, [tree, selected, unfold, full])
  const w = Math.max(...[...coords.values()].map((c) => c.x)) + 210,
    h = Math.max(...[...coords.values()].map((c) => c.y)) + 69
  useLayoutEffect(() => {
    const ro = new ResizeObserver(([e]) => dim({ w: e.contentRect.width, h: e.contentRect.height }))
    ro.observe(stage.current!)
    return () => ro.disconnect()
  }, [])
  const fit = () => {
    const a = Math.max(0.03, Math.min(1, (dims.w - 36) / w, (dims.h - 114) / h))
    set({ x: (dims.w - w * a) / 2, y: (dims.h - h * a) / 2 - 4, k: a })
  }
  function center(id: string) {
    const c = coords.get(id)
    if (!c) return
    const a = Math.max(0.8, k)
    set({ x: dims.w / 2 - (c.x + 97) * a, y: dims.h / 2 - (c.y + 34) * a, k: a })
  }
  useLayoutEffect(() => {
    if (dims.w && dims.h) {
      if (selected) center(selected)
      else if (!moved.current) fit()
    }
  }, [dims, selected, branch.length, full, unfold])
  function zoom(mult: number, px = dims.w / 2, py = dims.h / 2) {
    moved.current = true
    set((t) => {
      const a = Math.min(2, Math.max(0.05, t.k * mult))
      return { x: px - ((px - t.x) * a) / t.k, y: py - ((py - t.y) * a) / t.k, k: a }
    })
  }
  const drag = useRef<{ id: number; x: number; y: number; ox: number; oy: number } | null>(null)
  const line = (a: string, b: string, alt = false) => {
    if (!coords.has(a) || !coords.has(b) || a === b) return
    const from = coords.get(a)!,
      to = coords.get(b)!,
      p = from.x + 194,
      q = to.x
    const width = (q - p) / 2
    return (
      <path
        key={a + '-' + b + (alt ? 'x' : '')}
        className={(alt ? 'cross ' : '') + (a === selected || b === selected ? 'highlight' : '')}
        d={`M${p},${from.y + 34} C${p + width},${from.y + 34} ${q - width},${to.y + 34} ${q},${to.y + 34}`}
      />
    )
  }
  return (
    <div
      className="map"
      ref={stage}
      style={{
        backgroundPosition: x + 'px ' + y + 'px',
        backgroundSize: Math.max(10, 22 * k) + 'px ' + Math.max(10, 22 * k) + 'px',
      }}
      onPointerDown={(e) => {
        if ((e.target as Element).closest('button')) return
        e.currentTarget.setPointerCapture(e.pointerId)
        drag.current = { id: e.pointerId, x: e.clientX, y: e.clientY, ox: x, oy: y }
      }}
      onPointerMove={(e) => {
        const p = drag.current
        if (p && p.id === e.pointerId) {
          moved.current = true
          set({ x: p.ox + e.clientX - p.x, y: p.oy + e.clientY - p.y, k })
        }
      }}
      onPointerUp={() => (drag.current = null)}
      onPointerCancel={() => (drag.current = null)}
      onWheel={(e) => {
        const r = e.currentTarget.getBoundingClientRect()
        zoom(Math.exp(-e.deltaY * 0.002), e.clientX - r.left, e.clientY - r.top)
      }}
    >
      <div className="map-surface" style={{ transform: `translate(${x}px,${y}px) scale(${k})` }}>
        <svg width={w} height={h}>
          {branch.map((p) => line(p.parent, p.id))}
          {branch.flatMap((p) =>
            p.links
              .filter(
                (l) =>
                  (cross || p.id === selected || l === selected) &&
                  l !== p.parent &&
                  tree.all.get(l)?.parent !== p.id,
              )
              .map((l) => line(l, p.id, true)),
          )}
        </svg>
        {branch.map((p) => (
          <React.Fragment key={p.id}>
            <button
              className={'map-node ' + color(p) + (p.id === selected ? ' selected' : '')}
              key={p.id}
              title={p.line}
              style={{ left: coords.get(p.id)!.x, top: coords.get(p.id)!.y }}
              onClick={() => select(p.id)}
            >
              <b>
                <Icon node={p} />
                {p.name}
                <small>{p.id}</small>
              </b>
              <span>{p.line}</span>
            </button>
            {folded.has(p.id) && (
              <button
                title={'Expand ' + p.id}
                className="unfold"
                style={{ left: coords.get(p.id)!.x + 180, top: coords.get(p.id)!.y + 19 }}
                onClick={() => {
                  moved.current = false
                  toggleNode([...unfold, p.id])
                }}
              >
                +{tree.children.get(p.id)?.length}
              </button>
            )}
          </React.Fragment>
        ))}
      </div>
      {tree.list.length >= 11 && (
        <button
          className="map-all small"
          onClick={() => {
            moved.current = false
            select('')
            toggleNode([])
            expand(!full)
          }}
        >
          {full ? 'Collapse branches' : 'Show all ' + tree.list.length}
        </button>
      )}
      <div className="map-controls">
        <button className="icon" title="Zoom out" onClick={() => zoom(0.8)}>
          <Minus />
        </button>
        <button onClick={() => zoom(1 / k)}>{Math.round(k * 100)}%</button>
        <button className="icon" title="Zoom in" onClick={() => zoom(1.25)}>
          <Plus />
        </button>
        <button
          className="icon"
          title="Fit graph"
          onClick={() => {
            moved.current = true
            fit()
          }}
        >
          <Maximize />
        </button>
        <button
          className={'icon ' + (cross ? 'on' : '')}
          title="Toggle dependency edges"
          onClick={() => toggle(!cross)}
        >
          <GitBranch />
        </button>
      </div>
    </div>
  )
}

export function Receipt({ sid, run, id }: { sid: string; run: string; id: string }) {
  const { data: r, error } = useResource<Raw>(evidence(sid, run) + '/receipt?id=' + encodeURIComponent(id))
  if (!r) return error ? <p className="alert">{error}</p> : <Spinner />
  return (
    <div className="receipt">
      <div className="meta-tags">
        <span>{roles[r.tool_scope]}</span>
        <span>
          {r.tool_calls} command{r.tool_calls === 1 ? '' : 's'}
        </span>
        <span>Revision {r.write_revision}</span>
        <span>{r.complete ? 'Complete' : 'Incomplete'}</span>
        <span>Exit {r.exit_code}</span>
        <span>{r.elapsed_s}s</span>
      </div>
      {r.escalation?.reason && (
        <>
          <h4>Escalation</h4>
          <p>{r.escalation.reason}</p>
          <p>{r.escalation.findings}</p>
          {r.escalation.open_questions?.map((q: string, i: number) => (
            <p key={i}>{q}</p>
          ))}
        </>
      )}
      {!!r.inspected_files?.length && (
        <>
          <h4>Inspected files</h4>
          <div className="wrap">{r.inspected_files.join(', ')}</div>
        </>
      )}
      <h4>Worker summary</h4>
      <div className="wrap">{r.summary}</div>
      {r.code_diff && (
        <>
          <h4>
            Code changes <CopyText text={r.code_diff} />
          </h4>
          <Diff text={r.code_diff} />
        </>
      )}
      <h4>
        Tool output <CopyText text={r.tool_receipts} />
      </h4>
      <pre className="raw">{r.tool_receipts || 'No tool results.'}</pre>
    </div>
  )
}
export function Diff({ text }: { text: string }) {
  return (
    <pre className="raw diff">
      {text.split('\n').map((l, i) => (
        <span
          key={i}
          className={l.startsWith('+') ? 'ins' : l.startsWith('-') ? 'del' : l.startsWith('@@') ? 'line' : ''}
        >
          {l + '\n'}
        </span>
      ))}
    </pre>
  )
}
function Inspector({
  p,
  run,
  sid,
  tree,
  select,
  live,
}: {
  p: Point
  run: Run
  sid: string
  tree: Tree
  select: (key: string) => void
  live: boolean
}) {
  const { notify, refresh, open, show } = useWorkspace()
  const [adding, add] = useState(false),
    [constraint, set] = useState('')
  const children = tree.children.get(p.id) || [],
    worker = run.workers?.find((w) => w.action === (p.type === 'receipt' ? p.raw.action_id : p.id))
  const steer = async (data: Steer) => {
    try {
      await request(base(sid) + '/steer', { ...data, run: run.id })
      add(false)
      set('')
      notify('Queued for the next planner turn.')
      await refresh()
    } catch (e) {
      notify(errorText(e))
    }
  }
  return (
    <section className="inspector scroll">
      <div className="inspector-title">
        <Icon node={p} />
        <strong>{p.name}</strong>
        <code>{p.id}</code>
        <span className={'badge ' + color(p)}>{human(p.state)}</span>
        <span className="grow" />
        <button className="icon" onClick={() => select('')} title="Close inspector">
          <X />
        </button>
      </div>
      <p className="wrap">{p.line}</p>
      {[
        'instruction',
        'why',
        'falsifier',
        'evidence_criteria',
        'expected_observation',
        'spec_basis',
        'side_a',
        'side_b',
        'resolution',
        'confidence',
        'pointers',
      ].map((key) => {
        const val = p.raw[key]
        return (
          val !== undefined &&
          String(val) && (
            <div key={key}>
              <h4>{human(key)}</h4>
              <div className="wrap">{Array.isArray(val) ? val.join('\n') : String(val)}</div>
            </div>
          )
        )
      })}
      <div className="links">
        {p.type !== 'goal' && <button onClick={() => select(p.parent)}>↑ {p.parent}</button>}
        {unique([...p.links, ...children.map((c) => c.id)]).map(
          (id) =>
            tree.all.get(id) && (
              <button key={id} title={tree.all.get(id)?.line} onClick={() => select(id)}>
                <Icon node={tree.all.get(id)!} />
                {id}
              </button>
            ),
        )}
        {worker && (
          <button
            onClick={() =>
              open(
                makeTab(sid, 'trace', {
                  run: run.id,
                  worker: worker.n,
                  target: run.id + '-' + worker.n,
                  label: worker.model,
                }),
                'right',
              )
            }
          >
            <TerminalSquare />
            Worker trace
            <ArrowUpRight />
          </button>
        )}
      </div>
      {live && run.state === 'running' && !run.outcome && p.type !== 'receipt' && (
        <div className="steering">
          <button className="small" onClick={() => add(!adding)}>
            <Plus />
            Add constraint
          </button>
          {['facts', 'hypothesis'].includes(p.type) && p.state !== 'falsified' && (
            <button
              className="small"
              onClick={() =>
                show({
                  kind: 'confirm',
                  sid,
                  title: 'Challenge this claim?',
                  message: 'The next planner turn will mark ' + p.id + ' as falsified.',
                  label: 'Challenge',
                  confirm: () => steer({ op: 'challenge_fact', id: p.id }),
                })
              }
            >
              Challenge
            </button>
          )}
          {p.type === 'conflicts' && p.raw.kind !== 'advisory' && (
            <button
              className="small"
              onClick={() =>
                show({
                  kind: 'confirm',
                  sid,
                  title: 'Mark advisory?',
                  message: 'This conflict will no longer block completion.',
                  label: 'Mark advisory',
                  confirm: () => steer({ op: 'mark_conflict_advisory', id: p.id }),
                })
              }
            >
              Mark advisory
            </button>
          )}
          {adding && (
            <form
              onSubmit={(e) => {
                e.preventDefault()
                steer({ op: 'add_condition', text: constraint, parent_id: p.id })
              }}
            >
              <textarea
                autoFocus
                value={constraint}
                onChange={(e) => set(e.target.value)}
                placeholder="Describe the constraint…"
              />
              <button className="primary" disabled={!constraint.trim()}>
                Queue constraint
              </button>
            </form>
          )}
        </div>
      )}
      {p.type === 'receipt' && <Receipt sid={sid} run={run.id} id={p.id} />}
      <details>
        <summary>Node data</summary>
        <pre className="raw">{JSON.stringify(p.raw, null, 2)}</pre>
      </details>
    </section>
  )
}

export function RunPicker({
  runs,
  current,
  change,
}: {
  runs: Run[]
  current: Run
  change: (key: string) => void
}) {
  return runs.length > 1 ? (
    <select
      className="run-picker"
      value={current.id}
      aria-label="Choose run"
      onChange={(e) => change(e.target.value)}
    >
      {[...runs].reverse().map((r, i) => (
        <option key={r.id} value={r.id}>
          Run {runs.length - i} · {r.text.slice(0, 64)}
        </option>
      ))}
    </select>
  ) : null
}

function Graph({ tab }: { tab: GraphView }) {
  const { details, graph } = useWorkspace(),
    sid = tab.sid
  const runs = details[sid]?.runs.filter((x) => x.graph) ?? []
  const [turn, setTurn] = useState('live'),
    [mode, setMode] = useState(tab.node ? 'Tree' : 'Map')
  const [selected, set] = useState(tab.node ?? ''),
    [q, filter] = useState(''),
    [hidden, hide] = useState<string[]>([])
  const run = runs.find((x) => x.id === tab.run) ?? runs.at(-1)
  const { data, error } = useResource<GraphData>(
    run ? evidence(sid, run.id) + '/graph?turn=' + turn : '',
    run?.graph,
  )
  const tree = useMemo(() => (data ? points(data.graph) : null), [data])
  useEffect(() => {
    setTurn('live')
    set(tab.node || '')
    if (tab.node) setMode('Tree')
  }, [tab.run, tab.node])
  useEffect(() => {
    setTurn('live')
    hide([])
    filter('')
    set(tab.node || '')
  }, [run?.id])
  if (!run)
    return (
      <Empty title="No graph yet" icon={<Network />}>
        Send a task in chat to see goals, actions and verification as they happen.
      </Empty>
    )
  if (!tree || !data) return <div className="center">{error || <Spinner />}</div>
  const current = tree.all.get(selected),
    g = data.graph
  const passing = Object.values(g.conditions || {}).filter((x: any) => x.status === 'satisfied').length
  const nodes = tree.list.filter((p) =>
    q ? (p.id + p.line + p.name + p.state).toLowerCase().includes(q.toLowerCase()) : true,
  )
  const collapsed = new Set<string>()
  const queued = run.steers.length - (g.steer_log?.length ?? 0)
  return (
    <div className="insight">
      <RunPicker runs={runs} current={run} change={(id) => graph(sid, id, undefined, true)} />
      <div className="viewhead">
        <div className="seg">
          {['Tree', 'Map', 'Timeline'].map((label, i) => (
            <button key={label} className={mode === label ? 'active' : ''} onClick={() => setMode(label)}>
              {i === 0 ? <ListTree /> : i === 1 ? <Network /> : <History />}
              {label}
            </button>
          ))}
        </div>
        <select
          aria-label="Graph turn"
          value={turn}
          onChange={(e) => {
            setTurn(e.target.value)
            set('')
          }}
        >
          <option value="live">
            {run.state === 'running' ? 'Live' : 'Latest'} · {run.steps?.length ?? 0}
          </option>
          {data.turns.map((t) => (
            <option key={t} value={t}>
              {t === 0 ? 'Initial handoff' : 'Turn ' + t}
            </option>
          ))}
        </select>
      </div>
      <div className="stats">
        <span className={g.goal_status === 'verified' ? 'mint' : ''}>
          <ShieldCheck />
          {passing}/{Object.keys(g.conditions || {}).length} satisfied
        </span>
        <span>{tree.list.length} nodes</span>
        <span>Rev {g.latest_write_revision}</span>
        {turn === 'live' && queued > 0 && (
          <span className="warning">
            {queued} {run.state === 'running' ? 'queued' : 'not applied'}
          </span>
        )}
      </div>
      {mode === 'Tree' ? (
        <>
          <label className="searchbox node-search">
            <Search />
            <input value={q} placeholder="Find a node or status" onChange={(e) => filter(e.target.value)} />
          </label>
          <div className="node-list scroll">
            {nodes.map((p) => {
              if (!q && p.id !== 'g1' && (collapsed.has(p.parent) || hidden.includes(p.parent))) {
                collapsed.add(p.id)
                return null
              }
              return (
                <div
                  className={'treerow ' + (current?.id === p.id ? 'picked' : '')}
                  key={p.id}
                  style={{ paddingLeft: 12 + (!q ? Math.min(6, p.level) * 16 : 0) }}
                >
                  {!q && tree.children.get(p.id)?.length ? (
                    <button
                      className="icon fold"
                      title="Toggle branch"
                      onClick={() =>
                        hide(hidden.includes(p.id) ? hidden.filter((x) => x !== p.id) : [...hidden, p.id])
                      }
                    >
                      {hidden.includes(p.id) ? <ChevronRight /> : <ChevronDown />}
                    </button>
                  ) : (
                    <i />
                  )}
                  <button className="point" onClick={() => set(p.id)}>
                    <Icon node={p} />
                    <div>
                      <b>
                        {p.name} <code>{p.id}</code>
                        <span className={color(p)}>{human(p.state)}</span>
                      </b>
                      <span>{p.line}</span>
                    </div>
                  </button>
                </div>
              )
            })}
            {!nodes.length && <p className="muted pad">No matching nodes.</p>}
          </div>
        </>
      ) : mode === 'Map' ? (
        <GraphMap tree={tree} selected={selected} select={set} />
      ) : (
        <div className="timeline scroll">
          {data.events.map((evt, i) => (
            <details key={i}>
              <summary>
                Turn {evt.turn} · {human(evt.kind.toLowerCase())}
              </summary>
              <p>{evt.payload?.rationale}</p>
              <pre className="raw">{JSON.stringify(evt.payload, null, 2)}</pre>
            </details>
          ))}
          {data.telemetry?.mechanism_fidelity && (
            <details>
              <summary>Run diagnostics</summary>
              <pre className="raw">{JSON.stringify(data.telemetry.mechanism_fidelity, null, 2)}</pre>
            </details>
          )}
          {g.health_signals?.stall_signals?.map((x: Raw, i: number) => (
            <p key={i} className="alert">
              {x.detail}
            </p>
          ))}
        </div>
      )}
      {current && (
        <Inspector
          key={current.id}
          p={current}
          tree={tree}
          run={run}
          sid={sid}
          select={set}
          live={turn === 'live'}
        />
      )}
    </div>
  )
}

export function GraphChat({ session, children }: { session: Session; children: React.ReactNode }) {
  const { graph, graphs, details } = useWorkspace()
  const [large, maximize] = useState(false),
    [width, resize] = useState(440)
  const host = useRef<HTMLDivElement>(null),
    view = graphs[session.id]
  const recent = details[session.id]?.runs.at(-1)
  useEffect(() => {
    if (!recent?.graph || recent.route !== 'harness') return
    const key = 'openedGraph.' + session.id
    if (saved(key, '') === recent.id) return
    save(key, recent.id)
    graph(session.id, recent.id, undefined, true)
  }, [recent?.id, recent?.route, !!recent?.graph])
  useEffect(() => {
    if (!view) maximize(false)
  }, [view])
  return (
    <div
      ref={host}
      className={'conversation ' + (view ? 'with-graph ' : '') + (large && view ? 'maximized' : '')}
    >
      <div className="chat-space">{children}</div>
      {view && (
        <>
          <div
            className="graph-sash"
            role="separator"
            aria-label="Resize graph"
            aria-orientation="vertical"
            tabIndex={0}
            onPointerDown={(e) => {
              e.currentTarget.setPointerCapture(e.pointerId)
              e.preventDefault()
            }}
            onPointerMove={(e) => {
              if (e.currentTarget.hasPointerCapture(e.pointerId))
                resize(Math.max(315, Math.min(760, host.current!.getBoundingClientRect().right - e.clientX)))
            }}
            onDoubleClick={() => resize(440)}
            onKeyDown={(e) => {
              if (e.key === 'ArrowLeft') resize(Math.min(width + 15, 760))
              if (e.key === 'ArrowRight') resize(Math.max(width - 15, 315))
            }}
          />
          <aside
            className="chat-graph"
            aria-label="Reasoning graph"
            style={{ '--graph-width': width + 'px' } as React.CSSProperties}
          >
            <header>
              <Network />
              <b>Reasoning graph</b>
              <span className="grow" />
              <button
                className="icon"
                title={large ? 'Show conversation' : 'Expand graph'}
                aria-label={large ? 'Show conversation' : 'Expand graph'}
                onClick={() => maximize(!large)}
              >
                {large ? <Minimize2 /> : <Maximize2 />}
              </button>
              <button
                className="icon"
                title="Close graph"
                aria-label="Close graph"
                onClick={() => graph(session.id)}
              >
                <X />
              </button>
            </header>
            <Graph tab={view} />
          </aside>
        </>
      )}
    </div>
  )
}
