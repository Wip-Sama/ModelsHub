import {
  ChevronRight,
  Copy,
  Database,
  Download,
  File,
  Folder,
  HardDrive,
  Layers,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import {
  hubApi,
  type DatasetDetail,
  type DatasetSummary,
  type StorageEntry,
} from '../api/client'
import type { StoragePack } from '../types'

interface Props {
  isAdmin: boolean
  packs: StoragePack[]
  onToast: (kind: 'success' | 'error' | 'info', title: string, message?: string) => void
}

type SubTab = 'packs' | 'datasets' | 'explorer'

export function StorageBrowserPanel({ isAdmin, packs, onToast }: Props) {
  const [tab, setTab] = useState<SubTab>('packs')
  const [datasets, setDatasets] = useState<DatasetSummary[]>([])
  const [selectedDs, setSelectedDs] = useState<DatasetDetail | null>(null)
  const [currentDir, setCurrentDir] = useState('')
  const [entries, setEntries] = useState<StorageEntry[]>([])
  const [loading, setLoading] = useState(false)

  const loadDatasets = useCallback(async () => {
    setLoading(true)
    try {
      const res = await hubApi.listDatasets()
      setDatasets(res.datasets ?? [])
    } catch (err) {
      onToast('error', 'Failed to list datasets', err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [onToast])

  const loadDir = useCallback(
    async (dirPath: string) => {
      setLoading(true)
      try {
        const res = await hubApi.listStorageEntries(dirPath)
        setCurrentDir(res.dir)
        setEntries(res.entries ?? [])
      } catch (err) {
        onToast('error', 'Failed to list storage directory', err instanceof Error ? err.message : String(err))
      } finally {
        setLoading(false)
      }
    },
    [onToast],
  )

  useEffect(() => {
    if (tab === 'datasets') void loadDatasets()
    if (tab === 'explorer') void loadDir(currentDir)
  }, [tab, loadDatasets, loadDir, currentDir])

  const openDataset = async (name: string) => {
    setLoading(true)
    try {
      setSelectedDs(await hubApi.getDataset(name))
    } catch (err) {
      onToast('error', `Failed to load dataset ${name}`, err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }

  const handleDeleteEntry = async (entry: StorageEntry) => {
    const fullPath = currentDir ? `${currentDir}/${entry.name}` : entry.name
    try {
      await hubApi.deleteStoragePath(fullPath, entry.is_dir)
      onToast('success', 'Deleted from storage', fullPath)
      await loadDir(currentDir)
    } catch (err) {
      onToast('error', 'Delete failed', err instanceof Error ? err.message : String(err))
    }
  }

  const breadcrumbs = currentDir ? currentDir.split('/') : []

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <button
            onClick={() => setTab('packs')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
              tab === 'packs'
                ? 'bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/40'
                : 'bg-slate-900 text-slate-400 hover:text-slate-200'
            }`}
          >
            <Database className="h-3.5 w-3.5" /> Packs &amp; Splits ({packs.length})
          </button>
          <button
            onClick={() => setTab('datasets')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
              tab === 'datasets'
                ? 'bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/40'
                : 'bg-slate-900 text-slate-400 hover:text-slate-200'
            }`}
          >
            <Layers className="h-3.5 w-3.5" /> Layered Datasets ({datasets.length})
          </button>
          <button
            onClick={() => setTab('explorer')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
              tab === 'explorer'
                ? 'bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/40'
                : 'bg-slate-900 text-slate-400 hover:text-slate-200'
            }`}
          >
            <HardDrive className="h-3.5 w-3.5" /> Storage Explorer
          </button>
        </div>

        {tab !== 'packs' && (
          <button
            disabled={loading}
            onClick={() => (tab === 'datasets' ? void loadDatasets() : void loadDir(currentDir))}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
          </button>
        )}
      </div>

      {tab === 'packs' && (
        packs.length === 0 ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 text-xs text-slate-400">
            No packs registered yet. Publish one with{' '}
            <code className="mono text-emerald-300">modelshub pack publish &lt;name&gt; -v v1 &lt;path&gt;</code>.
          </div>
        ) : (
          <div className="grid gap-3 md:grid-cols-2">
            {packs.map((p) => (
              <div key={p.id} className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                <div className="flex items-center justify-between">
                  <span className="mono text-sm font-semibold text-emerald-300">
                    {p.name}@{p.version}
                  </span>
                  <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                    {p.kind}
                  </span>
                </div>
                <p className="mt-1.5 text-xs text-slate-400">{p.note || '—'}</p>
                <p className="mono mt-2 truncate text-[10px] text-sky-300">{p.public_url || p.id}</p>
                <p className="mono mt-1 text-[10px] text-slate-500">
                  sha256: {p.sha256.slice(0, 16) || '—'} · {p.size_mb.toFixed(1)} MB
                </p>
              </div>
            ))}
          </div>
        )
      )}

      {tab === 'datasets' && (
        <div className="grid gap-4 lg:grid-cols-12">
          <div className="space-y-2 lg:col-span-4">
            {datasets.length === 0 ? (
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs text-slate-400">
                No layered datasets found. Initialize one with{' '}
                <code className="mono text-emerald-300">modelshub dataset init &lt;name&gt; &lt;dir&gt;</code>.
              </div>
            ) : (
              datasets.map((ds) => (
                <button
                  key={ds.name}
                  onClick={() => void openDataset(ds.name)}
                  className={`w-full rounded-xl border p-3.5 text-left transition ${
                    selectedDs?.dataset === ds.name
                      ? 'border-emerald-500/50 bg-slate-800/70'
                      : 'border-slate-800 bg-slate-900/60 hover:bg-slate-800/40'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="mono text-sm font-semibold text-slate-100">{ds.name}</span>
                    <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                      {ds.latest}
                    </span>
                  </div>
                  <p className="mt-1 text-[11px] text-slate-400">
                    {ds.version_count} version(s) · {ds.batch_count} batch(es) ·{' '}
                    {(ds.total_size_bytes / (1024 * 1024)).toFixed(1)} MB
                  </p>
                </button>
              ))
            )}
          </div>

          <div className="lg:col-span-8">
            {selectedDs ? (
              <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="mono text-sm font-semibold text-emerald-300">
                      {selectedDs.dataset}@{selectedDs.latest}
                    </h3>
                    <p className="text-[11px] text-slate-400">
                      Layered-batch manifest versions and SSD cache status
                    </p>
                  </div>
                  <button
                    onClick={() => {
                      const cmd = `modelshub submit -c configs/train.yaml --dataset ${selectedDs.dataset}@${selectedDs.latest}`
                      void navigator.clipboard.writeText(cmd)
                      onToast('info', 'Copied CLI submit snippet', cmd)
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200 hover:border-emerald-500/50"
                  >
                    <Copy className="h-3 w-3" /> Copy Submit Cmd
                  </button>
                </div>

                <div className="overflow-x-auto rounded-lg border border-slate-800">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
                      <tr>
                        <th className="px-3 py-2">Version</th>
                        <th className="px-3 py-2">Batches</th>
                        <th className="px-3 py-2">Note</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {Object.entries(selectedDs.versions).map(([ver, info]) => (
                        <tr key={ver}>
                          <td className="mono px-3 py-2 font-semibold text-cyan-300">{ver}</td>
                          <td className="mono px-3 py-2 text-[11px] text-slate-300">
                            {info.batches.join(', ')}
                          </td>
                          <td className="px-3 py-2 text-slate-400">{info.note || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="overflow-x-auto rounded-lg border border-slate-800">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
                      <tr>
                        <th className="px-3 py-2">Batch</th>
                        <th className="px-3 py-2 text-right">Size (MB)</th>
                        <th className="px-3 py-2">SHA-256</th>
                        <th className="px-3 py-2">SSD Cache</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {Object.entries(selectedDs.batches).map(([bName, meta]) => (
                        <tr key={bName}>
                          <td className="mono px-3 py-2 text-slate-200">{bName}</td>
                          <td className="mono px-3 py-2 text-right text-slate-300">
                            {(meta.size_bytes / (1024 * 1024)).toFixed(2)}
                          </td>
                          <td className="mono px-3 py-2 text-[11px] text-slate-500">
                            {meta.sha256.slice(0, 16)}
                          </td>
                          <td className="px-3 py-2">
                            {meta.cached_on_ssd ? (
                              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                                warm
                              </span>
                            ) : (
                              <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                                remote
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            ) : (
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center text-xs text-slate-500">
                Select a dataset on the left to inspect its versions and batch archives.
              </div>
            )}
          </div>
        </div>
      )}

      {tab === 'explorer' && (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
          <div className="flex flex-wrap items-center gap-1 border-b border-slate-800 bg-slate-950/70 px-4 py-2.5 text-xs">
            <button onClick={() => setCurrentDir('')} className="mono text-emerald-300 hover:underline">
              root
            </button>
            {breadcrumbs.map((seg, idx) => {
              const target = breadcrumbs.slice(0, idx + 1).join('/')
              return (
                <span key={target} className="inline-flex items-center gap-1">
                  <ChevronRight className="h-3 w-3 text-slate-600" />
                  <button onClick={() => setCurrentDir(target)} className="mono text-slate-300 hover:text-emerald-300">
                    {seg}
                  </button>
                </span>
              )
            })}
          </div>

          <div className="divide-y divide-slate-800/70">
            {entries.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500">Empty directory.</div>
            ) : (
              entries.map((e) => {
                const fullPath = currentDir ? `${currentDir}/${e.name}` : e.name
                return (
                  <div
                    key={fullPath}
                    className="flex items-center justify-between px-4 py-2.5 text-xs hover:bg-slate-800/30"
                  >
                    <button
                      onClick={() => {
                        if (e.is_dir) setCurrentDir(fullPath)
                      }}
                      className="flex min-w-0 items-center gap-2 text-left"
                    >
                      {e.is_dir ? (
                        <Folder className="h-4 w-4 shrink-0 text-amber-400" />
                      ) : (
                        <File className="h-4 w-4 shrink-0 text-sky-400" />
                      )}
                      <span className="mono truncate text-slate-200">{e.name}</span>
                    </button>
                    <div className="flex items-center gap-3">
                      {!e.is_dir && e.size !== null && (
                        <span className="mono text-[11px] text-slate-500">
                          {(e.size / (1024 * 1024)).toFixed(2)} MB
                        </span>
                      )}
                      {!e.is_dir && (
                        <a
                          href={`/api/storage/file/${fullPath}`}
                          download={e.name}
                          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-emerald-300"
                          title="Download file"
                        >
                          <Download className="h-3.5 w-3.5" />
                        </a>
                      )}
                      {isAdmin && (
                        <button
                          onClick={() => void handleDeleteEntry(e)}
                          className="rounded p-1 text-slate-500 hover:bg-rose-500/15 hover:text-rose-300"
                          title="Delete"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>
      )}
    </div>
  )
}
