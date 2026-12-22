import type { JobStatus } from '../types'

const STYLES: Record<JobStatus, string> = {
  queued: 'bg-slate-800 text-slate-300 border-slate-700',
  running: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
  submitted_to_kaggle: 'bg-violet-500/15 text-violet-300 border-violet-500/30',
  completed: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  failed: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  cancelled: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
}

export function StatusBadge({ status }: { status: JobStatus }) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium ${STYLES[status] ?? STYLES.queued}`}
    >
      {status.replace(/_/g, ' ')}
    </span>
  )
}
