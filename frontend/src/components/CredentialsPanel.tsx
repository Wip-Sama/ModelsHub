import {
  Bell,
  CheckCircle2,
  Copy,
  KeyRound,
  Send,
  ShieldCheck,
  Trash2,
  UploadCloud,
  UserCheck,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { hubApi, type ApiUser } from '../api/client'
import type { CredentialItem, PatToken } from '../types'

interface Props {
  user: ApiUser | null
  mlflowUri: string
  credentials: CredentialItem[]
  tokens: PatToken[]
  newlyCreatedToken?: string | null
  onDismissNewToken?: () => void
  onSaveCredential: (
    provider: CredentialItem['provider'],
    username: string,
    secret: string,
  ) => Promise<void> | void
  onTestCredential?: (provider: CredentialItem['provider']) => Promise<void> | void
  onCreateToken: (name: string) => Promise<void> | void
  onRevokeToken?: (tokenId: string) => Promise<void> | void
  onToast: (kind: 'success' | 'error' | 'info', title: string, message?: string) => void
  onRefreshUser: () => Promise<void> | void
}

export function CredentialsPanel({
  user,
  mlflowUri,
  credentials,
  tokens,
  newlyCreatedToken,
  onDismissNewToken,
  onSaveCredential,
  onTestCredential,
  onCreateToken,
  onRevokeToken,
  onToast,
  onRefreshUser,
}: Props) {
  const [newTokenName, setNewTokenName] = useState('')
  const [editing, setEditing] = useState<CredentialItem['provider'] | null>(null)
  const [draftUser, setDraftUser] = useState('')
  const [draftSecret, setDraftSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)

  const [botConfigured, setBotConfigured] = useState(false)
  const [defaultChatConfigured, setDefaultChatConfigured] = useState(false)
  const [chatId, setChatId] = useState('')
  const [discordUrl, setDiscordUrl] = useState('')
  const [webhookUrl, setWebhookUrl] = useState('')
  const [notifyComplete, setNotifyComplete] = useState(true)
  const [notifyFail, setNotifyFail] = useState(true)
  const [notifyStop, setNotifyStop] = useState(true)
  const [notifySubmit, setNotifySubmit] = useState(false)

  const providerLabels: Record<CredentialItem['provider'], { title: string; desc: string }> = {
    kaggle: {
      title: 'Kaggle Account (Per-User)',
      desc: 'Isolated KAGGLE_API_TOKEN & 2 private kernel slots so teammates never overwrite each other.',
    },
    colab: {
      title: 'Google Colab ADC (Per-User, Optional)',
      desc: 'Encrypted application_default_credentials.json unpacked to isolated CLOUDSDK_CONFIG per user.',
    },
    mlflow: {
      title: 'MLflow OIDC Access Key (Per-User)',
      desc: mlflowUri
        ? `Personal credentials injected ONLY into your jobs for ${mlflowUri}.`
        : 'Personal MLflow Access Key injected ONLY into your cloud training jobs.',
    },
    github: {
      title: 'GitHub PAT Override (Optional)',
      desc: 'Leave blank to use the server read-only fine-grained PAT for the configured repository.',
    },
  }

  useEffect(() => {
    let active = true
    hubApi
      .getTelegramStatus()
      .then((res) => {
        if (!active) return
        setBotConfigured(res.bot_configured)
        setDefaultChatConfigured(res.default_chat_configured)
        setChatId(res.user_chat_id || '')
        setDiscordUrl(String(user?.preferences?.discord_webhook_url ?? ''))
        setWebhookUrl(String(user?.preferences?.webhook_url ?? ''))
        setNotifyComplete(Boolean(res.preferences.telegram_notify_complete ?? true))
        setNotifyFail(Boolean(res.preferences.telegram_notify_fail ?? true))
        setNotifyStop(Boolean(res.preferences.telegram_notify_stop ?? true))
        setNotifySubmit(Boolean(res.preferences.telegram_notify_submit ?? false))
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [user])

  const saveTelegramPrefs = async () => {
    setBusy(true)
    try {
      await hubApi.updatePreferences({
        telegram_chat_id: chatId.trim(),
        discord_webhook_url: discordUrl.trim(),
        webhook_url: webhookUrl.trim(),
        telegram_notify_complete: notifyComplete,
        telegram_notify_fail: notifyFail,
        telegram_notify_stop: notifyStop,
        telegram_notify_submit: notifySubmit,
      })
      onToast('success', 'Notification preferences saved')
      await onRefreshUser()
    } catch (err) {
      onToast('error', 'Failed to save notification settings', err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const testChannel = async (channel: 'telegram' | 'discord' | 'webhook') => {
    setBusy(true)
    onToast('info', `Sending ${channel} test...`)
    try {
      const target =
        channel === 'telegram'
          ? chatId.trim() || undefined
          : channel === 'discord'
            ? discordUrl.trim() || undefined
            : webhookUrl.trim() || undefined
      const res = await hubApi.testNotification(channel, target)
      onToast(res.ok ? 'success' : 'error', `${channel} test ${res.ok ? 'delivered' : 'failed'}`, res.detail)
    } catch (err) {
      onToast('error', `${channel} test failed`, err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-6">
      {user && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <UserCheck className="h-5 w-5 text-emerald-400" />
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm font-semibold text-slate-100">{user.display_name}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      user.role === 'admin'
                        ? 'bg-amber-500/15 text-amber-300'
                        : 'bg-slate-800 text-slate-300'
                    }`}
                  >
                    role: {user.role}
                  </span>
                </div>
                <p className="mono text-[11px] text-slate-400">{user.email}</p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="text-slate-500">OIDC groups/roles:</span>
              {user.oidc_groups && user.oidc_groups.length > 0 ? (
                user.oidc_groups.map((g) => (
                  <span
                    key={g}
                    className="mono rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[10px] text-sky-300"
                  >
                    {g}
                  </span>
                ))
              ) : (
                <span className="text-slate-500">none recorded</span>
              )}
            </div>
          </div>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="mb-4 flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-emerald-400" />
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                My Encrypted Credential Vault (Fernet)
              </h3>
              <p className="text-xs text-slate-400">
                Secrets are encrypted at rest and never returned in API responses or logs.
              </p>
            </div>
          </div>
          <div className="space-y-3">
            {credentials.map((cred) => {
              const meta = providerLabels[cred.provider]
              return (
                <div key={cred.provider} className="rounded-lg border border-slate-800 bg-slate-950/70 p-3.5">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-slate-100">{meta.title}</span>
                        {cred.configured ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                            <CheckCircle2 className="h-3 w-3" /> {cred.verification_status}
                          </span>
                        ) : (
                          <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] text-slate-400">
                            Not set
                          </span>
                        )}
                      </div>
                      <p className="mt-0.5 text-xs text-slate-400">{meta.desc}</p>
                      {cred.configured && (
                        <p className="mono mt-1.5 text-[11px] text-slate-300">
                          user: {cred.username || '—'} · hint: {cred.masked_hint}
                        </p>
                      )}
                      {cred.verification_message && (
                        <p className="mt-1 text-[11px] text-slate-500">{cred.verification_message}</p>
                      )}
                    </div>
                    <div className="flex shrink-0 gap-1.5">
                      {cred.configured && onTestCredential && (
                        <button
                          disabled={busy}
                          onClick={() => void onTestCredential(cred.provider)}
                          className="rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-sky-300 hover:border-sky-500/60"
                        >
                          Test
                        </button>
                      )}
                      <button
                        onClick={() => {
                          setEditing(editing === cred.provider ? null : cred.provider)
                          setDraftUser(cred.username)
                          setDraftSecret('')
                        }}
                        className="rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200 hover:border-emerald-500/60"
                      >
                        {cred.configured ? 'Rotate' : 'Add'}
                      </button>
                    </div>
                  </div>
                  {editing === cred.provider && (
                    <div className="mt-3 flex flex-wrap gap-2 border-t border-slate-800 pt-3">
                      <input
                        value={draftUser}
                        onChange={(e) => setDraftUser(e.target.value)}
                        placeholder={cred.provider === 'colab' ? 'adc' : 'username / email'}
                        className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 outline-none focus:border-emerald-500"
                      />
                      <input
                        type="password"
                        value={draftSecret}
                        onChange={(e) => setDraftSecret(e.target.value)}
                        placeholder={cred.provider === 'colab' ? 'Paste ADC JSON' : 'Secret / API token'}
                        className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 outline-none focus:border-emerald-500"
                      />
                      <button
                        disabled={busy}
                        onClick={async () => {
                          setBusy(true)
                          try {
                            await onSaveCredential(
                              cred.provider,
                              draftUser || (cred.provider === 'colab' ? 'adc' : ''),
                              draftSecret,
                            )
                            setEditing(null)
                            setDraftSecret('')
                          } finally {
                            setBusy(false)
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                      >
                        <UploadCloud className="h-3.5 w-3.5" /> Save
                      </button>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>

        <div className="space-y-6">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="mb-4 flex items-center gap-2">
              <KeyRound className="h-5 w-5 text-sky-400" />
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  CLI Personal Access Tokens (PATs)
                </h3>
                <p className="text-xs text-slate-400">
                  Use Bearer tokens in CLI or run <span className="mono">modelshub auth login</span>.
                </p>
              </div>
            </div>

            {newlyCreatedToken && (
              <div className="mb-4 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-emerald-300">
                    Save this token now — shown only once:
                  </span>
                  <button onClick={onDismissNewToken} className="text-[11px] text-slate-400 hover:text-slate-200">
                    Dismiss
                  </button>
                </div>
                <div className="mt-2 flex items-center gap-2">
                  <code className="mono flex-1 overflow-x-auto rounded bg-slate-950 px-2.5 py-1.5 text-[11px] text-emerald-200">
                    {newlyCreatedToken}
                  </code>
                  <button
                    onClick={() => {
                      void navigator.clipboard.writeText(newlyCreatedToken)
                      setCopied(true)
                      setTimeout(() => setCopied(false), 1800)
                    }}
                    className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1.5 text-[11px] font-medium text-white hover:bg-emerald-500"
                  >
                    <Copy className="h-3 w-3" /> {copied ? 'Copied' : 'Copy'}
                  </button>
                </div>
              </div>
            )}

            <div className="mb-4 flex gap-2">
              <input
                value={newTokenName}
                onChange={(e) => setNewTokenName(e.target.value)}
                placeholder="Token name (e.g. workstation-cli)"
                className="flex-1 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 outline-none focus:border-sky-500"
              />
              <button
                disabled={busy || !newTokenName.trim()}
                onClick={async () => {
                  if (!newTokenName.trim()) return
                  setBusy(true)
                  try {
                    await onCreateToken(newTokenName.trim())
                    setNewTokenName('')
                  } finally {
                    setBusy(false)
                  }
                }}
                className="rounded-md bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
              >
                New PAT
              </button>
            </div>

            <div className="space-y-2.5">
              {tokens.length === 0 ? (
                <p className="text-xs text-slate-500">No active tokens yet.</p>
              ) : (
                tokens.map((tok) => (
                  <div
                    key={tok.id}
                    className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5"
                  >
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-slate-100">{tok.name}</span>
                        <span className="mono rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-sky-300">
                          {tok.prefix}...
                        </span>
                        {tok.revoked && (
                          <span className="rounded bg-rose-500/15 px-1.5 py-0.5 text-[10px] text-rose-300">
                            revoked
                          </span>
                        )}
                      </div>
                      <p className="mt-0.5 text-[11px] text-slate-400">
                        scopes: {tok.scopes.join(', ')} · last used:{' '}
                        {tok.last_used_at ? tok.last_used_at.slice(0, 16).replace('T', ' ') : 'never'}
                      </p>
                    </div>
                    {!tok.revoked && onRevokeToken && (
                      <button
                        title="Revoke token"
                        onClick={() => void onRevokeToken(tok.id)}
                        className="rounded-md p-1.5 text-slate-500 hover:bg-rose-500/15 hover:text-rose-300"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="mb-3 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Bell className="h-5 w-5 text-violet-400" />
                <div>
                  <h3 className="text-sm font-semibold text-slate-100">Telegram Notifications</h3>
                  <p className="text-xs text-slate-400">Receive job alerts from the Hub bot.</p>
                </div>
              </div>
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                  botConfigured ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'
                }`}
              >
                {botConfigured ? 'bot ready' : 'bot unset'}
              </span>
            </div>

            <div className="space-y-3 text-xs">
              <label className="block text-slate-400">
                My Telegram Chat ID{' '}
                {defaultChatConfigured && <span className="text-slate-500">(optional)</span>}
                <input
                  value={chatId}
                  onChange={(e) => setChatId(e.target.value)}
                  placeholder="e.g. 123456789 or -100..."
                  className="mono mt-1 w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 outline-none focus:border-violet-500"
                />
              </label>

              <label className="block text-slate-400">
                Discord Webhook URL <span className="text-slate-500">(optional)</span>
                <input
                  value={discordUrl}
                  onChange={(e) => setDiscordUrl(e.target.value)}
                  placeholder="https://discord.com/api/webhooks/..."
                  className="mono mt-1 w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 outline-none focus:border-violet-500"
                />
              </label>

              <label className="block text-slate-400">
                Generic JSON Webhook URL <span className="text-slate-500">(optional — Slack/ntfy/custom)</span>
                <input
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  placeholder="https://hooks.example.com/modelshub"
                  className="mono mt-1 w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 outline-none focus:border-violet-500"
                />
              </label>

              <div className="grid grid-cols-2 gap-2 text-slate-300">
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={notifyComplete} onChange={(e) => setNotifyComplete(e.target.checked)} className="accent-emerald-500" />
                  On Complete
                </label>
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={notifyFail} onChange={(e) => setNotifyFail(e.target.checked)} className="accent-rose-500" />
                  On Failure
                </label>
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={notifyStop} onChange={(e) => setNotifyStop(e.target.checked)} className="accent-amber-500" />
                  On Stop
                </label>
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={notifySubmit} onChange={(e) => setNotifySubmit(e.target.checked)} className="accent-sky-500" />
                  On Submit
                </label>
              </div>

              <div className="flex flex-wrap gap-2 pt-1">
                <button
                  disabled={busy}
                  onClick={() => void saveTelegramPrefs()}
                  className="rounded-md bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-500 disabled:opacity-50"
                >
                  Save Preferences
                </button>
                <button
                  disabled={busy || !botConfigured}
                  onClick={() => void testChannel('telegram')}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-violet-500/60 disabled:opacity-40"
                >
                  <Send className="h-3.5 w-3.5" /> Test Telegram
                </button>
                <button
                  disabled={busy}
                  onClick={() => void testChannel('discord')}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-sky-500/60 disabled:opacity-40"
                >
                  <Send className="h-3.5 w-3.5" /> Test Discord
                </button>
                <button
                  disabled={busy}
                  onClick={() => void testChannel('webhook')}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-emerald-500/60 disabled:opacity-40"
                >
                  <Send className="h-3.5 w-3.5" /> Test Webhook
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
