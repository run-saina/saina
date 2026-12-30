import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Globe, Hand, Plus, Power, RefreshCw, Play, ShieldCheck, X } from 'lucide-react'
import { protectedUrl } from './auth'
import { base, errorText, request, Session, useWorkspace } from './data'
import { Spinner } from './chat'

type View = { url: string; tabs: string[]; tab: number; manual: boolean; reason: string; waiting: boolean }
type Command = { op: string; [key: string]: unknown }

export function BrowserView({ session }: { session: Session }) {
  const sid = session.id
  const { browser, show, notify, refresh } = useWorkspace()
  const [state, update] = useState<View>()
  const [error, fail] = useState('')
  const [attempt, retry] = useState(0)
  const address = useRef<HTMLInputElement>(null)
  const screen = useRef<HTMLDivElement>(null)
  const pixels = useRef<HTMLImageElement>(null)
  const keyboard = useRef<HTMLTextAreaElement>(null)
  const send = useRef<(cmd: Command) => void>(() => {})
  const manual = !!state?.manual
  const empty = !state || state.url === 'about:blank'
  useEffect(() => {
    const box = screen.current!, img = pixels.current!
    let live = true, frame = '', timer = 0
    const socket = new WebSocket('wss://' + location.host + protectedUrl(base(sid) + '/browser'))
    send.current = (cmd) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(cmd))
    }
    const resize = () => {
      clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (box.clientHeight && box.clientWidth)
          send.current({ op: 'resize', width: box.clientWidth, height: box.clientHeight })
      }, 100)
    }
    const observer = new ResizeObserver(resize)
    observer.observe(box)
    socket.onopen = resize
    socket.onmessage = (ev) => {
      if (!live) return
      if (typeof ev.data === 'string') {
        const data = JSON.parse(ev.data)
        if (data.error) { fail(data.error); return }
        update(data)
        fail('')
        if (address.current && document.activeElement !== address.current)
          address.current.value = data.url === 'about:blank' ? '' : data.url
      } else {
        if (frame) URL.revokeObjectURL(frame)
        img.src = frame = URL.createObjectURL(ev.data)
      }
    }
    socket.onclose = () => {
      if (!live) return
      update(undefined)
      fail((old) => old || 'Browser disconnected.')
    }
    return () => {
      live = false
      observer.disconnect()
      clearTimeout(timer)
      socket.close()
      if (frame) URL.revokeObjectURL(frame)
    }
  }, [sid, attempt])

  function run(op: string, value?: unknown) {
    fail('')
    send.current({ op, value })
  }
  function end(forget = false) {
    show({
      kind: 'confirm', sid, title: forget ? 'Clear shared logins for all chats?' : 'End this browser?',
      message: forget
        ? 'All chats share one browser profile. This closes every chat’s browser tabs, removes cookies and site data, and signs you out of websites across the workspace.'
        : 'This closes only this chat’s browser tabs. All chats keep their shared website logins.',
      label: forget ? 'Clear for all chats' : 'End browser',
      confirm: async () => {
        try {
          await request(base(sid) + (forget ? '/forget-browser' : '/end-browser'), forget ? { scope: 'all-chats' } : {})
          browser(sid)
          await refresh()
        } catch (e) { notify(errorText(e)) }
      },
    })
  }

  const touch = useRef<{ x: number; y: number; moved: boolean } | null>(null)
  function point(e: React.PointerEvent, phase: 'down' | 'move' | 'up') {
    if (!manual || empty) return
    const img = pixels.current!, rect = img.getBoundingClientRect()
    if (!img.naturalWidth) return
    const x = (e.clientX - rect.left) * img.naturalWidth / rect.width
    const y = (e.clientY - rect.top) * img.naturalHeight / rect.height
    if (phase === 'down') {
      e.currentTarget.setPointerCapture(e.pointerId)
      keyboard.current?.focus({ preventScroll: true })
    }
    if (e.pointerType === 'touch') {
      if (phase === 'down') touch.current = { x, y, moved: false }
      const last = touch.current
      if (!last) return
      if (phase === 'move' && Math.hypot(x - last.x, y - last.y) > 3) {
        send.current({ op: 'scroll', x: last.x - x, y: last.y - y })
        touch.current = { x, y, moved: true }
      }
      if (phase !== 'up' || last.moved) return
      send.current({ op: 'mouse', x, y, state: 'down' })
    }
    send.current({ op: 'mouse', x, y, state: phase })
  }

  return (
    <div className="browser-view">
      <div className={'control-bar' + (state?.waiting ? ' waiting' : '')}>
        <span className="dot" />
        <b>{!state ? 'Connecting' : manual ? 'You have control' : 'Saina has control'}</b>
        <span className="grow" />
        {state && <button className="small control" onClick={() => {
          fail('')
          send.current({ op: 'control', manual: !manual })
        }}>
          {manual ? <Play /> : <Hand />}
          {manual ? (state.waiting ? 'Return control' : 'Give control') : 'Take control'}
        </button>}
        <button className="icon" aria-label="Shared website logins"
          title="Website logins are shared across chats. Manage saved data."
          disabled={session.busy} onClick={() => end(true)}><ShieldCheck /></button>
        <button className="icon" aria-label="End browser" title={session.busy ? 'Wait for the task to finish' : 'End browser'}
          disabled={session.busy} onClick={() => end()}><Power /></button>
      </div>
      {state?.waiting && <p className="browser-notice">
        {state.reason || 'Saina is waiting for browser control.'}
      </p>}
      {state && state.tabs.length > 1 && (
        <div className="browser-tabs">
          {state.tabs.map((url, i) => (
            <button key={i} className={state.tab === i + 1 ? 'on' : ''} disabled={!manual}
              title={url} onClick={() => run('tab', i + 1)}>
              <span className="truncate">{url === 'about:blank' ? 'New tab' : url.split('/')[2] || url || 'New tab'}</span>
            </button>
          ))}
          <button className="icon" aria-label="Close browser tab" disabled={!manual} onClick={() => run('close')}><X /></button>
        </div>
      )}
      <form className="browser-nav" onSubmit={(e) => {
        e.preventDefault()
        const input = address.current!
        const text = input.value.trim()
        if (!manual || !text) return
        input.blur()
        run('open', /^https?:\/\//i.test(text) ? text : /^(localhost|127\.0\.0\.1)(:|\/|$)/i.test(text) ? 'http://' + text : 'https://' + text)
      }}>
        <button type="button" className="icon" title="Back" disabled={!manual} onClick={() => run('back')}><ArrowLeft /></button>
        <button type="button" className="icon" title="Forward" disabled={!manual} onClick={() => run('forward')}><ArrowRight /></button>
        <button type="button" className="icon" title="Reload" disabled={!manual} onClick={() => run('reload')}><RefreshCw /></button>
        <input aria-label="Browser address" ref={address} placeholder="Enter a URL" autoComplete="off"
          spellCheck={false} autoCapitalize="off" inputMode="url" readOnly={!manual} onFocus={(e) => e.target.select()}
          onKeyDown={(e) => { if (e.key === 'Escape') { e.currentTarget.value = state?.url || ''; e.currentTarget.blur() } }} />
        <button type="button" className="icon" title="New browser tab" disabled={!manual} onClick={() => run('new')}><Plus /></button>
      </form>
      {error && <div className="alert">{error}
        {!state && <button onClick={() => { fail(''); retry(attempt + 1) }}>Reconnect</button>}
      </div>}
      <div className="browser-screen" ref={screen}
        onPointerDown={(e) => { e.preventDefault(); point(e, 'down') }}
        onPointerMove={(e) => point(e, 'move')} onPointerUp={(e) => point(e, 'up')}
        onPointerCancel={(e) => point(e, 'up')}
        onWheel={(e) => { if (manual) send.current({ op: 'scroll', x: e.deltaX, y: e.deltaY }) }}>
        <img alt="Live browser" ref={pixels} draggable={false} hidden={empty} />
        {empty && <div className="browser-empty">
          {state ? <><Globe /><b>Browser for this chat</b><span>Tabs belong to this chat. Website logins are shared across all chats.</span>
            <span>{manual ? 'Enter a URL above, or give Saina control and ask it to browse.' : 'Ask Saina to open a page in chat.'}</span>
          </> : !error && <Spinner />}
        </div>}
        <textarea ref={keyboard} className="browser-keyboard" aria-label="Type in browser" disabled={!manual}
          autoComplete="off" autoCapitalize="off" spellCheck={false}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || ['Shift', 'Meta', 'Control', 'Alt', 'Unidentified', 'Process', 'Dead'].includes(e.key)) return
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') return
            e.preventDefault()
            if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey)
              send.current({ op: 'text', text: e.key })
            else send.current({ op: 'key', key: (e.ctrlKey || e.metaKey ? 'Control+' : '') +
              (e.shiftKey ? 'Shift+' : '') + (e.altKey ? 'Alt+' : '') + e.key })
          }}
          onInput={(e) => {
            if ((e.nativeEvent as InputEvent).isComposing) return
            if (e.currentTarget.value) send.current({ op: 'text', text: e.currentTarget.value })
            e.currentTarget.value = ''
          }}
        />
      </div>
    </div>
  )
}
