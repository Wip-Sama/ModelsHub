import {
  AlertTriangle,
  ArrowUpDown,
  Box,
  Check,
  Copy,
  Database,
  ExternalLink,
  GitCompare,
  KeyRound,
  Layers,
  Plus,
  RotateCcw,
  Shield,
  Square,
} from 'lucide-react'
import { Fragment, useMemo, useState } from 'react'
import type { ApiUser } from '../api/client'
import type {
  CredentialItem,
  EvalPayload,
  ExperimentRun,
  PatToken,
  StoragePack,
} from '../types'
import { AdminPanel } from '../components/AdminPanel'
import { CredentialsPanel } from '../components/CredentialsPanel'
import { EvalPanelRegistry } from '../components/eval/EvalPanelRegistry'
import { LogViewer } from '../components/LogViewer'
import { LossChart } from '../components/LossChart'
import { ModelsRegistryPanel } from '../components/ModelsRegistryPanel'
import { StatusBadge } from '../components/StatusBadge'
import { StorageBrowserPanel } from '../components/StorageBrowserPanel'

interface Props {
  user: ApiUser | null
  isAdmin: boolean
  currentUserId: string
  mlflowUri: string
  configuredMetrics: string[]
  runs: ExperimentRun[]
  packs: StoragePack[]
  evalPayloads: EvalPayload[]
  credentials: CredentialItem[]
  tokens: PatToken[]
  newlyCreatedToken: string | null
  onDismissNewToken: () => void
  onOpenLaunch: (mode?: 'new' | 'clone' | 'resume', job?: ExperimentRun | null) => void
  onStopRun: (jobId: string) => Promise<void> | void
  onExpandRun: (jobId: string) => Promise<void> | void
  onRefreshRuns: () => Promise<void> | void
  onSaveCredential: (
    provider: CredentialItem['provider'],
    username: string,
    secret: string,
  ) => Promise<void> | void
  onTestCredential: (provider: CredentialItem['provider']) => Promise<void> | void
  onCreateToken: (name: string) => Promise<void> | void
  onRevokeToken: (tokenId: string) => Promise<void> | void
  onToast: (kind: 'success' | 'error' | 'info', title: string, message?: string) => void
  onRefreshUser: () => Promise<void> | void
}

type SectionKey = 'bench' | 'packs' | 'models' | 'creds' | 'admin'

