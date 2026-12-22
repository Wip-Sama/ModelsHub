import { ChevronDown, ChevronRight, Database, FileCode2, Grid3X3, RefreshCw, Rocket, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  hubApi,
  type DatasetDetail,
  type DatasetSummary,
  type RepoConfigEntry,
  type RepoConfigPreviewResponse,
} from '../api/client'
import type { ComputeBackend, ExperimentRun, RunnerMode, StoragePack } from '../types'

type DataSourceKind = 'dataset' | 'pack' | 'none'

interface Props {
  open: boolean
  mode?: 'new' | 'clone' | 'resume'
  initialJob?: ExperimentRun | null
  recentJobs?: ExperimentRun[]
  onClose: () => void
  packs: StoragePack[]
  defaultEntrypoint: string
  defaultBranch: string
  onSubmit: (payload: Record<string, unknown>) => void
  onSubmitSweep?: (payload: { base: Record<string, unknown>; grid: string[][] }) => void
}

const CUSTOM_SENTINEL = '__custom__'
const MODEL_FAMILY_PRESETS = ['yolo', 'rf-detr', 'rt-detr', 'inpaint', 'ocr', 'segmentation', 'custom']

export function LaunchJobModal({
  open,
  mode = 'new',
  initialJob = null,
  recentJobs = [],
  onClose,
  packs,
  defaultEntrypoint,
  defaultBranch,
  onSubmit,
  onSubmitSweep,
}: Props) {
  const [backend, setBackend] = useState<ComputeBackend>('kaggle')
  const [gpu, setGpu] = useState('2xT4')
  const [runnerMode, setRunnerMode] = useState<RunnerMode>('contract')
  const [modelFamily, setModelFamily] = useState('custom')
  const [entrypoint, setEntrypoint] = useState(defaultEntrypoint || 'train')
  const [configPath, setConfigPath] = useState('')
  const [customConfigMode, setCustomConfigMode] = useState(false)
  const [branch, setBranch] = useState(defaultBranch || 'main')
  const [customBranchMode, setCustomBranchMode] = useState(false)

  // Data source state
  const [dataSourceKind, setDataSourceKind] = useState<DataSourceKind>('none')
  const [selectedDatasetName, setSelectedDatasetName] = useState('')
  const [selectedDatasetVersion, setSelectedDatasetVersion] = useState('latest')
  const [datasetSpecCustom, setDatasetSpecCustom] = useState('')
  const [featurePack, setFeaturePack] = useState('')
  const [overridesText, setOverridesText] = useState('')
  const [kaggleDatasets, setKaggleDatasets] = useState('')
  const [gdriveCacheDir, setGdriveCacheDir] = useState('')
  const [resumeCheckpoint, setResumeCheckpoint] = useState('')
  const [resumeRunId, setResumeRunId] = useState('')
  const [sweepMode, setSweepMode] = useState(false)
  const [sweepRowsText, setSweepRowsText] = useState('--lr 1e-3\n--lr 3e-4')
  const [showAdvanced, setShowAdvanced] = useState(false)

  // Discovery state
  const [branches, setBranches] = useState<string[]>([])
  const [loadingBranches, setLoadingBranches] = useState(false)
  const [configs, setConfigs] = useState<RepoConfigEntry[]>([])
  const [loadingConfigs, setLoadingConfigs] = useState(false)
  const [configFilter, setConfigFilter] = useState('')
  const [configPreview, setConfigPreview] = useState<RepoConfigPreviewResponse | null>(null)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [repoError, setRepoError] = useState('')

  const [datasets, setDatasets] = useState<DatasetSummary[]>([])
  const [loadingDatasets, setLoadingDatasets] = useState(false)
  const [datasetDetail, setDatasetDetail] = useState<DatasetDetail | null>(null)

  const applyJobToForm = useCallback(
    (job: ExperimentRun, asResume: boolean) => {
      setBackend(job.backend)
      setGpu(job.gpu)
      setRunnerMode(job.runner_mode)
      setModelFamily(job.model_family)
      setEntrypoint(job.entrypoint)
      setConfigPath(job.config_path)
      setBranch(job.git_branch)
      setOverridesText((job.overrides ?? []).join(' '))
      setKaggleDatasets((job.kaggle_dataset_sources ?? []).join(', '))
      setGdriveCacheDir(job.gdrive_cache_dir || '')

      if (job.dataset_spec) {
        setDataSourceKind('dataset')
        const [dName, dVer] = job.dataset_spec.split('@')
        setSelectedDatasetName(dName || '')
        setSelectedDatasetVersion(dVer || 'latest')
        setDatasetSpecCustom(job.dataset_spec)
        setFeaturePack('')
      } else if (job.feature_pack_spec) {
        setDataSourceKind('pack')
        setFeaturePack(job.feature_pack_spec)
        setSelectedDatasetName('')
        setDatasetSpecCustom('')
      } else {
        setDataSourceKind('none')
        setFeaturePack('')
        setSelectedDatasetName('')
        setDatasetSpecCustom('')
      }

      if (asResume) {
        const ckpts = (job.artifacts ?? []).filter((a) => a.kind === 'checkpoint')
        setResumeCheckpoint(ckpts[0]?.remote_key ?? '')
        setResumeRunId(job.mlflow_run_id ?? '')
      } else {
        setResumeCheckpoint('')
        setResumeRunId('')
      }
    },
    [],
  )

  const fetchBranchesAndDatasets = useCallback(async (refresh = false) => {
    setLoadingBranches(true)
    setLoadingDatasets(true)
    setRepoError('')
    try {
      const [brRes, dsRes] = await Promise.allSettled([
        hubApi.listRepoBranches(refresh),
        hubApi.listDatasets(),
      ])
      if (brRes.status === 'fulfilled') {
        setBranches(brRes.value.branches || [])
      } else {
        setRepoError(brRes.reason instanceof Error ? brRes.reason.message : 'Could not load repo branches')
      }
      if (dsRes.status === 'fulfilled') {
        setDatasets(dsRes.value.datasets || [])
      }
    } finally {
      setLoadingBranches(false)
      setLoadingDatasets(false)
    }
  }, [])

  // Initialize form when modal opens
  useEffect(() => {
    if (!open) return
    setSweepMode(false)
    setCustomBranchMode(false)
    setCustomConfigMode(false)
    setConfigFilter('')
    setConfigPreview(null)
    setShowAdvanced(false)

    if (initialJob && (mode === 'clone' || mode === 'resume')) {
      applyJobToForm(initialJob, mode === 'resume')
    } else {
      setEntrypoint(defaultEntrypoint || 'train')
      setBranch(defaultBranch || 'main')
      setResumeCheckpoint('')
      setResumeRunId('')
    }
    void fetchBranchesAndDatasets(false)
  }, [open, mode, initialJob, defaultEntrypoint, defaultBranch, applyJobToForm, fetchBranchesAndDatasets])

  // Cascade: fetch YAML configs whenever branch changes
  useEffect(() => {
    if (!open || !branch.trim()) return
    let cancelled = false
    setLoadingConfigs(true)
    setRepoError('')
    hubApi
      .listRepoConfigs(branch.trim(), false)
      .then((res) => {
        if (cancelled) return
        const items = res.configs || []
        setConfigs(items)
        if (items.length > 0 && !configPath) {
          setConfigPath(items[0].path)
          if (modelFamily === 'custom' && items[0].model_family) {
            setModelFamily(items[0].model_family)
          }
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setConfigs([])
        setRepoError(err instanceof Error ? err.message : 'Failed to list YAML configs')
      })
      .finally(() => {
        if (!cancelled) setLoadingConfigs(false)
      })
    return () => {
      cancelled = true
    }
  }, [open, branch]) // eslint-disable-line react-hooks/exhaustive-deps

  // Cascade: fetch config YAML preview when configPath changes
  useEffect(() => {
    if (!open || !branch.trim() || !configPath.trim()) {
      setConfigPreview(null)
      return
    }
    if (!configPath.toLowerCase().endsWith('.yaml') && !configPath.toLowerCase().endsWith('.yml')) {
      setConfigPreview(null)
      return
    }
    let cancelled = false
    setLoadingPreview(true)
    hubApi
      .previewRepoConfig(configPath.trim(), branch.trim())
      .then((res) => {
        if (!cancelled) setConfigPreview(res)
      })
      .catch(() => {
        if (!cancelled) setConfigPreview(null)
      })
      .finally(() => {
        if (!cancelled) setLoadingPreview(false)
      })
    return () => {
      cancelled = true
    }
  }, [open, branch, configPath])

  // Cascade: fetch dataset versions when selectedDatasetName changes
  useEffect(() => {
    if (!open || dataSourceKind !== 'dataset' || !selectedDatasetName) {
      setDatasetDetail(null)
      return
    }
    let cancelled = false
    hubApi
      .getDataset(selectedDatasetName)
      .then((res) => {
        if (!cancelled) setDatasetDetail(res)
      })
      .catch(() => {
        if (!cancelled) setDatasetDetail(null)
      })
    return () => {
      cancelled = true
    }
  }, [open, dataSourceKind, selectedDatasetName])

  const groupedConfigs = useMemo(() => {
    const q = configFilter.trim().toLowerCase()
    const filtered = q ? configs.filter((c) => c.path.toLowerCase().includes(q)) : configs
    const groups = new Map<string, RepoConfigEntry[]>()
    for (const item of filtered) {
      const existing = groups.get(item.group) ?? []
      existing.push(item)
      groups.set(item.group, existing)
    }
    return Array.from(groups.entries())
  }, [configs, configFilter])

  if (!open) return null

  const checkpoints = (initialJob?.artifacts ?? []).filter((a) => a.kind === 'checkpoint')
  const title =
    mode === 'resume'
      ? `Resume Job (${initialJob?.job_id ?? ''})`
      : mode === 'clone'
        ? `Clone Job (${initialJob?.job_id ?? ''})`
        : 'Launch Experiment Job'

  const effectiveDatasetSpec =
    dataSourceKind === 'dataset'
      ? selectedDatasetName
        ? `${selectedDatasetName}@${selectedDatasetVersion || 'latest'}`
        : datasetSpecCustom.trim()
      : ''

  const datasetVersionList = datasetDetail
    ? Object.keys(datasetDetail.versions || {}).sort().reverse()
    : []

  const handleLaunch = () => {
    const overrides = overridesText
      .split(/\s+/)
      .map((s) => s.trim())
      .filter(Boolean)
    const kaggle_dataset_sources = kaggleDatasets
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)

    const resolvedRunnerMode: RunnerMode =
      dataSourceKind === 'dataset' ? 'dataset' : runnerMode

    const base: Record<string, unknown> = {
      backend,
      gpu,
      model_family: modelFamily.trim() || 'custom',
      runner_mode: resolvedRunnerMode,
      entrypoint: entrypoint.trim() || defaultEntrypoint || 'train',
      config_path: configPath.trim() || 'configs/default.yaml',
      git_branch: branch.trim() || defaultBranch || 'main',
      overrides,
      kaggle_dataset_sources,
      gdrive_cache_dir: backend === 'colab' && gdriveCacheDir.trim() ? gdriveCacheDir.trim() : undefined,
      dataset_spec: dataSourceKind === 'dataset' && effectiveDatasetSpec ? effectiveDatasetSpec : undefined,
      feature_pack_spec: dataSourceKind === 'pack' && featurePack ? featurePack : undefined,
      parent_job_id: mode === 'resume' ? initialJob?.job_id : undefined,
      resume_checkpoint_remote: resumeCheckpoint.trim() || undefined,
      resume_run_id: resumeRunId.trim() || undefined,
    }

    if (sweepMode && onSubmitSweep) {
      const grid = sweepRowsText
        .split('\n')
        .map((line) => line.trim().split(/\s+/).filter(Boolean))
        .filter((row) => row.length > 0)
        .slice(0, 12)
      if (grid.length > 0) {
        onSubmitSweep({ base, grid })
        onClose()
        return
      }
    }

    onSubmit(base)
    onClose()
  }

  const branchInList = branches.includes(branch)
  const configInList = configs.some((c) => c.path === configPath)
  const previewEntries = Object.entries(configPreview?.summary ?? {})

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-slate-700 bg-slate-900 p-6 shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Rocket className="h-5 w-5 text-emerald-400" />
            <h3 className="text-base font-semibold text-slate-100">{title}</h3>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void fetchBranchesAndDatasets(true)}
              title="Refresh repo branches, configs & datasets"
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:border-slate-500 hover:text-slate-100"
            >
              <RefreshCw className={`h-3 w-3 ${loadingBranches || loadingConfigs ? 'animate-spin' : ''}`} />
              Refresh
            </button>
            {onSubmitSweep && mode !== 'resume' && (
              <button
                type="button"
                onClick={() => setSweepMode((v) => !v)}
                className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] font-medium ${
                  sweepMode
                    ? 'border-violet-500/50 bg-violet-500/20 text-violet-200'
                    : 'border-slate-700 bg-slate-950 text-slate-400 hover:text-slate-200'
                }`}
              >
                <Grid3X3 className="h-3.5 w-3.5" /> Sweep Grid
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        {/* Clone from Recent Job shortcut */}
        {mode === 'new' && recentJobs.length > 0 && (
          <div className="mb-4 rounded-xl border border-slate-800 bg-slate-950/70 p-3">
            <label className="block text-[11px] font-medium text-slate-400">
              Quick Prefill from Recent Job (Optional)
              <select
                defaultValue=""
                onChange={(e) => {
                  const chosen = recentJobs.find((j) => j.job_id === e.target.value)
                  if (chosen) applyJobToForm(chosen, false)
                }}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200"
              >
                <option value="">— Start fresh —</option>
                {recentJobs.map((j) => (
                  <option key={j.job_id} value={j.job_id}>
                    {j.job_id} · {j.config_path} · {j.git_branch}
                    {j.dataset_spec ? ` · ${j.dataset_spec}` : ''} ({j.status})
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}

        <div className="grid gap-3 sm:grid-cols-2">
          {/* Compute Profile & GPU */}
          <label className="text-xs text-slate-400">
            Compute Profile
            <select
              value={backend}
              onChange={(e) => {
                const next = e.target.value as ComputeBackend
                setBackend(next)
                setGpu(next === 'kaggle' ? '2xT4' : 'L4')
              }}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              <option value="kaggle">My Kaggle (auto slot1/slot2)</option>
              <option value="colab">My Google Colab (ADC)</option>
            </select>
          </label>
          <label className="text-xs text-slate-400">
            GPU Tier
            <select
              value={gpu}
              onChange={(e) => setGpu(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              {backend === 'kaggle' ? (
                <>
                  <option value="2xT4">2x T4</option>
                  <option value="P100">P100</option>
                </>
              ) : (
                <>
                  <option value="L4">L4 (24 GB VRAM)</option>
                  <option value="A100">A100 (40 GB VRAM)</option>
                  <option value="T4">T4 (16 GB VRAM)</option>
                </>
              )}
            </select>
          </label>

          {/* Connected Git Branch */}
          <label className="text-xs text-slate-400">
            Git Branch {loadingBranches && <span className="text-slate-500">(loading…)</span>}
            {!customBranchMode && branches.length > 0 ? (
              <select
                value={branchInList ? branch : CUSTOM_SENTINEL}
                onChange={(e) => {
                  if (e.target.value === CUSTOM_SENTINEL) {
                    setCustomBranchMode(true)
                  } else {
                    setBranch(e.target.value)
                  }
                }}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              >
                {branches.map((b) => (
                  <option key={b} value={b}>
                    {b}
                    {b === defaultBranch ? ' (default)' : ''}
                  </option>
                ))}
                {!branchInList && branch && <option value={branch}>{branch}</option>}
                <option value={CUSTOM_SENTINEL}>Custom branch…</option>
              </select>
            ) : (
              <div className="mt-1 flex gap-1.5">
                <input
                  value={branch}
                  onChange={(e) => setBranch(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                />
                {branches.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setCustomBranchMode(false)}
                    className="rounded-lg border border-slate-700 px-2 text-[11px] text-slate-400 hover:text-slate-200"
                  >
                    List
                  </button>
                )}
              </div>
            )}
          </label>

          {/* Model Family (auto-filled from config + presets) */}
          <label className="text-xs text-slate-400">
            Model Family
            <input
              list="model-family-presets"
              value={modelFamily}
              onChange={(e) => setModelFamily(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
            <datalist id="model-family-presets">
              {MODEL_FAMILY_PRESETS.map((f) => (
                <option key={f} value={f} />
              ))}
            </datalist>
          </label>

          {/* Connected Config Path (auto-refreshed per branch) */}
          <div className="sm:col-span-2">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-xs text-slate-400">
                <FileCode2 className="h-3.5 w-3.5 text-sky-400" />
                Config Path (branch: <span className="mono text-slate-200">{branch}</span>)
                {loadingConfigs && <span className="text-slate-500">· loading…</span>}
              </span>
              {configs.length > 8 && !customConfigMode && (
                <input
                  value={configFilter}
                  onChange={(e) => setConfigFilter(e.target.value)}
                  placeholder="Filter configs…"
                  className="w-44 rounded-md border border-slate-700 bg-slate-950 px-2 py-0.5 text-[11px] text-slate-200"
                />
              )}
            </div>

            {!customConfigMode && configs.length > 0 ? (
              <select
                value={configInList ? configPath : CUSTOM_SENTINEL}
                onChange={(e) => {
                  if (e.target.value === CUSTOM_SENTINEL) {
                    setCustomConfigMode(true)
                  } else {
                    const nextPath = e.target.value
                    setConfigPath(nextPath)
                    const found = configs.find((c) => c.path === nextPath)
                    if (found?.model_family) setModelFamily(found.model_family)
                  }
                }}
                className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              >
                {groupedConfigs.map(([group, items]) => (
                  <optgroup key={group} label={group}>
                    {items.map((c) => (
                      <option key={c.path} value={c.path}>
                        {c.path}
                      </option>
                    ))}
                  </optgroup>
                ))}
                {!configInList && configPath && <option value={configPath}>{configPath}</option>}
                <option value={CUSTOM_SENTINEL}>Custom config path…</option>
              </select>
            ) : (
              <div className="mt-1 flex gap-1.5">
                <input
                  value={configPath}
                  onChange={(e) => setConfigPath(e.target.value)}
                  placeholder="configs/train.yaml"
                  className="mono w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                />
                {configs.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setCustomConfigMode(false)}
                    className="rounded-lg border border-slate-700 px-2.5 text-[11px] text-slate-400 hover:text-slate-200"
                  >
                    List
                  </button>
                )}
              </div>
            )}

            {repoError && <p className="mt-1 text-[11px] text-amber-400">{repoError}</p>}

            {/* YAML Quick Preview Pills */}
            {(loadingPreview || previewEntries.length > 0) && (
              <div className="mt-2 flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-1.5 text-[11px]">
                {loadingPreview ? (
                  <span className="text-slate-500">Loading config preview…</span>
                ) : (
                  previewEntries.map(([k, v]) => (
                    <span
                      key={k}
                      className="rounded bg-slate-800/90 px-2 py-0.5 text-slate-300"
                    >
                      <span className="text-slate-500">{k}:</span>{' '}
                      <span className="mono text-sky-300">{String(v)}</span>
                    </span>
                  ))
                )}
              </div>
            )}
          </div>

          {/* Unified Connected Data Source Selector */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 sm:col-span-2">
            <div className="mb-2 flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-xs font-medium text-slate-300">
                <Database className="h-3.5 w-3.5 text-emerald-400" />
                Data Source
              </span>
              <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
                {(
                  [
                    ['dataset', 'Versioned Dataset'],
                    ['pack', 'Feature Pack'],
                    ['none', 'Kaggle / Repo Default'],
                  ] as const
                ).map(([kind, label]) => (
                  <button
                    key={kind}
                    type="button"
                    onClick={() => {
                      setDataSourceKind(kind)
                      if (kind === 'dataset') setRunnerMode('dataset')
                      else setRunnerMode('contract')
                    }}
                    className={`rounded-md px-2.5 py-1 font-medium transition ${
                      dataSourceKind === kind
                        ? 'bg-emerald-600/30 text-emerald-200'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            {dataSourceKind === 'dataset' && (
              <div className="grid gap-2 sm:grid-cols-3">
                <label className="text-[11px] text-slate-400 sm:col-span-2">
                  Dataset {loadingDatasets && <span className="text-slate-500">(loading…)</span>}
                  {datasets.length > 0 ? (
                    <select
                      value={selectedDatasetName}
                      onChange={(e) => {
                        setSelectedDatasetName(e.target.value)
                        setSelectedDatasetVersion('latest')
                      }}
                      className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                    >
                      <option value="">— Select dataset —</option>
                      {datasets.map((d) => (
                        <option key={d.name} value={d.name}>
                          {d.name} (latest: {d.latest}, {d.batch_count} batches,{' '}
                          {(d.total_size_bytes / (1024 * 1024)).toFixed(0)} MB)
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      value={datasetSpecCustom}
                      onChange={(e) => setDatasetSpecCustom(e.target.value)}
                      placeholder="webtoon-unified@latest"
                      className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                    />
                  )}
                </label>
                {datasets.length > 0 && (
                  <label className="text-[11px] text-slate-400">
                    Version
                    <select
                      value={selectedDatasetVersion}
                      onChange={(e) => setSelectedDatasetVersion(e.target.value)}
                      disabled={!selectedDatasetName}
                      className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 disabled:opacity-50"
                    >
                      <option value="latest">
                        latest{datasetDetail?.latest ? ` (${datasetDetail.latest})` : ''}
                      </option>
                      {datasetVersionList.map((v) => (
                        <option key={v} value={v}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
            )}

            {dataSourceKind === 'pack' && (
              <select
                value={featurePack}
                onChange={(e) => setFeaturePack(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
              >
                <option value="">— Select Feature Pack —</option>
                {packs
                  .filter((p) => p.kind === 'feature_pack' || p.kind === 'dataset')
                  .map((p) => (
                    <option key={p.id} value={`${p.name}@${p.version}`}>
                      {p.name}@{p.version} ({p.size_mb.toFixed(1)} MB)
                    </option>
                  ))}
              </select>
            )}

            {dataSourceKind === 'none' && (
              <p className="text-[11px] text-slate-500">
                Uses the dataset configured inside your YAML config, repo data, or Kaggle Dataset Sources below.
              </p>
            )}
          </div>

          {/* Extra CLI Overrides */}
          <label className="text-xs text-slate-400 sm:col-span-2">
            Extra CLI Overrides (space-separated)
            <input
              value={overridesText}
              onChange={(e) => setOverridesText(e.target.value)}
              placeholder="--epochs 80 --batch-size 32"
              className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
          </label>

          {/* Collapsible Advanced Settings */}
          <div className="sm:col-span-2">
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="inline-flex items-center gap-1 text-xs font-medium text-slate-400 hover:text-slate-200"
            >
              {showAdvanced ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
              Advanced Settings (Entrypoint, Runner Mode, Kaggle/Colab Sources)
            </button>
            {showAdvanced && (
              <div className="mt-2 grid gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3 sm:grid-cols-2">
                <label className="text-xs text-slate-400">
                  Runner Mode
                  <select
                    value={runnerMode}
                    onChange={(e) => setRunnerMode(e.target.value as RunnerMode)}
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  >
                    <option value="contract">Standard Contract (Packs / Splits)</option>
                    <option value="dataset">Layered-Batch Dataset (name@version)</option>
                  </select>
                </label>
                <label className="text-xs text-slate-400">
                  Python Entrypoint (`-m`)
                  <input
                    value={entrypoint}
                    onChange={(e) => setEntrypoint(e.target.value)}
                    className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  />
                </label>
                {backend === 'kaggle' ? (
                  <label className="text-xs text-slate-400 sm:col-span-2">
                    Kaggle Dataset Sources (comma-separated owner/slug, optional)
                    <input
                      value={kaggleDatasets}
                      onChange={(e) => setKaggleDatasets(e.target.value)}
                      placeholder="username/my-dataset"
                      className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                    />
                  </label>
                ) : (
                  <label className="text-xs text-slate-400 sm:col-span-2">
                    Colab Google Drive Cache Dir (optional)
                    <input
                      value={gdriveCacheDir}
                      onChange={(e) => setGdriveCacheDir(e.target.value)}
                      placeholder="/content/drive/MyDrive/ModelsHub/datasets"
                      className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                    />
                  </label>
                )}
              </div>
            )}
          </div>

          {mode === 'resume' && (
            <>
              <label className="text-xs text-slate-400 sm:col-span-2">
                Resume Checkpoint Remote Path
                {checkpoints.length > 0 ? (
                  <select
                    value={resumeCheckpoint}
                    onChange={(e) => setResumeCheckpoint(e.target.value)}
                    className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  >
                    {checkpoints.map((c) => (
                      <option key={c.id} value={c.remote_key}>
                        {c.remote_key} ({(c.size_bytes / (1024 * 1024)).toFixed(1)} MB)
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    value={resumeCheckpoint}
                    onChange={(e) => setResumeCheckpoint(e.target.value)}
                    placeholder="runs/<job_id>/checkpoints/last.pt"
                    className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  />
                )}
              </label>
              <label className="text-xs text-slate-400 sm:col-span-2">
                Resume MLflow Run ID (optional)
                <input
                  value={resumeRunId}
                  onChange={(e) => setResumeRunId(e.target.value)}
                  className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                />
              </label>
            </>
          )}

          {sweepMode && (
            <label className="text-xs text-violet-300 sm:col-span-2">
              Sweep Grid (one override set per line, max 12 jobs)
              <textarea
                rows={4}
                value={sweepRowsText}
                onChange={(e) => setSweepRowsText(e.target.value)}
                className="mono mt-1 w-full rounded-lg border border-violet-500/40 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              />
            </label>
          )}
        </div>

        <div className="mt-6 flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-700 px-4 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={handleLaunch}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500"
          >
            <Rocket className="h-3.5 w-3.5" /> {sweepMode ? 'Enqueue Sweep' : 'Enqueue Job'}
          </button>
        </div>
      </div>
    </div>
  )
}
