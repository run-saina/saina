import { useEffect, useState, type ReactNode } from 'react'
import { ArrowRight, LoaderCircle, Eye, EyeOff, LockKeyhole, LogOut } from 'lucide-react'

const scopeKey = 'saina.access'
export function protectedUrl(path: string) {
  const scope = sessionStorage.getItem(scopeKey)
  if (!scope || !/^[\w-]+$/.test(scope) || !path.startsWith('/api/')) throw Error('Please sign in again.')
  return '/access/' + scope + path
}

export function lock() {
  sessionStorage.removeItem(scopeKey)
  window.dispatchEvent(new Event('saina-lock'))
}

async function post(path: string, body: object = {}) {
  const response = await fetch(path, {
    method: 'POST',
    cache: 'no-store',
    headers: { 'X-Saina': 'workspace', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const data = await response.json()
  if (!response.ok)
    throw Object.assign(Error(data.error || 'Please try again.'), {
      status: response.status,
      wait: Number(response.headers.get('Retry-After')) || 0,
    })
  return data
}

export function SignOut() {
  const [leaving, set] = useState(false)
  return (
    <button
      aria-label="Sign out"
      title="Sign out"
      disabled={leaving}
      onClick={async () => {
        set(true)
        try {
          await post(protectedUrl('/api/logout'))
        } catch {
        } finally {
          lock()
        }
      }}
    >
      <LogOut />
    </button>
  )
}

function SignIn() {
  const [waiting, setWaiting] = useState(false)
  const [visible, reveal] = useState(false)
  const [error, setError] = useState('')
  const [password, setPassword] = useState('')
  async function submit() {
    if (waiting || !password) return
    setWaiting(true)
    setError('')
    try {
      const data = await post('/auth/login', { password })
      sessionStorage.setItem(scopeKey, data.scope)
      location.reload()
    } catch (e: any) {
      if (e.status === 401) setPassword('')
      setError(e.status ? e.message : 'Could not reach the workspace. Please try again.')
      setWaiting(false)
    }
  }
  return (
    <main className="login">
      <div className="login-brand">
        <img src="/mark.svg" width="28" alt="" />
        Saina <span>Harness</span>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <div className="login-emblem">
          <LockKeyhole />
        </div>
        <h1>Sign in to Saina</h1>
        <p>Enter your password to open the workspace.</p>
        <label htmlFor="password">Password</label>
        <div className="password-field">
          <input
            id="password"
            name="password"
            placeholder="Enter password"
            autoFocus
            autoComplete="current-password"
            type={visible ? 'text' : 'password'}
            required
            maxLength={256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <button
            type="button"
            aria-label={visible ? 'Hide password' : 'Show password'}
            onClick={() => reveal(!visible)}
          >
            {visible ? <EyeOff /> : <Eye />}
          </button>
        </div>
        {error && <div role="alert">{error}</div>}
        <button type="submit" className="primary" disabled={waiting || !password}>
          {waiting ? (
            <>
              <LoaderCircle className="spin" />
              Signing in…
            </>
          ) : (
            <>
              Sign in
              <ArrowRight />
            </>
          )}
        </button>
      </form>
    </main>
  )
}

export function AuthGate({ children }: { children: ReactNode }) {
  const [state, set] = useState<'checking' | 'locked' | 'open' | 'offline'>('checking')
  useEffect(() => {
    let alive = true
    const close = () => {
      document.title = 'Sign in · Saina Harness'
      set('locked')
    }
    const check = async () => {
      if (!sessionStorage.getItem(scopeKey)) {
        close()
        return
      }
      try {
        const response = await fetch(protectedUrl('/api/auth'), { cache: 'no-store' })
        if (!alive) return
        if (response.ok) set('open')
        else if (response.status === 401 || response.status === 403) lock()
        else set('offline')
      } catch {
        if (alive) set('offline')
      }
    }
    window.addEventListener('saina-lock', close)
    const restore = (event: PageTransitionEvent) => {
      if (event.persisted) {
        set('checking')
        check()
      }
    }
    window.addEventListener('pageshow', restore)
    check()
    return () => {
      alive = false
      window.removeEventListener('saina-lock', close)
      window.removeEventListener('pageshow', restore)
    }
  }, [])
  if (state === 'checking')
    return (
      <div className="center boot">
        <LoaderCircle className="spin" />
      </div>
    )
  if (state === 'offline')
    return (
      <div className="center boot">
        <button onClick={() => location.reload()}>Reconnect to Saina</button>
      </div>
    )
  return state === 'open' ? children : <SignIn />
}
