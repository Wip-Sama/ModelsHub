import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  FolderPlus,
  Gauge,
  HardDrive,
  KeyRound,
  LogOut,
  RefreshCw,
  Send,
  Server,
  Shield,
  ShieldAlert,
  Trash2,
  Users,
  Wrench,
} from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { hubApi, type AdminOverview, type AdminTokenRow } from '../api/client'

interface Props {
  currentUserId: string
  onToast: (kind: 'success' | 'error' | 'info', title: string, message?: string) => void
}

function CredPill({ label, status }: { label: string; status?: string | null }) {
  if (!status) {
    return <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-600">{label}</span>
  }
  const ok = status === 'ok'
  return (
    <span
      className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
        ok ? 'bg-emerald-500/15 text-emerald-300' : status === 'failed' ? 'bg-rose-500/15 text-rose-300' : 'bg-sky-500/15 text-sky-300'
      }`}
    >
      {label}
    </span>
  )
}

export function AdminPanel({ currentUserId, onToast }: Props) {
  const [overview, setOverview] = useState<AdminOverview | null>(null)
  const [tokens, setTokens] = useState<AdminTokenRow[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [keepLatest, setKeepLatest] = useState(5)

  const loadData = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [ov, toks] = await Promise.all([hubApi.getAdminOverview(), hubApi.listAllTokens()])
      setOverview(ov)
      setTokens(toks)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadData()
  }, [loadData])

  const runAction = async (label: string, fn: () => Promise<{ ok?: boolean; msg: string }>) => {
    setBusyAction(label)
    try {
      const res = await fn()
      onToast(res.ok === false ? 'error' : 'success', label, res.msg)
      await loadData()
    } catch (err) {
      onToast('error', `${label} failed`, err instanceof Error ? err.message : String(err))
    } finally {
      setBusyAction(null)
    }
  }

  if (error) {
    return (
      <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-5 text-sm text-rose-200">
        <div className="flex items-center gap-2 font-semibold">
          <ShieldAlert className="h-5 w-5" /> Admin access error
        </div>
        <p className="mt-1 text-xs text-rose-300">{error}</p>
      </div>
    )
  }

  if (!overview) {
    return <p className="text-xs text-slate-400">Loading admin console...</p>
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30">
            <Shield className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-lg font-semibold text-slate-100">Admin Console</h2>
            <p className="text-xs text-slate-400">
              Team roles, OIDC groups, PAT audit, Telegram bot, storage maintenance, and job pruning.
            </p>
          </div>
        </div>
        <button
          onClick={() => void loadData()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </button>
      </div>

      {overview.system.dev_auth_enabled && (
        <div className="flex items-start gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <div>
            <p className="font-semibold">Dev Preview Auth is active (`HUB_ALLOW_DEV_AUTH=true`)</p>
            <p className="mt-0.5 text-amber-200/80">
              Set <span className="mono">HUB_ALLOW_DEV_AUTH=false</span> and configure OIDC in <span className="mono">.env</span> for production.
            </p>
          </div>
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Auth &amp; OIDC</span>
            <Server className="h-4 w-4 text-emerald-400" />
          </div>
          <p className="mt-2 text-sm font-semibold text-slate-100">
            {overview.system.oidc_configured ? 'OIDC Active' : 'Dev Preview Mode'}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            {overview.system.active_sessions} session(s) · service token: {overview.system.service_token_configured ? 'set' : 'off'}
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Storage Backend</span>
            <HardDrive className="h-4 w-4 text-sky-400" />
          </div>
          <p className="mt-2 text-sm font-semibold text-slate-100">{overview.storage.backend}</p>
          <p className="mono mt-0.5 truncate text-[11px] text-slate-400">
            {overview.storage.public_base_url || overview.storage.base_dir}
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Telegram Bot</span>
            <Bell className="h-4 w-4 text-violet-400" />
          </div>
          <p className="mt-2 text-sm font-semibold text-slate-100">
            {overview.system.telegram_configured ? 'Configured' : 'Not Configured'}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            Default chat: {overview.system.telegram_default_chat_configured ? 'set' : 'unset'}
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Jobs &amp; Cache</span>
            <CheckCircle2 className="h-4 w-4 text-amber-400" />
          </div>
          <p className="mt-2 text-sm font-semibold text-slate-100">
            {overview.system.job_counts.total} jobs · {overview.storage.ssd_cache_mb.toFixed(1)} MB
            {overview.storage.max_cache_mb ? ` / ${(overview.storage.max_cache_mb / 1024).toFixed(1)} GB` : ''}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            {overview.system.job_counts.running} running · {overview.system.job_counts.failed} failed
          </p>
          {overview.storage.utilization_pct != null && (
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className="h-full bg-amber-400"
                style={{ width: `${Math.min(100, overview.storage.utilization_pct)}%` }}
              />
            </div>
          )}
        </div>
      </div>

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
            <Users className="h-4 w-4 text-emerald-400" /> Team Members ({overview.users.length})
          </div>
          <span className="text-[11px] text-slate-500">Secrets are encrypted per user</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
              <tr>
                <th className="px-4 py-2.5">Member</th>
                <th className="px-4 py-2.5">Role</th>
                <th className="px-4 py-2.5">OIDC Groups</th>
                <th className="px-4 py-2.5">Vault</th>
                <th className="px-4 py-2.5 text-right">PATs</th>
                <th className="px-4 py-2.5 text-right">Jobs</th>
                <th className="px-4 py-2.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {overview.users.map((u) => {
                const isSelf = u.id === currentUserId
                return (
                  <tr key={u.id} className="hover:bg-slate-800/30">
                    <td className="px-4 py-2.5">
                      <div className="font-semibold text-slate-100">
                        {u.display_name} {isSelf && <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">you</span>}
                      </div>
                      <div className="mono text-[10px] text-slate-500">{u.email}</div>
                    </td>
                    <td className="px-4 py-2.5">
                      <select
                        value={u.role}
                        disabled={isSelf || busyAction !== null}
                        onChange={(e) => {
                          const nextRole = e.target.value as 'admin' | 'member'
                          void runAction('Role Updated', async () => {
                            await hubApi.updateUserRole(u.id, nextRole)
                            return { msg: `Updated ${u.display_name} to ${nextRole}.` }
                          })
                        }}
                        className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 disabled:opacity-50"
                      >
                        <option value="admin">admin</option>
                        <option value="member">member</option>
                      </select>
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="flex flex-wrap gap-1">
                        {u.oidc_groups?.length ? (
                          u.oidc_groups.map((g) => (
                            <span key={g} className="mono rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-[10px] text-sky-300">
                              {g}
                            </span>
                          ))
                        ) : (
                          <span className="text-[10px] text-slate-500">—</span>
                        )}
                      </div>
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="flex flex-wrap gap-1">
                        <CredPill label="Kaggle" status={u.credentials.kaggle} />
                        <CredPill label="Colab" status={u.credentials.colab} />
                        <CredPill label="MLflow" status={u.credentials.mlflow} />
                        <CredPill label="GitHub" status={u.credentials.github} />
                      </div>
                    </td>
                    <td className="mono px-4 py-2.5 text-right text-slate-300">{u.active_pats}</td>
                    <td className="mono px-4 py-2.5 text-right text-slate-300">{u.total_jobs}</td>
                    <td className="px-4 py-2.5 text-right">
                      <button
                        disabled={busyAction !== null}
                        onClick={() =>
                          void runAction('Sessions Revoked', async () => {
                            const res = await hubApi.revokeUserSessions(u.id)
                            return { msg: `Revoked ${res.revoked_sessions} session(s) for ${u.display_name}.` }
                          })
                        }
                        className="inline-flex items-center gap-1 rounded-md border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:border-rose-500/50 hover:text-rose-300 disabled:opacity-40"
                      >
                        <LogOut className="h-3 w-3" /> Sign Out
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Wrench className="h-4 w-4 text-sky-400" /> Storage, Telegram &amp; SSD Cache Tools
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Storage Write Probe', async () => {
                  const res = await hubApi.testStorageWrite()
                  return { ok: res.ok, msg: res.ok ? `OK in ${res.latency_ms} ms` : `FAILED: ${res.error}` }
                })
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs font-medium text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-40"
            >
              <CheckCircle2 className="h-3.5 w-3.5" /> Test Storage Write
            </button>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Init Storage Folders', async () => {
                  const res = await hubApi.initStorageFolders()
                  return { msg: `Initialized [${res.folders.join(', ')}] + .htaccess.` }
                })
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/10 px-3 py-2 text-xs font-medium text-sky-200 hover:bg-sky-500/20 disabled:opacity-40"
            >
              <FolderPlus className="h-3.5 w-3.5" /> Init Folders + .htaccess
            </button>
            <button
              disabled={busyAction !== null || !overview.system.telegram_configured}
              onClick={() =>
                void runAction('Telegram Bot Test', async () => {
                  const res = await hubApi.adminTestTelegram()
                  return { ok: res.ok, msg: res.detail }
                })
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-500/10 px-3 py-2 text-xs font-medium text-violet-200 hover:bg-violet-500/20 disabled:opacity-40"
            >
              <Send className="h-3.5 w-3.5" /> Test Telegram Bot
            </button>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Speedtest (5 MB)', async () => {
                  const res = await hubApi.storageSpeedtest(5)
                  return {
                    ok: res.ok,
                    msg: res.ok ? `UP ${res.upload_mb_per_sec} MB/s · DOWN ${res.download_mb_per_sec} MB/s` : `Failed: ${res.error}`,
                  }
                })
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
            >
              <Gauge className="h-3.5 w-3.5" /> Speedtest (5 MB)
            </button>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Clear SSD Cache', async () => {
                  const res = await hubApi.clearSsdCache()
                  return { msg: `Removed ${res.deleted_files} file(s), freed ${res.freed_mb} MB.` }
                })
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-40"
            >
              <Trash2 className="h-3.5 w-3.5" /> Clear SSD Cache
            </button>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Maintenance Cycle', async () => {
                  const res = await hubApi.runMaintenance()
                  return {
                    msg: `Purged ${res.purged_sessions} sessions, ${res.purged_tickets} tickets, ${res.pruned_logs} logs, evicted ${res.evicted_cache_files} cache file(s).`,
                  }
                })
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-40"
            >
              <Wrench className="h-3.5 w-3.5" /> Run Maintenance Now
            </button>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Trash2 className="h-4 w-4 text-amber-400" /> Job History Maintenance
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1.5 text-xs text-slate-400">
              Keep latest
              <input
                type="number"
                min={0}
                max={100}
                value={keepLatest}
                onChange={(e) => setKeepLatest(Number(e.target.value) || 0)}
                className="mono w-16 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100"
              />
            </label>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Prune Jobs', async () => {
                  const res = await hubApi.pruneJobs({
                    statuses: ['failed', 'cancelled', 'superseded'],
                    keep_latest: keepLatest,
                  })
                  return { msg: `Pruned ${res.deleted} job(s); ${res.remaining} remaining.` }
                })
              }
              className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-40"
            >
              Prune Failed/Cancelled
            </button>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction('Prune All Non-Running', async () => {
                  const res = await hubApi.pruneJobs({ all: true, keep_latest: keepLatest })
                  return { msg: `Pruned ${res.deleted} job(s); ${res.remaining} remaining.` }
                })
              }
              className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-40"
            >
              Prune All Non-Running
            </button>
          </div>
        </div>
      </div>

      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
        <div className="flex items-center gap-2 border-b border-slate-800 px-4 py-3 text-xs font-semibold text-slate-200">
          <KeyRound className="h-4 w-4 text-sky-400" /> Team PAT Security Audit ({tokens.length})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-950/70 text-slate-400">
              <tr>
                <th className="px-4 py-2">Owner</th>
                <th className="px-4 py-2">Token Name</th>
                <th className="px-4 py-2">Prefix</th>
                <th className="px-4 py-2">Scopes</th>
                <th className="px-4 py-2">Status</th>
                <th className="px-4 py-2 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {tokens.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-4 text-center text-slate-500">
                    No Personal Access Tokens issued yet.
                  </td>
                </tr>
              ) : (
                tokens.map((t) => (
                  <tr key={t.id} className="hover:bg-slate-800/30">
                    <td className="px-4 py-2 text-slate-200">{t.owner_name}</td>
                    <td className="px-4 py-2 font-medium text-slate-100">{t.name}</td>
                    <td className="mono px-4 py-2 text-sky-300">{t.token_prefix}...</td>
                    <td className="px-4 py-2 text-[11px] text-slate-400">{t.scopes.join(', ')}</td>
                    <td className="px-4 py-2">
                      {t.revoked_at ? (
                        <span className="rounded bg-rose-500/15 px-2 py-0.5 text-[10px] text-rose-300">revoked</span>
                      ) : (
                        <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-300">active</span>
                      )}
                    </td>
                    <td className="px-4 py-2 text-right">
                      {!t.revoked_at && (
                        <button
                          disabled={busyAction !== null}
                          onClick={() =>
                            void runAction('Revoke PAT', async () => {
                              await hubApi.adminRevokeToken(t.id)
                              return { msg: `Revoked ${t.token_prefix} (${t.owner_name}).` }
                            })
                          }
                          className="rounded-md border border-rose-500/40 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-500/15 disabled:opacity-40"
                        >
                          Revoke
                        </button>
                      )}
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
