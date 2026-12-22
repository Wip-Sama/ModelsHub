export interface AuthConfig {
  project_name: string
  default_entrypoint: string
  default_branch: string
  leaderboard_metrics: string[]
  oidc_configured: boolean
  dev_auth_enabled: boolean
  mlflow_tracking_uri: string
  storage_public_base_url: string
}

export interface ApiUser {
  id: string
  email: string
  display_name: string
  role: 'admin' | 'member'
  oidc_groups: string[]
  preferences: {
    telegram_chat_id?: string
    telegram_notify_complete?: boolean
    telegram_notify_fail?: boolean
    telegram_notify_stop?: boolean
    telegram_notify_submit?: boolean
    discord_webhook_url?: string
    webhook_url?: string
    [key: string]: unknown
  }
  auth_method: string
  scopes: string[]
}

export interface AdminUserRow {
  id: string
  email: string
  display_name: string
  role: 'admin' | 'member'
  oidc_groups: string[]
  created_at: string
  last_login_at: string
  active_pats: number
  total_jobs: number
  credentials: {
    kaggle?: string | null
    colab?: string | null
    mlflow?: string | null
    github?: string | null
  }
}

export interface AdminTokenRow {
  id: string
  user_id: string
  owner_name: string
  owner_email: string
  name: string
  token_prefix: string
  scopes: string[]
  expires_at: number | null
  revoked_at: string | null
  last_used_at: string | null
  created_at: string
}

export interface AdminOverview {
  timestamp_utc: string
  system: {
    service: string
    project_name: string
    version: string
    public_url: string
    oidc_configured: boolean
    oidc_issuer_url: string
    dev_auth_enabled: boolean
    service_token_configured: boolean
    mlflow_tracking_uri: string
    repo_url: string
    github_token_configured: boolean
    telegram_configured: boolean
    telegram_default_chat_configured: boolean
    discord_configured?: boolean
    webhook_configured?: boolean
    log_retention_days?: number
    active_sessions: number
    feature_packs_count: number
    job_counts: {
      total: number
      running: number
      completed: number
      failed: number
    }
  }
  storage: {
    backend: string
    base_dir: string
    public_base_url: string
    prefixes: Record<string, string>
    ssd_cache_mb: number
    max_cache_mb?: number | null
    utilization_pct?: number | null
    cached_files: Array<{ path: string; size_mb: number }>
  }
  users: AdminUserRow[]
}

export interface ComputeQuotaResponse {
  user_id: string
  kaggle: {
    configured: boolean
    slug?: string
    url?: string
    status_text?: string
    error?: string
  }
  colab: {
    configured: boolean
    stdout?: string
    stderr?: string
    error?: string
  }
}

export interface DatasetSummary {
  name: string
  latest: string
  version_count: number
  batch_count: number
  total_size_bytes: number
}

export interface DatasetDetail {
  dataset: string
  latest: string
  versions: Record<string, { batches: string[]; note?: string; created_utc?: string }>
  batches: Record<
    string,
    {
      remote_key: string
      sha256: string
      size_bytes: number
      file_count?: number
      note?: string
      created_utc?: string
      cached_on_ssd?: boolean
    }
  >
}

export interface StorageEntry {
  name: string
  is_dir: boolean
  size: number | null
}

export interface RepoBranchesResponse {
  repo: string
  default_branch: string
  branches: string[]
  configured: boolean
}

export interface RepoConfigEntry {
  path: string
  group: string
  model_family: string
}

export interface RepoConfigsResponse {
  repo?: string
  branch: string
  configs: RepoConfigEntry[]
  configured: boolean
}

export interface RepoConfigPreviewResponse {
  path: string
  branch: string
  model_family: string
  summary: Record<string, string | number | boolean>
  raw_preview: string
}

export interface MlflowModelsResponse {
  tracking_uri: string
  registered_models: Array<{
    name: string
    latest_version: string
    run_id: string
    status: string
    key_metric: string
    run_url?: string
  }>
  runs: Array<{
    run_id: string
    run_name: string
    experiment_id: string
    status: string
    key_metric: string
    run_url?: string
  }>
  error?: string
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: 'same-origin',
    headers: {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers ?? {}),
    },
    ...init,
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const parsed = await res.json()
      if (parsed?.detail) detail = String(parsed.detail)
    } catch {
      // ignore non-json
    }
    const err = new Error(`HTTP ${res.status}: ${detail}`) as Error & { status?: number }
    err.status = res.status
    throw err
  }
  return res.json() as Promise<T>
}

