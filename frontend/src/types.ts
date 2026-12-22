export type JobStatus =
  | 'queued'
  | 'running'
  | 'submitted_to_kaggle'
  | 'completed'
  | 'failed'
  | 'cancelled'

export type ComputeBackend = 'kaggle' | 'colab'
export type RunnerMode = 'contract' | 'dataset'

export interface HistoryPoint {
  epoch: number
  [metric: string]: number
}

export interface JobArtifact {
  id: string
  kind: 'checkpoint' | 'eval_predictions' | 'metrics' | 'config' | 'plot'
  remote_key: string
  public_url: string
  size_bytes: number
  sha256: string
  created_at: string
}

export interface ExperimentRun {
  job_id: string
  parent_job_id?: string
  author_name: string
  backend: ComputeBackend
  gpu: string
  kaggle_slot?: string
  model_family: string
  runner_mode: RunnerMode
  entrypoint: string
  config_path: string
  overrides: string[]
  git_branch: string
  git_commit: string
  dataset_spec: string
  gdrive_cache_dir?: string
  kaggle_dataset_sources: string[]
  feature_pack_spec: string
  split_hash: string
  canonical_split_match: boolean
  status: JobStatus
  epoch: number
  total_epochs: number
  metrics: Record<string, number>
  mlflow_run_id?: string
  mlflow_url?: string
  artifacts: JobArtifact[]
  updated_at: string
  color: string
  history: HistoryPoint[]
  logs: string[]
  error?: string
}

export interface TimeSeriesEvalSimulation {
  id_sim: number
  r_ext?: number
  label: string
  points: Array<Record<string, number>>
}

export interface DetectionEvalClass {
  name: string
  ap50?: number
  ap50_95?: number
  precision?: number
  recall?: number
}

export interface EvalPayload {
  jobId: string
  modelFamily: string
  color: string
  schema?: string
  simulations?: Array<{
    id_sim: number
    r_ext?: number
    label?: string
    time: number[]
    true_A: number[]
    pred_A: number[]
    light_mse?: number
    light_mae?: number
  }>
  classes?: DetectionEvalClass[]
  pr_curve?: Array<{ recall: number; precision: number }>
  confusion_matrix?: {
    labels: string[]
    matrix: number[][]
  }
  metrics?: Record<string, number>
}

export interface StoragePack {
  id: string
  name: string
  version: string
  kind: 'feature_pack' | 'split' | 'dataset'
  size_mb: number
  sha256: string
  split_hash: string
  public_url: string
  created_by: string
  created_at: string
  note: string
}

export interface CredentialItem {
  provider: 'kaggle' | 'colab' | 'mlflow' | 'github'
  configured: boolean
  username: string
  masked_hint: string
  verification_status: 'ok' | 'unverified' | 'failed' | 'not_configured'
  verification_message?: string
  updated_at?: string
}

export interface PatToken {
  id: string
  name: string
  prefix: string
  scopes: string[]
  created_at: string
  last_used_at: string
  revoked: boolean
}
