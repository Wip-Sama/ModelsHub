import { Cpu, RefreshCw, Square } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { hubApi, type ComputeQuotaResponse } from '../api/client'

interface Props {
  activeKaggleCount: number
  onToast: (kind: 'success' | 'error' | 'info', title: string, message?: string) => void
}

export function ComputeQuotaBar({ activeKaggleCount, onToast }: Props) {
  const [quota, setQuota] = useState<ComputeQuotaResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [stopping, setStopping] = useState(false)

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      setQuota(await hubApi.getComputeQuota())
    } catch {
      // ignore if user not signed in
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const handleStopAllColab = async () => {
    setStopping(true)
    try {
      const res = await hubApi.colabStopAll()
      onToast(
        res.returncode === 0 ? 'success' : 'error',
        'Colab Stop-All',
        (res.stdout || res.stderr || 'Done').slice(0, 180),
      )
      await refresh()
    } catch (err) {
      onToast('error', 'Colab Stop-All failed', err instanceof Error ? err.message : String(err))
    } finally {
      setStopping(false)
    }
  }

  const colabSummary = (quota?.colab?.stdout || '')
    .split('\n')
    .map((l) => l.trim())
    .find(Boolean)

  return (
    <div className="hidden items-center gap-2 rounded-full border border-slate-800 bg-slate-900/90 px-3 py-1 text-[11px] lg:flex">
      <Cpu className="h-3.5 w-3.5 text-emerald-400" />
      <span className="text-slate-400">
        Kaggle:{' '}
        <span className="mono text-slate-200">
          {quota?.kaggle?.configured ? `${activeKaggleCount}/2 slots` : 'unset'}
        </span>
      </span>
      <span className="text-slate-700">|</span>
      <span className="max-w-44 truncate text-slate-400" title={colabSummary || ''}>
        Colab:{' '}
        <span className="mono text-slate-200">
          {quota?.colab?.configured ? colabSummary || 'ready' : 'unset'}
        </span>
      </span>
      {quota?.colab?.configured && (
        <button
          title="Emergency stop all active Colab sessions"
          disabled={stopping}
          onClick={() => void handleStopAllColab()}
          className="inline-flex items-center gap-0.5 rounded border border-rose-500/40 bg-rose-500/10 px-1.5 py-0.5 text-[10px] text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
        >
          <Square className="h-2.5 w-2.5 fill-current" /> Stop All
        </button>
      )}
      <button
        title="Refresh compute quota"
        disabled={loading}
        onClick={() => void refresh()}
        className="text-slate-500 hover:text-slate-200"
      >
        <RefreshCw className={`h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
      </button>
    </div>
  )
}
