import { useState } from 'react'
import { Check, Copy } from 'lucide-react'
import { useWorkspace } from './data'

export function CopyText({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, set] = useState(false)
  const { notify } = useWorkspace()
  return (
    <button
      className="icon"
      aria-label={label}
      title={label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          set(true)
          setTimeout(() => set(false), 1400)
        } catch {
          notify('Could not access your clipboard.')
        }
      }}
    >
      {done ? <Check /> : <Copy />}
    </button>
  )
}
