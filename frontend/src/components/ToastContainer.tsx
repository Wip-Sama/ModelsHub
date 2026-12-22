import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react'

export interface ToastItem {
  id: string
  kind: 'success' | 'error' | 'info'
  title: string
  message?: string
}

export function ToastContainer({
  toasts,
  onDismiss,
}: {
  toasts: ToastItem[]
  onDismiss: (id: string) => void
}) {
  if (toasts.length === 0) return null
  return (
    <div className="fixed right-4 bottom-4 z-50 flex w-80 flex-col gap-2">
      {toasts.map((t) => {
        const Icon = t.kind === 'success' ? CheckCircle2 : t.kind === 'error' ? AlertCircle : Info
        const border =
          t.kind === 'success'
            ? 'border-emerald-500/40 bg-slate-900/95 text-emerald-200'
            : t.kind === 'error'
              ? 'border-rose-500/40 bg-slate-900/95 text-rose-200'
              : 'border-sky-500/40 bg-slate-900/95 text-sky-200'
        return (
          <div key={t.id} className={`flex items-start gap-2.5 rounded-xl border p-3 shadow-xl ${border}`}>
            <Icon className="mt-0.5 h-4 w-4 shrink-0" />
            <div className="min-w-0 flex-1 text-xs">
              <p className="font-semibold text-slate-100">{t.title}</p>
              {t.message && <p className="mt-0.5 break-words text-[11px] opacity-85">{t.message}</p>}
            </div>
            <button onClick={() => onDismiss(t.id)} className="text-slate-400 hover:text-slate-100">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )
      })}
    </div>
  )
}
