import { Box, Copy, ExternalLink, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { hubApi, type MlflowModelsResponse } from '../api/client'

interface Props {
  onToast: (kind: 'success' | 'error' | 'info', title: string, message?: string) => void
}

export function ModelsRegistryPanel({ onToast }: Props) {
  const [data, setData] = useState<MlflowModelsResponse | null>(null)
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setData(await hubApi.listMlflowModels(true, 25))
    } catch (err) {
      onToast('error', 'Failed to query MLflow Registry', err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [onToast])

  useEffect(() => {
    void load()
  }, [load])

  const copyCmd = (cmd: string) => {
    void navigator.clipboard.writeText(cmd)
    onToast('info', 'Copied pull command', cmd)
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/30">
            <Box className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-lg font-semibold text-slate-100">MLflow Model Registry</h2>
            <p className="mono text-[11px] text-slate-400">
              {data?.tracking_uri || 'Configure MLFLOW_TRACKING_URI in .env'}
            </p>
          </div>
        </div>
        <button
          disabled={loading}
          onClick={() => void load()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </button>
      </div>

      {data?.error && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs text-amber-200">
          {data.error}
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
        <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
          Registered Models ({data?.registered_models?.length ?? 0})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
              <tr>
                <th className="px-4 py-2.5">Model Name</th>
                <th className="px-4 py-2.5">Latest Version</th>
                <th className="px-4 py-2.5">Run ID</th>
                <th className="px-4 py-2.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {!data?.registered_models?.length ? (
                <tr>
                  <td colSpan={4} className="px-4 py-5 text-center text-slate-500">
                    No registered models found.
                  </td>
                </tr>
              ) : (
                data.registered_models.map((m) => (
                  <tr key={m.name} className="hover:bg-slate-800/30">
                    <td className="mono px-4 py-2.5 font-semibold text-emerald-300">{m.name}</td>
                    <td className="mono px-4 py-2.5 text-slate-200">v{m.latest_version}</td>
                    <td className="mono px-4 py-2.5 text-[11px] text-slate-400">{m.run_id || '—'}</td>
                    <td className="px-4 py-2.5 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          onClick={() => copyCmd(`modelshub model pull ${m.name}@${m.latest_version}`)}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 hover:border-emerald-500/50"
                        >
                          <Copy className="h-3 w-3" /> Pull Cmd
                        </button>
                        {m.run_url && (
                          <a
                            href={m.run_url}
                            target="_blank"
                            rel="noreferrer"
                            className="rounded border border-slate-700 bg-slate-950 p-1 text-sky-400 hover:text-sky-300"
                          >
                            <ExternalLink className="h-3.5 w-3.5" />
                          </a>
                        )}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
        <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
          Recent MLflow Runs ({data?.runs?.length ?? 0})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
              <tr>
                <th className="px-4 py-2.5">Run Name</th>
                <th className="px-4 py-2.5">Status</th>
                <th className="px-4 py-2.5">Key Metric</th>
                <th className="px-4 py-2.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {!data?.runs?.length ? (
                <tr>
                  <td colSpan={4} className="px-4 py-5 text-center text-slate-500">
                    No recent MLflow runs found.
                  </td>
                </tr>
              ) : (
                data.runs.map((r) => (
                  <tr key={r.run_id} className="hover:bg-slate-800/30">
                    <td className="px-4 py-2.5">
                      <div className="font-medium text-slate-100">{r.run_name || r.run_id.slice(0, 12)}</div>
                      <div className="mono text-[10px] text-slate-500">{r.run_id}</div>
                    </td>
                    <td className="px-4 py-2.5 text-slate-300">{r.status}</td>
                    <td className="mono px-4 py-2.5 text-emerald-300">{r.key_metric || '—'}</td>
                    <td className="px-4 py-2.5 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          onClick={() => copyCmd(`modelshub model pull run:${r.run_id}`)}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 hover:border-emerald-500/50"
                        >
                          <Copy className="h-3 w-3" /> Pull
                        </button>
                        {r.run_url && (
                          <a
                            href={r.run_url}
                            target="_blank"
                            rel="noreferrer"
                            className="rounded border border-slate-700 bg-slate-950 p-1 text-sky-400 hover:text-sky-300"
                          >
                            <ExternalLink className="h-3.5 w-3.5" />
                          </a>
                        )}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