export const hubApi = {
  getAuthConfig: () => apiFetch<AuthConfig>('/api/auth/config'),
  getMe: () => apiFetch<ApiUser>('/api/me'),
  updatePreferences: (body: Record<string, unknown>) =>
    apiFetch<{ ok: boolean; preferences: ApiUser['preferences'] }>('/api/me/preferences', {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  logout: () => apiFetch<{ ok: boolean }>('/auth/logout', { method: 'POST' }),

  // Notifications (Telegram + Discord + Generic Webhook)
  getTelegramStatus: () =>
    apiFetch<{
      bot_configured: boolean
      default_chat_configured: boolean
      user_chat_id: string
      preferences: Record<string, boolean>
    }>('/api/notifications/telegram/status'),
  testTelegram: (chat_id?: string) =>
    apiFetch<{ ok: boolean; chat_id: string; detail: string }>('/api/notifications/telegram/test', {
      method: 'POST',
      body: JSON.stringify({ chat_id: chat_id || null }),
    }),
  getNotificationStatus: () =>
    apiFetch<{
      telegram: { bot_configured: boolean; default_chat_configured: boolean; user_chat_id: string }
      discord: { server_default_configured: boolean; user_webhook_configured: boolean }
      webhook: { server_default_configured: boolean; user_webhook_configured: boolean }
      preferences: Record<string, boolean>
    }>('/api/notifications/status'),
  testNotification: (channel: 'telegram' | 'discord' | 'webhook', target?: string) =>
    apiFetch<{ ok: boolean; channel: string; detail: string }>('/api/notifications/test', {
      method: 'POST',
      body: JSON.stringify({ channel, target: target || null }),
    }),

  // Credentials & PATs
  listCredentials: () => apiFetch<Array<Record<string, unknown>>>('/api/credentials'),
  upsertCredential: (provider: string, body: Record<string, unknown>) =>
    apiFetch<Record<string, unknown>>(`/api/credentials/${provider}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  testCredential: (provider: string) =>
    apiFetch<{ ok: boolean; message: string }>(`/api/credentials/${provider}/test`, {
      method: 'POST',
    }),
  deleteCredential: (provider: string) =>
    apiFetch<{ ok: boolean }>(`/api/credentials/${provider}`, { method: 'DELETE' }),

  listTokens: () => apiFetch<Array<Record<string, unknown>>>('/api/tokens'),
  createToken: (name: string, scopes: string[], expires_days = 90) =>
    apiFetch<{ id: string; name: string; token_prefix: string; token: string; scopes: string[] }>(
      '/api/tokens',
      { method: 'POST', body: JSON.stringify({ name, scopes, expires_days }) },
    ),
  revokeToken: (tokenId: string) =>
    apiFetch<{ ok: boolean }>(`/api/tokens/${tokenId}`, { method: 'DELETE' }),

  // Experiments, Sweeps, Compute Quota & Packs
  getLeaderboard: () =>
    apiFetch<{ count: number; entries: Array<Record<string, unknown>> }>('/api/leaderboard'),
  listPacks: () => apiFetch<Array<Record<string, unknown>>>('/api/packs'),
  getJobLogs: (jobId: string, tail = 200) =>
    apiFetch<{ job_id: string; logs: string }>(`/api/jobs/${jobId}/logs?tail=${tail}`),
  getJobEval: (jobId: string) => apiFetch<Record<string, unknown>>(`/api/jobs/${jobId}/eval`),
  submitJob: (body: Record<string, unknown>) =>
    apiFetch<Record<string, unknown>>('/api/jobs/submit', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  submitSweep: (body: { base: Record<string, unknown>; grid: string[][] }) =>
    apiFetch<{ ok: boolean; count: number; jobs: Array<Record<string, unknown>> }>('/api/jobs/sweep', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  stopJob: (jobId: string) =>
    apiFetch<{ ok: boolean; already_stopped: boolean; detail: string }>(`/api/jobs/${jobId}/stop`, {
      method: 'POST',
    }),
  getComputeQuota: () => apiFetch<ComputeQuotaResponse>('/api/compute/quota'),
  colabStopAll: () =>
    apiFetch<{ returncode: number; stdout: string; stderr: string }>('/api/compute/colab/stop-all', {
      method: 'POST',
    }),

  // Storage, Datasets, Repo Discovery & MLflow Browsers
  listDatasets: () => apiFetch<{ datasets: DatasetSummary[] }>('/api/datasets'),
  getDataset: (name: string) => apiFetch<DatasetDetail>(`/api/datasets/${encodeURIComponent(name)}`),
  listRepoBranches: (refresh = false) =>
    apiFetch<RepoBranchesResponse>(`/api/repo/branches?refresh=${refresh ? 'true' : 'false'}`),
  listRepoConfigs: (branch: string, refresh = false) =>
    apiFetch<RepoConfigsResponse>(
      `/api/repo/configs?branch=${encodeURIComponent(branch)}&refresh=${refresh ? 'true' : 'false'}`,
    ),
  previewRepoConfig: (path: string, branch: string) =>
    apiFetch<RepoConfigPreviewResponse>(
      `/api/repo/config-preview?path=${encodeURIComponent(path)}&branch=${encodeURIComponent(branch)}`,
    ),
  listStorageEntries: (remoteDir = '') =>
    apiFetch<{ dir: string; entries: StorageEntry[] }>(
      remoteDir ? `/api/storage/list-entries/${remoteDir}` : '/api/storage/list-entries',
    ),
  deleteStoragePath: (remotePath: string, recursive = false) =>
    apiFetch<{ ok: boolean; path: string; deleted: boolean }>(
      `/api/storage/file/${remotePath}?recursive=${recursive ? 'true' : 'false'}`,
      { method: 'DELETE' },
    ),
  listMlflowModels: (includeRuns = true, limit = 25) =>
    apiFetch<MlflowModelsResponse>(
      `/api/mlflow/models?include_runs=${includeRuns ? 'true' : 'false'}&limit=${limit}`,
    ),

  // Admin & Maintenance
  getAdminOverview: () => apiFetch<AdminOverview>('/api/admin/overview'),
  listAllTokens: () => apiFetch<AdminTokenRow[]>('/api/admin/tokens'),
  updateUserRole: (userId: string, role: 'admin' | 'member') =>
    apiFetch<{ ok: boolean }>(`/api/admin/users/${userId}/role`, {
      method: 'PATCH',
      body: JSON.stringify({ role }),
    }),
  revokeUserSessions: (userId: string) =>
    apiFetch<{ ok: boolean; revoked_sessions: number }>(`/api/admin/users/${userId}/sessions`, {
      method: 'DELETE',
    }),
  adminRevokeToken: (tokenId: string) =>
    apiFetch<{ ok: boolean }>(`/api/admin/tokens/${tokenId}`, { method: 'DELETE' }),
  adminTestTelegram: (chat_id?: string) =>
    apiFetch<{ ok: boolean; chat_id: string; detail: string }>('/api/admin/telegram/test', {
      method: 'POST',
      body: JSON.stringify({ chat_id: chat_id || null }),
    }),
  runMaintenance: () =>
    apiFetch<{
      ok: boolean
      purged_sessions: number
      purged_tickets: number
      evicted_cache_files: number
      freed_cache_mb: number
      pruned_logs: number
    }>('/api/admin/maintenance/run', { method: 'POST' }),
  testStorageWrite: () =>
    apiFetch<{ ok: boolean; base_dir: string; latency_ms?: number; error?: string }>(
      '/api/storage/test-write',
      { method: 'POST' },
    ),
  initStorageFolders: () =>
    apiFetch<{ ok: boolean; folders: string[]; htaccess: boolean }>('/api/storage/init-storage', {
      method: 'POST',
    }),
  clearSsdCache: () =>
    apiFetch<{ ok: boolean; deleted_files: number; freed_mb: number }>('/api/cache', {
      method: 'DELETE',
    }),
  storageSpeedtest: (sizeMb = 5) =>
    apiFetch<{ ok: boolean; upload_mb_per_sec?: number; download_mb_per_sec?: number; error?: string }>(
      `/api/diag/speedtest/storage?size_mb=${sizeMb}`,
      { method: 'POST' },
    ),
  pruneJobs: (payload: { statuses?: string[]; all?: boolean; keep_latest?: number }) =>
    apiFetch<{ ok: boolean; deleted: number; remaining: number }>('/api/jobs/prune', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
}
