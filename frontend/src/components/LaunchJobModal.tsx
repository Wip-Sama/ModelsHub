import { Grid3X3, Rocket, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import type { ComputeBackend, ExperimentRun, RunnerMode, StoragePack } from '../types'

interface Props {
  open: boolean
  mode?: 'new' | 'clone' | 'resume'
  initialJob?: ExperimentRun | null
  onClose: () => void
  packs: StoragePack[]
  defaultEntrypoint: string
  defaultBranch: string
  onSubmit: (payload: Record<string, unknown>) => void
  onSubmitSweep?: (payload: { base: Record<string, unknown>; grid: string[][] }) => void
}

export function LaunchJobModal({
  open,
  mode = 'new',
  initialJob = null,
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
  const [configPath, setConfigPath] = useState('configs/default.yaml')
  const [branch, setBranch] = useState(defaultBranch || 'main')
  const [datasetSpec, setDatasetSpec] = useState('')
  const [featurePack, setFeaturePack] = useState('')
  const [overridesText, setOverridesText] = useState('')
  const [kaggleDatasets, setKaggleDatasets] = useState('')
  const [gdriveCacheDir, setGdriveCacheDir] = useState('')
  const [resumeCheckpoint, setResumeCheckpoint] = useState('')
  const [resumeRunId, setResumeRunId] = useState('')
  const [sweepMode, setSweepMode] = useState(false)
  const [sweepRowsText, setSweepRowsText] = useState('--lr 1e-3\n--lr 3e-4')

  useEffect(() => {
    if (!open) return
    setSweepMode(false)
    if (initialJob && (mode === 'clone' || mode === 'resume')) {
      setBackend(initialJob.backend)
      setGpu(initialJob.gpu)
      setRunnerMode(initialJob.runner_mode)
      setModelFamily(initialJob.model_family)
      setEntrypoint(initialJob.entrypoint)
      setConfigPath(initialJob.config_path)
      setBranch(initialJob.git_branch)
      setDatasetSpec(initialJob.dataset_spec || '')
      setFeaturePack(initialJob.feature_pack_spec || '')
      setOverridesText((initialJob.overrides ?? []).join(' '))
      setKaggleDatasets((initialJob.kaggle_dataset_sources ?? []).join(', '))
      setGdriveCacheDir(initialJob.gdrive_cache_dir || '')
      if (mode === 'resume') {
        const ckpts = (initialJob.artifacts ?? []).filter((a) => a.kind === 'checkpoint')
        setResumeCheckpoint(ckpts[0]?.remote_key ?? '')
        setResumeRunId(initialJob.mlflow_run_id ?? '')
      } else {
        setResumeCheckpoint('')
        setResumeRunId('')
      }
    } else {
      setEntrypoint(defaultEntrypoint || 'train')
      setBranch(defaultBranch || 'main')
      setResumeCheckpoint('')
      setResumeRunId('')
    }
  }, [open, mode, initialJob, defaultEntrypoint, defaultBranch])

  if (!open) return null

  const checkpoints = (initialJob?.artifacts ?? []).filter((a) => a.kind === 'checkpoint')
  const title =
    mode === 'resume'
      ? `Resume Job (${initialJob?.job_id ?? ''})`
      : mode === 'clone'
        ? `Clone Job (${initialJob?.job_id ?? ''})`
        : 'Launch Experiment Job'

  const handleLaunch = () => {
    const overrides = overridesText
      .split(/\s+/)
      .map((s) => s.trim())
      .filter(Boolean)
    const kaggle_dataset_sources = kaggleDatasets
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)

    const base: Record<string, unknown> = {
      backend,
      gpu,
      model_family: modelFamily,
      runner_mode: runnerMode,
      entrypoint,
      config_path: configPath,
      git_branch: branch,
      overrides,
      kaggle_dataset_sources,
      gdrive_cache_dir: backend === 'colab' && gdriveCacheDir.trim() ? gdriveCacheDir.trim() : undefined,
      dataset_spec: runnerMode === 'dataset' && datasetSpec.trim() ? datasetSpec.trim() : undefined,
      feature_pack_spec: runnerMode === 'contract' && featurePack ? featurePack : undefined,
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

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-2xl border border-slate-700 bg-slate-900 p-6 shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Rocket className="h-5 w-5 text-emerald-400" />
            <h3 className="text-base font-semibold text-slate-100">{title}</h3>
          </div>
          <div className="flex items-center gap-2">
            {onSubmitSweep && mode !== 'resume' && (
              <button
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
            <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100">
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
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
          <label className="text-xs text-slate-400">
            Model Family
            <input
              value={modelFamily}
              onChange={(e) => setModelFamily(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
          </label>
          <label className="text-xs text-slate-400">
            Git Branch
            <input
              value={branch}
              onChange={(e) => setBranch(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
          </label>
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
          <label className="text-xs text-slate-400 sm:col-span-2">
            Config Path (repo-relative)
            <input
              value={configPath}
              onChange={(e) => setConfigPath(e.target.value)}
              className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
          </label>

          {runnerMode === 'dataset' ? (
            <label className="text-xs text-slate-400 sm:col-span-2">
              Layered Dataset Spec (e.g. my-dataset@latest)
              <input
                value={datasetSpec}
                onChange={(e) => setDatasetSpec(e.target.value)}
                placeholder="dataset-name@latest"
                className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              />
            </label>
          ) : (
            <label className="text-xs text-slate-400 sm:col-span-2">
              Feature Pack / Dataset Pack (Optional)
              <select
                value={featurePack}
                onChange={(e) => setFeaturePack(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              >
                <option value="">None (use native Kaggle dataset / repo data)</option>
                {packs
                  .filter((p) => p.kind === 'feature_pack' || p.kind === 'dataset')
                  .map((p) => (
                    <option key={p.id} value={`${p.name}@${p.version}`}>
                      {p.name}@{p.version} ({p.size_mb.toFixed(1)} MB)
                    </option>
                  ))}
              </select>
            </label>
          )}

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

          <label className="text-xs text-slate-400 sm:col-span-2">
            Extra CLI Overrides (space-separated)
            <input
              value={overridesText}
              onChange={(e) => setOverridesText(e.target.value)}
              placeholder="--epochs 80 --batch-size 32"
              className="mono mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
          </label>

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
            onClick={onClose}
            className="rounded-lg border border-slate-700 px-4 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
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
