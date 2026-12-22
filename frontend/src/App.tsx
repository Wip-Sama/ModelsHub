import { Boxes, ExternalLink, LogIn, LogOut, Shield } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { hubApi, type ApiUser, type AuthConfig } from './api/client'
import { ComputeQuotaBar } from './components/ComputeQuotaBar'
import { LaunchJobModal } from './components/LaunchJobModal'
import { ToastContainer, type ToastItem } from './components/ToastContainer'
import { WorkbenchLayout } from './layouts/WorkbenchLayout'
import type {
  ComputeBackend,
  CredentialItem,
  EvalPayload,
  ExperimentRun,
  HistoryPoint,
  JobArtifact,
  PatToken,
  RunnerMode,
  StoragePack,
} from './types'

const RUN_COLORS = ['#10b981', '#38bdf8', '#a78bfa', '#f59e0b', '#fb7185', '#22d3ee']

function mapApiRun(raw: Record<string, unknown>, idx: number): ExperimentRun {
  const metrics = (raw.metrics as Record<string, number>) ?? {}
  const summary = (raw.summary_metrics as Record<string, unknown>) ?? {}
  const rawHistory = Array.isArray(summary.history) ? summary.history : []
  const history: HistoryPoint[] = rawHistory
    .filter((pt): pt is Record<string, unknown> => typeof pt === 'object' && pt !== null)
    .map((pt) => {
      const point: HistoryPoint = { epoch: Number(pt.epoch ?? 0) }
      for (const [k, v] of Object.entries(pt)) {
        if (typeof v === 'number') point[k] = v
      }
      return point
    })
  const progress = (raw.progress as Record<string, number>) ?? {}
  return {
    job_id: String(raw.job_id ?? ''),
    parent_job_id: raw.parent_job_id ? String(raw.parent_job_id) : undefined,
    author_name: String(raw.author_name ?? raw.created_by ?? 'unknown'),
    backend: (raw.backend === 'colab' ? 'colab' : 'kaggle') as ComputeBackend,
    gpu: String(raw.gpu ?? '2xT4'),
    kaggle_slot: raw.kaggle_slot ? String(raw.kaggle_slot) : undefined,
    model_family: String(raw.model_family ?? 'custom'),
    runner_mode: (raw.runner_mode === 'dataset' ? 'dataset' : 'contract') as RunnerMode,
    entrypoint: String(raw.entrypoint ?? 'train'),
    config_path: String(raw.config_path ?? ''),
    overrides: Array.isArray(raw.overrides) ? raw.overrides.map(String) : [],
    git_branch: String(raw.git_branch ?? 'main'),
    git_commit: String(raw.git_commit ?? ''),
    dataset_spec: String(raw.dataset_spec ?? ''),
    gdrive_cache_dir: raw.gdrive_cache_dir ? String(raw.gdrive_cache_dir) : undefined,
    kaggle_dataset_sources: Array.isArray(raw.kaggle_dataset_sources)
      ? raw.kaggle_dataset_sources.map(String)
      : [],
    feature_pack_spec: String(raw.feature_pack_spec ?? ''),
    split_hash: String(raw.split_hash ?? ''),
    canonical_split_match: Boolean(raw.canonical_split_match ?? true),
    status: (raw.status as ExperimentRun['status']) ?? 'queued',
    epoch: Number(progress.epoch ?? 0),
    total_epochs: Number(progress.total_epochs ?? 100),
    metrics,
    mlflow_run_id: raw.mlflow_run_id ? String(raw.mlflow_run_id) : undefined,
    mlflow_url: raw.mlflow_url ? String(raw.mlflow_url) : undefined,
    artifacts: Array.isArray(raw.artifacts) ? (raw.artifacts as JobArtifact[]) : [],
    updated_at: String(raw.updated_at ?? ''),
    color: RUN_COLORS[idx % RUN_COLORS.length],
    history,
    logs: raw.error ? [`[ERROR] ${String(raw.error)}`] : [],
  }
}

