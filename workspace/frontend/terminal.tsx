import { useEffect, useRef, useState } from 'react'
import { protectedUrl } from './auth'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { Square } from 'lucide-react'
import { base, Tab, names, useWorkspace, errorText, request } from './data'
export default function NativeTerminal({ tab }: { tab: Tab }) {
  const { sessions, notify, refresh, show, close } = useWorkspace()
  const term = sessions.find((s) => s.id === tab.sid)?.terminals?.find((t) => t.id === tab.target)
  const container = useRef<HTMLDivElement>(null)
  const [status, set] = useState('Connecting')
  const write = useRef<(s: string) => void>(() => {})
  useEffect(() => {
    if (!container.current || !term) return
    const el = container.current
    const x = new Terminal({
      fontFamily: '"Plex Mono", monospace',
      fontSize: 13,
      lineHeight: 1.22,
      cursorBlink: true,
      scrollback: 15000,
      theme: {
        background: '#101314',
        foreground: '#e6e9e8',
        cursor: '#96e4c1',
        selectionBackground: '#42775c',
      },
      allowProposedApi: false,
    })
    const fit = new FitAddon()
    x.loadAddon(fit)
    x.open(el)
    let ws: WebSocket,
      live = true,
      timer: number,
      ended = false
    const send = (text: string) => {
      if (ws?.readyState === 1) ws.send(new TextEncoder().encode(text))
    }
    write.current = send
    x.onData(send)
    const resize = () => {
      if (el.clientWidth > 30 && el.clientHeight > 30) {
        fit.fit()
        if (ws?.readyState === 1) ws.send(JSON.stringify({ cols: x.cols, rows: x.rows }))
      }
    }
    const ro = new ResizeObserver(resize)
    ro.observe(el)
    const connect = () => {
      ws = new WebSocket('wss://' + location.host + protectedUrl(base(tab.sid) + '/term/' + tab.target))
      ws.binaryType = 'arraybuffer'
      ws.onopen = () => {
        if (!live) return
        x.reset()
        set('Live')
        resize()
        x.focus()
      }
      ws.onmessage = (e) => {
        if (!live) return
        if (typeof e.data === 'string') {
          set('Exited · ' + JSON.parse(e.data).exit)
          ended = true
        } else x.write(new Uint8Array(e.data))
      }
      ws.onclose = () => {
        if (live && !ended) {
          set('Reconnecting')
          timer = window.setTimeout(connect, 1800)
        }
      }
    }
    connect()
    return () => {
      live = false
      clearTimeout(timer)
      ws.close()
      ro.disconnect()
      x.dispose()
    }
  }, [term?.id])
  async function stop() {
    try {
      await request(base(tab.sid) + '/end', { id: tab.target })
      close(tab.key)
      await refresh()
    } catch (e) {
      notify(errorText(e))
    }
  }
  if (!term) return <div className="center">This terminal has ended.</div>
  return (
    <div className="native-terminal">
      <div className="panel-title">
        <span className="dot" />
        {term.backend === 'shell' ? 'Bash' : names[term.backend]} · {status}
        <small>{term.readonly ? 'Read-only' : 'Writable'}</small>
        <span className="grow" />
        <button
          className="small"
          onClick={() =>
            term.exit === null
              ? show({
                  kind: 'confirm',
                  sid: tab.sid,
                  title: 'End this terminal?',
                  message: 'The process will stop. Close the tab to keep it running.',
                  confirm: stop,
                  label: 'End terminal',
                })
              : stop()
          }
        >
          <Square />
          End
        </button>
      </div>
      <div className="xterm-host" ref={container} />
      <div className="termkeys">
        {Object.entries({
          Esc: '\x1b',
          Tab: '\t',
          'Ctrl C': '\x03',
          '↑': '\x1b[A',
          '↓': '\x1b[B',
          '←': '\x1b[D',
          '→': '\x1b[C',
          Enter: '\r',
        }).map(([k, v]) => (
          <button key={k} onPointerDown={(e) => e.preventDefault()} onClick={() => write.current(v)}>
            {k}
          </button>
        ))}
      </div>
    </div>
  )
}
