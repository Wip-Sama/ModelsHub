import { Copy, Download, Pause, Play, Search, Terminal } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { JobStatus } from '../types'

interface Props {
  jobId: string
  status: JobStatus
  title: string
  logs: string[]
  maxHeight?: string
  onStreamEnd?: () => void
}

const MAX_LINES = 2000

export function LogViewer({
  jobId,
  status,
  title,
  logs,
  maxHeight = '220px',
  onStreamEnd,
}: Props) {
  const [liveLines, setLiveLines] = useState<string[]>(logs)
  const [autoScroll, setAutoScroll] = useState(true)
  const [search, setSearch] = useState('')
  const [streamState, setStreamState] = useState<'idle' | 'live' | 'ended' | 'reconnecting'>('idle')
  const [copied, setCopied] = useState(false)
  const preRef = useRef<HTMLPreElement | null>(null)

  const isActive = status === 'queued' || status === 'running' || status === 'submitted_to_kaggle'

  useEffect(() => {
    if (!isActive) {
      setLiveLines(logs)
      setStreamState('ended')
    }
  }, [isActive, logs])

  useEffect(() => {
    if (!isActive || !jobId) return
    setLiveLines([])
    setStreamState('live')

    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/logs/stream`, {
      withCredentials: true,
    })

    es.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data) as { line?: string }
        if (typeof parsed.line === 'string') {
          setLiveLines((prev) => {
            const next = [...prev, parsed.line as string]
            return next.length > MAX_LINES ? next.slice(next.length - MAX_LINES) : next
          })
          setStreamState('live')
        }
      } catch {
        // ignore malformed chunk
      }
    }

    es.addEventListener('end', () => {
      setStreamState('ended')
      es.close()
      onStreamEnd?.()
    })

    es.onerror = () => {
      setStreamState('reconnecting')
    }

    return () => {
      es.close()
    }
  }, [isActive, jobId, onStreamEnd])

  const filteredLines = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return liveLines
    return liveLines.filter((line) => line.toLowerCase().includes(q))
  }, [liveLines, search])

  useEffect(() => {
    if (autoScroll && preRef.current) {
      preRef.current.scrollTop = preRef.current.scrollHeight
    }
  }, [filteredLines, autoScroll])

  const handleDownload = () => {
    const blob = new Blob([liveLines.join('\n')], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${jobId}.log`
    a.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="overflow-hidden rounded-lg border border-slate-800 bg-slate-950">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-1.5 text-[11px] font-medium text-slate-400">
        <div className="flex items-center gap-2">
          <Terminal className="h-3.5 w-3.5 text-emerald-400" />
          <span className="truncate">{title}</span>
          {streamState === 'live' && (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-300">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-400" /> LIVE
            </span>
          )}
          {streamState === 'reconnecting' && (
            <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-300">
              reconnecting
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1.5 left-2 h-3 w-3 text-slate-500" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter logs..."
              className="w-36 rounded border border-slate-800 bg-slate-900 py-0.5 pr-2 pl-6 text-[11px] text-slate-200 outline-none focus:border-emerald-500"
            />
          </div>
          <button
            title={autoScroll ? 'Pause auto-scroll' : 'Resume auto-scroll'}
            onClick={() => setAutoScroll((v) => !v)}
            className="rounded border border-slate-800 bg-slate-900 p-1 text-slate-300 hover:border-slate-700"
          >
            {autoScroll ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
          </button>
          <button
            title="Copy logs"
            onClick={() => {
              void navigator.clipboard.writeText(filteredLines.join('\n'))
              setCopied(true)
              setTimeout(() => setCopied(false), 1500)
            }}
            className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-slate-700"
          >
            <Copy className="inline h-3 w-3" /> {copied ? 'Copied' : ''}
          </button>
          <button
            title="Download .log"
            onClick={handleDownload}
            className="rounded border border-slate-800 bg-slate-900 p-1 text-slate-300 hover:border-slate-700"
          >
            <Download className="h-3 w-3" />
          </button>
        </div>
      </div>
      <pre
        ref={preRef}
        style={{ maxHeight }}
        className="mono overflow-y-auto p-3 text-[11px] leading-relaxed text-slate-300"
      >
        {filteredLines.length > 0 ? filteredLines.join('\n') : '(No log lines yet)'}
      </pre>
    </div>
  )
}