export function WorkbenchLayout({
  user,
  isAdmin,
  currentUserId,
  mlflowUri,
  configuredMetrics,
  runs,
  packs,
  evalPayloads,
  credentials,
  tokens,
  newlyCreatedToken,
  onDismissNewToken,
  onOpenLaunch,
  onStopRun,
  onExpandRun,
  onRefreshRuns,
  onSaveCredential,
  onTestCredential,
  onCreateToken,
  onRevokeToken,
  onToast,
  onRefreshUser,
}: Props) {
  const [section, setSection] = useState<SectionKey>('bench')
  const [familyFilter, setFamilyFilter] = useState<string>('all')
  const [authorFilter, setAuthorFilter] = useState<string>('all')
  const [sortBy, setSortBy] = useState<string>('updated_at')
  const [sortAsc, setSortAsc] = useState(false)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [stoppingId, setStoppingId] = useState<string | null>(null)
  const [comparedIds, setComparedIds] = useState<string[]>(() =>
    runs.slice(0, 3).map((r) => r.job_id),
  )

  const metricColumns = useMemo(() => {
    if (configuredMetrics.length > 0) return configuredMetrics.slice(0, 4)
    const discovered = new Set<string>()
    for (const r of runs) {
      for (const k of Object.keys(r.metrics)) {
        discovered.add(k)
        if (discovered.size >= 4) break
      }
      if (discovered.size >= 4) break
    }
    return discovered.size > 0 ? Array.from(discovered) : ['val_loss']
  }, [configuredMetrics, runs])

  const families = useMemo(() => Array.from(new Set(runs.map((r) => r.model_family))), [runs])
  const authors = useMemo(() => Array.from(new Set(runs.map((r) => r.author_name))), [runs])

  const filtered = useMemo(() => {
    return runs
      .filter((r) => familyFilter === 'all' || r.model_family === familyFilter)
      .filter((r) => authorFilter === 'all' || r.author_name === authorFilter)
      .sort((a, b) => {
        const dir = sortAsc ? 1 : -1
        if (sortBy === 'updated_at') return a.updated_at.localeCompare(b.updated_at) * dir
        const av = a.metrics[sortBy] ?? Number.POSITIVE_INFINITY
        const bv = b.metrics[sortBy] ?? Number.POSITIVE_INFINITY
        return (av - bv) * dir
      })
  }, [runs, familyFilter, authorFilter, sortBy, sortAsc])

  const effectiveComparedIds = useMemo(() => {
    const valid = comparedIds.filter((id) => runs.some((r) => r.job_id === id))
    return valid.length > 0 ? valid : runs.slice(0, 3).map((r) => r.job_id)
  }, [comparedIds, runs])

  const comparedRuns = runs.filter((r) => effectiveComparedIds.includes(r.job_id))

  const toggleCompare = (id: string) => {
    setComparedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const handleSort = (key: string) => {
    if (sortBy === key) setSortAsc(!sortAsc)
    else {
      setSortBy(key)
      setSortAsc(key !== 'updated_at')
    }
  }

  const navItems: Array<{ id: SectionKey; icon: typeof Layers; title: string; accent?: boolean }> = [
    { id: 'bench', icon: Layers, title: 'Experiments Workbench' },
    { id: 'packs', icon: Database, title: 'Storage, Datasets & Packs' },
    { id: 'models', icon: Box, title: 'MLflow Model Registry' },
    { id: 'creds', icon: KeyRound, title: 'Credentials, PATs & Notifications' },
    ...(isAdmin ? [{ id: 'admin' as SectionKey, icon: Shield, title: 'Admin Console', accent: true }] : []),
  ]

  return (
    <div className="flex h-[calc(100vh-52px)] overflow-hidden">
      <nav className="flex h-full w-14 shrink-0 flex-col items-center gap-3 border-r border-slate-800 bg-slate-950 py-3">
        {navItems.map(({ id, icon: Icon, title, accent }) => (
          <button
            key={id}
            title={title}
            onClick={() => setSection(id)}
            className={`flex h-9 w-9 items-center justify-center rounded-lg transition ${
              section === id
                ? accent
                  ? 'bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40'
                  : 'bg-emerald-500/20 text-emerald-300 ring-1 ring-emerald-500/40'
                : accent
                  ? 'text-amber-500/70 hover:bg-amber-500/10 hover:text-amber-300'
                  : 'text-slate-500 hover:bg-slate-800 hover:text-slate-200'
            }`}
          >
            <Icon className="h-4.5 w-4.5" />
          </button>
        ))}
        <div className="mt-auto">
          <button
            title="New Run / Sweep"
            onClick={() => onOpenLaunch('new', null)}
            className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-600 text-white hover:bg-emerald-500"
          >
            <Plus className="h-4.5 w-4.5" />
          </button>
        </div>
      </nav>

      {section === 'bench' && (
        <aside className="hidden h-full w-60 shrink-0 overflow-y-auto border-r border-slate-800 bg-slate-900/45 p-3.5 md:block">
          <p className="mb-2 text-[10px] font-semibold tracking-wider text-slate-500 uppercase">
            Model Families
          </p>
          <div className="space-y-1">
            <button
              onClick={() => setFamilyFilter('all')}
              className={`flex w-full items-center justify-between rounded-lg border-l-2 px-2.5 py-2 text-xs transition ${
                familyFilter === 'all'
                  ? 'border-emerald-400 bg-slate-800/80 text-emerald-300'
                  : 'border-transparent text-slate-400 hover:bg-slate-800/40'
              }`}
            >
              <span>All Families</span>
              <span className="mono text-[10px]">{runs.length}</span>
            </button>
            {families.map((fam) => {
              const famRuns = runs.filter((r) => r.model_family === fam)
              return (
                <div
                  key={fam}
                  onClick={() => setFamilyFilter(fam)}
                  className={`group flex cursor-pointer items-center justify-between rounded-lg border-l-2 px-2.5 py-2 text-xs transition ${
                    familyFilter === fam
                      ? 'border-emerald-400 bg-slate-800/80 text-slate-100'
                      : 'border-transparent text-slate-400 hover:bg-slate-800/40'
                  }`}
                >
                  <span className="truncate font-medium">{fam}</span>
                  <div className="flex items-center gap-1">
                    <span className="mono text-[10px] text-slate-500">{famRuns.length}</span>
                    <button
                      title={`Compare all ${fam} runs`}
                      onClick={(e) => {
                        e.stopPropagation()
                        setFamilyFilter(fam)
                        setComparedIds(famRuns.map((r) => r.job_id))
                      }}
                      className="rounded p-1 text-slate-500 opacity-70 hover:bg-emerald-500/20 hover:text-emerald-300 group-hover:opacity-100"
                    >
                      <GitCompare className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              )
            })}
          </div>

          <p className="mt-5 mb-2 text-[10px] font-semibold tracking-wider text-slate-500 uppercase">
            Author Filter
          </p>
          <div className="flex flex-wrap gap-1">
            {['all', ...authors].map((a) => (
              <button
                key={a}
                onClick={() => setAuthorFilter(a)}
                className={`rounded-md px-2 py-1 text-[10px] font-medium ${
                  authorFilter === a
                    ? 'bg-sky-500/20 text-sky-300 ring-1 ring-sky-500/40'
                    : 'bg-slate-950 text-slate-400 hover:text-slate-200'
                }`}
              >
                {a === 'all' ? 'All' : a}
              </button>
            ))}
          </div>
        </aside>
      )}

      <main className="h-full flex-1 space-y-5 overflow-y-auto overflow-x-hidden p-5">
        {section === 'admin' && isAdmin && (
          <AdminPanel currentUserId={currentUserId} onToast={onToast} />
        )}

        {section === 'creds' && (
          <CredentialsPanel
            user={user}
            mlflowUri={mlflowUri}
            credentials={credentials}
            tokens={tokens}
            newlyCreatedToken={newlyCreatedToken}
            onDismissNewToken={onDismissNewToken}
            onSaveCredential={onSaveCredential}
            onTestCredential={onTestCredential}
            onCreateToken={onCreateToken}
            onRevokeToken={onRevokeToken}
            onToast={onToast}
            onRefreshUser={onRefreshUser}
          />
        )}

        {section === 'packs' && (
          <StorageBrowserPanel isAdmin={isAdmin} packs={packs} onToast={onToast} />
        )}

        {section === 'models' && <ModelsRegistryPanel onToast={onToast} />}

        {section === 'bench' && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-slate-100">
                  Experiment Leaderboard &amp; History
                </h2>
                <p className="text-xs text-slate-400">
                  Click any row for live SSE logs &amp; controls; check runs to compare curves.
                </p>
              </div>
              <button
                onClick={() => onOpenLaunch('new', null)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
              >
                <Plus className="h-3.5 w-3.5" /> New Run / Sweep
              </button>
            </div>

            {filtered.length === 0 ? (
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center text-xs text-slate-400">
                <p className="text-sm font-medium text-slate-200">No experiment runs yet</p>
                <p className="mt-1">
                  Submit your first run using <span className="mono text-emerald-300">New Run / Sweep</span> or{' '}
                  <span className="mono text-emerald-300">modelshub submit</span>.
                </p>
              </div>
            ) : (
              <>
                <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/60">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
                      <tr>
                        <th className="px-3 py-2.5">Cmp</th>
                        <th className="px-3 py-2.5">Model / Config</th>
                        <th className="px-3 py-2.5">Author</th>
                        <th className="px-3 py-2.5">Status</th>
                        {metricColumns.map((col) => (
                          <th key={col} className="px-3 py-2.5 text-right">
                            <button
                              onClick={() => handleSort(col)}
                              className="inline-flex items-center gap-1 hover:text-slate-100"
                            >
                              {col} <ArrowUpDown className="h-3 w-3" />
                            </button>
                          </th>
                        ))}
                        <th className="px-3 py-2.5">Data / Split</th>
                        <th className="px-3 py-2.5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {filtered.map((r) => {
                        const checked = effectiveComparedIds.includes(r.job_id)
                        const expanded = expandedId === r.job_id
                        const active =
                          r.status === 'queued' ||
                          r.status === 'running' ||
                          r.status === 'submitted_to_kaggle'
                        return (
                          <Fragment key={r.job_id}>
                            <tr
                              onClick={() => {
                                const next = expanded ? null : r.job_id
                                setExpandedId(next)
                                if (next) void onExpandRun(next)
                              }}
                              className={`cursor-pointer transition ${
                                expanded ? 'bg-slate-800/50' : 'hover:bg-slate-800/30'
                              }`}
                            >
                              <td className="px-3 py-2.5">
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation()
                                    toggleCompare(r.job_id)
                                  }}
                                  className={`flex h-4 w-4 items-center justify-center rounded border ${
                                    checked ? 'border-transparent text-slate-950' : 'border-slate-600 bg-slate-950'
                                  }`}
                                  style={{ backgroundColor: checked ? r.color : undefined }}
                                >
                                  {checked && <Check className="h-3 w-3 stroke-[3]" />}
                                </button>
                              </td>
                              <td className="px-3 py-2.5">
                                <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                                  {r.model_family}
                                  {r.mlflow_url && (
                                    <a
                                      href={r.mlflow_url}
                                      target="_blank"
                                      rel="noreferrer"
                                      onClick={(e) => e.stopPropagation()}
                                      className="text-sky-400 hover:text-sky-300"
                                    >
                                      <ExternalLink className="h-3 w-3" />
                                    </a>
                                  )}
                                </div>
                                <div className="mono text-[10px] text-slate-500">
                                  {r.config_path} · {r.git_commit || r.git_branch}
                                </div>
                              </td>
                              <td className="px-3 py-2.5 text-slate-300">{r.author_name}</td>
                              <td className="px-3 py-2.5">
                                <StatusBadge status={r.status} />
                              </td>
                              {metricColumns.map((col) => (
                                <td key={col} className="mono px-3 py-2.5 text-right text-emerald-300">
                                  {r.metrics[col] !== undefined ? r.metrics[col].toFixed(4) : '—'}
                                </td>
                              ))}
                              <td className="mono px-3 py-2.5 text-[11px] text-slate-400">
                                {r.dataset_spec || r.feature_pack_spec || '—'}
                                {!r.canonical_split_match && (
                                  <span className="ml-1.5 inline-flex items-center gap-0.5 text-amber-300">
                                    <AlertTriangle className="h-3 w-3" />
                                  </span>
                                )}
                              </td>
                              <td className="px-3 py-2.5 text-right">
                                <div className="inline-flex items-center gap-1">
                                  <button
                                    title="Clone / Re-run"
                                    onClick={(e) => {
                                      e.stopPropagation()
                                      onOpenLaunch('clone', r)
                                    }}
                                    className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:border-sky-500/50 hover:text-sky-300"
                                  >
                                    <Copy className="h-3 w-3" />
                                  </button>
                                  <button
                                    title="Resume from checkpoint"
                                    onClick={(e) => {
                                      e.stopPropagation()
                                      onOpenLaunch('resume', r)
                                    }}
                                    className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:border-emerald-500/50 hover:text-emerald-300"
                                  >
                                    <RotateCcw className="h-3 w-3" />
                                  </button>
                                  {active && (
                                    <button
                                      disabled={stoppingId === r.job_id}
                                      onClick={async (e) => {
                                        e.stopPropagation()
                                        setStoppingId(r.job_id)
                                        try {
                                          await onStopRun(r.job_id)
                                        } finally {
                                          setStoppingId(null)
                                        }
                                      }}
                                      className="inline-flex items-center gap-1 rounded-md border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-[11px] font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                                    >
                                      <Square className="h-2.5 w-2.5 fill-current" />
                                      {stoppingId === r.job_id ? '...' : 'Stop'}
                                    </button>
                                  )}
                                </div>
                              </td>
                            </tr>
                            {expanded && (
                              <tr className="bg-slate-950/80">
                                <td colSpan={6 + metricColumns.length} className="p-4">
                                  <div className="grid gap-4 lg:grid-cols-12">
                                    <div className="lg:col-span-8">
                                      <LogViewer
                                        jobId={r.job_id}
                                        status={r.status}
                                        title={`Logs · ${r.job_id}`}
                                        logs={r.logs}
                                        maxHeight="200px"
                                        onStreamEnd={() => void onRefreshRuns()}
                                      />
                                    </div>
                                    <div className="space-y-2 text-[11px] text-slate-400 lg:col-span-4">
                                      <p>
                                        <span className="text-slate-500">Mode:</span>{' '}
                                        <span className="mono text-slate-200">{r.runner_mode}</span>
                                      </p>
                                      <p>
                                        <span className="text-slate-500">Entrypoint:</span>{' '}
                                        <span className="mono text-slate-200">{r.entrypoint}</span>
                                      </p>
                                      <p>
                                        <span className="text-slate-500">Compute:</span>{' '}
                                        <span className="mono text-slate-200">
                                          {r.backend} ({r.gpu}) {r.kaggle_slot ? `· ${r.kaggle_slot}` : ''}
                                        </span>
                                      </p>
                                      <p>
                                        <span className="text-slate-500">Branch:</span>{' '}
                                        <span className="mono text-slate-200">{r.git_branch}</span>
                                      </p>
                                      <p>
                                        <span className="text-slate-500">Artifacts:</span>{' '}
                                        <span className="mono text-slate-200">{r.artifacts.length} file(s)</span>
                                      </p>
                                    </div>
                                  </div>
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        )
                      })}
                    </tbody>
                  </table>
                </div>

                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                  <LossChart runs={comparedRuns} metricKey={metricColumns[0] ?? 'val_loss'} height={220} />
                </div>

                <EvalPanelRegistry
                  evalPayloads={evalPayloads}
                  runs={runs}
                  activeRunIds={effectiveComparedIds}
                />
              </>
            )}
          </>
        )}
      </main>
    </div>
  )
}