export default function App() {
  const [authConfig, setAuthConfig] = useState<AuthConfig | null>(null)
  const [user, setUser] = useState<ApiUser | null>(null)
  const [authChecked, setAuthChecked] = useState(false)

  const [runs, setRuns] = useState<ExperimentRun[]>([])
  const [packs, setPacks] = useState<StoragePack[]>([])
  const [creds, setCreds] = useState<CredentialItem[]>([])
  const [tokens, setTokens] = useState<PatToken[]>([])
  const [evalPayloads, setEvalPayloads] = useState<EvalPayload[]>([])

  const [newlyCreatedToken, setNewlyCreatedToken] = useState<string | null>(null)
  const [launchOpen, setLaunchOpen] = useState(false)
  const [launchMode, setLaunchMode] = useState<'new' | 'clone' | 'resume'>('new')
  const [launchInitialJob, setLaunchInitialJob] = useState<ExperimentRun | null>(null)
  const [toasts, setToasts] = useState<ToastItem[]>([])

  const projectName = authConfig?.project_name || 'ModelsHub'

  useEffect(() => {
    document.title = projectName
  }, [projectName])

  const pushToast = useCallback((kind: ToastItem['kind'], title: string, message?: string) => {
    const id = `toast-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`
    setToasts((prev) => [...prev.slice(-4), { id, kind, title, message }])
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id))
    }, 4500)
  }, [])

  const refreshUser = useCallback(async () => {
    try {
      setUser(await hubApi.getMe())
    } catch {
      // ignore
    }
  }, [])

  const refreshData = useCallback(async () => {
    try {
      const [lb, packRows, credRows, tokRows] = await Promise.all([
        hubApi.getLeaderboard(),
        hubApi.listPacks(),
        hubApi.listCredentials(),
        hubApi.listTokens(),
      ])
      const mappedRuns = (lb.entries ?? []).map(mapApiRun)
      setRuns((prev) =>
        mappedRuns.map((nextRun) => {
          const old = prev.find((p) => p.job_id === nextRun.job_id)
          return old && old.logs.length > nextRun.logs.length ? { ...nextRun, logs: old.logs } : nextRun
        }),
      )
      setPacks(
        (packRows ?? []).map((p) => ({
          id: String(p.id),
          name: String(p.name),
          version: String(p.version),
          kind: p.kind as StoragePack['kind'],
          size_mb: Number(p.size_bytes ?? 0) / (1024 * 1024),
          sha256: String(p.sha256 ?? ''),
          split_hash: String(p.split_hash ?? ''),
          public_url: String(p.public_url ?? ''),
          created_by: String(p.created_by ?? ''),
          created_at: String(p.created_at ?? ''),
          note: String(((p.metadata as Record<string, unknown>) ?? {}).note ?? ''),
        })),
      )
      setCreds(
        (credRows ?? []).map((c) => ({
          provider: c.provider as CredentialItem['provider'],
          configured: Boolean(c.configured),
          username: String(c.username ?? ''),
          masked_hint: String(c.masked_hint ?? ''),
          verification_status:
            (c.verification_status as CredentialItem['verification_status']) ?? 'not_configured',
          verification_message: String(c.verification_message ?? ''),
          updated_at: c.updated_at ? String(c.updated_at) : undefined,
        })),
      )
      setTokens(
        (tokRows ?? []).map((t) => ({
          id: String(t.id),
          name: String(t.name),
          prefix: String(t.token_prefix ?? ''),
          scopes: (t.scopes as string[]) ?? [],
          created_at: String(t.created_at ?? ''),
          last_used_at: String(t.last_used_at ?? ''),
          revoked: Boolean(t.revoked_at),
        })),
      )

      const completed = mappedRuns.filter((r) => r.status === 'completed').slice(0, 3)
      if (completed.length > 0) {
        const evalResults = await Promise.allSettled(
          completed.map(async (r) => ({ run: r, data: await hubApi.getJobEval(r.job_id) })),
        )
        const payloads: EvalPayload[] = []
        for (const item of evalResults) {
          if (item.status !== 'fulfilled') continue
          const { run, data } = item.value
          payloads.push({
            ...(data as Omit<EvalPayload, 'jobId' | 'modelFamily' | 'color'>),
            jobId: run.job_id,
            modelFamily: run.model_family,
            color: run.color,
          })
        }
        setEvalPayloads(payloads)
      } else {
        setEvalPayloads([])
      }
    } catch (err) {
      pushToast('error', 'Failed to refresh Hub data', err instanceof Error ? err.message : String(err))
    }
  }, [pushToast])

  useEffect(() => {
    let active = true
    Promise.all([hubApi.getAuthConfig().catch(() => null), hubApi.getMe().catch(() => null)]).then(
      ([cfg, me]) => {
        if (!active) return
        setAuthConfig(cfg)
        setUser(me)
        setAuthChecked(true)
        if (me) void refreshData()
      },
    )
    return () => {
      active = false
    }
  }, [refreshData])

  const handleExpandRun = async (jobId: string) => {
    try {
      const res = await hubApi.getJobLogs(jobId, 200)
      const lines = res.logs ? res.logs.split('\n') : []
      setRuns((prev) => prev.map((r) => (r.job_id === jobId ? { ...r, logs: lines } : r)))
    } catch (err) {
      pushToast('error', `Failed to load logs for ${jobId}`, err instanceof Error ? err.message : String(err))
    }
  }

  const handleSaveCredential = async (
    provider: CredentialItem['provider'],
    username: string,
    secret: string,
  ) => {
    try {
      const body: Record<string, unknown> = { username, secret }
      if (provider === 'colab') {
        body.adc_json = JSON.parse(secret)
        body.secret = ''
      }
      await hubApi.upsertCredential(provider, body)
      pushToast('success', `Saved ${provider} credential`, 'Encrypted at rest with Fernet.')
      await refreshData()
    } catch (err) {
      pushToast('error', `Failed to save ${provider}`, err instanceof Error ? err.message : String(err))
    }
  }

  const handleTestCredential = async (provider: CredentialItem['provider']) => {
    pushToast('info', `Testing ${provider.toUpperCase()}...`)
    try {
      const res = await hubApi.testCredential(provider)
      pushToast(res.ok ? 'success' : 'error', `${provider.toUpperCase()} test ${res.ok ? 'passed' : 'failed'}`, res.message)
      await refreshData()
    } catch (err) {
      pushToast('error', `${provider.toUpperCase()} test failed`, err instanceof Error ? err.message : String(err))
    }
  }

  const handleStopRun = async (jobId: string) => {
    try {
      const res = await hubApi.stopJob(jobId)
      pushToast('success', `Stop issued for ${jobId}`, res.detail)
      await refreshData()
    } catch (err) {
      pushToast('error', `Could not stop ${jobId}`, err instanceof Error ? err.message : String(err))
    }
  }

  const handleCreateToken = async (name: string) => {
    try {
      const scopes =
        user?.role === 'admin'
          ? ['read', 'jobs:write', 'storage:write', 'admin']
          : ['read', 'jobs:write', 'storage:write']
      const res = await hubApi.createToken(name, scopes)
      setNewlyCreatedToken(res.token)
      pushToast('success', 'PAT created', `Prefix: ${res.token_prefix}`)
      await refreshData()
    } catch (err) {
      pushToast('error', 'Failed to create PAT', err instanceof Error ? err.message : String(err))
    }
  }

  const handleRevokeToken = async (tokenId: string) => {
    try {
      await hubApi.revokeToken(tokenId)
      pushToast('info', 'PAT revoked', tokenId)
      await refreshData()
    } catch (err) {
      pushToast('error', 'Failed to revoke PAT', err instanceof Error ? err.message : String(err))
    }
  }

  const handleSubmitJob = async (payload: Record<string, unknown>) => {
    try {
      const created = await hubApi.submitJob(payload)
      pushToast('success', 'Job enqueued', String(created.job_id ?? ''))
      await refreshData()
    } catch (err) {
      pushToast('error', 'Job submit failed', err instanceof Error ? err.message : String(err))
    }
  }

  const handleSubmitSweep = async (payload: { base: Record<string, unknown>; grid: string[][] }) => {
    try {
      const res = await hubApi.submitSweep(payload)
      pushToast('success', `Sweep enqueued (${res.count} jobs)`)
      await refreshData()
    } catch (err) {
      pushToast('error', 'Sweep submit failed', err instanceof Error ? err.message : String(err))
    }
  }

  if (authChecked && !user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-6 text-slate-100">
        <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/80 p-8 text-center shadow-2xl">
          <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-emerald-500/20 text-emerald-400">
            <Boxes className="h-6 w-6" />
          </div>
          <h1 className="text-xl font-bold text-slate-100">{projectName}</h1>
          <p className="mt-2 text-xs text-slate-400">
            Sign in with SSO to access experiments, datasets/packs, and your encrypted credential vault.
          </p>
          {authConfig?.oidc_configured ? (
            <a
              href="/auth/login"
              className="mt-6 inline-flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-emerald-500"
            >
              <LogIn className="h-4 w-4" /> Sign in with OIDC
            </a>
          ) : (
            <p className="mt-6 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
              OIDC is not configured yet. Configure <span className="mono">OIDC_*</span> in <span className="mono">.env</span>.
            </p>
          )}
        </div>
      </div>
    )
  }

  const isAdmin = user?.role === 'admin'
  const activeKaggleCount = runs.filter(
    (r) =>
      r.backend === 'kaggle' &&
      (r.status === 'queued' || r.status === 'running' || r.status === 'submitted_to_kaggle'),
  ).length

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-40 flex h-13 flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-950/95 px-4 backdrop-blur">
        <div className="flex items-center gap-2.5">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-500/20 text-emerald-400">
            <Boxes className="h-4 w-4" />
          </div>
          <span className="text-sm font-bold tracking-tight text-slate-100">{projectName}</span>
          {authConfig?.mlflow_tracking_uri && (
            <a
              href={authConfig.mlflow_tracking_uri}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900 px-2 py-0.5 text-[11px] text-sky-300 hover:border-sky-500/50"
            >
              MLflow <ExternalLink className="h-2.5 w-2.5" />
            </a>
          )}
        </div>

        <div className="flex items-center gap-2.5">
          {user && <ComputeQuotaBar activeKaggleCount={activeKaggleCount} onToast={pushToast} />}
          {user && (
            <div className="flex items-center gap-2 rounded-full border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px]">
              <span className="text-slate-200">{user.display_name}</span>
              {user.role === 'admin' ? (
                <span className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
                  <Shield className="h-2.5 w-2.5" /> admin
                </span>
              ) : (
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">member</span>
              )}
              {user.auth_method === 'session' && (
                <button
                  title="Sign out"
                  onClick={async () => {
                    await hubApi.logout()
                    setUser(null)
                  }}
                  className="text-slate-400 hover:text-rose-300"
                >
                  <LogOut className="h-3 w-3" />
                </button>
              )}
            </div>
          )}
        </div>
      </header>

      <WorkbenchLayout
        user={user}
        isAdmin={isAdmin}
        currentUserId={user?.id ?? ''}
        mlflowUri={authConfig?.mlflow_tracking_uri ?? ''}
        configuredMetrics={authConfig?.leaderboard_metrics ?? []}
        runs={runs}
        packs={packs}
        evalPayloads={evalPayloads}
        credentials={creds}
        tokens={tokens}
        newlyCreatedToken={newlyCreatedToken}
        onDismissNewToken={() => setNewlyCreatedToken(null)}
        onOpenLaunch={(mode = 'new', job = null) => {
          setLaunchMode(mode)
          setLaunchInitialJob(job)
          setLaunchOpen(true)
        }}
        onStopRun={handleStopRun}
        onExpandRun={handleExpandRun}
        onRefreshRuns={refreshData}
        onSaveCredential={handleSaveCredential}
        onTestCredential={handleTestCredential}
        onCreateToken={handleCreateToken}
        onRevokeToken={handleRevokeToken}
        onToast={pushToast}
        onRefreshUser={refreshUser}
      />

      <LaunchJobModal
        open={launchOpen}
        mode={launchMode}
        initialJob={launchInitialJob}
        recentJobs={runs.slice(0, 10)}
        onClose={() => setLaunchOpen(false)}
        packs={packs}
        defaultEntrypoint={authConfig?.default_entrypoint ?? 'train'}
        defaultBranch={authConfig?.default_branch ?? 'main'}
        onSubmit={(payload) => void handleSubmitJob(payload)}
        onSubmitSweep={(payload) => void handleSubmitSweep(payload)}
      />

      <ToastContainer
        toasts={toasts}
        onDismiss={(id) => setToasts((prev) => prev.filter((t) => t.id !== id))}
      />
    </div>
  )
}
