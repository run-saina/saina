import React, { useState, useEffect, useRef } from 'react'
import { ArrowLeft, Boxes, Globe, Maximize2, Minimize2, Network, X } from 'lucide-react'
import { useWorkspace, Session, saved, save } from './data'
import { BrowserView } from './browser'
import { Graph } from './graph'
import { Workers, Trace } from './panels'

export function Conversation({ session, children }: { session: Session; children: React.ReactNode }) {
  const { graph, browser, workers, inspectors, details, show } = useWorkspace()
  const [large, maximize] = useState(false),
    [width, resize] = useState(440)
  const host = useRef<HTMLDivElement>(null),
    view = inspectors[session.id]
  const browsing = view?.mode === 'browser'
  const activity = view?.mode === 'workers'
  const trace = activity && view.worker !== undefined && !!view.run
  const name = browsing ? 'browser' : activity ? 'workers' : 'graph'
  const recent = details[session.id]?.runs.at(-1)
  useEffect(() => {
    if (recent?.state !== 'running' || recent.route !== 'single_worker' || !recent.workers?.length) return
    const key = 'openedWorkers.' + session.id
    if (saved(key, '') === recent.id) return
    save(key, recent.id)
    if (!browsing) workers(session.id, recent.id, undefined, true)
  }, [recent?.id, recent?.state, recent?.route, !!recent?.workers?.length])
  useEffect(() => {
    if (!recent?.graph || recent.route !== 'harness') return
    const key = 'openedGraph.' + session.id
    if (saved(key, '') === recent.id) return
    save(key, recent.id)
    if (!browsing) graph(session.id, recent.id, undefined, true)
  }, [recent?.id, recent?.route, !!recent?.graph])
  useEffect(() => {
    const notice = session.browser?.notice
    const key = 'openedBrowser.' + session.id
    if (!session.browser?.open || !notice || saved(key, '') === notice) return
    save(key, notice)
    browser(session.id, true)
  }, [session.id, session.browser?.notice, session.browser?.open])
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
            aria-label={'Resize ' + name}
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
            aria-label={browsing ? 'Browser' : activity ? 'Workers' : 'Reasoning graph'}
            style={{ '--graph-width': width + 'px' } as React.CSSProperties}
          >
            <header>
              {trace ? (
                <button className="icon" aria-label="Back to workers" title="Back to workers"
                  onClick={() => workers(session.id, view.run, undefined, true)}>
                  <ArrowLeft />
                </button>
              ) : browsing ? <Globe /> : activity ? <Boxes /> : <Network />}
              <b>{browsing ? 'Browser' : trace ? 'Worker activity' : activity ? 'Workers' : 'Reasoning graph'}</b>
              <span className="grow" />
              {activity && !trace && (
                <button className="small" onClick={() => show({kind: 'settings', sid: session.id})}>
                  Configure
                </button>
              )}
              <button
                className="icon expand-inspector"
                title={large ? 'Show conversation' : 'Expand ' + name}
                aria-label={large ? 'Show conversation' : 'Expand ' + name}
                onClick={() => maximize(!large)}
              >
                {large ? <Minimize2 /> : <Maximize2 />}
              </button>
              <button
                className="icon"
                title={'Close ' + name}
                aria-label={'Close ' + name}
                onClick={() => browsing ? browser(session.id) : activity ? workers(session.id) : graph(session.id)}
              >
                <X />
              </button>
            </header>
            {browsing ? <BrowserView key={session.id} session={session} /> : trace ? (
              <Trace key={view.run + '-' + view.worker} session={session} runId={view.run!} index={view.worker!} />
            ) : activity ? (
              <Workers session={session} runId={view.run} />
            ) : (
              <Graph tab={view} />
            )}
          </aside>
        </>
      )}
    </div>
  )
}
